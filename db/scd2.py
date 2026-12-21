import duckdb
import config

_AGG_SRC = """
    SELECT
        cik,
        cusip,
        ANY_VALUE(ticker) AS ticker,
        ANY_VALUE(company_name) AS company_name,
        quarter,
        SUM(shares) AS shares,
        SUM(value)  AS value
    FROM holdings_raw
    {where_clause}
    GROUP BY cik, cusip, quarter
"""

_EXPIRE_CHANGED_ROWS = """
    UPDATE holdings_dim AS tgt
    SET    is_current   = FALSE,
           expiry_date  = current_date
    FROM   ({agg_src}) AS src
    WHERE  tgt.cik        = src.cik
      AND  tgt.cusip      = src.cusip
      AND  tgt.quarter    = src.quarter
      AND  tgt.is_current = TRUE
      AND  tgt.row_hash  != md5(src.shares::VARCHAR || '|' || src.value::VARCHAR)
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
    FROM ({agg_src}) src
    WHERE NOT EXISTS (
        SELECT 1 FROM holdings_dim tgt
        WHERE  tgt.cik        = src.cik
          AND  tgt.cusip      = src.cusip
          AND  tgt.quarter    = src.quarter
          AND  tgt.is_current = TRUE
    )
"""

_EXPIRE_DUPLICATE_CURRENT = """
    UPDATE holdings_dim
    SET    is_current  = FALSE,
           expiry_date = current_date
    WHERE  is_current = TRUE
      AND  surrogate_key NOT IN (
          SELECT MAX(surrogate_key)
          FROM holdings_dim
          WHERE is_current = TRUE
          GROUP BY cik, cusip, quarter
      )
      {quarter_filter}
"""

_EXPIRE_SECURITIES = """
    UPDATE securities_dim AS tgt
    SET    is_current = FALSE, expiry_date = current_date
    FROM   ({agg_src}) AS src
    WHERE  tgt.cusip      = src.cusip
      AND  tgt.is_current = TRUE
      AND  COALESCE(src.ticker, '') != ''
      AND  COALESCE(tgt.ticker, '') != COALESCE(src.ticker, '')
"""

_INSERT_NEW_SECURITIES = """
    INSERT INTO securities_dim (cusip, ticker, company_name, effective_date, is_current)
    SELECT
        src.cusip,
        ANY_VALUE(src.ticker),
        ANY_VALUE(src.company_name),
        current_date,
        TRUE
    FROM ({agg_src}) src
    WHERE src.cusip IS NOT NULL
      AND src.cusip != ''
      AND NOT EXISTS (
          SELECT 1 FROM securities_dim tgt
          WHERE  tgt.cusip      = src.cusip
            AND  tgt.is_current = TRUE
      )
    GROUP BY src.cusip
"""


def run_scd2_merge(quarter: str = None):
    """
    Run the SCD2 merge inside a transaction.
    If quarter is provided, only processes rows for that quarter.

    Raw rows are aggregated to one position per (cik, cusip, quarter) so
    duplicate 13F lots cannot create multiple current dimension rows.
    """
    params = []
    where_clause = ""
    quarter_filter = ""
    if quarter:
        where_clause = "WHERE quarter = ?"
        quarter_filter = "AND quarter = ?"
        params = [quarter]

    agg_src = _AGG_SRC.format(where_clause=where_clause)
    expire_sql = _EXPIRE_CHANGED_ROWS.format(agg_src=agg_src)
    insert_sql = _INSERT_NEW_VERSIONS.format(agg_src=agg_src)
    expire_dups_sql = _EXPIRE_DUPLICATE_CURRENT.format(quarter_filter=quarter_filter)
    expire_sec_sql = _EXPIRE_SECURITIES.format(agg_src=agg_src)
    insert_sec_sql = _INSERT_NEW_SECURITIES.format(agg_src=agg_src)

    con = duckdb.connect(config.DB_PATH)
    try:
        con.execute("BEGIN TRANSACTION")
        print("[SCD2] Expiring changed rows...")
        con.execute(expire_sql, params)
        print("[SCD2] Inserting new versions...")
        con.execute(insert_sql, params)
        print("[SCD2] Collapsing duplicate current rows...")
        con.execute(expire_dups_sql, params if quarter else [])
        print("[SCD2] Updating securities dimension...")
        con.execute(expire_sec_sql, params)
        con.execute(insert_sec_sql, params)
        con.execute("COMMIT")
        print("[SCD2] Complete.")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
