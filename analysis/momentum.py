"""Momentum analysis functions for SEC 13F data.

Core thesis: stocks with increasing unique institutional holders have positive momentum.
"""

import pandas as pd

from db.queries import (
    get_holder_counts,
    get_momentum,
    get_momentum_pct,
    get_stock_history,
    get_top_accumulated,
    get_new_positions,
    get_concentration_score,
)


def momentum_report(year: int, quarter: int, min_holders: int = 5,
                    limit: int = 30) -> pd.DataFrame:
    """Generate a momentum report for a quarter.

    Shows stocks with the biggest increase in unique holders, combining
    absolute and percentage changes.
    """
    rows = get_momentum(year, quarter, min_holders, limit)
    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df = df[[
        "ticker", "name_of_issuer", "unique_holders", "prev_holders",
        "holder_change", "holder_change_pct", "total_shares", "shares_change",
        "total_value_thousands"
    ]]
    df = df.rename(columns={
        "ticker": "Ticker",
        "name_of_issuer": "Issuer",
        "unique_holders": "Holders",
        "prev_holders": "Prev Holders",
        "holder_change": "Change",
        "holder_change_pct": "Change %",
        "total_shares": "Total Shares",
        "shares_change": "Shares Change",
        "total_value_thousands": "Value ($K)",
    })
    return df


def holder_timeseries(ticker: str, periods: int = 8) -> pd.DataFrame:
    """Get holder count timeseries for a stock.

    Returns a DataFrame with quarter labels and holder counts,
    suitable for charting.
    """
    rows = get_stock_history(ticker, periods)
    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df["period"] = df.apply(lambda r: f"{r['quarter']}Q{r['year']}", axis=1)
    return df[["period", "unique_holders", "total_shares", "total_value_thousands"]]


def screen_momentum(year: int, quarter: int,
                    min_holders: int = 10,
                    min_holder_change: int = 3,
                    max_concentration: float = 0.15) -> pd.DataFrame:
    """Screen for stocks with strong institutional momentum.

    Filters:
    - At least min_holders unique holders (filters micro-caps)
    - At least min_holder_change new holders this quarter
    - Herfindahl concentration below max_concentration (filters IPOs)
    """
    rows = get_momentum(year, quarter, min_holders, limit=200)
    if not rows:
        return pd.DataFrame()

    results = []
    for row in rows:
        if row["holder_change"] < min_holder_change:
            continue

        # Check concentration to filter IPO-like stocks
        conc = get_concentration_score(row["cusip"], year, quarter)
        hhi = conc.get("herfindahl_index")
        if hhi and hhi > max_concentration:
            continue

        row["herfindahl_index"] = round(hhi, 4) if hhi else None
        results.append(row)

    df = pd.DataFrame(results)
    if df.empty:
        return df

    df = df[[
        "ticker", "name_of_issuer", "unique_holders", "holder_change",
        "holder_change_pct", "herfindahl_index", "total_value_thousands",
    ]]
    df = df.rename(columns={
        "ticker": "Ticker",
        "name_of_issuer": "Issuer",
        "unique_holders": "Holders",
        "holder_change": "New Buyers",
        "holder_change_pct": "Change %",
        "herfindahl_index": "HHI",
        "total_value_thousands": "Value ($K)",
    })
    return df


def compare_quarters(ticker: str, q1_year: int, q1_quarter: int,
                     q2_year: int, q2_quarter: int) -> dict:
    """Compare holder metrics between two quarters for a stock."""
    rows1 = get_holder_counts(ticker=ticker, start_year=q1_year, end_year=q1_year)
    rows2 = get_holder_counts(ticker=ticker, start_year=q2_year, end_year=q2_year)

    q1_data = next((r for r in rows1 if r["quarter"] == q1_quarter), None)
    q2_data = next((r for r in rows2 if r["quarter"] == q2_quarter), None)

    return {
        "ticker": ticker,
        f"{q1_quarter}Q{q1_year}": q1_data,
        f"{q2_quarter}Q{q2_year}": q2_data,
        "holder_change": (
            (q2_data["unique_holders"] - q1_data["unique_holders"])
            if q1_data and q2_data else None
        ),
        "shares_change": (
            (q2_data["total_shares"] - q1_data["total_shares"])
            if q1_data and q2_data else None
        ),
    }
