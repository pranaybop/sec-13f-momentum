"""Merge DuckDB files from multiple machines into one.

Usage
-----
After each machine finishes its quarter range, copy all .duckdb files to one
location and run:

    python merge_dbs.py machine2.duckdb machine3.duckdb machine4.duckdb

This merges them all into the primary sec_13f.duckdb (defined in config.py).
Run from the project directory: sec-13f-momentum/

Typical workflow
----------------
  Machine 1 (primary):  python main.py download --all --start 1Q14 --end 4Q17
  Machine 2:            python main.py download --all --start 1Q18 --end 4Q20
  Machine 3:            python main.py download --all --start 1Q21 --end 4Q22
  Machine 4:            python main.py download --all --start 1Q23 --end 4Q25

Then copy machine2/3/4's sec_13f.duckdb files here as machine2.duckdb etc.
and run: python merge_dbs.py machine2.duckdb machine3.duckdb machine4.duckdb
"""

import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).parent))
from config import DB_PATH


def merge(source_paths: list[str]):
    print(f"Primary DB: {DB_PATH}")
    primary = duckdb.connect(DB_PATH)

    for src_path in source_paths:
        if not Path(src_path).exists():
            print(f"  [SKIP] {src_path} not found")
            continue

        print(f"\nMerging {src_path}...")
        alias = "src_db"
        primary.execute(f"ATTACH '{src_path}' AS {alias} (READ_ONLY)")

        # filings_index — skip duplicates
        before = primary.execute("SELECT COUNT(*) FROM filings_index").fetchone()[0]
        primary.execute(f"""
            INSERT INTO filings_index
            SELECT * FROM {alias}.filings_index
            ON CONFLICT (accession_number) DO NOTHING
        """)
        after = primary.execute("SELECT COUNT(*) FROM filings_index").fetchone()[0]
        print(f"  filings_index: +{after - before:,} rows ({after:,} total)")

        # holdings_raw — append all (no unique key)
        before = primary.execute("SELECT COUNT(*) FROM holdings_raw").fetchone()[0]
        primary.execute(f"""
            INSERT INTO holdings_raw
            SELECT h.* FROM {alias}.holdings_raw h
            WHERE NOT EXISTS (
                SELECT 1 FROM holdings_raw r
                WHERE r.cik = h.cik AND r.cusip = h.cusip AND r.quarter = h.quarter
            )
        """)
        after = primary.execute("SELECT COUNT(*) FROM holdings_raw").fetchone()[0]
        print(f"  holdings_raw:  +{after - before:,} rows ({after:,} total)")

        # managers — upsert
        before = primary.execute("SELECT COUNT(*) FROM managers").fetchone()[0]
        primary.execute(f"""
            INSERT INTO managers
            SELECT * FROM {alias}.managers
            ON CONFLICT (cik) DO UPDATE SET
                name         = excluded.name,
                last_updated = now()
        """)
        after = primary.execute("SELECT COUNT(*) FROM managers").fetchone()[0]
        print(f"  managers:      +{after - before:,} rows ({after:,} total)")

        # securities_dim — insert new CUSIPs only
        before = primary.execute("SELECT COUNT(*) FROM securities_dim").fetchone()[0]
        primary.execute(f"""
            INSERT INTO securities_dim
            SELECT s.* FROM {alias}.securities_dim s
            WHERE NOT EXISTS (
                SELECT 1 FROM securities_dim p WHERE p.cusip = s.cusip
            )
        """)
        after = primary.execute("SELECT COUNT(*) FROM securities_dim").fetchone()[0]
        print(f"  securities_dim:+{after - before:,} rows ({after:,} total)")

        primary.execute(f"DETACH {alias}")

    primary.close()

    from db.scd2 import run_scd2_merge
    from db.connection import refresh_views
    print("\nRebuilding SCD2 tables and views from merged raw holdings...")
    run_scd2_merge()
    refresh_views()

    primary = duckdb.connect(DB_PATH)
    print("\nMerge complete. Final counts:")
    for tbl in ("filings_index", "holdings_raw", "managers", "securities_dim"):
        n = primary.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        print(f"  {tbl}: {n:,}")

    primary.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    merge(sys.argv[1:])
