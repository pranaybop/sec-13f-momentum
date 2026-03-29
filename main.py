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

from db.connection import init_db, execute_query
from db.queries import (
    get_holder_counts, get_momentum, get_stock_history,
    get_manager_holdings, get_db_stats,
)
from downloader.edgar import download_quarter, download_all, download_recent
from analysis.momentum import (
    momentum_report, holder_timeseries, screen_momentum,
)
from parser.cusip_mapper import update_securities_from_holdings
import pandas as pd


def parse_quarter_str(q_str: str) -> tuple[int, int]:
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
    init_db()


def cmd_download(args):
    if args.all:
        download_all()
    elif args.recent:
        download_recent(args.recent)
    elif args.quarter:
        year, quarter = parse_quarter_str(args.quarter)
        download_quarter(year, quarter)
    elif args.year and args.q:
        download_quarter(args.year, args.q)
    else:
        print("Specify --quarter 4Q25, --recent N, or --all")
        sys.exit(1)


def cmd_momentum(args):
    year, quarter = parse_quarter_str(args.quarter)
    df = momentum_report(year, quarter, min_holders=args.min_holders, limit=args.limit)
    print(f"\nMomentum Report: {args.quarter}")
    print(f"Stocks with biggest increase in unique institutional holders\n")
    print_df(df)


def cmd_momentum_pct(args):
    year, quarter = parse_quarter_str(args.quarter)
    from db.queries import get_momentum_pct
    rows = get_momentum_pct(year, quarter, min_holders=args.min_holders, limit=args.limit)
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    print(f"\nMomentum Report (% Change): {args.quarter}\n")
    print_df(df)


def cmd_history(args):
    df = holder_timeseries(args.ticker, periods=args.periods)
    print(f"\nHolder History: {args.ticker.upper()}")
    print(f"Unique institutional holders over time\n")
    print_df(df)


def cmd_top_accumulated(args):
    year, quarter = parse_quarter_str(args.quarter)
    from db.queries import get_top_accumulated
    rows = get_top_accumulated(year, quarter, limit=args.limit)
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    print(f"\nTop Accumulated Stocks: {args.quarter}\n")
    print_df(df)


def cmd_new_positions(args):
    year, quarter = parse_quarter_str(args.quarter)
    from db.queries import get_new_positions
    rows = get_new_positions(year, quarter, limit=args.limit)
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    print(f"\nNew Position Entries: {args.quarter}")
    print(f"Stocks appearing in the most new portfolios\n")
    print_df(df)


def cmd_screen(args):
    year, quarter = parse_quarter_str(args.quarter)
    df = screen_momentum(
        year, quarter,
        min_holders=args.min_holders,
        min_holder_change=args.min_change,
        max_concentration=args.max_hhi,
    )
    print(f"\nMomentum Screen: {args.quarter}")
    print(f"Filters: min {args.min_holders} holders, min {args.min_change} new, "
          f"max HHI {args.max_hhi}\n")
    print_df(df)


def cmd_manager(args):
    rows = get_manager_holdings(args.cik)
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    print(f"\nHoldings for CIK {args.cik}\n")
    print_df(df)


def cmd_stats(args):
    stats = get_db_stats()
    print("\nDatabase Statistics")
    print("=" * 40)
    for key, val in stats.items():
        print(f"  {key:20s}: {val:>10}" if isinstance(val, int) else f"  {key:20s}: {val}")


def cmd_query(args):
    rows = execute_query(args.sql)
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    print_df(df)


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
    q.add_argument("sql", help="SQL query string")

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
