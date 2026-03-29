"""Configuration for SEC 13F Momentum Tracker."""

import os
from pathlib import Path

# Project paths
PROJECT_DIR = Path(__file__).parent
DB_PATH = PROJECT_DIR / "data" / "sec_13f.db"
DATA_DIR = PROJECT_DIR / "data"

# SEC EDGAR identity (required for API access)
# Set these via environment variables or edit directly
SEC_IDENTITY = os.getenv("SEC_IDENTITY", "Pranay Boppana pranayboppana@gmail.com")

# Data range
# SEC required XML format starting Q2 2013 (May 2013)
DATA_START_YEAR = 2014
DATA_START_QUARTER = 1

# Rate limiting
SEC_REQUESTS_PER_SECOND = 9  # SEC allows 10, we use 9 for safety

# Quarter definitions
QUARTER_END_MONTHS = {1: 3, 2: 6, 3: 9, 4: 12}
QUARTER_END_DAYS = {1: 31, 2: 30, 3: 30, 4: 31}

# Filing deadline: 45 days after quarter end
FILING_DEADLINE_DAYS = 45
