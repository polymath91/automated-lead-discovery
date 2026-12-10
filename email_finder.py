"""Find public contact emails and social profiles for a CSV lead list.

Reads leads.csv (Business Name, Owner Name, Website URL) and writes
leads_enriched.csv with four added columns: Found Emails, MX Valid,
Social Links, and Status.

Status values:
    ok             at least one email domain has valid MX records
    no_mx          emails found, but none have valid MX records
    no_email       pages fetched, but no emails found
    fetch_failed   no page could be fetched
    invalid_url    website URL is malformed
    no_website     website URL is blank
    error          unexpected error while processing the row

MX Valid is "yes" when at least one found email domain has MX records,
"no" when emails were found but none passed, and blank when none were found.
"""

import csv
import re
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import dns.exception
import dns.resolver
import httpx
from bs4 import BeautifulSoup

INPUT_CSV = Path("leads.csv")
OUTPUT_CSV = Path("leads_enriched.csv")

REQUIRED_COLUMNS = ("Business Name", "Owner Name", "Website URL")
ENRICHMENT_COLUMNS = ("Found Emails", "MX Valid", "Social Links", "Status")

COMMON_PATHS = ("/contact", "/contact-us", "/about", "/about-us")
REQUEST_TIMEOUT = 10.0
MX_TIMEOUT = 5.0

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

ASSET_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".css", ".js", ".json", ".woff", ".woff2", ".ttf",
)

JUNK_DOMAINS = {
    "example.com", "example.org", "example.net",
    "sentry.io", "wix.com", "wixpress.com", "wixsite.com",
    "wordpress.com", "wordpress.org",
}

FACEBOOK_HOSTS = {
    "facebook.com", "m.facebook.com", "mbasic.facebook.com", "web.facebook.com",
}
INSTAGRAM_HOSTS = {"instagram.com", "m.instagram.com"}

SOCIAL_SKIP_SEGMENTS = {
    "facebook": {
        "about", "ads", "business", "connect", "dialog", "donate", "events",
        "friends", "gaming", "groups", "hashtag", "help", "home.php", "login",
        "marketplace", "messages", "notifications", "permalink.php", "photo",
        "photos", "plugins", "policies", "privacy", "r.php", "reel", "reels",
        "saved", "search", "settings", "share", "sharer", "story.php", "terms",
        "tr", "video", "video.php", "watch",
    },
    "instagram": {
        "about", "accounts", "challenge", "developer", "directory", "explore",
        "legal", "p", "reel", "reels", "share", "stories", "tv", "web",
    },
}


def normalize_url(raw_url: str) -> str | None:
    """Return a usable http(s) URL, or None if it is malformed."""
    raw_url = raw_url.strip()
    if not raw_url:
        return None

    if raw_url.startswith("//"):
        raw_url = "https:" + raw_url
    elif "://" not in raw_url:
        raw_url = "https://" + raw_url

    try:
        parsed = urlparse(raw_url)
    except ValueError:
        return None

    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    return raw_url


def is_junk_email(email: str) -> bool:
    email = email.lower().strip(".")
    if email.endswith(ASSET_SUFFIXES):
        return True

    domain = email.rsplit("@", 1)[-1]
    return any(
        domain == junk or domain.endswith("." + junk)
        for junk in JUNK_DOMAINS
    )


def has_mx(domain: str, cache: dict[str, bool]) -> bool:
    if domain in cache:
        return cache[domain]

    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=MX_TIMEOUT)
        valid = any(str(record.exchange) != "." for record in answers)
    except dns.exception.DNSException:
        valid = False

    cache[domain] = valid
    return valid


def parse_social_link(href: str, page_url: str) -> str | None:
    """Return a clean public Facebook/Instagram profile URL, else None."""
    href = href.strip()
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None

    parsed = urlparse(urljoin(page_url, href))
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    if host in FACEBOOK_HOSTS:
        network = "facebook"
    elif host in INSTAGRAM_HOSTS:
        network = "instagram"
    else:
        return None

    segments = [unquote(part) for part in parsed.path.split("/") if part]
    if not segments:
        return None

    first = segments[0].lower()
    if first in SOCIAL_SKIP_SEGMENTS[network]:
        return None

    if network == "facebook":
        if first.endswith(".php") and first != "profile.php":
            return None
        if first == "profile.php":
            profile_id = parse_qs(parsed.query).get("id", [""])[0]
            if not profile_id:
                return None
            return f"https://www.facebook.com/profile.php?id={profile_id}"
        if len(segments) == 1 or first in {"pages", "people"}:
            return "https://www.facebook.com/" + "/".join(segments).lower()
        return None

    # Instagram profile URLs have exactly one path segment (the username).
    if len(segments) == 1:
        return "https://www.instagram.com/" + segments[0].lower()
    return None


def extract_from_html(html: str, page_url: str) -> tuple[list[str], list[str]]:
    soup = BeautifulSoup(html, "html.parser")

    raw_emails = set(EMAIL_RE.findall(soup.get_text(" ", strip=True)))
    socials: list[str] = []

    for link in soup.find_all("a", href=True):
        href = link["href"]
        if href.strip().lower().startswith("mailto:"):
            decoded = unquote(href.strip()[7:])
            raw_emails.update(EMAIL_RE.findall(decoded))

        social = parse_social_link(href, page_url)
        if social and social not in socials:
            socials.append(social)

    emails = sorted({
        email.lower()
        for email in raw_emails
        if not is_junk_email(email)
    })
    return emails, socials


def fetch_page(client: httpx.Client, url: str) -> tuple[str | None, str]:
    """Fetch a page. Returns (html or None, status note)."""
    try:
        response = client.get(url)
    except httpx.HTTPError as exc:
        return None, type(exc).__name__

    if response.status_code >= 400:
        return None, str(response.status_code)
    return response.text, str(response.status_code)


def scan_site(
    client: httpx.Client,
    url: str,
) -> tuple[list[str], list[str], int]:
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    targets = [(url, "homepage")] + [
        (urljoin(origin, path), path) for path in COMMON_PATHS
    ]

    emails: set[str] = set()
    socials: list[str] = []
    pages_fetched = 0
    seen: set[str] = set()

    for page_url, label in targets:
        dedupe_key = page_url.rstrip("/")
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        html, note = fetch_page(client, page_url)
        if html is None:
            print(f"    {label}: {note}")
            continue

        pages_fetched += 1
        page_emails, page_socials = extract_from_html(html, page_url)
        emails.update(page_emails)
        for social in page_socials:
            if social not in socials:
                socials.append(social)

        print(f"    {label}: {note} ({len(page_emails)} email(s))")

    return sorted(emails), socials, pages_fetched


def process_lead(
    client: httpx.Client,
    row: dict[str, str],
    mx_cache: dict[str, bool],
) -> tuple[list[str], str, list[str], str]:
    raw_url = (row.get("Website URL") or "").strip()
    if not raw_url:
        print("    status: no_website")
        return [], "", [], "no_website"

    url = normalize_url(raw_url)
    if url is None:
        print("    status: invalid_url")
        return [], "", [], "invalid_url"

    emails, socials, pages_fetched = scan_site(client, url)

    mx_results: dict[str, bool] = {}
    if pages_fetched:
        for email in emails:
            domain = email.rsplit("@", 1)[1]
            mx_results[email] = has_mx(domain, mx_cache)

    print(f"    emails: {'; '.join(emails) if emails else 'none'}")
    if emails:
        print("    MX: " + "; ".join(
            f"{email}={'valid' if mx_results[email] else 'invalid'}"
            for email in emails
        ))
    print(f"    socials: {'; '.join(socials) if socials else 'none'}")

    if not pages_fetched:
        mx_valid, status = "", "fetch_failed"
    elif any(mx_results.values()):
        mx_valid, status = "yes", "ok"
    elif emails:
        mx_valid, status = "no", "no_mx"
    else:
        mx_valid, status = "", "no_email"

    print(f"    status: {status}")
    return emails, mx_valid, socials, status


def write_output(
    rows: list[dict[str, str]],
    fieldnames: list[str],
) -> None:
    output_fields = fieldnames + [
        column for column in ENRICHMENT_COLUMNS if column not in fieldnames
    ]
    with OUTPUT_CSV.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=output_fields)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    if not INPUT_CSV.exists():
        print(f"Input file not found: {INPUT_CSV.resolve()}")
        print("Create leads.csv with columns: " + ", ".join(REQUIRED_COLUMNS))
        return 1

    with INPUT_CSV.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        missing = [column for column in REQUIRED_COLUMNS if column not in fieldnames]
        if missing:
            print("leads.csv is missing required columns: " + ", ".join(missing))
            print("Found columns: " + (", ".join(fieldnames) or "(none)"))
            return 1
        leads = list(reader)

    print(f"Reading {INPUT_CSV.resolve()} ({len(leads)} lead(s))")
    print(
        f"Fetching up to {len(COMMON_PATHS) + 1} pages per lead "
        f"with a {REQUEST_TIMEOUT:g}s timeout\n"
    )

    results: list[dict[str, str]] = []
    status_counts: Counter[str] = Counter()

    with httpx.Client(
        timeout=REQUEST_TIMEOUT,
        follow_redirects=True,
        headers=HEADERS,
    ) as client:
        mx_cache: dict[str, bool] = {}

        for index, row in enumerate(leads, start=1):
            business = (row.get("Business Name") or "").strip()
            raw_url = (row.get("Website URL") or "").strip()
            label = business or f"Lead {index}"
            print(f"[{index}/{len(leads)}] {label}")
            print(f"    website: {raw_url or '(none)'}")

            try:
                emails, mx_valid, socials, status = process_lead(
                    client, row, mx_cache
                )
            except Exception as exc:  # Keep one bad page from stopping the list.
                print(f"    error: {type(exc).__name__}: {exc}")
                emails, mx_valid, socials, status = [], "", [], "error"

            results.append({
                **row,
                "Found Emails": "; ".join(emails),
                "MX Valid": mx_valid,
                "Social Links": "; ".join(socials),
                "Status": status,
            })
            status_counts[status] += 1
            print()

    try:
        write_output(results, fieldnames)
    except OSError as exc:
        print(f"Could not write {OUTPUT_CSV.resolve()}: {exc}")
        return 1

    print(f"Done. Wrote {len(results)} row(s) to {OUTPUT_CSV.resolve()}")
    print("Statuses: " + ", ".join(
        f"{status}={count}" for status, count in sorted(status_counts.items())
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
