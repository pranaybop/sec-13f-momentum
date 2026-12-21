"""SEC 13F Momentum Tracker — Streamlit Dashboard."""

import sys
from pathlib import Path

import duckdb
import pandas as pd
import plotly.express as px
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent))
from config import DB_PATH

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="SEC 13F Tracker",
    page_icon="📈",
    layout="wide",
)

# ---------------------------------------------------------------------------
# DB helper (read-only, cached connection)
# ---------------------------------------------------------------------------

@st.cache_resource
def get_db():
    return duckdb.connect(DB_PATH, read_only=True)


def q(sql, params=None):
    con = get_db()
    if params:
        return con.execute(sql, params).df()
    return con.execute(sql).df()


def format_usd(amount) -> str:
    """Format a dollar amount stored in holdings_raw.value."""
    amount = float(amount or 0)
    if abs(amount) >= 1e9:
        return f"${amount/1e9:,.2f}B"
    if abs(amount) >= 1e6:
        return f"${amount/1e6:,.2f}M"
    return f"${amount:,.0f}"


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------

st.sidebar.title("📈 SEC 13F Tracker")

if not Path(DB_PATH).exists():
    st.error("No database yet. Run: `python main.py init` then download a quarter.")
    st.stop()

quarters = q("""
    SELECT DISTINCT quarter
    FROM holdings_raw
    ORDER BY CAST(SUBSTR(quarter, 3, 2) AS INTEGER) DESC,
             CAST(SUBSTR(quarter, 1, 1) AS INTEGER) DESC
""")["quarter"].tolist()
if not quarters:
    st.error("No data yet. Run: `python main.py download --quarter 3Q24 --limit 200`")
    st.stop()

selected_quarter = st.sidebar.selectbox("Quarter", quarters)
page = st.sidebar.radio(
    "View",
    ["Overview", "Top Holdings", "Top Managers", "Stock Lookup", "Manager Lookup"],
)

st.sidebar.markdown("---")
st.sidebar.caption(f"DB: `{Path(DB_PATH).name}`")
db_size = Path(DB_PATH).stat().st_size / 1024 / 1024
filings_n = q("SELECT COUNT(DISTINCT cik) FROM holdings_raw WHERE quarter = ?", [selected_quarter]).iloc[0, 0]
holdings_n = q("SELECT COUNT(*) FROM holdings_raw WHERE quarter = ?", [selected_quarter]).iloc[0, 0]
st.sidebar.metric("Managers", f"{filings_n:,}")
st.sidebar.metric("Holdings", f"{holdings_n:,}")
st.sidebar.metric("DB Size", f"{db_size:.1f} MB")

# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

if page == "Overview":
    st.title(f"Portfolio Snapshot — {selected_quarter}")

    col1, col2, col3, col4 = st.columns(4)

    total_value = q("SELECT SUM(value) FROM holdings_raw WHERE quarter = ?", [selected_quarter]).iloc[0, 0] or 0
    unique_cusips = q("SELECT COUNT(DISTINCT cusip) FROM holdings_raw WHERE quarter = ?", [selected_quarter]).iloc[0, 0]
    col1.metric("Managers", f"{filings_n:,}")
    col2.metric("Unique Securities", f"{unique_cusips:,}")
    col3.metric("Total Holdings", f"{holdings_n:,}")
    col4.metric("Total Value", format_usd(total_value))

    st.markdown("---")

    # Top 20 securities by total value
    st.subheader("Top 20 Securities by Institutional Value")
    top_sec = q("""
        SELECT company_name, cusip,
               COUNT(DISTINCT cik) AS holders,
               SUM(shares) AS total_shares,
               SUM(value) AS total_value
        FROM holdings_raw
        WHERE quarter = ?
        GROUP BY company_name, cusip
        ORDER BY total_value DESC
        LIMIT 20
    """, [selected_quarter])
    top_sec["total_value_M"] = (top_sec["total_value"] / 1e6).round(2)
    top_sec = top_sec.rename(columns={
        "company_name": "Company", "cusip": "CUSIP",
        "holders": "Holders", "total_shares": "Shares",
        "total_value_M": "Value ($M)"
    })

    col_left, col_right = st.columns([2, 3])
    with col_left:
        st.dataframe(top_sec[["Company", "Holders", "Value ($M)"]].reset_index(drop=True), width="stretch")
    with col_right:
        fig = px.bar(
            top_sec.head(15), x="Value ($M)", y="Company",
            orientation="h", color="Holders",
            color_continuous_scale="Blues",
            title="Top 15 by Total Institutional Value",
        )
        fig.update_layout(yaxis={"categoryorder": "total ascending"}, height=450)
        st.plotly_chart(fig, width="stretch")

    # Sector concentration (top holders by portfolio value)
    st.markdown("---")
    st.subheader("Largest Managers by Portfolio Value")
    top_mgr = q("""
        SELECT m.name, h.cik,
               COUNT(DISTINCT h.cusip) AS positions,
               SUM(h.value) AS portfolio_value
        FROM holdings_raw h
        LEFT JOIN managers m ON h.cik = m.cik
        WHERE h.quarter = ?
        GROUP BY h.cik, m.name
        ORDER BY portfolio_value DESC
        LIMIT 15
    """, [selected_quarter])
    top_mgr["name"] = top_mgr["name"].fillna(top_mgr["cik"])
    top_mgr["portfolio_value_M"] = (top_mgr["portfolio_value"] / 1e6).round(2)
    fig2 = px.bar(
        top_mgr, x="portfolio_value_M", y="name",
        orientation="h", color="positions",
        color_continuous_scale="Greens",
        labels={"portfolio_value_M": "Portfolio Value ($M)", "name": "Manager", "positions": "Positions"},
        title="Top 15 Managers by Reported Portfolio Size",
    )
    fig2.update_layout(yaxis={"categoryorder": "total ascending"}, height=450)
    st.plotly_chart(fig2, width="stretch")

# ---------------------------------------------------------------------------
# Top Holdings
# ---------------------------------------------------------------------------

elif page == "Top Holdings":
    st.title(f"Top Holdings — {selected_quarter}")

    min_holders = st.slider("Minimum holder count", 1, 20, 3)
    limit = st.slider("Results to show", 10, 100, 30)

    df = q("""
        SELECT company_name AS company, cusip,
               COUNT(DISTINCT cik) AS holders,
               SUM(shares) AS total_shares,
               ROUND(SUM(value) / 1e6, 2) AS value_M
        FROM holdings_raw
        WHERE quarter = ?
        GROUP BY company_name, cusip
        HAVING COUNT(DISTINCT cik) >= ?
        ORDER BY holders DESC, value_M DESC
        LIMIT ?
    """, [selected_quarter, min_holders, limit])

    col1, col2 = st.columns([3, 2])
    with col1:
        st.dataframe(df.reset_index(drop=True), width="stretch")
    with col2:
        fig = px.scatter(
            df, x="holders", y="value_M",
            hover_name="company", size="total_shares",
            size_max=40, color="holders",
            color_continuous_scale="Viridis",
            labels={"holders": "# Holders", "value_M": "Value ($M)"},
            title="Holders vs Value",
        )
        st.plotly_chart(fig, width="stretch")

# ---------------------------------------------------------------------------
# Top Managers
# ---------------------------------------------------------------------------

elif page == "Top Managers":
    st.title(f"Top Managers — {selected_quarter}")

    df = q("""
        SELECT m.name, h.cik,
               COUNT(DISTINCT h.cusip) AS positions,
               ROUND(SUM(h.value) / 1e6, 2) AS portfolio_M
        FROM holdings_raw h
        LEFT JOIN managers m ON h.cik = m.cik
        WHERE h.quarter = ?
        GROUP BY h.cik, m.name
        ORDER BY portfolio_M DESC
        LIMIT 50
    """, [selected_quarter])
    df["name"] = df["name"].fillna(df["cik"])

    st.dataframe(df.reset_index(drop=True), width="stretch")

    fig = px.treemap(
        df.head(30), path=["name"], values="portfolio_M",
        color="positions", color_continuous_scale="RdBu",
        title="Manager Portfolio Size (top 30)",
    )
    fig.update_layout(height=500)
    st.plotly_chart(fig, width="stretch")

# ---------------------------------------------------------------------------
# Stock Lookup
# ---------------------------------------------------------------------------

elif page == "Stock Lookup":
    st.title("Stock Lookup")

    search = st.text_input("Search by company name or CUSIP", placeholder="e.g. NVIDIA or 67066G104")

    if search:
        df = q("""
            SELECT company_name, cusip, quarter,
                   COUNT(DISTINCT cik) AS holders,
                   SUM(shares) AS total_shares,
                   ROUND(SUM(value) / 1e6, 3) AS value_M
            FROM holdings_raw
            WHERE UPPER(company_name) LIKE UPPER(?) OR cusip = ?
            GROUP BY company_name, cusip, quarter
            ORDER BY CAST(SUBSTR(quarter, 3, 2) AS INTEGER) DESC,
                     CAST(SUBSTR(quarter, 1, 1) AS INTEGER) DESC,
                     holders DESC
        """, [f"%{search}%", search])

        if df.empty:
            st.warning("No results found.")
        else:
            st.dataframe(df.reset_index(drop=True), width="stretch")

            # Who holds it?
            cusip = df.iloc[0]["cusip"]
            st.subheader(f"Holders of {df.iloc[0]['company_name']} ({cusip})")
            holders = q("""
                SELECT m.name AS manager, h.cik, h.shares, h.value
                FROM holdings_raw h
                LEFT JOIN managers m ON h.cik = m.cik
                WHERE h.cusip = ? AND h.quarter = ?
                ORDER BY h.value DESC
                LIMIT 30
            """, [cusip, selected_quarter])
            st.dataframe(holders.reset_index(drop=True), width="stretch")

# ---------------------------------------------------------------------------
# Manager Lookup
# ---------------------------------------------------------------------------

elif page == "Manager Lookup":
    st.title("Manager Lookup")

    search = st.text_input("Search manager name or CIK", placeholder="e.g. Vanguard or 102909")

    if search:
        managers_df = q("""
            SELECT DISTINCT m.name, h.cik,
                   COUNT(DISTINCT h.cusip) AS positions,
                   ROUND(SUM(h.value)/1e6, 2) AS portfolio_M
            FROM holdings_raw h
            LEFT JOIN managers m ON h.cik = m.cik
            WHERE UPPER(m.name) LIKE UPPER(?) OR h.cik = ?
            GROUP BY m.name, h.cik
            ORDER BY portfolio_M DESC
            LIMIT 10
        """, [f"%{search}%", search])

        if managers_df.empty:
            st.warning("No managers found.")
        else:
            selected_cik = st.selectbox(
                "Select manager",
                managers_df["cik"].tolist(),
                format_func=lambda c: f"{managers_df[managers_df['cik']==c]['name'].iloc[0]} ({c})",
            )

            holdings = q("""
                SELECT company_name, cusip, shares, value,
                       ROUND(value * 100.0 / SUM(value) OVER (), 2) AS pct_portfolio
                FROM holdings_raw
                WHERE cik = ? AND quarter = ?
                ORDER BY value DESC
            """, [selected_cik, selected_quarter])

            col1, col2 = st.columns([2, 3])
            with col1:
                st.dataframe(holdings.reset_index(drop=True), width="stretch")
            with col2:
                fig = px.pie(
                    holdings.head(20), values="value", names="company_name",
                    title=f"Top 20 Positions — {managers_df[managers_df['cik']==selected_cik]['name'].iloc[0]}",
                )
                fig.update_traces(textposition="inside", textinfo="percent+label")
                st.plotly_chart(fig, width="stretch")
