CREATE OR REPLACE VIEW holder_counts AS
WITH per_holder AS (
    SELECT
        cusip,
        quarter,
        cik,
        ANY_VALUE(ticker) AS ticker,
        SUM(shares)       AS shares,
        SUM(value)        AS value
    FROM holdings_dim
    WHERE is_current = TRUE
    GROUP BY cusip, quarter, cik
),
agg AS (
    SELECT
        cusip,
        quarter,
        ANY_VALUE(ticker) AS ticker,
        COUNT(*)          AS holder_count,
        SUM(shares)       AS total_shares,
        SUM(value)        AS total_value
    FROM per_holder
    GROUP BY cusip, quarter
)
SELECT
    a.cusip,
    a.ticker,
    a.quarter,
    a.holder_count,
    a.total_shares,
    a.total_value,
    SUM(POWER(p.shares::DOUBLE / NULLIF(a.total_shares, 0), 2)) AS hhi
FROM per_holder p
JOIN agg a ON p.cusip = a.cusip AND p.quarter = a.quarter
GROUP BY a.cusip, a.ticker, a.quarter, a.holder_count, a.total_shares, a.total_value;

CREATE OR REPLACE VIEW momentum_summary AS
WITH lagged AS (
    SELECT *,
        LAG(holder_count) OVER (
            PARTITION BY cusip
            ORDER BY CAST(SUBSTR(quarter, 3, 2) AS INTEGER),
                     CAST(SUBSTR(quarter, 1, 1) AS INTEGER)
        ) AS prev_holders,
        LAG(total_shares) OVER (
            PARTITION BY cusip
            ORDER BY CAST(SUBSTR(quarter, 3, 2) AS INTEGER),
                     CAST(SUBSTR(quarter, 1, 1) AS INTEGER)
        ) AS prev_shares,
        LAG(total_value) OVER (
            PARTITION BY cusip
            ORDER BY CAST(SUBSTR(quarter, 3, 2) AS INTEGER),
                     CAST(SUBSTR(quarter, 1, 1) AS INTEGER)
        ) AS prev_value
    FROM holder_counts
)
SELECT
    cusip,
    ticker,
    quarter,
    holder_count,
    prev_holders,
    holder_count - prev_holders                                        AS holder_change,
    ROUND(
        (holder_count - prev_holders)::DOUBLE / NULLIF(prev_holders, 0) * 100,
        2
    )                                                                  AS holder_change_pct,
    total_shares,
    total_value,
    total_shares - COALESCE(prev_shares, 0)                            AS shares_accumulated,
    total_value  - COALESCE(prev_value,  0)                            AS value_change,
    ROUND(hhi, 4)                                                      AS hhi
FROM lagged
WHERE prev_holders IS NOT NULL;

CREATE OR REPLACE VIEW screened_momentum AS
SELECT *
FROM momentum_summary
WHERE holder_count     >= 10
  AND holder_change    >=  3
  AND hhi               <  0.15
ORDER BY holder_change DESC;

CREATE OR REPLACE VIEW new_positions AS
SELECT
    src.cusip,
    src.ticker,
    src.quarter,
    COUNT(DISTINCT src.cik) AS new_buyer_count
FROM holdings_dim src
WHERE src.is_current = TRUE
  AND NOT EXISTS (
      SELECT 1 FROM holdings_dim prev
      WHERE  prev.cik     = src.cik
        AND  prev.cusip   = src.cusip
        AND  prev.is_current = TRUE
        AND  (
            CAST(SUBSTR(prev.quarter, 3, 2) AS INTEGER)
                < CAST(SUBSTR(src.quarter, 3, 2) AS INTEGER)
            OR (
                CAST(SUBSTR(prev.quarter, 3, 2) AS INTEGER)
                    = CAST(SUBSTR(src.quarter, 3, 2) AS INTEGER)
                AND CAST(SUBSTR(prev.quarter, 1, 1) AS INTEGER)
                    < CAST(SUBSTR(src.quarter, 1, 1) AS INTEGER)
            )
        )
  )
GROUP BY src.cusip, src.ticker, src.quarter
ORDER BY new_buyer_count DESC;

CREATE OR REPLACE VIEW top_accumulated AS
SELECT
    cusip,
    ticker,
    quarter,
    shares_accumulated,
    value_change,
    holder_change
FROM momentum_summary
WHERE shares_accumulated > 0
ORDER BY shares_accumulated DESC;
