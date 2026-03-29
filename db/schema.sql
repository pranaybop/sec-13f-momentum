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

-- Indexes
CREATE INDEX IF NOT EXISTS idx_holdings_dim_cusip    ON holdings_dim (cusip, is_current);
CREATE INDEX IF NOT EXISTS idx_holdings_dim_quarter  ON holdings_dim (quarter);
CREATE INDEX IF NOT EXISTS idx_holdings_dim_cik      ON holdings_dim (cik, quarter);
CREATE INDEX IF NOT EXISTS idx_holdings_raw_quarter  ON holdings_raw (quarter, cusip);
CREATE INDEX IF NOT EXISTS idx_securities_cusip      ON securities_dim (cusip, is_current);
