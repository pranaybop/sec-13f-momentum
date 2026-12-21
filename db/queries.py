from db.connection import run_query, execute_query
from quarters import quarter_sort_sql, quarter_str

_QUARTER_ORDER = quarter_sort_sql("quarter")


def get_momentum(quarter: str, min_holders: int = 5, limit: int = 30):
    return run_query("""
        SELECT cusip, ticker, holder_count, holder_change,
               holder_change_pct, hhi, total_shares, total_value
        FROM momentum_summary
        WHERE quarter = ?
          AND holder_count >= ?
        ORDER BY holder_change DESC
        LIMIT ?
    """, [quarter, min_holders, limit])

def get_screened(quarter: str, min_holders: int = 10, min_change: int = 3,
                 max_hhi: float = 0.15, limit: int = 30):
    return run_query("""
        SELECT *
        FROM momentum_summary
        WHERE quarter = ?
          AND holder_count >= ?
          AND holder_change >= ?
          AND hhi <= ?
        ORDER BY holder_change DESC
        LIMIT ?
    """, [quarter, min_holders, min_change, max_hhi, limit])

def resolve_cusips(query: str) -> list[str]:
    """Resolve a ticker, CUSIP, or issuer name to matching CUSIPs."""
    q = query.strip()
    rows = execute_query("""
        SELECT DISTINCT cusip
        FROM holder_counts
        WHERE UPPER(COALESCE(ticker, '')) = UPPER(?)
           OR cusip = ?
        UNION
        SELECT DISTINCT cusip
        FROM holdings_raw
        WHERE cusip = ?
           OR UPPER(company_name) = UPPER(?)
           OR UPPER(company_name) LIKE UPPER(?)
    """, (q, q, q, q, f"%{q}%"))
    return [r["cusip"] for r in rows if r.get("cusip")]


def get_history(ticker: str, periods: int = 8):
    cusips = resolve_cusips(ticker)
    if not cusips:
        import pandas as pd
        return pd.DataFrame(columns=["cusip", "ticker", "quarter", "holder_count", "holder_change", "holder_change_pct"])
    placeholders = ", ".join(["?"] * len(cusips))
    return run_query(f"""
        SELECT
            h.cusip,
            h.ticker,
            h.quarter,
            h.holder_count,
            m.holder_change,
            m.holder_change_pct
        FROM holder_counts h
        LEFT JOIN momentum_summary m
          ON m.cusip = h.cusip AND m.quarter = h.quarter
        WHERE h.cusip IN ({placeholders})
        ORDER BY {_QUARTER_ORDER.replace("quarter", "h.quarter")} DESC
        LIMIT ?
    """, [*cusips, periods])

def get_stats():
    return run_query("""
        SELECT 'holdings_raw' AS tbl, COUNT(*) AS rows FROM holdings_raw
        UNION ALL SELECT 'holdings_dim',    COUNT(*) FROM holdings_dim
        UNION ALL SELECT 'securities_dim',  COUNT(*) FROM securities_dim
        UNION ALL SELECT 'managers',        COUNT(*) FROM managers
        UNION ALL SELECT 'filings_index',   COUNT(*) FROM filings_index
    """)

def get_manager_holdings(cik: str):
    return run_query(f"""
        SELECT cusip, ticker, quarter, shares, value
        FROM holdings_dim
        WHERE cik = ? AND is_current = TRUE
        ORDER BY {_QUARTER_ORDER} DESC, value DESC
    """, [cik])

def get_new_positions(quarter: str, limit: int = 30):
    return run_query(
        "SELECT * FROM new_positions WHERE quarter = ? LIMIT ?",
        [quarter, limit],
    )

def get_top_accumulated(quarter: str, limit: int = 30):
    return run_query(
        "SELECT * FROM top_accumulated WHERE quarter = ? LIMIT ?",
        [quarter, limit],
    )


# =============================================================================
# Backward-compatible functions for analysis/momentum.py
# =============================================================================

def get_holder_counts(ticker: str = None, cusip: str = None,
                      start_year: int = None, end_year: int = None):
    """Get unique holder counts per stock per quarter (legacy interface)."""
    conditions = []
    params = []
    if ticker:
        conditions.append("ticker = ?")
        params.append(ticker.upper())
    if cusip:
        conditions.append("cusip = ?")
        params.append(cusip)
    if start_year:
        conditions.append("CAST(SUBSTR(quarter, 3, 2) AS INTEGER) + 2000 >= ?")
        params.append(start_year)
    if end_year:
        conditions.append("CAST(SUBSTR(quarter, 3, 2) AS INTEGER) + 2000 <= ?")
        params.append(end_year)

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    return execute_query(
        f"SELECT * FROM holder_counts {where} ORDER BY {_QUARTER_ORDER}",
        tuple(params),
    )


def get_momentum_pct(year: int, quarter: int, min_holders: int = 5, limit: int = 50):
    """Get stocks with biggest percentage increase in holders."""
    q_str = quarter_str(year, quarter)
    return run_query("""
        SELECT * FROM momentum_summary
        WHERE quarter = ?
          AND holder_count >= ?
          AND holder_change_pct > 0
        ORDER BY holder_change_pct DESC
        LIMIT ?
    """, [q_str, min_holders, limit])


def get_stock_history(ticker: str, periods: int = 8):
    """Get full ownership timeline for a stock (last N quarters)."""
    df = get_history(ticker, periods)
    return df.to_dict("records") if df is not None and not df.empty else []


def get_concentration_score(cusip: str, year: int, quarter: int) -> dict:
    """Return Herfindahl index for holder concentration from the pre-computed view."""
    q_str = quarter_str(year, quarter)
    result = run_query("""
        SELECT holder_count, hhi FROM holder_counts
        WHERE cusip = ? AND quarter = ?
    """, [cusip, q_str])
    if result.empty:
        return {"num_holders": 0, "herfindahl_index": None}
    return {
        "num_holders": int(result.iloc[0]["holder_count"]),
        "herfindahl_index": result.iloc[0]["hhi"],
    }


def get_vic_overlap(year: int, quarter: int):
    """Return 13F momentum rows that also appear as VIC ideas."""
    q_str = quarter_str(year, quarter)
    return execute_query("""
        SELECT
            m.ticker,
            COALESCE(NULLIF(m.ticker, ''), m.cusip) AS name_of_issuer,
            m.holder_count AS unique_holders,
            m.holder_change,
            m.holder_change_pct,
            v.author AS vic_author,
            v.idea_type AS vic_type,
            v.publish_date AS vic_date,
            v.company_name AS vic_title
        FROM momentum_summary m
        JOIN vic_ideas v
          ON UPPER(COALESCE(m.ticker, '')) = UPPER(v.ticker)
        WHERE m.quarter = ?
        ORDER BY m.holder_change DESC
    """, (q_str,))
