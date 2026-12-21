"""Quarter parsing and 13F report/filing period helpers.

Form 13F holdings are reported for a calendar quarter-end and filed with the
SEC during the following quarter (45-day deadline). EDGAR quarterly indexes
are organized by filing date, so report quarter N is found in filing quarter
N+1.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional, Tuple

from config import QUARTER_END_DAYS, QUARTER_END_MONTHS


def quarter_str(year: int, quarter: int) -> str:
    """Convert (year, quarter) to the canonical label, e.g. '4Q25'."""
    _validate_quarter(quarter)
    return f"{quarter}Q{str(year)[-2:]}"


def parse_quarter_str(q_str: str) -> Tuple[int, int]:
    """Parse quarter string like '4Q25' or '4Q2025' into (year, quarter)."""
    q_str = q_str.strip().upper()

    match = re.match(r"^(\d)Q(\d{2,4})$", q_str)
    if match:
        quarter = int(match.group(1))
        year = int(match.group(2))
        if year < 100:
            year += 2000
        _validate_quarter(quarter)
        return year, quarter

    match = re.match(r"^Q(\d)-?(\d{2,4})$", q_str)
    if match:
        quarter = int(match.group(1))
        year = int(match.group(2))
        if year < 100:
            year += 2000
        _validate_quarter(quarter)
        return year, quarter

    match = re.match(r"^(\d{4})-?Q(\d)$", q_str)
    if match:
        year = int(match.group(1))
        quarter = int(match.group(2))
        _validate_quarter(quarter)
        return year, quarter

    raise ValueError(f"Invalid quarter format: '{q_str}'. Use format like 4Q25 or 4Q2025")


def normalize_quarter_str(q_str: str) -> str:
    """Return the canonical '4Q25' label for any accepted quarter string."""
    year, quarter = parse_quarter_str(q_str)
    return quarter_str(year, quarter)


def next_quarter(year: int, quarter: int) -> Tuple[int, int]:
    """Return the next quarter after (year, quarter)."""
    _validate_quarter(quarter)
    if quarter == 4:
        return year + 1, 1
    return year, quarter + 1


def prev_quarter(year: int, quarter: int) -> Tuple[int, int]:
    """Return the quarter before (year, quarter)."""
    _validate_quarter(quarter)
    if quarter == 1:
        return year - 1, 4
    return year, quarter - 1


def filing_period_for_report(year: int, quarter: int) -> Tuple[int, int]:
    """EDGAR filing year/quarter that contains 13F reports for this period."""
    return next_quarter(year, quarter)


def report_period_for_filing(year: int, quarter: int) -> Tuple[int, int]:
    """Report year/quarter covered by 13F filings submitted in this EDGAR quarter."""
    return prev_quarter(year, quarter)


def quarter_end_date(year: int, quarter: int) -> str:
    """ISO date for the last day of a report quarter."""
    _validate_quarter(quarter)
    month = QUARTER_END_MONTHS[quarter]
    day = QUARTER_END_DAYS[quarter]
    return f"{year:04d}-{month:02d}-{day:02d}"


def quarter_sort_sql(column: str = "quarter") -> str:
    """SQL expression that sorts '1Q25' labels in chronological order."""
    return (
        f"(CAST(SUBSTR({column}, 3, 2) AS INTEGER) * 4 + "
        f"CAST(SUBSTR({column}, 1, 1) AS INTEGER))"
    )


def latest_complete_report_quarter(today: Optional[date] = None) -> Tuple[int, int]:
    """Most recent report quarter whose 45-day filing deadline has passed."""
    today = today or date.today()
    year = today.year
    month = today.month

    # Filing deadlines: Feb 14, May 15, Aug 14, Nov 14
    if month >= 11 and today.day >= 14:
        return year, 3
    if month >= 8 and today.day >= 14:
        return year, 2
    if month >= 5 and today.day >= 15:
        return year, 1
    if month >= 2 and today.day >= 14:
        return year - 1, 4
    return year - 1, 3


def _validate_quarter(quarter: int) -> None:
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"Quarter must be 1-4, got {quarter}")
