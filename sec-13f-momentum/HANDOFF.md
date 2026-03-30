# SEC 13F Momentum Tracker — Handoff Summary

## What exists
**Project**: `~/GitHub/sec-13f-momentum/`
**Stack**: Python 3.12 + SQLite (stdlib) + edgartools (free SEC API) + pandas

## Architecture
```
main.py                        # CLI entry point (12 commands)
config.py                      # SEC identity, paths, constants
db/schema.sql                  # 5 tables, 9 indexes, 3 views
db/connection.py               # SQLite WAL mode, bulk inserts, upserts
db/queries.py                  # 10 parameterized analytical queries
downloader/edgar.py            # Downloads 13F filings via edgartools library
downloader/vic.py              # VIC scraper (basic, needs testing)
parser/filing_parser.py        # Fallback XML parser (if edgartools fails)
parser/cusip_mapper.py         # CUSIP→ticker mapping builder
analysis/momentum.py           # Momentum reports, screening, timeseries
analysis/cross_reference.py    # VIC x 13F overlap
scheduler/quarterly_update.py  # Cron-ready quarterly refresh
```

## Database schema
- **managers** — institutional filers (CIK, name)
- **filings** — one row per 13F-HR filing (accession number, CIK, quarter, portfolio value)
- **holdings** — one row per position per filing (CUSIP, shares, value, put/call)
- **securities** — CUSIP→ticker mapping (built incrementally from edgartools data)
- **vic_ideas** — VIC recommendations (ticker, author, long/short, date)

## Key views (the core deliverable)
- **`v_holder_counts`** — `COUNT(DISTINCT cik)` per stock per quarter
- **`v_momentum`** — QoQ holder change (absolute + %) with shares change
- **`v_manager_size`** — managers ranked by portfolio value

## Current state
- DB initialized and pipeline tested with 10 filings (3,932 holdings, 1,361 securities mapped)
- Q4 2025 full download was kicked off (8,333 filings) — may still be running or may have timed out
- No venv (system python3-venv package needs sudo) — packages installed to `--user` site-packages
- Git repo initialized, not yet committed

## How to use
```bash
cd ~/GitHub/sec-13f-momentum
python3 main.py init                     # create DB (already done)
python3 main.py download --quarter 4Q25  # download one quarter
python3 main.py download --recent 4      # last 4 quarters
python3 main.py download --all           # full history 2014-present
python3 main.py momentum 4Q25            # stocks with most new holders
python3 main.py momentum-pct 4Q25        # by % change
python3 main.py screen 4Q25              # IPO-filtered momentum screen
python3 main.py history NVDA             # holder timeline
python3 main.py stats                    # row counts
python3 main.py query "SELECT ..."       # raw SQL
```

## Known issues / incomplete
1. **Q4 2025 download may need restarting** — check `python3 main.py stats` to see how far it got. It skips already-downloaded filings on retry.
2. **No venv** — `sudo apt install python3.12-venv` needed. Packages installed globally with `--user` for now.
3. **VIC scraper untested** — `downloader/vic.py` is written but VIC's HTML structure may differ from what's coded. Needs manual testing and likely CSS selector adjustments.
4. **No git commit yet**
5. **`get_new_positions` query in `db/queries.py`** — uses a complex CTE with many parameters; may need debugging once real multi-quarter data is loaded.
6. **Amended filings (13F-HR/A)** — currently excluded (`amendments=False`). Some filers only submit amendments; these will be missing.

## Next steps (priority order)
1. **Check/restart Q4 2025 download**, then download Q3 2025 so momentum view has two quarters to compare
2. **Test momentum commands** with real data: `python3 main.py momentum 4Q25`
3. **Download more history** — at least 2 years (8 quarters) for meaningful timeseries
4. **Set up quarterly cron**: `0 0 15 2,5,8,11 * cd ~/GitHub/sec-13f-momentum && python3 scheduler/quarterly_update.py`
5. **Test and fix VIC scraper** for cross-referencing
6. **Future**: Streamlit dashboard, migrate to PostgreSQL/Snowflake, add Airflow orchestration

## Dependencies installed (user site-packages)
`edgartools 5.27.0`, `pandas 3.0.1`, `requests`, `beautifulsoup4`, `lxml`, `httpx`, `pyarrow`, `pydantic`
