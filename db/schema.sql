-- SEC 13F Momentum Tracker — Database Schema
-- SQLite with WAL mode for concurrent reads

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- ============================================================
-- CORE TABLES
-- ============================================================

-- Institutional investment managers (filers)
CREATE TABLE IF NOT EXISTS managers (
    cik TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    first_seen_date TEXT,
    last_filing_date TEXT
);

-- One row per 13F-HR filing
CREATE TABLE IF NOT EXISTS filings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    accession_number TEXT UNIQUE NOT NULL,
    cik TEXT NOT NULL REFERENCES managers(cik),
    report_date TEXT NOT NULL,          -- quarter end date (YYYY-MM-DD)
    filing_date TEXT,                   -- date filed with SEC
    year INTEGER NOT NULL,
    quarter INTEGER NOT NULL,           -- 1, 2, 3, or 4
    total_value_thousands BIGINT,       -- portfolio value in $1000s
    total_positions INTEGER,
    is_amendment INTEGER DEFAULT 0,     -- 1 if 13F-HR/A
    created_at TEXT DEFAULT (datetime('now'))
);

-- One row per holding per filing
CREATE TABLE IF NOT EXISTS holdings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filing_id INTEGER NOT NULL REFERENCES filings(id),
    name_of_issuer TEXT,
    title_of_class TEXT,
    cusip TEXT NOT NULL,
    value_thousands BIGINT,             -- market value in $1000s
    shares BIGINT,
    shares_type TEXT,                   -- SH (shares) or PRN (principal)
    investment_discretion TEXT,         -- SOLE, DEFINED, OTHER
    put_call TEXT,                      -- PUT, CALL, or NULL
    created_at TEXT DEFAULT (datetime('now'))
);

-- CUSIP to ticker mapping (built incrementally)
CREATE TABLE IF NOT EXISTS securities (
    cusip TEXT PRIMARY KEY,
    ticker TEXT,
    company_name TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);

-- VIC (Value Investors Club) recommendations
CREATE TABLE IF NOT EXISTS vic_ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    author TEXT,
    publish_date TEXT,
    idea_type TEXT,                     -- LONG or SHORT
    title TEXT,
    summary TEXT,
    url TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

-- ============================================================
-- INDEXES
-- ============================================================

CREATE INDEX IF NOT EXISTS idx_filings_cik ON filings(cik);
CREATE INDEX IF NOT EXISTS idx_filings_cik_quarter ON filings(cik, year, quarter);
CREATE INDEX IF NOT EXISTS idx_filings_year_quarter ON filings(year, quarter);
CREATE INDEX IF NOT EXISTS idx_holdings_filing ON holdings(filing_id);
CREATE INDEX IF NOT EXISTS idx_holdings_cusip ON holdings(cusip);
CREATE INDEX IF NOT EXISTS idx_holdings_cusip_filing ON holdings(cusip, filing_id);
CREATE INDEX IF NOT EXISTS idx_securities_ticker ON securities(ticker);
CREATE INDEX IF NOT EXISTS idx_vic_ticker ON vic_ideas(ticker);
CREATE INDEX IF NOT EXISTS idx_vic_date ON vic_ideas(publish_date);

-- ============================================================
-- ANALYTICAL VIEWS
-- ============================================================

-- Unique holders per stock per quarter (THE core momentum metric)
CREATE VIEW IF NOT EXISTS v_holder_counts AS
SELECT
    h.cusip,
    COALESCE(s.ticker, h.cusip) AS ticker,
    h.name_of_issuer,
    f.year,
    f.quarter,
    COUNT(DISTINCT f.cik) AS unique_holders,
    SUM(h.shares) AS total_shares,
    SUM(h.value_thousands) AS total_value_thousands
FROM holdings h
JOIN filings f ON h.filing_id = f.id
LEFT JOIN securities s ON h.cusip = s.cusip
WHERE h.shares_type = 'SH'
GROUP BY h.cusip, f.year, f.quarter;

-- Quarter-over-quarter momentum (holder count change)
CREATE VIEW IF NOT EXISTS v_momentum AS
WITH numbered AS (
    SELECT *,
        (year * 4 + quarter) AS period_num
    FROM v_holder_counts
)
SELECT
    curr.cusip,
    curr.ticker,
    curr.name_of_issuer,
    curr.year,
    curr.quarter,
    curr.unique_holders,
    curr.total_shares,
    curr.total_value_thousands,
    prev.unique_holders AS prev_holders,
    curr.unique_holders - COALESCE(prev.unique_holders, 0) AS holder_change,
    CASE WHEN prev.unique_holders > 0
        THEN ROUND((curr.unique_holders - prev.unique_holders) * 100.0 / prev.unique_holders, 2)
        ELSE NULL
    END AS holder_change_pct,
    curr.total_shares - COALESCE(prev.total_shares, 0) AS shares_change
FROM numbered curr
LEFT JOIN numbered prev
    ON curr.cusip = prev.cusip
    AND curr.period_num = prev.period_num + 1;

-- Top holders by portfolio value (identifies major institutional players)
CREATE VIEW IF NOT EXISTS v_manager_size AS
SELECT
    f.cik,
    m.name AS manager_name,
    f.year,
    f.quarter,
    f.total_value_thousands,
    f.total_positions
FROM filings f
JOIN managers m ON f.cik = m.cik
ORDER BY f.total_value_thousands DESC;
