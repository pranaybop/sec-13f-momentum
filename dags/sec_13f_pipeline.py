from airflow.decorators import dag, task
from datetime import datetime, timedelta

default_args = {
    "owner": "pranay",
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
}

@dag(
    dag_id="sec_13f_duckdb",
    schedule="0 6 * * 1",
    start_date=datetime(2025, 1, 1),
    catchup=True,
    default_args=default_args,
    tags=["sec", "13f", "finance"],
)
def sec_13f_pipeline():

    @task
    def detect_new_filings(**context):
        from downloader.edgar import get_new_filings
        logical_date = context["logical_date"]
        return get_new_filings(since=logical_date)

    @task
    def download_xml(filing_urls: list):
        from downloader.edgar import download_filings
        return download_filings(filing_urls)

    @task
    def parse_to_parquet(xml_paths: list):
        from parser.filing_parser import parse_all
        return parse_all(xml_paths)

    @task
    def load_raw_to_duckdb(parquet_paths: list):
        import duckdb
        from config import DB_PATH
        con = duckdb.connect(DB_PATH)
        for path in parquet_paths:
            con.execute(f"""
                INSERT INTO holdings_raw
                SELECT * FROM read_parquet('{path}')
                WHERE cusip NOT IN (
                    SELECT DISTINCT cusip FROM holdings_raw
                    WHERE quarter = (
                        SELECT DISTINCT quarter FROM read_parquet('{path}') LIMIT 1
                    )
                )
            """)
        con.close()
        return parquet_paths

    @task
    def run_scd2(parquet_paths: list):
        from db.scd2 import run_scd2_merge
        run_scd2_merge()

    @task
    def refresh_views():
        import duckdb
        from config import DB_PATH
        con = duckdb.connect(DB_PATH)
        con.execute(open("db/views.sql").read())
        con.close()

    urls     = detect_new_filings()
    xml      = download_xml(urls)
    parquets = parse_to_parquet(xml)
    loaded   = load_raw_to_duckdb(parquets)
    run_scd2(loaded) >> refresh_views()

sec_13f_pipeline()
