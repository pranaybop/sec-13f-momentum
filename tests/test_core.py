"""Regression tests for quarter handling, schema, SCD2, and CLI queries."""

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class QuarterHelpersTest(unittest.TestCase):
    def test_parse_and_normalize(self):
        from quarters import parse_quarter_str, normalize_quarter_str, quarter_str

        self.assertEqual(parse_quarter_str("4Q25"), (2025, 4))
        self.assertEqual(parse_quarter_str("4Q2025"), (2025, 4))
        self.assertEqual(parse_quarter_str("2025Q4"), (2025, 4))
        self.assertEqual(normalize_quarter_str("4Q2025"), "4Q25")
        self.assertEqual(quarter_str(2025, 4), "4Q25")
        with self.assertRaises(ValueError):
            parse_quarter_str("5Q25")

    def test_report_and_filing_periods(self):
        from quarters import filing_period_for_report, report_period_for_filing

        self.assertEqual(filing_period_for_report(2025, 4), (2026, 1))
        self.assertEqual(filing_period_for_report(2025, 3), (2025, 4))
        self.assertEqual(report_period_for_filing(2025, 4), (2025, 3))

    def test_latest_complete_report_quarter(self):
        from quarters import latest_complete_report_quarter

        self.assertEqual(latest_complete_report_quarter(date(2026, 12, 21)), (2026, 3))
        self.assertEqual(latest_complete_report_quarter(date(2026, 2, 10)), (2025, 3))
        self.assertEqual(latest_complete_report_quarter(date(2026, 2, 14)), (2025, 4))


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.duckdb")
        import config
        import db.connection as connection
        import db.scd2 as scd2

        self._orig_db = config.DB_PATH
        config.DB_PATH = self.db_path
        connection.DB_PATH = self.db_path
        scd2.config.DB_PATH = self.db_path
        connection.init_db()

    def tearDown(self):
        import config
        import db.connection as connection
        import db.scd2 as scd2

        config.DB_PATH = self._orig_db
        connection.DB_PATH = self._orig_db
        scd2.config.DB_PATH = self._orig_db
        self.tmp.cleanup()

    def _insert_position(self, cik, cusip, ticker, quarter, shares, value, report_date):
        from db.connection import insert_filing, bulk_insert_holdings, upsert_manager

        upsert_manager(cik, f"Manager {cik}", report_date)
        insert_filing({
            "accession_number": f"{cik}-{quarter}",
            "cik": cik,
            "quarter": quarter,
            "report_date": report_date,
            "filing_date": report_date,
            "form_type": "13F-HR",
        })
        bulk_insert_holdings([{
            "cik": cik,
            "cusip": cusip,
            "ticker": ticker,
            "name_of_issuer": ticker,
            "shares": shares,
            "value_thousands": value,
            "quarter": quarter,
            "report_date": report_date,
        }], cik)

    def test_momentum_query_and_quarter_order(self):
        from db.connection import refresh_views
        from db.queries import get_momentum, get_history
        from db.scd2 import run_scd2_merge

        # Two managers hold NVDA in 4Q24; a third joins in 1Q25.
        self._insert_position("1", "67066G104", "NVDA", "4Q24", 100, 1000, "2024-12-31")
        self._insert_position("2", "67066G104", "NVDA", "4Q24", 50, 500, "2024-12-31")
        self._insert_position("1", "67066G104", "NVDA", "1Q25", 110, 1100, "2025-03-31")
        self._insert_position("2", "67066G104", "NVDA", "1Q25", 55, 550, "2025-03-31")
        self._insert_position("3", "67066G104", "NVDA", "1Q25", 10, 100, "2025-03-31")
        run_scd2_merge()
        refresh_views()

        momentum = get_momentum("1Q25", min_holders=1, limit=10)
        self.assertFalse(momentum.empty)
        self.assertEqual(int(momentum.iloc[0]["holder_change"]), 1)
        self.assertIn("total_shares", momentum.columns)

        history = get_history("NVDA", periods=8)
        self.assertEqual(list(history["quarter"]), ["1Q25", "4Q24"])

    def test_scd2_is_idempotent_with_duplicate_lots(self):
        from db.connection import get_conn, bulk_insert_holdings
        from db.scd2 import run_scd2_merge

        bulk_insert_holdings([
            {"cusip": "037833100", "shares": 10, "value_thousands": 100, "quarter": "4Q25",
             "report_date": "2025-12-31", "name_of_issuer": "APPLE"},
            {"cusip": "037833100", "shares": 15, "value_thousands": 150, "quarter": "4Q25",
             "report_date": "2025-12-31", "name_of_issuer": "APPLE"},
            {"cusip": "037833100", "shares": 99, "value_thousands": 1, "quarter": "4Q25",
             "report_date": "2025-12-31", "name_of_issuer": "APPLE", "put_call": "PUT"},
        ], "99")

        run_scd2_merge("4Q25")
        run_scd2_merge("4Q25")

        con = get_conn()
        raw = con.execute("SELECT shares, value FROM holdings_raw WHERE cik='99'").fetchall()
        current = con.execute(
            "SELECT shares, value FROM holdings_dim WHERE cik='99' AND is_current"
        ).fetchall()
        dim_count = con.execute("SELECT COUNT(*) FROM holdings_dim WHERE cik='99'").fetchone()[0]
        con.close()

        self.assertEqual(len(raw), 1)
        self.assertEqual(raw[0][0], 25)
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0][0], 25)
        self.assertEqual(dim_count, 1)

    def test_cusip_mapper_uses_current_schema(self):
        from parser.cusip_mapper import update_securities_from_holdings, get_ticker_for_cusip
        from db.scd2 import run_scd2_merge

        self._insert_position("7", "123456789", "", "3Q25", 10, 20, "2025-09-30")
        inserted = update_securities_from_holdings()
        self.assertGreaterEqual(inserted, 0)
        run_scd2_merge("3Q25")
        # Mapping table is queryable even when ticker is blank.
        get_ticker_for_cusip("123456789")

    def test_cross_reference_import(self):
        from analysis.cross_reference import vic_momentum_overlap
        df = vic_momentum_overlap(2025, 4)
        self.assertTrue(df.empty)


if __name__ == "__main__":
    unittest.main()
