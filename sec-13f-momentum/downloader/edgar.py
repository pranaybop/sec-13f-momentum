from typing import Tuple
"""SEC EDGAR 13F filing downloader using edgartools."""

import time
import traceback
from datetime import date

from edgar import set_identity, get_filings

from config import SEC_IDENTITY, DATA_START_YEAR, DATA_START_QUARTER
from db.connection import (
    insert_filing, bulk_insert_holdings,
    upsert_manager, upsert_security, get_connection,
)


def init_edgar():
    """Initialize edgartools with SEC identity."""
    set_identity(SEC_IDENTITY)


def _quarter_from_report_date(report_date) -> Tuple[int, int]:
    """Extract (year, quarter) from a report date."""
    if isinstance(report_date, str):
        month = int(report_date.split("-")[1])
        year = int(report_date.split("-")[0])
    elif isinstance(report_date, date):
        month = report_date.month
        year = report_date.year
    else:
        raise ValueError(f"Unexpected report_date type: {type(report_date)}")

    quarter = (month - 1) // 3 + 1
    return year, quarter


def _parse_filing_to_records(filing) -> Tuple[dict, list, list]:
    """Parse an edgartools Filing into a filing dict, holdings, and ticker mappings.

    Returns (filing_record, holdings_list, ticker_mappings).
    """
    obj = filing.obj()

    report_date = str(
        getattr(filing, 'period_of_report', None)
        or getattr(filing, 'report_date', None)
        or obj.report_period
    )
    year, quarter = _quarter_from_report_date(report_date)

    filing_record = {
        "accession_number": filing.accession_no,
        "cik": str(filing.cik),
        "report_date": report_date,
        "filing_date": str(filing.filing_date),
        "year": year,
        "quarter": quarter,
        "total_value_thousands": int((obj.total_value or 0)) // 1000,
        "total_positions": obj.total_holdings or 0,
        "is_amendment": 1 if "A" in (filing.form or "") else 0,
    }

    holdings_list = []
    ticker_mappings = []
    if obj.holdings is not None and len(obj.holdings) > 0:
        for _, row in obj.holdings.iterrows():
            shares_val = row.get("SharesPrnAmount", 0)
            value_val = row.get("Value", 0)

            holding = {
                "name_of_issuer": row.get("Issuer", ""),
                "title_of_class": row.get("Class", ""),
                "cusip": row.get("Cusip", ""),
                "value_thousands": int(value_val or 0) // 1000,
                "shares": shares_val or 0,
                "shares_type": "SH" if row.get("Type", "Shares") == "Shares" else "PRN",
                "investment_discretion": None,
                "put_call": row.get("PutCall", "") or None,
            }
            holdings_list.append(holding)

            # Collect ticker mapping if available
            cusip = row.get("Cusip", "")
            ticker = row.get("Ticker", "")
            if cusip and ticker:
                ticker_mappings.append({
                    "cusip": cusip,
                    "ticker": ticker,
                    "company_name": row.get("Issuer", ""),
                })

    return filing_record, holdings_list, ticker_mappings


def download_quarter(year: int, quarter: int, progress_callback=None) -> dict:
    """Download and store all 13F filings for a specific quarter.

    Returns stats dict with counts of filings/holdings processed.
    """
    init_edgar()

    print(f"Fetching 13F filing index for {quarter}Q{year}...")
    filings = get_filings(year=year, quarter=quarter, form="13F-HR", amendments=False)

    if filings is None or filings.empty:
        print(f"No filings found for {quarter}Q{year}")
        return {"filings": 0, "holdings": 0, "errors": 0}

    total = len(filings)
    print(f"Found {total} filings for {quarter}Q{year}")

    stats = {"filings": 0, "holdings": 0, "errors": 0, "skipped": 0}

    # Check which filings we already have
    with get_connection(readonly=True) as conn:
        existing = set()
        cursor = conn.execute(
            "SELECT accession_number FROM filings WHERE year = ? AND quarter = ?",
            (year, quarter)
        )
        for row in cursor:
            existing.add(row["accession_number"])

    for i, filing in enumerate(filings):
        # Skip if already downloaded
        if filing.accession_no in existing:
            stats["skipped"] += 1
            if progress_callback:
                progress_callback(i + 1, total, filing.company, skipped=True)
            continue

        try:
            filing_record, holdings_list, ticker_mappings = _parse_filing_to_records(filing)

            # Upsert manager
            upsert_manager(
                cik=filing_record["cik"],
                name=filing.company,
                filing_date=filing_record["filing_date"],
            )

            # Insert filing
            filing_id = insert_filing(filing_record)
            if filing_id == 0:
                stats["skipped"] += 1
                continue

            # Insert holdings
            if holdings_list:
                bulk_insert_holdings(holdings_list, filing_id)

            # Update securities mapping with tickers from edgartools
            for mapping in ticker_mappings:
                upsert_security(mapping["cusip"], mapping["ticker"], mapping["company_name"])

            stats["filings"] += 1
            stats["holdings"] += len(holdings_list)

            if progress_callback:
                progress_callback(i + 1, total, filing.company)

        except Exception as e:
            stats["errors"] += 1
            print(f"  Error processing {filing.company} ({filing.accession_no}): {e}")
            if stats["errors"] <= 3:
                traceback.print_exc()
            continue

    print(f"\n{quarter}Q{year} complete: "
          f"{stats['filings']} filings, {stats['holdings']} holdings, "
          f"{stats['skipped']} skipped, {stats['errors']} errors")
    return stats


def download_all(start_year: int = None, start_quarter: int = None,
                 end_year: int = None, end_quarter: int = None) -> dict:
    """Download all 13F filings from start to end.

    Defaults to DATA_START_YEAR through the most recent complete quarter.
    """
    if start_year is None:
        start_year = DATA_START_YEAR
    if start_quarter is None:
        start_quarter = DATA_START_QUARTER

    today = date.today()
    if end_year is None:
        # Most recent complete quarter
        current_quarter = (today.month - 1) // 3 + 1
        if current_quarter == 1:
            end_year = today.year - 1
            end_quarter = 4
        else:
            end_year = today.year
            end_quarter = current_quarter - 1
    if end_quarter is None:
        end_quarter = 4

    total_stats = {"filings": 0, "holdings": 0, "errors": 0, "skipped": 0}

    year, quarter = start_year, start_quarter
    while (year, quarter) <= (end_year, end_quarter):
        print(f"\n{'='*60}")
        print(f"Processing {quarter}Q{year}")
        print(f"{'='*60}")

        def progress(current, total, company, skipped=False):
            if current % 100 == 0 or current == total:
                status = "skipped" if skipped else "processed"
                print(f"  [{current}/{total}] {status}: {company}")

        stats = download_quarter(year, quarter, progress_callback=progress)

        for key in total_stats:
            total_stats[key] += stats.get(key, 0)

        # Next quarter
        if quarter == 4:
            year += 1
            quarter = 1
        else:
            quarter += 1

    print(f"\n{'='*60}")
    print(f"TOTAL: {total_stats['filings']} filings, "
          f"{total_stats['holdings']} holdings, "
          f"{total_stats['skipped']} skipped, "
          f"{total_stats['errors']} errors")
    print(f"{'='*60}")
    return total_stats


def download_recent(num_quarters: int = 2) -> dict:
    """Download the most recent N quarters of filings."""
    today = date.today()
    current_quarter = (today.month - 1) // 3 + 1

    # Start from the most recent complete quarter
    if current_quarter == 1:
        end_year = today.year - 1
        end_quarter = 4
    else:
        end_year = today.year
        end_quarter = current_quarter - 1

    # Go back num_quarters
    start_year = end_year
    start_quarter = end_quarter - num_quarters + 1
    while start_quarter <= 0:
        start_quarter += 4
        start_year -= 1

    return download_all(start_year, start_quarter, end_year, end_quarter)
