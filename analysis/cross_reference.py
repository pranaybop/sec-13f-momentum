"""Cross-reference VIC recommendations with 13F momentum data."""

import pandas as pd

from db.queries import get_vic_overlap, get_momentum
from db.connection import execute_query


def vic_momentum_overlap(year: int, quarter: int) -> pd.DataFrame:
    """Find stocks that VIC recommends AND show 13F momentum.

    This is the intersection of human conviction (VIC authors) and
    institutional conviction (13F holder increases).
    """
    rows = get_vic_overlap(year, quarter)
    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df = df.rename(columns={
        "ticker": "Ticker",
        "name_of_issuer": "Issuer",
        "unique_holders": "13F Holders",
        "holder_change": "Holder Change",
        "holder_change_pct": "Change %",
        "vic_author": "VIC Author",
        "vic_type": "Long/Short",
        "vic_date": "VIC Date",
        "vic_title": "VIC Title",
    })
    return df


def vic_author_accuracy() -> pd.DataFrame:
    """Rank VIC authors by how often their picks show subsequent 13F momentum.

    Looks at whether stocks recommended on VIC saw holder increases
    in the following quarter(s).
    """
    sql = """
        WITH vic_with_quarter AS (
            SELECT
                v.ticker,
                v.author,
                v.idea_type,
                v.publish_date,
                YEAR(v.publish_date) AS pub_year,
                CAST((MONTH(v.publish_date) - 1) / 3 + 1 AS INTEGER) AS pub_quarter
            FROM vic_ideas v
            WHERE v.publish_date IS NOT NULL
        ),
        next_q AS (
            SELECT
                v.*,
                CASE WHEN v.pub_quarter = 4 THEN v.pub_year + 1 ELSE v.pub_year END AS next_year,
                CASE WHEN v.pub_quarter = 4 THEN 1 ELSE v.pub_quarter + 1 END AS next_quarter
            FROM vic_with_quarter v
        )
        SELECT
            nq.author,
            COUNT(*) AS total_ideas,
            SUM(CASE
                WHEN nq.idea_type = 'LONG' AND m.holder_change > 0 THEN 1
                WHEN nq.idea_type = 'SHORT' AND m.holder_change < 0 THEN 1
                ELSE 0
            END) AS correct_direction,
            ROUND(
                SUM(CASE
                    WHEN nq.idea_type = 'LONG' AND m.holder_change > 0 THEN 1
                    WHEN nq.idea_type = 'SHORT' AND m.holder_change < 0 THEN 1
                    ELSE 0
                END) * 100.0 / COUNT(*), 1
            ) AS accuracy_pct
        FROM next_q nq
        LEFT JOIN momentum_summary m
            ON nq.ticker = m.ticker
            AND nq.next_year = CAST(SUBSTR(m.quarter, 3, 2) AS INTEGER) + 2000
            AND nq.next_quarter = CAST(SUBSTR(m.quarter, 1, 1) AS INTEGER)
        WHERE m.ticker IS NOT NULL
        GROUP BY nq.author
        HAVING total_ideas >= 3
        ORDER BY accuracy_pct DESC
    """
    rows = execute_query(sql)
    return pd.DataFrame(rows) if rows else pd.DataFrame()
