from db.connection import run_query, execute_query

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

def get_screened(quarter: str):
    return run_query(
        "SELECT * FROM screened_momentum WHERE quarter = ?", [quarter]
    )

def get_history(ticker: str, periods: int = 8):
    return run_query("""
        SELECT quarter, holder_count, holder_change, holder_change_pct
        FROM momentum_summary
        WHERE ticker = ?
        ORDER BY quarter DESC
        LIMIT ?
    """, [ticker.upper(), periods])

def get_stats():
    return run_query("""
        SELECT 'holdings_raw' AS tbl, COUNT(*) AS rows FROM holdings_raw
        UNION ALL SELECT 'holdings_dim',    COUNT(*) FROM holdings_dim
        UNION ALL SELECT 'securities_dim',  COUNT(*) FROM securities_dim
        UNION ALL SELECT 'managers',        COUNT(*) FROM managers
    """)

def get_manager_holdings(cik: str):
    return run_query("""
        SELECT cusip, ticker, quarter, shares, value
        FROM holdings_dim
        WHERE cik = ? AND is_current = TRUE
        ORDER BY value DESC
    """, [cik])

def get_new_positions(quarter: str):
    return run_query(
        "SELECT * FROM new_positions WHERE quarter = ?", [quarter]
    )

def get_top_accumulated(quarter: str):
    return run_query(
        "SELECT * FROM top_accumulated WHERE quarter = ?", [quarter]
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
    return execute_query(f"SELECT * FROM holder_counts {where} ORDER BY quarter", tuple(params))


def get_momentum_pct(year: int, quarter: int, min_holders: int = 5, limit: int = 50):
    """Get stocks with biggest percentage increase in holders."""
    q_str = f"{quarter}Q{str(year)[-2:]}"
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
    return execute_query("""
        SELECT * FROM holder_counts
        WHERE ticker = ?
        ORDER BY quarter DESC
        LIMIT ?
    """, (ticker.upper(), periods))


def get_concentration_score(cusip: str, year: int, quarter: int) -> dict:
    """Return Herfindahl index for holder concentration from the pre-computed view."""
    q_str = f"{quarter}Q{str(year)[-2:]}"
    result = run_query("""
        SELECT hhi FROM holder_counts
        WHERE cusip = ? AND quarter = ?
    """, [cusip, q_str])
    if result.empty:
        return {"num_holders": 0, "herfindahl_index": None}
    return {"num_holders": 0, "herfindahl_index": result.iloc[0]["hhi"]}
