"""VIC (Value Investors Club) scraper.

Scrapes public VIC investment ideas (45-day delayed free tier).
Note: Be respectful of VIC's servers — rate limit requests.
"""

import time
import requests
from bs4 import BeautifulSoup

from db.connection import get_connection


VIC_BASE_URL = "https://www.valueinvestorsclub.com"
REQUEST_DELAY = 2  # seconds between requests


def _get_page(url: str) -> BeautifulSoup | None:
    """Fetch a page and return BeautifulSoup object."""
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; SEC13F-Research/1.0)"
    }
    try:
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        time.sleep(REQUEST_DELAY)
        return BeautifulSoup(resp.text, "html.parser")
    except Exception as e:
        print(f"Error fetching {url}: {e}")
        return None


def scrape_recent_ideas(max_pages: int = 5) -> list[dict]:
    """Scrape recent VIC ideas from the public listing.

    Returns list of dicts with: ticker, author, publish_date, idea_type, title, url.
    Note: Full idea text requires VIC membership or 45-day delay.
    """
    ideas = []

    for page in range(1, max_pages + 1):
        url = f"{VIC_BASE_URL}/ideas?page={page}"
        soup = _get_page(url)
        if soup is None:
            break

        # VIC's HTML structure may change — this is a best-effort parser
        idea_rows = soup.select("table.ideas-table tbody tr")
        if not idea_rows:
            # Try alternative selectors
            idea_rows = soup.select(".idea-row, .idea-list-item")

        if not idea_rows:
            print(f"No ideas found on page {page} — VIC layout may have changed")
            break

        for row in idea_rows:
            try:
                idea = _parse_idea_row(row)
                if idea:
                    ideas.append(idea)
            except Exception as e:
                print(f"Error parsing idea row: {e}")
                continue

        print(f"Page {page}: found {len(idea_rows)} ideas")

    return ideas


def _parse_idea_row(row) -> dict | None:
    """Parse a single idea row from VIC's HTML."""
    cells = row.find_all("td")
    if len(cells) < 3:
        return None

    # Extract ticker (usually first cell or a link)
    ticker_el = row.find("a", href=lambda h: h and "/idea/" in h)
    if not ticker_el:
        return None

    ticker = ticker_el.text.strip().upper()
    url = VIC_BASE_URL + ticker_el["href"] if ticker_el.get("href") else None

    # Extract other fields from cells
    author = cells[1].text.strip() if len(cells) > 1 else None
    date_str = cells[2].text.strip() if len(cells) > 2 else None
    idea_type = "LONG"  # Default; check for SHORT indicators
    if any("short" in c.text.lower() for c in cells):
        idea_type = "SHORT"

    title = cells[3].text.strip() if len(cells) > 3 else ticker

    return {
        "ticker": ticker,
        "author": author,
        "publish_date": date_str,
        "idea_type": idea_type,
        "title": title,
        "summary": None,
        "url": url,
    }


def save_ideas_to_db(ideas: list[dict]) -> int:
    """Save scraped VIC ideas to database."""
    sql = """
        INSERT OR IGNORE INTO vic_ideas (
            ticker, author, publish_date, idea_type, title, summary, url
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """
    params = [
        (
            idea["ticker"],
            idea.get("author"),
            idea.get("publish_date"),
            idea.get("idea_type", "LONG"),
            idea.get("title"),
            idea.get("summary"),
            idea.get("url"),
        )
        for idea in ideas
    ]

    with get_connection() as conn:
        conn.executemany(sql, params)

    print(f"Saved {len(ideas)} VIC ideas to database")
    return len(ideas)
