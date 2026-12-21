# SEC 13F Momentum Tracker

A Python tool that downloads and analyzes SEC Form 13F filings to identify stocks with growing institutional investor interest.

**Core thesis:** Stocks with an increasing number of unique institutional holders have positive momentum and may be worth investigating.

## How It Works

1. Downloads quarterly 13F filings from the SEC EDGAR database
2. Parses holdings data (CUSIP, shares, values) into a local DuckDB database
3. Builds a CUSIP-to-ticker mapping table
4. Calculates quarter-over-quarter changes in institutional holder counts
5. Screens stocks using concentration metrics (Herfindahl index) to filter out IPOs and other noise
6. Optionally cross-references momentum with Value Investors Club recommendations

## Installation

**Requirements:** Python 3.12+

```bash
# Clone the repo
git clone https://github.com/pranaybop/sec-13f-momentum.git
cd sec-13f-momentum

# Create and activate a virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

## Configuration

Edit `config.py` to set your SEC identity (required for EDGAR API compliance):

```python
SEC_IDENTITY = "Your Name youremail@example.com"
```

Or set it as an environment variable:

```bash
export SEC_IDENTITY="Your Name youremail@example.com"
```

## Usage

**Initialize the database:**
```bash
python3 main.py init
```

**Download filings:**
```bash
python3 main.py download --quarter 4Q25    # report quarter (holdings as of quarter-end)
python3 main.py download --recent 4        # last 4 complete report quarters
python3 main.py download --all             # all history (2014–present)
```

`--quarter 4Q25` means the Q4 2025 report period (December 31, 2025 holdings). Those 13F forms are filed in the following EDGAR quarter.

**Analyze momentum:**
```bash
# Stocks with the most new institutional holders
python3 main.py momentum 4Q25 --min-holders 5 --limit 30

# Momentum ranked by % change
python3 main.py momentum-pct 4Q25

# Holder count timeseries for a specific stock
python3 main.py history NVDA --periods 8
python3 main.py history 037833100 --periods 8   # CUSIP also works if ticker mapping is empty

# Quality-screened momentum candidates
python3 main.py screen 4Q25 --min-holders 10 --min-change 3 --max-hhi 0.15

# Stocks with the most new buyers this quarter
python3 main.py new-positions 4Q25

# Stocks with most shares accumulated
python3 main.py top-accumulated 4Q25
```

**Inspect the database:**
```bash
python3 main.py stats                           # row counts and coverage
python3 main.py manager 0001067983              # a single manager's holdings
python3 main.py query "SELECT COUNT(*) FROM holdings"  # raw SQL
python3 main.py update-securities               # refresh CUSIP→ticker mappings
```

## Key Metrics

| Metric | Description |
|--------|-------------|
| **Holder Count** | Unique institutional managers holding the stock in a quarter |
| **Holder Change** | QoQ increase in holder count (the momentum signal) |
| **Holder Change %** | Percentage growth in holders |
| **Concentration (HHI)** | Herfindahl index — screens out IPOs and concentrated holdings |
| **Shares Change** | Total shares accumulated by all holders |

## Automated Quarterly Updates

A cron-ready scheduler is included. It determines the latest complete quarter (accounting for the 45-day filing deadline), checks for missing quarters, downloads any gaps, and updates the CUSIP mapping.

```bash
# Run quarterly on the 15th of Feb, May, Aug, Nov
0 0 15 2,5,8,11 * cd ~/path/to/sec-13f-momentum && python3 scheduler/quarterly_update.py
```

**Dashboard:**
```bash
pip install -r requirements.txt
streamlit run dashboard.py
```

Airflow is optional. Install `requirements-airflow.txt` only if you run `dags/sec_13f_pipeline.py`.

## Project Structure

```
├── main.py                  # CLI entry point (12 commands)
├── dashboard.py             # Streamlit dashboard
├── config.py                # SEC identity, paths, constants
├── quarters.py              # Report/filing quarter helpers
├── requirements.txt
├── db/
│   ├── schema.sql           # DuckDB tables and compatibility views
│   ├── views.sql            # Holder-count and momentum views
│   ├── connection.py        # DuckDB connection and bulk operations
│   ├── scd2.py              # Slowly changing dimension merges
│   └── queries.py           # Parameterized analytical queries
├── downloader/
│   ├── edgar_bulk.py        # Fast 13F downloader from EDGAR indexes
│   ├── edgar.py             # 13F downloader via edgartools
│   └── vic.py               # Value Investors Club scraper
├── parser/
│   ├── filing_parser.py     # Fallback XML parser
│   └── cusip_mapper.py      # CUSIP→ticker mapping utilities
├── analysis/
│   ├── momentum.py          # Reports, screening, timeseries
│   └── cross_reference.py   # VIC × 13F overlap analysis
├── dags/
│   └── sec_13f_pipeline.py  # Optional Airflow DAG
└── scheduler/
    └── quarterly_update.py  # Quarterly refresh script
```

## Data Notes

- Data is stored locally in `data/sec_13f.duckdb` (DuckDB, excluded from git)
- Quarter labels refer to the 13F report period, not the EDGAR filing quarter
- SEC rate limit is respected (9 req/sec, below the 10 req/sec cap)
- Amended filings (13F-HR/A) are currently excluded
- CUSIP-to-ticker mapping is built incrementally; proprietary CUSIP data is not required
- Bulk downloads store issuer name and CUSIP; ticker is filled when a mapping is available. Use a CUSIP or issuer name with `history` if tickers are blank

## License

MIT
