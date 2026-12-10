import csv
import json
import os
import smtplib
import subprocess
import sys
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

load_dotenv()

BASE_DIR = Path(__file__).parent
LEADS_CSV = BASE_DIR / "leads.csv"
ENRICHED_CSV = BASE_DIR / "leads_enriched.csv"
SENT_LOG = BASE_DIR / "sent_log.json"

app = FastAPI(title="Lead Hunter Dashboard")


class SendRequest(BaseModel):
    to_email: str
    subject: str
    body: str


def load_log() -> dict:
    if SENT_LOG.exists():
        return json.loads(SENT_LOG.read_text(encoding="utf-8"))
    return {"sent_emails": [], "daily_counts": {}}


def save_log(data: dict) -> None:
    SENT_LOG.write_text(json.dumps(data, indent=2), encoding="utf-8")


def read_enriched_rows() -> list[dict]:
    if not ENRICHED_CSV.exists():
        return []
    with ENRICHED_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@app.get("/")
def home():
    return FileResponse(BASE_DIR / "dashboard.html")


@app.get("/api/leads")
def get_leads():
    log = load_log()
    today = str(date.today())
    sent_set = {e.lower() for e in log.get("sent_emails", [])}
    rows = read_enriched_rows()
    for row in rows:
        raw_emails = row.get("Found Emails") or row.get("Email / Contact") or ""
        emails = [e.strip() for e in raw_emails.split(";") if "@" in e]
        row["_emails"] = emails
        row["_already_sent"] = any(e.lower() in sent_set for e in emails)

    return {
        "leads": rows,
        "sent_today": log.get("daily_counts", {}).get(today, 0),
        "daily_limit": int(os.getenv("DAILY_SEND_LIMIT", "15")),
        "gmail_configured": bool(os.getenv("GMAIL_ADDRESS") and os.getenv("GMAIL_APP_PASSWORD")),
    }


@app.post("/api/upload")
async def upload_csv(file: UploadFile = File(...)):
    content = await file.read()
    LEADS_CSV.write_bytes(content)

    proc = subprocess.run(
        [sys.executable, str(BASE_DIR / "email_finder.py")],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise HTTPException(status_code=500, detail=f"email_finder.py failed: {proc.stderr or proc.stdout}")

    return get_leads()


@app.post("/api/send")
def send_email(req: SendRequest):
    gmail_user = os.getenv("GMAIL_ADDRESS", "").strip()
    gmail_pass = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    daily_limit = int(os.getenv("DAILY_SEND_LIMIT", "15"))

    if not gmail_user or not gmail_pass:
        raise HTTPException(status_code=400, detail="Missing GMAIL_ADDRESS or GMAIL_APP_PASSWORD in .env")

    log = load_log()
    today = str(date.today())
    sent_today = log.get("daily_counts", {}).get(today, 0)

    if sent_today >= daily_limit:
        raise HTTPException(status_code=429, detail=f"Daily send limit ({daily_limit}) reached for today.")

    target = req.to_email.strip().lower()
    if target in {e.lower() for e in log.get("sent_emails", [])}:
        raise HTTPException(status_code=409, detail=f"Already sent an email to {target}.")

    msg = EmailMessage()
    msg["From"] = gmail_user
    msg["To"] = req.to_email.strip()
    msg["Subject"] = req.subject.strip()
    msg.set_content(req.body.strip())

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
            smtp.login(gmail_user, gmail_pass)
            smtp.send_message(msg)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gmail SMTP error: {exc}")

    log.setdefault("sent_emails", []).append(target)
    log.setdefault("daily_counts", {})[today] = sent_today + 1
    save_log(log)

    return {"ok": True, "sent_today": sent_today + 1, "daily_limit": daily_limit}
