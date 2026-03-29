import duckdb
import os
from config import DB_PATH

def get_conn() -> duckdb.DuckDBPyConnection:
    """Return a DuckDB connection. Creates the DB file if it doesn't exist."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    return duckdb.connect(DB_PATH)

def init_db():
    """Initialize the database schema from schema.sql."""
    con = get_conn()
    schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
    con.execute(open(schema_path).read())
    con.close()
    print(f"Database initialized at {DB_PATH}")

def bulk_insert(table: str, df):
    """Insert a pandas or Arrow DataFrame into a DuckDB table."""
    con = get_conn()
    con.execute(f"INSERT INTO {table} SELECT * FROM df")
    con.close()

def run_query(sql: str, params=None):
    """Run a SQL query and return results as a pandas DataFrame."""
    con = get_conn()
    result = con.execute(sql, params or []).df()
    con.close()
    return result


# =============================================================================
# Backward-compatible functions for downloaders (deprecated in DuckDB era)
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
                self.conn.execute(sql, params)
            else:
                self.conn.execute(sql)
            return self
        def executemany(self, sql, params_list):
            for params in params_list:
                self.conn.execute(sql, params)
            return self
        def commit(self):
            pass
        def fetchone(self):
            return self.conn.fetchone()
        def fetchall(self):
            return self.conn.fetchall()
        def close(self):
            self.conn.close()
    return DuckDBConnection(get_conn())

def execute_query(sql: str, params: tuple = (), fetchall: bool = True):
    """Execute a read query and return results as list of dicts."""
    con = get_conn()
    result = con.execute(sql, params or []).fetchall()
    con.close()
    return [dict(row) for row in result] if fetchall else (dict(result[0]) if result else None)

def execute_write(sql: str, params: tuple = ()):
    """Execute a write query."""
    con = get_conn()
    con.execute(sql, params or [])
    con.close()

def insert_filing(filing: dict) -> int:
    """Insert a filing into filings_index table."""
    con = get_conn()
    con.execute("""
        INSERT OR IGNORE INTO filings_index (
            accession_number, cik, quarter, report_date, filed_date, form_type
        ) VALUES (?, ?, ?, ?, ?, ?)
    """, (
        filing.get("accession_number"),
        filing.get("cik"),
        filing.get("quarter"),
        filing.get("report_date"),
        filing.get("filing_date"),
        filing.get("form_type", "13F-HR"),
    ))
    con.close()
    return 1

def bulk_insert_holdings(holdings: list[dict], filing_id: int):
    """Insert a batch of holdings into holdings_raw table."""
    con = get_conn()
    for h in holdings:
        con.execute("""
            INSERT INTO holdings_raw (
                cik, cusip, ticker, company_name, shares, value, quarter, report_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            h.get("cik", ""),
            h.get("cusip"),
            h.get("ticker", ""),
            h.get("name_of_issuer", ""),
            h.get("shares", 0),
            h.get("value_thousands", 0),
            h.get("quarter", ""),
            h.get("report_date"),
        ))
    con.close()

def upsert_manager(cik: str, name: str, filing_date: str = None):
    """Insert or update a manager."""
    con = get_conn()
    con.execute("""
        INSERT INTO managers (cik, name, first_seen, last_updated)
        VALUES (?, ?, ?, current_timestamp)
        ON CONFLICT(cik) DO UPDATE SET
            name = excluded.name,
            last_updated = current_timestamp
    """, (cik, name, filing_date))
    con.close()

def upsert_security(cusip: str, ticker: str = None, company_name: str = None):
    """Insert or update a CUSIP-to-ticker mapping."""
    con = get_conn()
    con.execute("""
        INSERT INTO securities_dim (cusip, ticker, company_name, effective_date, is_current)
        VALUES (?, ?, ?, current_date, TRUE)
        ON CONFLICT(cusip) DO UPDATE SET
            ticker = COALESCE(excluded.ticker, securities_dim.ticker),
            company_name = COALESCE(excluded.company_name, securities_dim.company_name),
            expiry_date = '9999-12-31',
            is_current = TRUE
    """, (cusip, ticker, company_name))
    con.close()
