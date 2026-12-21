"""Fast bulk 13F downloader using SEC EDGAR quarterly indexes.

Strategy
--------
1. Download the quarterly company.gz index (1 HTTP request, ~4 MB compressed).
2. Derive report_date from the filing quarter — no primary_doc.xml needed.
   13F forms filed in EDGAR quarter N always cover the last day of quarter N-1:
     Q1 filings → Dec 31 (prev year), Q2 → Mar 31, Q3 → Jun 30, Q4 → Sep 30
3. For each filing fetch only infotable.xml — 1 request per filing.
4. Parse XML and batch-write to DuckDB under a single lock acquisition.

Throughput: 9 req/s (SEC limit) ÷ 1 req/filing = ~9 filings/s theoretical,
~5-6 filings/s observed → ~25 min/quarter for ~7,700 filings.
"""

import gzip
import io
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import requests

from config import (
    DATA_START_YEAR,
    DATA_START_QUARTER,
    SEC_IDENTITY,
    SEC_REQUESTS_PER_SECOND,
)
from db.connection import (
    bulk_insert_holdings,
    get_connection,
    insert_filing,
    upsert_manager,
    upsert_security,
)
from quarters import (
    filing_period_for_report,
    latest_complete_report_quarter,
    quarter_end_date,
    quarter_str as format_quarter,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EDGAR_BASE = "https://www.sec.gov"
INDEX_URL = EDGAR_BASE + "/Archives/edgar/full-index/{year}/QTR{quarter}/company.gz"
ARCHIVES_BASE = EDGAR_BASE + "/Archives/edgar/data"

# One request per filing now (infotable only) — use full worker budget.
MAX_WORKERS = 8

# XML namespaces in 13F info tables
_NS_INFO = "http://www.sec.gov/edgar/document/thirteenf/informationtable"
_NS_VARIANTS = [
    _NS_INFO,
    "http://www.sec.gov/edgar/document/thirteenf/informationtablev2",
    "http://www.sec.gov/edgar/document/thirteenf/informationtable2",
    "",
]

_db_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------

class _TokenBucket:
    """Thread-safe token bucket rate limiter."""

    def __init__(self, rate: float):
        self.rate = rate
        self._tokens = float(rate)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self):
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
            time.sleep(0.01)


# ---------------------------------------------------------------------------
# Shared requests session (connection pooling)
# ---------------------------------------------------------------------------

def _make_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = SEC_IDENTITY
    s.headers["Accept-Encoding"] = "gzip, deflate"
    return s


# ---------------------------------------------------------------------------
# Index parsing
# ---------------------------------------------------------------------------

def _download_quarter_index(year: int, quarter: int) -> list[dict]:
    """Download and parse the EDGAR quarterly company.gz index.

    Returns a list of dicts: {cik, company_name, accession_no, filed_date}.
    Only 13F-HR (original filings, no amendments) are included.
    """
    url = INDEX_URL.format(year=year, quarter=quarter)
    session = _make_session()
    resp = None
    for attempt in range(10):
        resp = session.get(url, timeout=60)
        if resp.status_code == 429:
            wait = 30 * (attempt + 1) + random.uniform(0, 30)
            print(f"Rate limited on index download, retrying in {wait:.0f}s...", flush=True)
            time.sleep(wait)
            continue
        resp.raise_for_status()
        break
    else:
        raise RuntimeError(
            f"SEC rate limit: failed to download index after 10 attempts for {year}Q{quarter}"
        )

    # The file is gzip-compressed fixed-width text. Fall back to raw bytes if
    # a proxy already decompressed the payload.
    payload = resp.content
    try:
        with gzip.open(io.BytesIO(payload)) as f:
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        lines = payload.decode("utf-8", errors="replace").splitlines()

    filings = []
    for line in lines:
        if "13F-HR" not in line or "edgar/data/" not in line:
            continue
        # Columns are separated by 2+ spaces
        # Format: company_name  form_type  CIK  date_filed  path
        tokens = re.split(r"  +", line.strip())
        if len(tokens) < 5:
            continue

        company_name = tokens[0].strip()
        form_type = tokens[1].strip()
        if form_type != "13F-HR":
            continue

        cik = tokens[2].strip().lstrip("0") or "0"
        filed_date = tokens[3].strip()
        filename = tokens[4].strip()  # edgar/data/<cik>/<accession>.txt

        try:
            accession_no = filename.split("/")[-1].replace(".txt", "")
        except Exception:
            continue

        filings.append(
            {
                "cik": cik,
                "company_name": company_name,
                "accession_no": accession_no,
                "filed_date": filed_date,
            }
        )

    return filings


# ---------------------------------------------------------------------------
# XML fetching and parsing
# ---------------------------------------------------------------------------

def _xml_url(cik: str, accession_no: str, filename: str) -> str:
    acc_clean = accession_no.replace("-", "")
    return f"{ARCHIVES_BASE}/{cik}/{acc_clean}/{filename}"


def _report_date_for_report_quarter(quarter_label: str) -> str:
    """Return the quarter-end date for a canonical report-quarter label."""
    q = int(quarter_label[0])
    yr = 2000 + int(quarter_label[2:])
    return quarter_end_date(yr, q)


def _parse_infotable(xml_bytes: bytes) -> list[dict]:
    """Parse infotable.xml bytes into a list of holding dicts."""
    root = ET.fromstring(xml_bytes)

    # Detect which namespace is in use
    ns = ""
    for variant in _NS_VARIANTS:
        tag = f"{{{variant}}}infoTable" if variant else "infoTable"
        if root.find(f".//{tag}") is not None:
            ns = variant
            break

    def _tag(name):
        return f"{{{ns}}}{name}" if ns else name

    holdings = []
    for row in root.findall(f".//{_tag('infoTable')}"):
        def txt(tag_name, default=""):
            el = row.find(_tag(tag_name))
            return el.text.strip() if (el is not None and el.text) else default

        try:
            shares_el = row.find(_tag("shrsOrPrnAmt"))
            shares = 0
            if shares_el is not None:
                shr = shares_el.find(_tag("sshPrnamt"))
                if shr is not None and shr.text:
                    shares = int(shr.text.strip().replace(",", ""))

            value_raw = txt("value", "0").replace(",", "")
            value = int(float(value_raw)) if value_raw else 0

            put_call = txt("putCall") or None

            holdings.append(
                {
                    "name_of_issuer": txt("nameOfIssuer"),
                    "cusip": txt("cusip"),
                    "shares": shares,
                    "value_thousands": value,
                    "put_call": put_call,
                }
            )
        except (ValueError, AttributeError):
            continue

    return holdings


def _find_infotable_filename(session: requests.Session, cik: str,
                             accession_no: str,
                             rate_limiter: Optional[_TokenBucket] = None) -> Optional[str]:
    """Parse the filing index HTML to find the infotable XML filename."""
    acc_clean = accession_no.replace("-", "")
    index_url = (
        f"{ARCHIVES_BASE}/{cik}/{acc_clean}/{accession_no}-index.htm"
    )
    try:
        if rate_limiter is not None:
            resp = _get_with_retry(session, index_url, rate_limiter, timeout=15)
        else:
            resp = session.get(index_url, timeout=15)
        if resp is None or resp.status_code != 200:
            return None
        # Find all .xml hrefs, skip primary_doc and xsl-prefixed paths
        matches = re.findall(
            r'href="[^"]+/([^/"]+\.xml)"', resp.text, re.I
        )
        for fname in matches:
            if "primary_doc" not in fname.lower() and "xsl" not in fname.lower():
                return fname
    except Exception:
        pass
    return None


def _get_with_retry(session: requests.Session, url: str, rate_limiter: _TokenBucket,
                    timeout: int = 60, attempts: int = 6) -> Optional[requests.Response]:
    """GET a SEC URL with rate limiting and 429 retries."""
    resp = None
    for attempt in range(attempts):
        rate_limiter.acquire()
        try:
            resp = session.get(url, timeout=timeout)
        except requests.RequestException:
            time.sleep(1 + attempt)
            continue
        if resp.status_code == 429:
            wait = 5 * (attempt + 1) + random.uniform(0, 5)
            time.sleep(wait)
            continue
        return resp
    return resp


def _get_holdings(session: requests.Session, cik: str, accession_no: str,
                  rate_limiter: _TokenBucket) -> Optional[list[dict]]:
    """Fetch infotable.xml (or equivalent) and return parsed holdings."""
    url = _xml_url(cik, accession_no, "infotable.xml")
    try:
        resp = _get_with_retry(session, url, rate_limiter)
        if resp is None:
            return None
        if resp.status_code == 404:
            # Some filers use a custom filename — discover it from the index
            fname = _find_infotable_filename(session, cik, accession_no, rate_limiter)
            if not fname:
                return None
            resp = _get_with_retry(session, _xml_url(cik, accession_no, fname), rate_limiter)
            if resp is None or resp.status_code != 200:
                return None
        if resp.status_code != 200:
            return None
        return _parse_infotable(resp.content)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Existing filings cache
# ---------------------------------------------------------------------------

def _build_existing_set(year: int, quarter: int) -> set:
    existing = set()
    with get_connection(readonly=True) as conn:
        cursor = conn.execute(
            "SELECT accession_number FROM filings WHERE year = ? AND quarter = ?",
            (year, quarter),
        )
        for row in cursor:
            existing.add(row["accession_number"])
    return existing


# ---------------------------------------------------------------------------
# Per-filing worker
# ---------------------------------------------------------------------------

def _process_one(filing: dict, existing: set, rate_limiter: _TokenBucket,
                 session: requests.Session, quarter_str: str) -> dict:
    """Download one filing's infotable.xml and return parsed result.

    Does NOT touch the DB — returns data so the caller can batch-write.
    """
    cik = filing["cik"]
    acc = filing["accession_no"]
    company = filing["company_name"]

    if acc in existing:
        return {"status": "skipped", "company": company, "holdings": [], "cik": cik}

    try:
        report_date = _report_date_for_report_quarter(quarter_str)
        holdings = _get_holdings(session, cik, acc, rate_limiter)
        if holdings is None:
            return {"status": "error", "company": company,
                    "error": "infotable.xml not found", "holdings": [], "cik": cik}

        for h in holdings:
            h["report_date"] = report_date
            h["cik"] = cik
            h["quarter"] = quarter_str

        return {
            "status": "ok",
            "company": company,
            "cik": cik,
            "acc": acc,
            "report_date": report_date,
            "filed_date": filing["filed_date"],
            "holdings": holdings,
        }

    except Exception as e:
        return {"status": "error", "company": company,
                "error": f"{type(e).__name__}: {e}", "holdings": [], "cik": cik}


def _write_batch(batch: list[dict], quarter_str: str):
    """Write a batch of successful filing results to DuckDB under one lock."""
    with _db_lock:
        for result in batch:
            if result["status"] != "ok":
                continue
            cik = result["cik"]
            upsert_manager(cik=cik, name=result["company"],
                           filing_date=result["filed_date"])
            insert_filing({
                "accession_number": result["acc"],
                "cik": cik,
                "quarter": quarter_str,
                "report_date": result["report_date"],
                "filing_date": result["filed_date"],
                "form_type": "13F-HR",
            })
            if result["holdings"]:
                bulk_insert_holdings(result["holdings"], cik)
            seen_cusips = set()
            for h in result["holdings"]:
                cusip = h.get("cusip")
                if cusip and cusip not in seen_cusips:
                    seen_cusips.add(cusip)
                    upsert_security(cusip, None, h.get("name_of_issuer"))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def download_quarter_bulk(year: int, quarter: int,
                          progress_callback=None,
                          max_workers: int = MAX_WORKERS,
                          limit: int = None) -> dict:
    """Download all 13F-HR filings for a report quarter using the bulk index.

    `year`/`quarter` are the holdings report period (e.g. 3Q25 = Sep 30, 2025).
    Those filings appear in the following EDGAR index quarter.
    """
    quarter_label = format_quarter(year, quarter)
    filing_year, filing_quarter = filing_period_for_report(year, quarter)
    print(
        f"Downloading {quarter_label} report-period filings "
        f"(EDGAR index {filing_quarter}Q{filing_year})...",
        flush=True,
    )

    filings = _download_quarter_index(filing_year, filing_quarter)
    if limit:
        filings = filings[:limit]
    total = len(filings)
    print(f"Found {total} 13F-HR filings — using {max_workers} workers", flush=True)

    existing = _build_existing_set(year, quarter)
    if existing:
        print(f"Skipping {len(existing)} already-downloaded filings", flush=True)

    rate_limiter = _TokenBucket(SEC_REQUESTS_PER_SECOND)
    stats = {"filings": 0, "holdings": 0, "errors": 0, "skipped": 0}
    completed = [0]
    lock = threading.Lock()
    start_time = time.monotonic()

    # Thread-local sessions for connection reuse within each thread
    thread_local = threading.local()

    def get_session():
        if not hasattr(thread_local, "session"):
            thread_local.session = _make_session()
        return thread_local.session

    # Collect results in batches; write every BATCH_SIZE filings to reduce
    # lock contention and let workers stay busy downloading.
    BATCH_SIZE = 20
    pending = []

    def task(filing):
        return _process_one(filing, existing, rate_limiter, get_session(), quarter_label)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for result in executor.map(task, filings):
            with lock:
                completed[0] += 1
                n = completed[0]

                if result["status"] == "ok":
                    stats["filings"] += 1
                    stats["holdings"] += len(result["holdings"])
                    pending.append(result)
                elif result["status"] == "skipped":
                    stats["skipped"] += 1
                else:
                    stats["errors"] += 1
                    if stats["errors"] <= 5:
                        print(f"  [ERROR] {result['company']}: {result.get('error')}", flush=True)

                # Flush batch to DB
                if len(pending) >= BATCH_SIZE or n == total:
                    if pending:
                        _write_batch(pending, quarter_label)
                        pending.clear()

                if n % 10 == 0 or n == total:
                    elapsed = time.monotonic() - start_time
                    rate = n / elapsed if elapsed > 0 else 0
                    remaining = (total - n) / rate if rate > 0 else 0
                    eta_min, eta_sec = divmod(int(remaining), 60)
                    status_tag = (
                        "skip" if result["status"] == "skipped"
                        else ("ERR " if result["status"] == "error" else "ok  ")
                    )
                    print(
                        f"  [{n:>4}/{total}] {status_tag} | "
                        f"{rate:4.1f}/s | "
                        f"ETA {eta_min}m{eta_sec:02d}s | "
                        f"{result['company'][:45]}",
                        flush=True,
                    )

                if progress_callback and (n % 100 == 0 or n == total):
                    skipped = result["status"] == "skipped"
                    progress_callback(n, total, result["company"], skipped=skipped)

    print(
        f"\n{quarter}Q{year} complete: {stats['filings']} new filings | "
        f"{stats['holdings']} holdings | "
        f"{stats['skipped']} skipped | "
        f"{stats['errors']} errors",
        flush=True,
    )
    return stats


def download_all_bulk(start_year: int = None, start_quarter: int = None,
                      end_year: int = None, end_quarter: int = None) -> dict:
    """Download all historical quarters using the bulk index approach."""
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
        print(f"\n{'='*60}\nProcessing {quarter}Q{year}\n{'='*60}", flush=True)
        stats = download_quarter_bulk(year, quarter)
        for k in total_stats:
            total_stats[k] += stats.get(k, 0)
        quarter = quarter % 4 + 1
        if quarter == 1:
            year += 1

    print(
        f"\nALL DONE: {total_stats['filings']} filings | "
        f"{total_stats['holdings']} holdings | "
        f"{total_stats['skipped']} skipped | "
        f"{total_stats['errors']} errors",
        flush=True,
    )
    return total_stats


def download_recent_bulk(num_quarters: int = 2) -> dict:
    """Download the most recent N quarters using the bulk approach."""
    end_year, end_quarter = latest_complete_report_quarter()

    start_quarter = end_quarter - num_quarters + 1
    start_year = end_year
    while start_quarter <= 0:
        start_quarter += 4
        start_year -= 1

    return download_all_bulk(start_year, start_quarter, end_year, end_quarter)
