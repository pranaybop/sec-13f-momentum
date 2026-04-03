from typing import Optional, Tuple
#!/usr/bin/env python3
"""Quarterly update scheduler for SEC 13F data.

Determines the most recent complete quarter and downloads any missing filings.
Designed to be run via cron:
    0 0 15 2,5,8,11 * cd /home/pranay/GitHub/sec-13f-momentum && python3 scheduler/quarterly_update.py

Filing deadlines (45 days after quarter end):
    Q4 (Dec 31) -> Feb 14
    Q1 (Mar 31) -> May 15
    Q2 (Jun 30) -> Aug 14
    Q3 (Sep 30) -> Nov 14
"""

import sys
from pathlib import Path
from datetime import date

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from db.connection import init_db, get_connection
from downloader.edgar import download_quarter
from parser.cusip_mapper import update_securities_from_holdings


def get_latest_downloaded_quarter() -> Optional[Tuple[int, int]]:
    """Check database for the most recent quarter we have data for."""
    try:
        with get_connection(readonly=True) as conn:
            row = conn.execute(
                "SELECT year, quarter FROM filings ORDER BY year DESC, quarter DESC LIMIT 1"
            ).fetchone()
            return (row["year"], row["quarter"]) if row else None
    except Exception:
        return None


def get_most_recent_complete_quarter() -> Tuple[int, int]:
    """Determine the most recent quarter whose filing deadline has passed."""
    today = date.today()
    year = today.year
    month = today.month

    # Filing deadlines: Feb 14, May 15, Aug 14, Nov 14
    # If we're past the deadline, that quarter's data should be available
    if month >= 11 and today.day >= 14:
        return year, 3        # Q3 data available after Nov 14
    elif month >= 8 and today.day >= 14:
        return year, 2        # Q2 data available after Aug 14
    elif month >= 5 and today.day >= 15:
        return year, 1        # Q1 data available after May 15
    elif month >= 2 and today.day >= 14:
        return year - 1, 4    # Q4 data available after Feb 14
    else:
        # Before Feb 14 — previous Q3 is the latest available
        return year - 1, 3


def next_quarter(year: int, quarter: int) -> Tuple[int, int]:
    """Return the next quarter after (year, quarter)."""
    if quarter == 4:
        return year + 1, 1
    return year, quarter + 1


def run_quarterly_update():
    """Download all missing quarters up to the most recent complete one."""
    # Ensure DB exists
    init_db()

    latest_available = get_most_recent_complete_quarter()
    latest_downloaded = get_latest_downloaded_quarter()

    print(f"Most recent complete quarter: {latest_available[1]}Q{latest_available[0]}")
    print(f"Latest in database: "
          f"{latest_downloaded[1]}Q{latest_downloaded[0]}" if latest_downloaded else "None")

    if latest_downloaded and latest_downloaded >= latest_available:
        print("Database is up to date. Nothing to download.")
        return

    # Determine start point
    if latest_downloaded:
        start_year, start_quarter = next_quarter(*latest_downloaded)
    else:
        # First run — download last 2 quarters by default
        start_year, start_quarter = latest_available
        # Go back 1 quarter
        if start_quarter == 1:
            start_year -= 1
            start_quarter = 4
        else:
            start_quarter -= 1

    # Download each missing quarter
    year, quarter = start_year, start_quarter
    while (year, quarter) <= latest_available:
        print(f"\nDownloading {quarter}Q{year}...")
        download_quarter(year, quarter)
        year, quarter = next_quarter(year, quarter)

    # Update CUSIP mappings
    print("\nUpdating CUSIP -> ticker mappings...")
    update_securities_from_holdings()

    print("\nQuarterly update complete!")


if __name__ == "__main__":
    run_quarterly_update()
