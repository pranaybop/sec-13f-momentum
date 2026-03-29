import duckdb
from config import DB_PATH

_EXPIRE_CHANGED_ROWS = """
    UPDATE holdings_dim AS tgt
    SET    is_current   = FALSE,
           expiry_date  = current_date
    FROM   holdings_raw AS src
    WHERE  tgt.cik        = src.cik
      AND  tgt.cusip      = src.cusip
      AND  tgt.quarter    = src.quarter
      AND  tgt.is_current = TRUE
      AND  tgt.row_hash  != md5(src.shares::VARCHAR || '|' || src.value::VARCHAR)
      {quarter_filter}
"""

_INSERT_NEW_VERSIONS = """
    INSERT INTO holdings_dim (
        cik, cusip, ticker, quarter, shares, value,
        row_hash, effective_date, expiry_date, is_current
    )
    SELECT
        src.cik,
        src.cusip,
        src.ticker,
        src.quarter,
        src.shares,
        src.value,
        md5(src.shares::VARCHAR || '|' || src.value::VARCHAR),
        current_date,
        '9999-12-31'::DATE,
        TRUE
    FROM holdings_raw src
    WHERE NOT EXISTS (
        SELECT 1 FROM holdings_dim tgt
        WHERE  tgt.cik        = src.cik
          AND  tgt.cusip      = src.cusip
          AND  tgt.quarter    = src.quarter
          AND  tgt.is_current = TRUE
    )
    {quarter_filter}
"""

_EXPIRE_SECURITIES = """
    UPDATE securities_dim AS tgt
    SET    is_current = FALSE, expiry_date = current_date
    FROM   holdings_raw AS src
    WHERE  tgt.cusip      = src.cusip
      AND  tgt.is_current = TRUE
      AND  tgt.ticker    != src.ticker
"""

_INSERT_NEW_SECURITIES = """
    INSERT INTO securities_dim (cusip, ticker, company_name, effective_date, is_current)
    SELECT DISTINCT
        src.cusip,
        src.ticker,
        src.company_name,
        current_date,
        TRUE
    FROM holdings_raw src
    WHERE NOT EXISTS (
        SELECT 1 FROM securities_dim tgt
        WHERE  tgt.cusip      = src.cusip
          AND  tgt.is_current = TRUE
    )
"""

def run_scd2_merge(quarter: str = None):
    """
    Run the two-step SCD2 merge inside a transaction.
    If quarter is provided, only processes rows for that quarter.
    1. Expire rows whose shares/value changed
    2. Insert new versions of those rows + brand new positions
    """
    quarter_filter = f"AND src.quarter = '{quarter}'" if quarter else ""

    expire_sql = _EXPIRE_CHANGED_ROWS.format(quarter_filter=quarter_filter)
    insert_sql = _INSERT_NEW_VERSIONS.format(quarter_filter=quarter_filter)

    con = duckdb.connect(DB_PATH)
    try:
        con.execute("BEGIN TRANSACTION")
        print("[SCD2] Expiring changed rows...")
        con.execute(expire_sql)
        print("[SCD2] Inserting new versions...")
        con.execute(insert_sql)
        print("[SCD2] Updating securities dimension...")
        con.execute(_EXPIRE_SECURITIES)
        con.execute(_INSERT_NEW_SECURITIES)
        con.execute("COMMIT")
        print("[SCD2] Complete.")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
