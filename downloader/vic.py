"""VIC (Value Investors Club) scraper.

Fetches public VIC investment ideas (90-day delayed free tier) via the
internal JSON API that the site uses to populate its ideas listing.

API endpoint: POST https://www.valueinvestorsclub.com/ideas/loadideas
Returns JSON — not HTML — so BeautifulSoup is not needed.

Note: Be respectful of VIC's servers — rate limit requests.
"""

import time
from datetime import datetime, date

import requests

from db.connection import get_connection


VIC_BASE_URL   = "https://www.valueinvestorsclub.com"
LOADIDEAS_URL  = f"{VIC_BASE_URL}/ideas/loadideas"
REQUEST_DELAY  = 2  # seconds between pages


def _post_page(page: int, session: requests.Session) -> dict | None:
    """POST to the loadideas endpoint and return the parsed JSON."""
    payload = {
        "show":           "all",
        "daterange":      "6",      # last 6 months
        "ls":             "all",    # long and short
        "loc":            "all",
        "sort":           "new",
        "marketcap_l":    "0",
        "marketcap_h":    "",
        "page":           str(page),
        "end_page":       str(page),
        "is_login":       "0",
        "show_alt_msgb":  "0",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; SEC13F-Research/1.0)",
        "Referer":    f"{VIC_BASE_URL}/ideas",
        "X-Requested-With": "XMLHttpRequest",
    }
    try:
        resp = session.post(LOADIDEAS_URL, data=payload, headers=headers, timeout=30)
        resp.raise_for_status()
        time.sleep(REQUEST_DELAY)
        data = resp.json()
        if not data.get("success"):
            print(f"[VIC] API returned success=false on page {page}: {data.get('message')}")
            return None
        return data
    except Exception as e:
        print(f"[VIC] Error fetching page {page}: {e}")
        return None


def _parse_date(raw: str) -> date | None:
    """Parse VIC's add_date string ('YYYY-MM-DD HH:MM:SS') to a date."""
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _parse_ideas_from_response(data: dict) -> list[dict]:
    """Extract a flat list of idea dicts from the loadideas JSON response."""
    ideas = []
    result = data.get("result", {})
    # result is a dict keyed by formatted date string, each value is a list of ideas
    for _date_label, day_ideas in result.items():
        if not isinstance(day_ideas, list):
            continue
        for item in day_ideas:
            ticker = (item.get("symbol") or "").strip()
            if not ticker:
                continue

            encode_name = item.get("encode_company_name", "")
            keyid       = item.get("keyid", "")
            url         = f"{VIC_BASE_URL}/idea/{encode_name}/{keyid}" if encode_name and keyid else None

            ideas.append({
                "vic_id":       item.get("id"),
                "ticker":       ticker.upper(),
                "company_name": item.get("company_name", ""),
                "author":       item.get("display_name"),   # hidden for non-members
                "publish_date": _parse_date(item.get("add_date")),
                "idea_type":    "LONG" if item.get("is_long") == 1 else "SHORT",
                "summary":      item.get("description"),
                "url":          url,
                "rating":       float(item["rating"]) if item.get("rating") is not None else None,
            })
    return ideas


def scrape_recent_ideas(max_pages: int = 5) -> list[dict]:
    """Fetch recent VIC ideas via the JSON API.

    Returns list of dicts with: vic_id, ticker, company_name, author,
    publish_date, idea_type, summary, url, rating.
    """
    ideas = []
    session = requests.Session()

    for page in range(1, max_pages + 1):
        data = _post_page(page, session)
        if data is None:
            break

        page_ideas = _parse_ideas_from_response(data)
        if not page_ideas:
            print(f"[VIC] No ideas on page {page}, stopping.")
            break

        ideas.extend(page_ideas)
        print(f"[VIC] Page {page}: fetched {len(page_ideas)} ideas (total: {len(ideas)})")

        # API returns the same last page repeatedly once exhausted
        if str(data.get("page")) != str(page):
            break

    return ideas


def save_ideas_to_db(ideas: list[dict]) -> int:
    """Save scraped VIC ideas to the database, skipping duplicates by vic_id."""
    if not ideas:
        return 0

    inserted = 0
    with get_connection() as conn:
        for idea in ideas:
            before = conn.execute(
                "SELECT COUNT(*) AS n FROM vic_ideas WHERE vic_id = ?",
                (idea["vic_id"],),
            ).fetchone()
            conn.execute("""
                INSERT INTO vic_ideas (
                    vic_id, ticker, company_name, author,
                    publish_date, idea_type, summary, url, rating
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (vic_id) DO NOTHING
            """, (
                idea["vic_id"],
                idea["ticker"],
                idea.get("company_name"),
                idea.get("author"),
                idea.get("publish_date"),
                idea.get("idea_type", "LONG"),
                idea.get("summary"),
                idea.get("url"),
                idea.get("rating"),
            ))
            if not before or before.get("n", 0) == 0:
                inserted += 1

    print(f"[VIC] Saved {inserted} ideas to database")
    return inserted
