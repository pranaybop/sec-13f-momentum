#!/usr/bin/env python3
"""SEC 13F Momentum Tracker — CLI entry point.

Usage:
    python main.py init                          Initialize the database
    python main.py download --quarter 4Q25       Download a specific quarter
    python main.py download --recent 2           Download last 2 quarters
    python main.py download --all                Download all historical data (2014+)
    python main.py momentum 4Q25                 Show momentum rankings
    python main.py momentum-pct 4Q25             Show momentum by % change
    python main.py history AAPL                  Show holder timeline for a stock
    python main.py top-accumulated 4Q25          Show most accumulated stocks
    python main.py new-positions 4Q25            Show stocks with most new buyers
    python main.py screen 4Q25                   Screen for momentum stocks (IPO-filtered)
    python main.py manager 0001067983            Show a manager's holdings
    python main.py stats                         Show database statistics
    python main.py query "SELECT ..."            Run a raw SQL query
    python main.py update-securities             Update CUSIP->ticker mappings
"""

import sys
import argparse
from typing import Tuple

# Add project root to path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))

from db.queries import get_stats, get_momentum, get_history, get_screened, get_manager_holdings
from downloader.edgar_bulk import (
    download_quarter_bulk as download_quarter,
    download_all_bulk as download_all,
    download_recent_bulk as download_recent,
)
from analysis.momentum import momentum_report, holder_timeseries, screen_momentum
from parser.cusip_mapper import update_securities_from_holdings
import pandas as pd


def _progress(current, total, company, skipped=False):
    if current % 100 == 0 or current == total:
        status = "skipped" if skipped else "processed"
        print(f"  [{current}/{total}] {status}: {company}", flush=True)


def parse_quarter_str(q_str: str) -> Tuple[int, int]:
    """Parse quarter string like '4Q25' or '4Q2025' into (year, quarter)."""
    q_str = q_str.strip().upper()

    # Handle formats: 4Q25, 4Q2025, Q4-25, Q4-2025, 2025Q4, 2025-Q4
    import re
    match = re.match(r"^(\d)Q(\d{2,4})$", q_str)
    if match:
        quarter = int(match.group(1))
        year = int(match.group(2))
        if year < 100:
            year += 2000
        return year, quarter

    match = re.match(r"^Q(\d)-?(\d{2,4})$", q_str)
    if match:
        quarter = int(match.group(1))
        year = int(match.group(2))
        if year < 100:
            year += 2000
        return year, quarter

    match = re.match(r"^(\d{4})-?Q(\d)$", q_str)
    if match:
        year = int(match.group(1))
        quarter = int(match.group(2))
        return year, quarter

    raise ValueError(f"Invalid quarter format: '{q_str}'. Use format like 4Q25 or 4Q2025")


def quarter_str(year: int, quarter: int) -> str:
    """Convert (year, quarter) to quarter string like '4Q25'."""
    return f"{quarter}Q{str(year)[-2:]}"


def print_df(df: pd.DataFrame, max_rows: int = 50):
    """Print a DataFrame in a readable format."""
    if df.empty:
        print("No data found.")
        return
    pd.set_option("display.max_rows", max_rows)
    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 200)
    pd.set_option("display.float_format", lambda x: f"{x:,.2f}")
    print(df.to_string(index=False))
    print(f"\n({len(df)} rows)")


def cmd_init(args):
    from db.connection import init_db
    import duckdb
    from pathlib import Path
    from config import DB_PATH
    init_db()
    views_sql = Path(__file__).parent / "db" / "views.sql"
    con = duckdb.connect(DB_PATH)
    con.execute(views_sql.read_text())
    con.close()
    print("Views created.")


def _load_parquet_and_refresh(quarter_str: str = None):
    """Load staged parquet file(s) into holdings_raw, run SCD2, and refresh views."""
    import duckdb
    import os
    from pathlib import Path
    from db.scd2 import run_scd2_merge
    from config import DB_PATH, PARQUET_STAGING_DIR

    views_sql = Path(__file__).parent / "db" / "views.sql"
    con = duckdb.connect(DB_PATH)
    try:
        if quarter_str:
            # Load only the parquet file for this specific quarter
            parquet_path = os.path.join(PARQUET_STAGING_DIR, f"holdings_{quarter_str}.parquet")
            if os.path.exists(parquet_path):
                con.execute("""
                    INSERT INTO holdings_raw
                    SELECT * FROM read_parquet(?)
                    WHERE (cik, cusip, quarter) NOT IN (
                        SELECT cik, cusip, quarter FROM holdings_raw WHERE quarter = ?
                    )
                """, [parquet_path, quarter_str])
            else:
                print(f"[Warning] No parquet file found for {quarter_str} at {parquet_path}")
        else:
            # Load all parquet files in staging
            for fname in sorted(os.listdir(PARQUET_STAGING_DIR)):
                if not fname.endswith(".parquet"):
                    continue
                parquet_path = os.path.join(PARQUET_STAGING_DIR, fname)
                con.execute("""
                    INSERT INTO holdings_raw
                    SELECT * FROM read_parquet(?)
                    WHERE (cik, cusip, quarter) NOT IN (
                        SELECT cik, cusip, quarter FROM holdings_raw
                    )
                """, [parquet_path])
        con.execute(views_sql.read_text())
    finally:
        con.close()

    run_scd2_merge(quarter=quarter_str)

    con = duckdb.connect(DB_PATH)
    try:
        con.execute(views_sql.read_text())
    finally:
        con.close()


def cmd_download(args):
    from db.connection import open_persistent_conn, close_persistent_conn
    open_persistent_conn()
    try:
        if args.all:
            kwargs = {}
            if args.start:
                sy, sq = parse_quarter_str(args.start)
                kwargs["start_year"], kwargs["start_quarter"] = sy, sq
            if args.end:
                ey, eq = parse_quarter_str(args.end)
                kwargs["end_year"], kwargs["end_quarter"] = ey, eq
            download_all(**kwargs)
            _load_parquet_and_refresh()
        elif args.recent:
            download_recent(args.recent)
            _load_parquet_and_refresh()
        elif args.quarter:
            year, q = parse_quarter_str(args.quarter)
            download_quarter(year, q, progress_callback=_progress, limit=args.limit)
            _load_parquet_and_refresh(quarter_str=args.quarter.strip().upper())
        elif args.year and args.q:
            download_quarter(args.year, args.q, progress_callback=_progress)

            _load_parquet_and_refresh(quarter_str=f"{args.q}Q{str(args.year)[-2:]}")
        else:
            print("Specify --quarter 4Q25, --recent N, or --all")
            sys.exit(1)
    finally:
        close_persistent_conn()


def cmd_momentum(args):
    quarter = args.quarter.strip().upper()
    df = get_momentum(quarter, min_holders=args.min_holders, limit=args.limit)
    print(f"\nMomentum Report: {args.quarter}")
    print(f"Stocks with biggest increase in unique institutional holders\n")
    print_df(df)


def cmd_momentum_pct(args):
    year, quarter = parse_quarter_str(args.quarter)
    from db.queries import get_momentum
    q_str = quarter_str(year, quarter)
    df = get_momentum(q_str, min_holders=args.min_holders, limit=args.limit)
    print(f"\nMomentum Report (% Change): {args.quarter}\n")
    print_df(df)


def cmd_history(args):
    df = get_history(args.ticker, periods=args.periods)
    print(f"\nHolder History: {args.ticker.upper()}")
    print(f"Unique institutional holders over time\n")
    print_df(df)


def cmd_top_accumulated(args):
    quarter = args.quarter.strip().upper()
    from db.queries import get_top_accumulated
    df = get_top_accumulated(quarter)
    print(f"\nTop Accumulated Stocks: {args.quarter}\n")
    print_df(df)


def cmd_new_positions(args):
    quarter = args.quarter.strip().upper()
    from db.queries import get_new_positions
    df = get_new_positions(quarter)
    print(f"\nNew Position Entries: {args.quarter}")
    print(f"Stocks appearing in the most new portfolios\n")
    print_df(df)


def cmd_screen(args):
    quarter = args.quarter.strip().upper()
    df = get_screened(quarter)
    print(f"\nMomentum Screen: {args.quarter}")
    print(f"Filters: min {args.min_holders} holders, min {args.min_change} new, "
          f"max HHI {args.max_hhi}\n")
    print_df(df)


def cmd_manager(args):
    df = get_manager_holdings(args.cik)
    print(f"\nHoldings for CIK {args.cik}\n")
    print_df(df)


def cmd_stats(args):
    df = get_stats()
    print("\nDatabase Statistics")
    print("=" * 40)
    print_df(df)


def cmd_query(args):
    from db.connection import run_query
    sql = " ".join(args.sql) if isinstance(args.sql, list) else args.sql
    print(run_query(sql).to_string())


def cmd_update_securities(args):
    update_securities_from_holdings()


def main():
    parser = argparse.ArgumentParser(
        description="SEC 13F Momentum Tracker",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command")

    # init
    sub.add_parser("init", help="Initialize database")

    # download
    dl = sub.add_parser("download", help="Download 13F filings")
    dl.add_argument("--quarter", "-q", help="Quarter to download (e.g., 4Q25)")
    dl.add_argument("--year", "-y", type=int, help="Year (used with --q)")
    dl.add_argument("--q", type=int, dest="q", help="Quarter number 1-4 (used with --year)")
    dl.add_argument("--recent", "-r", type=int, help="Download last N quarters")
    dl.add_argument("--all", "-a", action="store_true", help="Download all historical data")
    dl.add_argument("--start", help="Start quarter for --all range (e.g. 1Q14)")
    dl.add_argument("--end", help="End quarter for --all range (e.g. 4Q24)")
    dl.add_argument("--limit", "-l", type=int, help="Max filings to download (for testing)")

    # momentum
    m = sub.add_parser("momentum", help="Show momentum rankings")
    m.add_argument("quarter", help="Quarter (e.g., 4Q25)")
    m.add_argument("--min-holders", type=int, default=5, help="Min unique holders")
    m.add_argument("--limit", type=int, default=30, help="Max results")

    # momentum-pct
    mp = sub.add_parser("momentum-pct", help="Show momentum by % change")
    mp.add_argument("quarter", help="Quarter (e.g., 4Q25)")
    mp.add_argument("--min-holders", type=int, default=5, help="Min unique holders")
    mp.add_argument("--limit", type=int, default=30, help="Max results")

    # history
    h = sub.add_parser("history", help="Show holder timeline for a stock")
    h.add_argument("ticker", help="Stock ticker (e.g., AAPL)")
    h.add_argument("--periods", type=int, default=8, help="Number of quarters")

    # top-accumulated
    ta = sub.add_parser("top-accumulated", help="Most accumulated stocks")
    ta.add_argument("quarter", help="Quarter (e.g., 4Q25)")
    ta.add_argument("--limit", type=int, default=30, help="Max results")

    # new-positions
    np_cmd = sub.add_parser("new-positions", help="Stocks with most new buyers")
    np_cmd.add_argument("quarter", help="Quarter (e.g., 4Q25)")
    np_cmd.add_argument("--limit", type=int, default=30, help="Max results")

    # screen
    sc = sub.add_parser("screen", help="Screen for momentum stocks (IPO-filtered)")
    sc.add_argument("quarter", help="Quarter (e.g., 4Q25)")
    sc.add_argument("--min-holders", type=int, default=10, help="Min unique holders")
    sc.add_argument("--min-change", type=int, default=3, help="Min holder increase")
    sc.add_argument("--max-hhi", type=float, default=0.15, help="Max Herfindahl index")
    sc.add_argument("--limit", type=int, default=30, help="Max results")

    # manager
    mg = sub.add_parser("manager", help="Show a manager's holdings")
    mg.add_argument("cik", help="Manager CIK number")

    # stats
    sub.add_parser("stats", help="Show database statistics")

    # query
    q = sub.add_parser("query", help="Run a raw SQL query")
    q.add_argument("sql", nargs="+", help="SQL query string")

    # update-securities
    sub.add_parser("update-securities", help="Update CUSIP->ticker mappings")

    args = parser.parse_args()

    commands = {
        "init": cmd_init,
        "download": cmd_download,
        "momentum": cmd_momentum,
        "momentum-pct": cmd_momentum_pct,
        "history": cmd_history,
        "top-accumulated": cmd_top_accumulated,
        "new-positions": cmd_new_positions,
        "screen": cmd_screen,
        "manager": cmd_manager,
        "stats": cmd_stats,
        "query": cmd_query,
        "update-securities": cmd_update_securities,
    }

    if args.command in commands:
        commands[args.command](args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
