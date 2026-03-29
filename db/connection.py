"""SQLite connection manager for SEC 13F database."""

import sqlite3
from pathlib import Path
from contextlib import contextmanager

from config import DB_PATH, DATA_DIR


def get_db_path() -> Path:
    """Ensure data directory exists and return DB path."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DB_PATH


@contextmanager
def get_connection(readonly=False):
    """Context manager for database connections with WAL mode."""
    db_path = get_db_path()
    uri = f"file:{db_path}{'?mode=ro' if readonly else ''}"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        if not readonly:
            conn.commit()
    except Exception:
        if not readonly:
            conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    """Create all tables, indexes, and views from schema.sql."""
    schema_path = Path(__file__).parent / "schema.sql"
    schema_sql = schema_path.read_text()

    with get_connection() as conn:
        conn.executescript(schema_sql)
    print(f"Database initialized at {get_db_path()}")


def execute_query(sql: str, params: tuple = (), fetchall: bool = True):
    """Execute a read query and return results as list of dicts."""
    with get_connection(readonly=True) as conn:
        cursor = conn.execute(sql, params)
        if fetchall:
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        return dict(cursor.fetchone()) if cursor.fetchone() else None


def execute_write(sql: str, params: tuple = ()):
    """Execute a write query."""
    with get_connection() as conn:
        conn.execute(sql, params)


def executemany(sql: str, params_list: list):
    """Batch insert/update."""
    with get_connection() as conn:
        conn.executemany(sql, params_list)


def bulk_insert_holdings(holdings: list[dict], filing_id: int):
    """Insert a batch of holdings for a filing."""
    sql = """
        INSERT INTO holdings (
            filing_id, name_of_issuer, title_of_class, cusip,
            value_thousands, shares, shares_type,
            investment_discretion, put_call
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    params = [
        (
            filing_id,
            h.get("name_of_issuer"),
            h.get("title_of_class"),
            h["cusip"],
            h.get("value_thousands"),
            h.get("shares"),
            h.get("shares_type", "SH"),
            h.get("investment_discretion"),
            h.get("put_call"),
        )
        for h in holdings
    ]
    with get_connection() as conn:
        conn.executemany(sql, params)


def insert_filing(filing: dict) -> int:
    """Insert a filing and return its ID."""
    sql = """
        INSERT OR IGNORE INTO filings (
            accession_number, cik, report_date, filing_date,
            year, quarter, total_value_thousands, total_positions, is_amendment
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    with get_connection() as conn:
        cursor = conn.execute(sql, (
            filing["accession_number"],
            filing["cik"],
            filing["report_date"],
            filing.get("filing_date"),
            filing["year"],
            filing["quarter"],
            filing.get("total_value_thousands"),
            filing.get("total_positions"),
            filing.get("is_amendment", 0),
        ))
        if cursor.lastrowid == 0:
            # Filing already existed (OR IGNORE), look up existing ID
            row = conn.execute(
                "SELECT id FROM filings WHERE accession_number = ?",
                (filing["accession_number"],)
            ).fetchone()
            return row["id"] if row else 0
        return cursor.lastrowid


def upsert_manager(cik: str, name: str, filing_date: str = None):
    """Insert or update a manager."""
    sql = """
        INSERT INTO managers (cik, name, first_seen_date, last_filing_date)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(cik) DO UPDATE SET
            name = excluded.name,
            last_filing_date = CASE
                WHEN excluded.last_filing_date > managers.last_filing_date
                THEN excluded.last_filing_date
                ELSE managers.last_filing_date
            END
    """
    with get_connection() as conn:
        conn.execute(sql, (cik, name, filing_date, filing_date))


def upsert_security(cusip: str, ticker: str = None, company_name: str = None):
    """Insert or update a CUSIP-to-ticker mapping."""
    sql = """
        INSERT INTO securities (cusip, ticker, company_name, updated_at)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(cusip) DO UPDATE SET
            ticker = COALESCE(excluded.ticker, securities.ticker),
            company_name = COALESCE(excluded.company_name, securities.company_name),
            updated_at = datetime('now')
    """
    with get_connection() as conn:
        conn.execute(sql, (cusip, ticker, company_name))
