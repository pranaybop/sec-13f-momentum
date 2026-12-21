"""CUSIP to ticker mapping utilities.

Builds and maintains a local mapping table since CUSIP data is licensed.
We build our mapping from:
1. edgartools (provides Ticker column in holdings DataFrames)
2. SEC company_tickers.json (CIK -> ticker, not CUSIP -> ticker directly)
3. Accumulated from parsed filings over time
"""

import requests

from config import SEC_IDENTITY
from db.connection import upsert_security, execute_query


def load_sec_company_tickers() -> dict:
    """Download SEC company_tickers.json and return CIK -> ticker mapping."""
    url = "https://www.sec.gov/files/company_tickers.json"
    headers = {"User-Agent": SEC_IDENTITY}

    try:
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        # Format: {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}, ...}
        mapping = {}
        for entry in data.values():
            cik = str(entry["cik_str"]).zfill(10)
            mapping[cik] = {
                "ticker": entry["ticker"],
                "title": entry["title"],
            }
        return mapping
    except Exception as e:
        print(f"Warning: Could not load SEC company tickers: {e}")
        return {}


def update_securities_from_holdings():
    """Scan holdings for CUSIP/issuer pairs and populate securities_dim.

    Uses the most common issuer name per CUSIP as the company name.
    """
    sql = """
        SELECT
            h.cusip,
            h.company_name,
            COUNT(*) as cnt
        FROM holdings_raw h
        LEFT JOIN securities_dim s
          ON h.cusip = s.cusip AND s.is_current = TRUE
        WHERE s.cusip IS NULL
          AND h.cusip IS NOT NULL
          AND h.cusip != ''
        GROUP BY h.cusip, h.company_name
        ORDER BY h.cusip, cnt DESC
    """
    rows = execute_query(sql)

    seen_cusips = set()
    inserted = 0
    for row in rows:
        cusip = row["cusip"]
        if cusip in seen_cusips:
            continue
        seen_cusips.add(cusip)
        upsert_security(cusip, company_name=row["company_name"])
        inserted += 1

    print(f"Updated {inserted} new securities from holdings data")
    return inserted


def get_unmapped_cusips() -> list[dict]:
    """Find CUSIPs that don't have a ticker mapping yet."""
    sql = """
        SELECT s.cusip, s.company_name, COUNT(*) as holding_count
        FROM securities_dim s
        JOIN holdings_dim h ON s.cusip = h.cusip AND h.is_current = TRUE
        WHERE s.is_current = TRUE
          AND (s.ticker IS NULL OR s.ticker = '')
        GROUP BY s.cusip, s.company_name
        ORDER BY holding_count DESC
    """
    return execute_query(sql)


def get_ticker_for_cusip(cusip: str) -> str | None:
    """Look up ticker for a CUSIP from local cache."""
    result = execute_query(
        "SELECT ticker FROM securities_dim WHERE cusip = ? AND is_current = TRUE",
        (cusip,),
    )
    return result[0]["ticker"] if result else None


def get_cusip_for_ticker(ticker: str) -> str | None:
    """Look up CUSIP for a ticker from local cache."""
    result = execute_query(
        "SELECT cusip FROM securities_dim WHERE ticker = ? AND is_current = TRUE",
        (ticker.upper(),),
    )
    return result[0]["cusip"] if result else None
