import duckdb
import os
from config import DB_PATH

# Module-level persistent connection. When set, get_conn() returns a
# no-close wrapper around it so callers can't accidentally close it early.
_persistent_conn: duckdb.DuckDBPyConnection | None = None


class _NoCloseWrapper:
    """Proxy that forwards all DuckDB calls but makes close() a no-op.
    Used so individual functions can call con.close() without destroying
    the persistent connection managed by open_persistent_conn()."""
    def __init__(self, conn):
        self._conn = conn
    def __getattr__(self, name):
        return getattr(self._conn, name)
    def close(self):
        pass


def open_persistent_conn():
    """Open a single long-lived connection for the duration of a bulk operation.
    Call this before download_quarter/download_all; call close_persistent_conn()
    when done. All get_conn() calls in between reuse the same connection,
    eliminating per-operation open/close overhead."""
    global _persistent_conn
    if _persistent_conn is None:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        _persistent_conn = duckdb.connect(DB_PATH)


def close_persistent_conn():
    """Close the persistent connection opened by open_persistent_conn()."""
    global _persistent_conn
    if _persistent_conn is not None:
        _persistent_conn.close()
        _persistent_conn = None


def get_conn(readonly: bool = False) -> duckdb.DuckDBPyConnection:
    """Return a DuckDB connection. If a persistent connection is active,
    returns a no-close wrapper around it. Otherwise opens a new connection."""
    if _persistent_conn is not None:
        return _NoCloseWrapper(_persistent_conn)
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    if readonly and os.path.exists(DB_PATH):
        return duckdb.connect(DB_PATH, read_only=True)
    return duckdb.connect(DB_PATH)

def refresh_views(con=None):
    """Create or replace analytical views from views.sql."""
    owns_connection = con is None
    if owns_connection:
        con = get_conn()
    views_path = os.path.join(os.path.dirname(__file__), "views.sql")
    with open(views_path) as fh:
        con.execute(fh.read())
    if owns_connection:
        con.close()


def init_db():
    """Initialize the database schema from schema.sql and create views."""
    con = get_conn()
    schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(schema_path) as fh:
        con.execute(fh.read())
    refresh_views(con)
    con.close()
    print(f"Database initialized at {DB_PATH}")

def bulk_insert(table: str, df):
    """Insert a pandas or Arrow DataFrame into a DuckDB table."""
    con = get_conn()
    con.register("_bulk_df", df)
    con.execute(f"INSERT INTO {table} SELECT * FROM _bulk_df")
    con.close()

def run_query(sql: str, params=None):
    """Run a SQL query and return results as a pandas DataFrame."""
    con = get_conn(readonly=True)
    result = con.execute(sql, params or []).df()
    con.close()
    return result


# =============================================================================
# Backward-compatible functions for downloaders
# =============================================================================

def get_connection(readonly=False):
    """Context manager for database connections (backward compatibility)."""
    class DuckDBConnection:
        def __init__(self, conn):
            self.conn = conn
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.conn.close()
        def execute(self, sql, params=None):
            if params:
                self.conn.execute(sql, list(params) if isinstance(params, tuple) else params)
            else:
                self.conn.execute(sql)
            return self
        def executemany(self, sql, params_list):
            for params in params_list:
                self.conn.execute(sql, list(params) if isinstance(params, tuple) else params)
            return self
        def __iter__(self):
            """Iterate rows as dicts — supports `for row in cursor:` pattern."""
            try:
                df = self.conn.fetchdf()
                return iter(df.to_dict("records"))
            except Exception:
                return iter([])
        def commit(self):
            pass
        def fetchone(self):
            row = self.conn.fetchone()
            if row is None:
                return None
            # Return as a simple object supporting both index and key access
            desc = self.conn.description or []
            cols = [d[0] for d in desc]
            return dict(zip(cols, row)) if cols else row
        def fetchall(self):
            rows = self.conn.fetchall()
            desc = self.conn.description or []
            cols = [d[0] for d in desc]
            return [dict(zip(cols, r)) for r in rows] if cols else rows
        def close(self):
            self.conn.close()
    return DuckDBConnection(get_conn(readonly=readonly))

def execute_query(sql: str, params: tuple = (), fetchall: bool = True):
    """Execute a read query and return results as list of dicts."""
    con = get_conn(readonly=True)
    df = con.execute(sql, list(params) if params else []).df()
    con.close()
    records = df.to_dict("records")
    return records if fetchall else (records[0] if records else None)

def execute_write(sql: str, params: tuple = ()):
    """Execute a write query."""
    con = get_conn()
    con.execute(sql, list(params) if params else [])
    con.close()

def insert_filing(filing: dict) -> str:
    """Insert a filing into filings_index table.

    edgar.py passes quarter as an integer (1-4) alongside year — this function
    converts them to the '4Q25' string format used by filings_index.

    Returns the filing's CIK on success (used by edgar.py as a filing_id to
    pass CIK down to bulk_insert_holdings), or empty string on duplicate.
    """
    cik = filing.get("cik", "")
    year = filing.get("year")
    quarter_num = filing.get("quarter")

    # Convert integer year+quarter to '4Q25' string if needed
    if isinstance(quarter_num, int) and year:
        quarter_str = f"{quarter_num}Q{str(year)[-2:]}"
    else:
        quarter_str = str(quarter_num) if quarter_num else ""

    con = get_conn()
    con.execute("""
        INSERT INTO filings_index (
            accession_number, cik, quarter, report_date, filed_date, form_type
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (accession_number) DO NOTHING
    """, [
        filing.get("accession_number"),
        cik,
        quarter_str,
        filing.get("report_date"),
        filing.get("filing_date"),
        filing.get("form_type", "13F-HR"),
    ])
    con.close()
    # Return cik so edgar.py can thread it through to bulk_insert_holdings.
    # edgar.py treats 0 as "skip this filing" — any truthy cik means proceed.
    return cik or "unknown"

def bulk_insert_holdings(holdings: list[dict], cik_or_filing_id):
    """Insert a batch of holdings into holdings_raw table.

    edgar.py passes the return value of insert_filing() as cik_or_filing_id,
    which is now the CIK string. Holdings from edgar.py don't carry a 'cik'
    field themselves, so we use this parameter as the fallback CIK.

    PUT/CALL rows are skipped. Remaining lots are aggregated to one row per
    (cik, cusip, quarter) so later SCD2 merges stay idempotent.
    """
    if not holdings:
        return

    fallback_cik = str(cik_or_filing_id) if cik_or_filing_id else ""
    aggregated = {}
    for h in holdings:
        put_call = str(h.get("put_call") or "").strip().upper()
        if put_call in {"PUT", "CALL"}:
            continue

        cik = str(h.get("cik") or fallback_cik)
        quarter = h.get("quarter", "")
        report_date = h.get("report_date")
        if not quarter and report_date:
            rd = str(report_date)
            try:
                month = int(rd.split("-")[1])
                yr = int(rd.split("-")[0])
                q = (month - 1) // 3 + 1
                quarter = f"{q}Q{str(yr)[-2:]}"
            except Exception:
                quarter = ""

        cusip = h.get("cusip") or ""
        key = (cik, cusip, quarter)
        shares = h.get("shares") or 0
        value = h.get("value_thousands", h.get("value", 0)) or 0
        try:
            shares = int(shares)
        except (TypeError, ValueError):
            shares = 0
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = 0

        if key not in aggregated:
            aggregated[key] = {
                "cik": cik,
                "cusip": cusip,
                "ticker": h.get("ticker") or "",
                "company_name": h.get("name_of_issuer") or h.get("company_name") or "",
                "shares": shares,
                "value": value,
                "quarter": quarter,
                "report_date": report_date,
            }
        else:
            aggregated[key]["shares"] += shares
            aggregated[key]["value"] += value
            if not aggregated[key]["ticker"] and h.get("ticker"):
                aggregated[key]["ticker"] = h.get("ticker")

    if not aggregated:
        return

    import pandas as pd
    df = pd.DataFrame(list(aggregated.values()))
    con = get_conn()
    con.register("_holdings_df", df)
    con.execute("""
        INSERT INTO holdings_raw (
            cik, cusip, ticker, company_name, shares, value, quarter, report_date
        )
        SELECT cik, cusip, ticker, company_name, shares, value, quarter, report_date
        FROM _holdings_df
    """)
    con.close()

def upsert_manager(cik: str, name: str, filing_date: str = None):
    """Insert or update a manager."""
    con = get_conn()
    # Omit last_updated from INSERT — the DEFAULT (current_timestamp) handles it.
    # Use now() in the UPDATE to avoid mixing ? placeholders with SQL keywords.
    con.execute("""
        INSERT INTO managers (cik, name, first_seen)
        VALUES (?, ?, ?)
        ON CONFLICT (cik) DO UPDATE SET
            name = excluded.name,
            last_updated = now()
    """, [cik, name, filing_date])
    con.close()

def upsert_security(cusip: str, ticker: str = None, company_name: str = None):
    """Insert or update a CUSIP-to-ticker mapping (non-SCD2 path for direct updates)."""
    import math
    # edgartools returns pandas NaN (float) for missing tickers — coerce to None
    if isinstance(ticker, float):
        ticker = None if math.isnan(ticker) else str(ticker)
    if isinstance(company_name, float):
        company_name = None if math.isnan(company_name) else str(company_name)

    con = get_conn()
    # Use explicit CAST so DuckDB doesn't infer the wrong type for NULL params
    con.execute("""
        UPDATE securities_dim
        SET ticker       = COALESCE(CAST(? AS VARCHAR), ticker),
            company_name = COALESCE(CAST(? AS VARCHAR), company_name)
        WHERE cusip = ? AND is_current = TRUE
    """, [ticker, company_name, cusip])
    con.execute("""
        INSERT INTO securities_dim (cusip, ticker, company_name, effective_date, is_current)
        SELECT ?, CAST(? AS VARCHAR), CAST(? AS VARCHAR), current_date, TRUE
        WHERE NOT EXISTS (
            SELECT 1 FROM securities_dim WHERE cusip = ? AND is_current = TRUE
        )
    """, [cusip, ticker, company_name, cusip])
    con.close()
