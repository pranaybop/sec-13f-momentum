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

# Add project root to path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))

from db.queries import (
    get_stats, get_momentum, get_momentum_pct, get_history, get_screened,
    get_manager_holdings, get_new_positions, get_top_accumulated,
)
from downloader.edgar_bulk import (
    download_quarter_bulk as download_quarter,
    download_all_bulk as download_all,
    download_recent_bulk as download_recent,
)
from parser.cusip_mapper import update_securities_from_holdings
from quarters import parse_quarter_str, quarter_str, normalize_quarter_str
import pandas as pd


def _progress(current, total, company, skipped=False):
    if current % 100 == 0 or current == total:
        status = "skipped" if skipped else "processed"
        print(f"  [{current}/{total}] {status}: {company}", flush=True)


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
    init_db()
    print("Views created.")


def _load_parquet_and_refresh(quarter_label: str = None):
    """Load staged parquet file(s) into holdings_raw, run SCD2, and refresh views."""
    import duckdb
    import os
    from db.scd2 import run_scd2_merge
    from db.connection import refresh_views
    from config import DB_PATH, PARQUET_STAGING_DIR

    insert_sql = """
        INSERT INTO holdings_raw (
            cik, cusip, ticker, company_name, shares, value, quarter, report_date
        )
        SELECT cik, cusip, ticker, company_name, shares, value, quarter, report_date
        FROM read_parquet(?)
        WHERE (cik, cusip, quarter) NOT IN (
            SELECT cik, cusip, quarter FROM holdings_raw
            {quarter_predicate}
        )
    """
    con = duckdb.connect(DB_PATH)
    try:
        if quarter_label:
            parquet_path = os.path.join(PARQUET_STAGING_DIR, f"holdings_{quarter_label}.parquet")
            if os.path.exists(parquet_path):
                con.execute(
                    insert_sql.format(quarter_predicate="WHERE quarter = ?"),
                    [parquet_path, quarter_label],
                )
        elif os.path.isdir(PARQUET_STAGING_DIR):
            for fname in sorted(os.listdir(PARQUET_STAGING_DIR)):
                if not fname.endswith(".parquet"):
                    continue
                parquet_path = os.path.join(PARQUET_STAGING_DIR, fname)
                con.execute(
                    insert_sql.format(quarter_predicate=""),
                    [parquet_path],
                )
        refresh_views(con)
    finally:
        con.close()

    run_scd2_merge(quarter=quarter_label)

    con = duckdb.connect(DB_PATH)
    try:
        refresh_views(con)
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
            _load_parquet_and_refresh(quarter_label=quarter_str(year, q))
        elif args.year and args.q:
            download_quarter(args.year, args.q, progress_callback=_progress, limit=args.limit)
            _load_parquet_and_refresh(quarter_label=quarter_str(args.year, args.q))
        else:
            print("Specify --quarter 4Q25, --recent N, or --all")
            sys.exit(1)
    finally:
        close_persistent_conn()


def cmd_momentum(args):
    quarter = normalize_quarter_str(args.quarter)
    df = get_momentum(quarter, min_holders=args.min_holders, limit=args.limit)
    print(f"\nMomentum Report: {args.quarter}")
    print(f"Stocks with biggest increase in unique institutional holders\n")
    print_df(df)


def cmd_momentum_pct(args):
    year, quarter = parse_quarter_str(args.quarter)
    df = get_momentum_pct(year, quarter, min_holders=args.min_holders, limit=args.limit)
    print(f"\nMomentum Report (% Change): {args.quarter}\n")
    print_df(df)


def cmd_history(args):
    df = get_history(args.ticker, periods=args.periods)
    print(f"\nHolder History: {args.ticker.upper()}")
    print(f"Unique institutional holders over time\n")
    if df.empty:
        print("No data found. Try a CUSIP or issuer name if ticker mapping is empty.")
        return
    print_df(df)


def cmd_top_accumulated(args):
    quarter = normalize_quarter_str(args.quarter)
    df = get_top_accumulated(quarter, limit=args.limit)
    print(f"\nTop Accumulated Stocks: {args.quarter}\n")
    print_df(df)


def cmd_new_positions(args):
    quarter = normalize_quarter_str(args.quarter)
    df = get_new_positions(quarter, limit=args.limit)
    print(f"\nNew Position Entries: {args.quarter}")
    print(f"Stocks appearing in the most new portfolios\n")
    print_df(df)


def cmd_screen(args):
    quarter = normalize_quarter_str(args.quarter)
    df = get_screened(
        quarter,
        min_holders=args.min_holders,
        min_change=args.min_change,
        max_hhi=args.max_hhi,
        limit=args.limit,
    )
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
    h.add_argument("ticker", help="Ticker, CUSIP, or issuer name (e.g., AAPL or 037833100)")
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
