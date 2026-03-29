-- Raw ingest layer (append-only, partitioned by quarter)
CREATE TABLE IF NOT EXISTS holdings_raw (
    cik          VARCHAR,
    cusip        VARCHAR,
    ticker       VARCHAR,
    company_name VARCHAR,
    shares       BIGINT,
    value        BIGINT,
    quarter      VARCHAR,
    report_date  DATE,
    loaded_at    TIMESTAMP DEFAULT current_timestamp
);

-- SCD2 dimension table (full history of every position change)
CREATE SEQUENCE IF NOT EXISTS holdings_seq;

CREATE TABLE IF NOT EXISTS holdings_dim (
    surrogate_key  BIGINT DEFAULT nextval('holdings_seq') PRIMARY KEY,
    cik            VARCHAR NOT NULL,
    cusip          VARCHAR NOT NULL,
    ticker         VARCHAR,
    quarter        VARCHAR NOT NULL,
    shares         BIGINT,
    value          BIGINT,
    row_hash       VARCHAR,
    effective_date DATE NOT NULL,
    expiry_date    DATE DEFAULT '9999-12-31',
    is_current     BOOLEAN DEFAULT TRUE
);

-- Securities dimension (CUSIP → ticker, SCD2)
CREATE TABLE IF NOT EXISTS securities_dim (
    cusip          VARCHAR NOT NULL,
    ticker         VARCHAR,
    company_name   VARCHAR,
    effective_date DATE NOT NULL,
    expiry_date    DATE DEFAULT '9999-12-31',
    is_current     BOOLEAN DEFAULT TRUE
);

-- Manager metadata
CREATE TABLE IF NOT EXISTS managers (
    cik            VARCHAR PRIMARY KEY,
    name           VARCHAR,
    first_seen     DATE,
    last_updated   TIMESTAMP DEFAULT current_timestamp
);

-- Filing index (deduplication tracking)
CREATE TABLE IF NOT EXISTS filings_index (
    accession_number VARCHAR PRIMARY KEY,
    cik              VARCHAR,
    quarter          VARCHAR,
    report_date      DATE,
    filed_date       DATE,
    form_type        VARCHAR,
    loaded_at        TIMESTAMP DEFAULT current_timestamp
);

-- VIC (Value Investors Club) ideas
CREATE SEQUENCE IF NOT EXISTS vic_ideas_seq;

CREATE TABLE IF NOT EXISTS vic_ideas (
    id           BIGINT  DEFAULT nextval('vic_ideas_seq') PRIMARY KEY,
    vic_id       INTEGER UNIQUE NOT NULL,   -- VIC's internal idea ID (dedup key)
    ticker       VARCHAR NOT NULL,
    company_name VARCHAR,
    author       VARCHAR,
    publish_date DATE,
    idea_type    VARCHAR,                   -- 'LONG' or 'SHORT'
    summary      VARCHAR,
    url          VARCHAR,
    rating       DOUBLE,
    loaded_at    TIMESTAMP DEFAULT current_timestamp
);

-- Compatibility view so edgar.py can check for already-downloaded filings
-- edgar.py queries: SELECT accession_number FROM filings WHERE year = ? AND quarter = ?
CREATE OR REPLACE VIEW filings AS
SELECT
    accession_number,
    cik,
    CAST(SUBSTR(quarter, 3, 2) AS INTEGER) + 2000 AS year,
    CAST(SUBSTR(quarter, 1, 1) AS INTEGER)         AS quarter,
    quarter                                         AS quarter_str,
    report_date,
    filed_date                                      AS filing_date,
    form_type,
    loaded_at
FROM filings_index;

-- Indexes
CREATE INDEX IF NOT EXISTS idx_vic_ideas_ticker ON vic_ideas (ticker);
CREATE INDEX IF NOT EXISTS idx_vic_ideas_date   ON vic_ideas (publish_date);
-- Note: is_current is intentionally excluded from indexes — DuckDB has a bug
-- where UPDATEing a column that is part of a composite index key corrupts the
-- index. Since SCD2 updates is_current, we index only the non-mutated columns.
CREATE INDEX IF NOT EXISTS idx_holdings_dim_cusip    ON holdings_dim (cusip);
CREATE INDEX IF NOT EXISTS idx_holdings_dim_is_current ON holdings_dim (is_current);
CREATE INDEX IF NOT EXISTS idx_holdings_dim_quarter  ON holdings_dim (quarter);
CREATE INDEX IF NOT EXISTS idx_holdings_dim_cik      ON holdings_dim (cik, quarter);
CREATE INDEX IF NOT EXISTS idx_holdings_raw_quarter  ON holdings_raw (quarter, cusip);
CREATE INDEX IF NOT EXISTS idx_securities_cusip      ON securities_dim (cusip);
