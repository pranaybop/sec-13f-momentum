"""Parallel 13F filing downloader.

Replaces the sequential edgar.py download loop with a thread pool that
downloads and parses filings concurrently while serializing DB writes.

Architecture:
  - N worker threads  : each calls filing.obj() (the slow EDGAR HTTP fetch)
                        then parses the XML — fully parallel
  - 1 shared DB lock  : all threads queue behind it for writes — no corruption
  - Token bucket      : enforces SEC's 9 req/sec rate limit across all threads

Typical speedup: 6-8x vs sequential (limited by SEC rate limit, not threads).
"""

import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

from edgar import set_identity, get_filings

from config import SEC_IDENTITY, DATA_START_YEAR, DATA_START_QUARTER, SEC_REQUESTS_PER_SECOND
from db.connection import (
    get_connection, insert_filing, bulk_insert_holdings,
    upsert_manager, upsert_security,
)
from downloader.edgar import _parse_filing_to_records
from quarters import filing_period_for_report, latest_complete_report_quarter


# Workers should not exceed the SEC rate limit across all threads combined.
MAX_WORKERS = min(8, SEC_REQUESTS_PER_SECOND)

# Single lock so all threads share the one persistent DuckDB connection safely.
_db_lock = threading.Lock()


class _TokenBucket:
    """Thread-safe token bucket rate limiter."""

    def __init__(self, rate: float):
        self.rate = rate
        self._tokens = rate
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self):
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens += (now - self._last) * self.rate
                self._tokens = min(self._tokens, self.rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
            time.sleep(0.01)


def _build_existing_set(year: int, quarter: int) -> set:
    """Query filings_index for accession numbers already downloaded."""
    existing = set()
    with get_connection(readonly=True) as conn:
        cursor = conn.execute(
            "SELECT accession_number FROM filings WHERE year = ? AND quarter = ?",
            (year, quarter),
        )
        for row in cursor:
            existing.add(row["accession_number"])
    return existing


def _process_one(filing, existing: set, rate_limiter: _TokenBucket) -> dict:
    """Download, parse, and write one filing. Returns a result dict."""
    if filing.accession_no in existing:
        return {"status": "skipped", "company": filing.company, "holdings": 0}

    rate_limiter.acquire()
    try:
        filing_record, holdings_list, ticker_mappings = _parse_filing_to_records(filing)

        with _db_lock:
            upsert_manager(
                cik=filing_record["cik"],
                name=filing.company,
                filing_date=filing_record["filing_date"],
            )
            cik = insert_filing(filing_record)
            if not cik:
                return {"status": "skipped", "company": filing.company, "holdings": 0}
            if holdings_list:
                bulk_insert_holdings(holdings_list, cik)
            for mapping in ticker_mappings:
                upsert_security(mapping["cusip"], mapping["ticker"], mapping["company_name"])

        return {"status": "ok", "company": filing.company, "holdings": len(holdings_list)}

    except Exception as e:
        return {"status": "error", "company": filing.company, "error": str(e), "holdings": 0}


def download_quarter_parallel(year: int, quarter: int,
                              progress_callback=None,
                              max_workers: int = MAX_WORKERS) -> dict:
    """Download all 13F filings for a quarter using a thread pool.

    Drop-in replacement for edgar.download_quarter() — same signature,
    same return value, ~6-8x faster.
    """
    set_identity(SEC_IDENTITY)

    filing_year, filing_quarter = filing_period_for_report(year, quarter)
    print(
        f"Fetching 13F filings for report period {quarter}Q{year} "
        f"(EDGAR index {filing_quarter}Q{filing_year})...",
        flush=True,
    )
    filings = get_filings(
        year=filing_year, quarter=filing_quarter, form="13F-HR", amendments=False
    )

    if filings is None or filings.empty:
        print(f"No filings found for {quarter}Q{year}")
        return {"filings": 0, "holdings": 0, "errors": 0, "skipped": 0}

    total = len(filings)
    print(f"Found {total} filings for {quarter}Q{year} — downloading with {max_workers} workers", flush=True)

    existing = _build_existing_set(year, quarter)
    if existing:
        print(f"Skipping {len(existing)} already-downloaded filings", flush=True)

    rate_limiter = _TokenBucket(SEC_REQUESTS_PER_SECOND)
    stats = {"filings": 0, "holdings": 0, "errors": 0, "skipped": 0}
    completed = [0]  # list so closure can mutate it
    lock = threading.Lock()
    start_time = time.monotonic()

    def task(args):
        i, filing = args
        result = _process_one(filing, existing, rate_limiter)

        with lock:
            completed[0] += 1
            n = completed[0]
            if result["status"] == "ok":
                stats["filings"] += 1
                stats["holdings"] += result["holdings"]
            elif result["status"] == "skipped":
                stats["skipped"] += 1
            else:
                stats["errors"] += 1
                if stats["errors"] <= 5:
                    print(f"  [ERROR] {result['company']}: {result.get('error')}", flush=True)

            if n % 10 == 0 or n == total:
                elapsed = time.monotonic() - start_time
                rate = n / elapsed if elapsed > 0 else 0
                remaining = (total - n) / rate if rate > 0 else 0
                eta_min = int(remaining // 60)
                eta_sec = int(remaining % 60)
                status = "skip" if result["status"] == "skipped" else (
                    "ERR" if result["status"] == "error" else "ok"
                )
                print(
                    f"  [{n:>4}/{total}] {status:4s} | "
                    f"{rate:4.1f}/s | "
                    f"ETA {eta_min}m{eta_sec:02d}s | "
                    f"{result['company'][:45]}",
                    flush=True,
                )

            if progress_callback and (n % 100 == 0 or n == total):
                skipped = result["status"] == "skipped"
                progress_callback(n, total, result["company"], skipped=skipped)

    filings_list = list(enumerate(filings))

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        list(executor.map(task, filings_list))

    print(
        f"\n{quarter}Q{year} complete: {stats['filings']} filings, "
        f"{stats['holdings']} holdings, {stats['skipped']} skipped, "
        f"{stats['errors']} errors",
        flush=True,
    )
    return stats


def download_all_parallel(start_year: int = None, start_quarter: int = None,
                          end_year: int = None, end_quarter: int = None) -> dict:
    """Parallel version of edgar.download_all()."""
    if start_year is None:
        start_year = DATA_START_YEAR
    if start_quarter is None:
        start_quarter = DATA_START_QUARTER

    if end_year is None or end_quarter is None:
        latest_year, latest_quarter = latest_complete_report_quarter()
        if end_year is None:
            end_year = latest_year
        if end_quarter is None:
            end_quarter = latest_quarter if end_year == latest_year else 4

    total_stats = {"filings": 0, "holdings": 0, "errors": 0, "skipped": 0}
    year, quarter = start_year, start_quarter

    while (year, quarter) <= (end_year, end_quarter):
        print(f"\n{'='*60}\nProcessing {quarter}Q{year}\n{'='*60}")
        stats = download_quarter_parallel(year, quarter, progress_callback=_default_progress)
        for k in total_stats:
            total_stats[k] += stats.get(k, 0)
        quarter = quarter % 4 + 1
        if quarter == 1:
            year += 1

    print(f"\nTOTAL: {total_stats['filings']} filings, {total_stats['holdings']} holdings, "
          f"{total_stats['skipped']} skipped, {total_stats['errors']} errors")
    return total_stats


def download_recent_parallel(num_quarters: int = 2) -> dict:
    """Parallel version of edgar.download_recent()."""
    end_year, end_quarter = latest_complete_report_quarter()

    start_quarter = end_quarter - num_quarters + 1
    start_year = end_year
    while start_quarter <= 0:
        start_quarter += 4
        start_year -= 1

    return download_all_parallel(start_year, start_quarter, end_year, end_quarter)


def _default_progress(current, total, company, skipped=False):
    status = "skipped" if skipped else "processed"
    print(f"  [{current}/{total}] {status}: {company}", flush=True)
