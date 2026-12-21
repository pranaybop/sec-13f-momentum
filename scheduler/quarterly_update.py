#!/usr/bin/env python3
"""Quarterly update scheduler for SEC 13F data.

Determines the most recent complete report quarter and downloads any missing filings.
Designed to be run via cron:
    0 0 15 2,5,8,11 * cd /path/to/sec-13f-momentum && python3 scheduler/quarterly_update.py

Filing deadlines (45 days after quarter end):
    Q4 (Dec 31) -> Feb 14
    Q1 (Mar 31) -> May 15
    Q2 (Jun 30) -> Aug 14
    Q3 (Sep 30) -> Nov 14
"""

import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from db.connection import init_db, get_connection, refresh_views, open_persistent_conn, close_persistent_conn
from db.scd2 import run_scd2_merge
from downloader.edgar_bulk import download_quarter_bulk
from parser.cusip_mapper import update_securities_from_holdings
from quarters import latest_complete_report_quarter, next_quarter, quarter_str


def get_latest_downloaded_quarter() -> tuple[int, int] | None:
    """Check database for the most recent report quarter we have data for."""
    with get_connection(readonly=True) as conn:
        row = conn.execute(
            "SELECT year, quarter FROM filings ORDER BY year DESC, quarter DESC LIMIT 1"
        ).fetchone()
        return (row["year"], row["quarter"]) if row else None


def get_most_recent_complete_quarter() -> tuple[int, int]:
    """Determine the most recent report quarter whose filing deadline has passed."""
    return latest_complete_report_quarter()


def run_quarterly_update():
    """Download all missing quarters up to the most recent complete one."""
    init_db()

    latest_available = get_most_recent_complete_quarter()
    latest_downloaded = get_latest_downloaded_quarter()

    print(f"Most recent complete quarter: {latest_available[1]}Q{latest_available[0]}")
    if latest_downloaded:
        print(f"Latest in database: {latest_downloaded[1]}Q{latest_downloaded[0]}")
    else:
        print("Latest in database: None")

    if latest_downloaded and latest_downloaded >= latest_available:
        print("Database is up to date. Nothing to download.")
        refresh_views()
        return

    if latest_downloaded:
        start_year, start_quarter = next_quarter(*latest_downloaded)
    else:
        # First run — download last 2 quarters by default
        start_year, start_quarter = latest_available
        if start_quarter == 1:
            start_year -= 1
            start_quarter = 4
        else:
            start_quarter -= 1

    open_persistent_conn()
    try:
        year, quarter = start_year, start_quarter
        while (year, quarter) <= latest_available:
            print(f"\nDownloading {quarter}Q{year}...")
            download_quarter_bulk(year, quarter)
            run_scd2_merge(quarter=quarter_str(year, quarter))
            year, quarter = next_quarter(year, quarter)
    finally:
        close_persistent_conn()

    refresh_views()

    print("\nUpdating CUSIP -> ticker mappings...")
    update_securities_from_holdings()

    print("\nQuarterly update complete!")


if __name__ == "__main__":
    run_quarterly_update()
