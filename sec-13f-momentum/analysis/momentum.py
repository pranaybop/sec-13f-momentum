"""Momentum analysis functions for SEC 13F data.

Core thesis: stocks with increasing unique institutional holders have positive momentum.
"""

import pandas as pd

from db.queries import (
    get_holder_counts,
    get_momentum,
    get_momentum_pct,
    get_stock_history,
    get_screened,
    get_concentration_score,
)


def _to_quarter_str(year: int, quarter: int) -> str:
    return f"{quarter}Q{str(year)[-2:]}"


def momentum_report(year: int, quarter: int, min_holders: int = 5,
                    limit: int = 30) -> pd.DataFrame:
    """Generate a momentum report for a quarter.

    Shows stocks with the biggest increase in unique holders.
    """
    q_str = _to_quarter_str(year, quarter)
    df = get_momentum(q_str, min_holders=min_holders, limit=limit)
    if df.empty:
        return df

    return df.rename(columns={
        "ticker":            "Ticker",
        "holder_count":      "Holders",
        "prev_holders":      "Prev Holders",
        "holder_change":     "Change",
        "holder_change_pct": "Change %",
        "total_shares":      "Total Shares",
        "shares_accumulated": "Shares Added",
        "total_value":       "Value ($K)",
        "hhi":               "HHI",
    })


def holder_timeseries(ticker: str, periods: int = 8) -> pd.DataFrame:
    """Get holder count timeseries for a stock."""
    df = get_stock_history(ticker, periods)
    if df.empty:
        return df
    # quarter column is already in '4Q25' format
    return df[["quarter", "holder_count", "holder_change", "holder_change_pct"]]


def screen_momentum(year: int, quarter: int,
                    min_holders: int = 10,
                    min_holder_change: int = 3,
                    max_concentration: float = 0.15) -> pd.DataFrame:
    """Screen for stocks with strong institutional momentum.

    Note: screened_momentum view already applies default thresholds (10 holders,
    3 change, 0.15 HHI). This function passes the quarter filter and returns
    the result; custom thresholds beyond the view defaults require a raw query.
    """
    q_str = _to_quarter_str(year, quarter)
    df = get_screened(q_str)
    if df.empty:
        return df

    # Apply any tighter thresholds the caller requested
    df = df[
        (df["holder_count"] >= min_holders) &
        (df["holder_change"] >= min_holder_change) &
        (df["hhi"] < max_concentration)
    ]

    return df.rename(columns={
        "ticker":            "Ticker",
        "holder_count":      "Holders",
        "holder_change":     "New Buyers",
        "holder_change_pct": "Change %",
        "hhi":               "HHI",
        "total_value":       "Value ($K)",
    })


def compare_quarters(ticker: str, q1_year: int, q1_quarter: int,
                     q2_year: int, q2_quarter: int) -> dict:
    """Compare holder metrics between two quarters for a stock."""
    rows1 = get_holder_counts(ticker=ticker, start_year=q1_year, end_year=q1_year)
    rows2 = get_holder_counts(ticker=ticker, start_year=q2_year, end_year=q2_year)

    q1_data = next((r for r in rows1 if r.get("quarter") == _to_quarter_str(q1_year, q1_quarter)), None)
    q2_data = next((r for r in rows2 if r.get("quarter") == _to_quarter_str(q2_year, q2_quarter)), None)

    return {
        "ticker": ticker,
        f"{q1_quarter}Q{q1_year}": q1_data,
        f"{q2_quarter}Q{q2_year}": q2_data,
        "holder_change": (
            (q2_data["holder_count"] - q1_data["holder_count"])
            if q1_data and q2_data else None
        ),
        "shares_change": (
            (q2_data["total_shares"] - q1_data["total_shares"])
            if q1_data and q2_data else None
        ),
    }
