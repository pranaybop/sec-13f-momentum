from datetime import datetime, timedelta

from airflow.decorators import dag, task

default_args = {
    "owner": "pranay",
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
}


@dag(
    dag_id="sec_13f_duckdb",
    schedule="0 6 * * 1",
    start_date=datetime(2025, 1, 1),
    catchup=False,
    default_args=default_args,
    tags=["sec", "13f", "finance"],
)
def sec_13f_pipeline():

    @task
    def init_database():
        from db.connection import init_db
        init_db()

    @task
    def download_missing_quarters():
        from scheduler.quarterly_update import run_quarterly_update
        run_quarterly_update()

    @task
    def run_scd2():
        from db.scd2 import run_scd2_merge
        run_scd2_merge()

    @task
    def refresh_views():
        from db.connection import refresh_views as _refresh_views
        _refresh_views()

    init_database() >> download_missing_quarters() >> run_scd2() >> refresh_views()


sec_13f_pipeline()
