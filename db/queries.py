"""Analytical queries for SEC 13F momentum tracking."""

from db.connection import execute_query


def get_holder_counts(ticker: str = None, cusip: str = None,
                      start_year: int = None, end_year: int = None) -> list[dict]:
    """Get unique holder counts per stock per quarter.

    Filter by ticker or CUSIP, and optionally by year range.
    Returns rows from v_holder_counts view.
    """
    conditions = []
    params = []

    if ticker:
        conditions.append("ticker = ?")
        params.append(ticker.upper())
    if cusip:
        conditions.append("cusip = ?")
        params.append(cusip)
    if start_year:
        conditions.append("year >= ?")
        params.append(start_year)
    if end_year:
        conditions.append("year <= ?")
        params.append(end_year)

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    sql = f"""
        SELECT * FROM v_holder_counts
        {where}
        ORDER BY year, quarter
    """
    return execute_query(sql, tuple(params))


def get_momentum(year: int, quarter: int, min_holders: int = 5,
                 limit: int = 50) -> list[dict]:
    """Get stocks with biggest increase in unique holders for a quarter.

    Only includes stocks with at least min_holders to filter noise.
    """
    sql = """
        SELECT * FROM v_momentum
        WHERE year = ? AND quarter = ?
          AND unique_holders >= ?
          AND holder_change > 0
        ORDER BY holder_change DESC
        LIMIT ?
    """
    return execute_query(sql, (year, quarter, min_holders, limit))


def get_momentum_pct(year: int, quarter: int, min_holders: int = 5,
                     limit: int = 50) -> list[dict]:
    """Get stocks with biggest percentage increase in holders."""
    sql = """
        SELECT * FROM v_momentum
        WHERE year = ? AND quarter = ?
          AND unique_holders >= ?
          AND holder_change_pct > 0
          AND prev_holders >= ?
        ORDER BY holder_change_pct DESC
        LIMIT ?
    """
    return execute_query(sql, (year, quarter, min_holders, min_holders, limit))


def get_stock_history(ticker: str, periods: int = 8) -> list[dict]:
    """Get full ownership timeline for a stock (last N quarters)."""
    sql = """
        SELECT * FROM v_holder_counts
        WHERE ticker = ?
        ORDER BY year DESC, quarter DESC
        LIMIT ?
    """
    results = execute_query(sql, (ticker.upper(), periods))
    return list(reversed(results))


def get_top_accumulated(year: int, quarter: int, limit: int = 50) -> list[dict]:
    """Get stocks with most total shares accumulated this quarter."""
    sql = """
        SELECT * FROM v_momentum
        WHERE year = ? AND quarter = ?
          AND shares_change > 0
          AND unique_holders >= 5
        ORDER BY shares_change DESC
        LIMIT ?
    """
    return execute_query(sql, (year, quarter, limit))


def get_new_positions(year: int, quarter: int, limit: int = 50) -> list[dict]:
    """Get stocks that appeared in the most NEW portfolios this quarter.

    A 'new position' means a manager holds it this quarter but didn't last quarter.
    """
    sql = """
        WITH current_holders AS (
            SELECT h.cusip, f.cik
            FROM holdings h
            JOIN filings f ON h.filing_id = f.id
            WHERE f.year = ? AND f.quarter = ?
        ),
        prev_q AS (
            SELECT
                CASE WHEN ? = 1 THEN ? - 1 ELSE ? END AS prev_year,
                CASE WHEN ? = 1 THEN 4 ELSE ? - 1 END AS prev_quarter
        ),
        previous_holders AS (
            SELECT h.cusip, f.cik
            FROM holdings h
            JOIN filings f ON h.filing_id = f.id
            WHERE f.year = (SELECT prev_year FROM prev_q)
              AND f.quarter = (SELECT prev_quarter FROM prev_q)
        ),
        new_entries AS (
            SELECT c.cusip, c.cik
            FROM current_holders c
            LEFT JOIN previous_holders p ON c.cusip = p.cusip AND c.cik = p.cik
            WHERE p.cik IS NULL
        )
        SELECT
            n.cusip,
            COALESCE(s.ticker, n.cusip) AS ticker,
            COUNT(DISTINCT n.cik) AS new_buyers,
            hc.unique_holders AS total_holders
        FROM new_entries n
        LEFT JOIN securities s ON n.cusip = s.cusip
        LEFT JOIN v_holder_counts hc ON n.cusip = hc.cusip
            AND hc.year = ? AND hc.quarter = ?
        GROUP BY n.cusip
        HAVING total_holders >= 5
        ORDER BY new_buyers DESC
        LIMIT ?
    """
    # Parameters: year, quarter for current; quarter, year, year for prev calc;
    # quarter, quarter for prev calc; year, quarter for holder count join; limit
    return execute_query(sql, (
        year, quarter,
        quarter, year, year,
        quarter, quarter,
        year, quarter,
        limit
    ))


def get_manager_holdings(cik: str, year: int = None, quarter: int = None) -> list[dict]:
    """Get all holdings for a specific manager."""
    conditions = ["f.cik = ?"]
    params = [cik]

    if year:
        conditions.append("f.year = ?")
        params.append(year)
    if quarter:
        conditions.append("f.quarter = ?")
        params.append(quarter)

    where = " AND ".join(conditions)
    sql = f"""
        SELECT
            h.cusip,
            COALESCE(s.ticker, h.cusip) AS ticker,
            h.name_of_issuer,
            h.value_thousands,
            h.shares,
            h.put_call,
            f.year,
            f.quarter,
            m.name AS manager_name
        FROM holdings h
        JOIN filings f ON h.filing_id = f.id
        JOIN managers m ON f.cik = m.cik
        LEFT JOIN securities s ON h.cusip = s.cusip
        WHERE {where}
        ORDER BY f.year DESC, f.quarter DESC, h.value_thousands DESC
    """
    return execute_query(sql, tuple(params))


def get_vic_overlap(year: int, quarter: int) -> list[dict]:
    """Find stocks that appear in both VIC recommendations and 13F momentum."""
    sql = """
        SELECT
            m.ticker,
            m.name_of_issuer,
            m.unique_holders,
            m.holder_change,
            m.holder_change_pct,
            v.author AS vic_author,
            v.idea_type AS vic_type,
            v.publish_date AS vic_date,
            v.title AS vic_title
        FROM v_momentum m
        JOIN vic_ideas v ON m.ticker = v.ticker
        WHERE m.year = ? AND m.quarter = ?
          AND m.holder_change > 0
        ORDER BY m.holder_change DESC
    """
    return execute_query(sql, (year, quarter))


def get_concentration_score(cusip: str, year: int, quarter: int) -> dict:
    """Calculate Herfindahl index for holder concentration.

    High concentration (close to 1.0) = few large holders (IPO-like).
    Low concentration (close to 0.0) = many small holders (broad ownership).
    """
    sql = """
        WITH holder_shares AS (
            SELECT
                f.cik,
                h.shares,
                SUM(h.shares) OVER () AS total_shares
            FROM holdings h
            JOIN filings f ON h.filing_id = f.id
            WHERE h.cusip = ? AND f.year = ? AND f.quarter = ?
              AND h.shares_type = 'SH'
        )
        SELECT
            COUNT(*) AS num_holders,
            SUM(
                (CAST(shares AS REAL) / NULLIF(total_shares, 0))
                * (CAST(shares AS REAL) / NULLIF(total_shares, 0))
            ) AS herfindahl_index
        FROM holder_shares
    """
    results = execute_query(sql, (cusip, year, quarter))
    return results[0] if results else {"num_holders": 0, "herfindahl_index": None}


def get_db_stats() -> dict:
    """Get summary statistics about the database."""
    stats = {}
    for table, label in [
        ("managers", "managers"),
        ("filings", "filings"),
        ("holdings", "holdings"),
        ("securities", "securities"),
        ("vic_ideas", "vic_ideas"),
    ]:
        result = execute_query(f"SELECT COUNT(*) as cnt FROM {table}")
        stats[label] = result[0]["cnt"]

    # Date range
    result = execute_query(
        "SELECT MIN(year) as min_y, MAX(year) as max_y FROM filings"
    )
    if result and result[0]["min_y"]:
        stats["year_range"] = f"{result[0]['min_y']}-{result[0]['max_y']}"
    else:
        stats["year_range"] = "N/A"

    return stats
