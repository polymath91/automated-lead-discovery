![Lead Hunter project banner](assets/banner.svg)

# Lead Hunter

Business lists often contain inconsistent websites and incomplete contact fields. Lead Hunter augments structured records with public web findings and provides a dashboard for review.

## Implemented functionality

- The enrichment script normalizes website inputs and fetches public pages with HTTPX.
- HTML parsing extracts contact and social candidates. Domain MX checks help filter candidates.
- The script writes enriched CSV. FastAPI serves the dashboard, handles uploads and exposes processed results.
- The source includes a separate sending endpoint and status log. Provider execution was outside this verification.

## Technology stack

Python, FastAPI, Pydantic, HTTPX, Beautiful Soup, dnspython and HTML.

## Architecture

```mermaid
flowchart LR
    I[Input CSV] --> N[Normalize sites] --> F[Fetch public pages]
    F --> E[Extract candidates and check domains] --> C[Enriched CSV]
    C --> A[FastAPI data endpoint] --> U[Research dashboard]
```

## Data and execution flow

The enrichment script processes website records and appends candidate evidence. FastAPI reads the processed rows for the dashboard, decoupling inspection from enrichment.

## Engineering decisions

The CSV boundary lets reviewers audit results independently of network requests. Normalization and DNS checks filter some invalid inputs while individual mailbox validity remains unknown.

## Repository structure

| Path | Responsibility |
| --- | --- |
| [`email_finder.py`](email_finder.py) | Web research and enrichment |
| [`app.py`](app.py) | FastAPI, upload and optional outbound integration |
| [`dashboard.html`](dashboard.html) | Dashboard |
| [`requirements.txt`](requirements.txt) | Dependency manifest |

## Setup and limitations

Standalone setup and the provider workflow were unverified. Data quality and coverage depend on available public pages.

## Security and privacy

Use fictional records in testing. Protect contact lists and keep outbound credentials outside Git. Review access controls before serving the upload and dashboard endpoints externally.

## Developer

Nihar Thatikonda · Applied AI and Software Developer

[GitHub profile](https://github.com/polymath91) · [Developer portfolio](https://nihar-thatikonda.pages.dev)
