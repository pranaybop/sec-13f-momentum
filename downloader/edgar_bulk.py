"""Fast bulk 13F downloader using SEC EDGAR quarterly indexes.

Strategy
--------
1. Download the quarterly company.gz index (1 HTTP request, ~4 MB compressed).
   This file lists every filing for the quarter with CIK + accession number.
2. For each 13F-HR filing, derive the two XML URLs directly:
     primary_doc.xml  -> periodOfReport (report date)
     infotable.xml    -> all holdings rows
3. Fetch and parse XML in parallel — no edgartools overhead, no filing-directory
   browsing, just two GET requests per filing.
4. Write to DuckDB through the same connection/lock pattern as edgar_parallel.py.

Typical speed: 10-15 min/quarter vs 60-90 min for the edgartools approach,
because we skip edgartools' per-filing HTTP round-trips to resolve XML URLs.
"""

import gzip
import io
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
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

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EDGAR_BASE = "https://www.sec.gov"
INDEX_URL = EDGAR_BASE + "/Archives/edgar/full-index/{year}/QTR{quarter}/company.gz"
ARCHIVES_BASE = EDGAR_BASE + "/Archives/edgar/data"

# Each filing needs 2 requests (primary_doc + infotable); use half the budget
# so combined throughput still stays under 9 req/s.
MAX_WORKERS = min(8, SEC_REQUESTS_PER_SECOND // 2)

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
    resp = session.get(url, timeout=60)
    resp.raise_for_status()

    # The file is gzip-compressed fixed-width text
    with gzip.open(io.BytesIO(resp.content)) as f:
        lines = f.read().decode("utf-8", errors="replace").splitlines()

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


def _get_report_date(session: requests.Session, cik: str, accession_no: str,
                     rate_limiter: _TokenBucket) -> Optional[str]:
    """Fetch primary_doc.xml and return the periodOfReport date string."""
    rate_limiter.acquire()
    url = _xml_url(cik, accession_no, "primary_doc.xml")
    try:
        resp = session.get(url, timeout=30)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        # primary_doc uses a different namespace from infotable
        # Search all elements for periodOfReport regardless of namespace
        for el in root.iter():
            local = el.tag.split("}")[-1] if "}" in el.tag else el.tag
            if local in ("periodOfReport", "reportCalendarOrQuarter") and el.text:
                raw = el.text.strip()
                for fmt in ("%m-%d-%Y", "%Y-%m-%d"):
                    try:
                        return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
                    except ValueError:
                        continue
    except Exception:
        pass
    return None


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
                             accession_no: str) -> Optional[str]:
    """Parse the filing index HTML to find the infotable XML filename."""
    acc_clean = accession_no.replace("-", "")
    index_url = (
        f"{ARCHIVES_BASE}/{cik}/{acc_clean}/{accession_no}-index.htm"
    )
    try:
        resp = session.get(index_url, timeout=15)
        if resp.status_code != 200:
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


def _get_holdings(session: requests.Session, cik: str, accession_no: str,
                  rate_limiter: _TokenBucket) -> Optional[list[dict]]:
    """Fetch infotable.xml (or equivalent) and return parsed holdings."""
    rate_limiter.acquire()
    url = _xml_url(cik, accession_no, "infotable.xml")
    try:
        resp = session.get(url, timeout=60)
        if resp.status_code == 404:
            # Some filers use a custom filename — discover it from the index
            fname = _find_infotable_filename(session, cik, accession_no)
            if not fname:
                return None
            rate_limiter.acquire()
            resp = session.get(_xml_url(cik, accession_no, fname), timeout=60)
            if resp.status_code != 200:
                return None
        resp.raise_for_status()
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
    cik = filing["cik"]
    acc = filing["accession_no"]
    company = filing["company_name"]

    if acc in existing:
        return {"status": "skipped", "company": company, "holdings": 0}

    try:
        report_date = _get_report_date(session, cik, acc, rate_limiter)

        # Fall back to quarter-end if primary_doc missing
        if not report_date:
            q_num = int(quarter_str[0])
            yr = int("20" + quarter_str[2:])
            month_end = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}[q_num]
            report_date = f"{yr}-{month_end}"

        holdings = _get_holdings(session, cik, acc, rate_limiter)
        if holdings is None:
            return {"status": "error", "company": company, "error": "infotable.xml not found", "holdings": 0}

        # Attach quarter, report_date, cik to each holding explicitly
        # so bulk_insert_holdings doesn't try to re-derive the quarter
        for h in holdings:
            h["report_date"] = report_date
            h["cik"] = cik
            h["quarter"] = quarter_str  # filing quarter, e.g. "3Q24"

        filing_record = {
            "accession_number": acc,
            "cik": cik,
            "quarter": quarter_str,   # '3Q24' style — insert_filing handles conversion
            "report_date": report_date,
            "filing_date": filing["filed_date"],
            "form_type": "13F-HR",
        }

        with _db_lock:
            upsert_manager(cik=cik, name=company, filing_date=filing["filed_date"])
            returned_cik = insert_filing(filing_record)
            if not returned_cik:
                return {"status": "skipped", "company": company, "holdings": 0}
            if holdings:
                bulk_insert_holdings(holdings, cik)
            # Build a minimal ticker mapping from company name + cusip
            for h in holdings:
                if h.get("cusip"):
                    upsert_security(h["cusip"], None, h.get("name_of_issuer"))

        return {"status": "ok", "company": company, "holdings": len(holdings)}

    except Exception as e:
        return {"status": "error", "company": company,
                "error": f"{type(e).__name__}: {e}", "holdings": 0}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def download_quarter_bulk(year: int, quarter: int,
                          progress_callback=None,
                          max_workers: int = MAX_WORKERS,
                          limit: int = None) -> dict:
    """Download all 13F-HR filings for a quarter using the bulk index approach.

    One index request + 2 HTTP requests per filing, fully parallelised.
    Much faster than the edgartools approach which adds extra round-trips.
    """
    quarter_str = f"{quarter}Q{str(year)[-2:]}"
    print(f"Downloading quarterly index for {quarter}Q{year}...", flush=True)

    filings = _download_quarter_index(year, quarter)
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

    def task(filing):
        result = _process_one(
            filing, existing, rate_limiter, get_session(), quarter_str
        )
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

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        list(executor.map(task, filings))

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

    today = date.today()
    if end_year is None:
        cq = (today.month - 1) // 3 + 1
        end_year, end_quarter = (today.year - 1, 4) if cq == 1 else (today.year, cq - 1)
    if end_quarter is None:
        end_quarter = 4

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
    today = date.today()
    cq = (today.month - 1) // 3 + 1
    end_year, end_quarter = (today.year - 1, 4) if cq == 1 else (today.year, cq - 1)

    start_quarter = end_quarter - num_quarters + 1
    start_year = end_year
    while start_quarter <= 0:
        start_quarter += 4
        start_year -= 1

    return download_all_bulk(start_year, start_quarter, end_year, end_quarter)
