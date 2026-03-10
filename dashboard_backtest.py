"""
Backtest dashboard for Polymarket weather trading.

Visualizes model accuracy, calibration, simulated edge,
and market volume intelligence across historical data.

Usage:
    streamlit run dashboard_backtest.py
"""

import json
import os
import re
import sys

import numpy as np
import pandas as pd
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402

st.set_page_config(
    page_title="Backtest — Polymarket Weather",
    page_icon="📊",
    layout="wide",
)

US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]


@st.cache_data(ttl=60)
def load_backtest_results():
    """Load pre-computed backtest results from DB."""
    from scripts.backtester import load_results, get_last_run_ts
    return load_results(), get_last_run_ts()


@st.cache_data(ttl=3600)
def load_market_volume_data():
    """Load historical Polymarket volume data from market_history table."""
    import sqlite3

    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        # Check if table exists
        check = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='market_history'",
        ).fetchone()
        if not check:
            return None

        rows = conn.execute("""
            SELECT event_slug, city, market_date, question,
                   bucket, bucket_mid, volume, yes_resolved,
                   event_closed, market_closed
            FROM market_history
            WHERE event_closed = 1 AND bucket IS NOT NULL
            ORDER BY city, market_date
        """).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

    # Group by event_slug
    from collections import defaultdict
    event_groups = defaultdict(list)
    for r in rows:
        event_groups[dict(r)["event_slug"]].append(dict(r))

    events = []
    for slug, markets in event_groups.items():
        city = markets[0]["city"]
        date = markets[0]["market_date"]
        if not city or not date:
            continue

        total_vol = sum(m["volume"] or 0 for m in markets)
        if total_vol == 0:
            continue

        # Volume favorite (highest volume bucket)
        vol_fav = max(markets, key=lambda m: m["volume"] or 0)

        # Volume-weighted temperature consensus
        vol_wtd_temp = sum(
            (m["bucket_mid"] or 0) * (m["volume"] or 0) for m in markets
        ) / total_vol

        # Actual winner (yes_resolved == 1.0)
        winners = [m for m in markets if m["yes_resolved"] == 1.0]
        if not winners:
            continue
        actual = winners[0]

        vol_share_top = (vol_fav["volume"] or 0) / total_vol
        vol_share_actual = (actual["volume"] or 0) / total_vol

        events.append({
            "city": city,
            "date": date,
            "vol_favorite": vol_fav["bucket"],
            "vol_fav_mid": vol_fav["bucket_mid"],
            "vol_fav_volume": vol_fav["volume"],
            "vol_share_top": vol_share_top,
            "actual_bucket": actual["bucket"],
            "actual_mid": actual["bucket_mid"],
            "actual_volume": actual["volume"],
            "vol_share_actual": vol_share_actual,
            "vol_wtd_temp": vol_wtd_temp,
            "total_volume": total_vol,
            "n_buckets": len(markets),
            "vol_fav_correct": vol_fav["bucket"] == actual["bucket"],
            "vol_wtd_bias": vol_wtd_temp - (actual["bucket_mid"] or 0),
        })

    return pd.DataFrame(events) if events else None


def rerun_backtest():
    """Re-run backtest, save to DB, clear cache."""
    from scripts.backtester import run_all_cities, save_results
    results = run_all_cities(US_CITIES)
    save_results(results)
    st.cache_data.clear()


# ── Sidebar controls ────────────────────────────────────────────────

with st.sidebar:
    st.header("Backtest Settings")
    selected_cities = st.multiselect(
        "Cities", US_CITIES, default=US_CITIES,
    )
    selected_leads = st.multiselect(
        "Lead Times",
        [0, 24, 48, 72],
        default=[0, 24, 48, 72],
        format_func=lambda x: f"D-{x // 24}",
    )
    st.divider()
    if st.button("🔄 Re-run Backtest", help="Re-fits models and re-runs all predictions (~2 min)"):
        with st.spinner("Running backtest across all cities..."):
            rerun_backtest()
        st.rerun()
    st.caption("Or run from CLI: `python -m scripts.backtester`")

if not selected_cities:
    st.warning("Select at least one city.")
    st.stop()

# Load from DB
results, last_run = load_backtest_results()
if not results:
    st.warning("No backtest results in DB. Click 'Re-run Backtest' or run: `python -m scripts.backtester`")
    st.stop()

# Filter by selected cities and leads
results = [
    r for r in results
    if r["city"] in selected_cities and r["lead_hours"] in selected_leads
]
if not results:
    st.warning("No results for selected filters.")
    st.stop()

df = pd.DataFrame(results)

# ── Header ───────────────────────────────────────────────────────────

st.title("📊 Model Backtest")
run_info = f"Last run: {last_run[:16]}" if last_run else "Never run"
st.caption(
    f"{len(results)} predictions | "
    f"{df['date'].nunique()} dates | "
    f"{len(selected_cities)} cities | "
    f"Leads: {', '.join(f'D-{l//24}' for l in sorted(selected_leads))} | "
    f"{run_info}"
)

# ── Section 1: Summary metrics ──────────────────────────────────────

st.header("Performance Summary")

cols = st.columns(len(selected_cities))
for col, city in zip(cols, selected_cities):
    city_df = df[df["city"] == city]
    if city_df.empty:
        continue
    with col:
        mae = city_df["abs_error"].mean()
        hit_rate = city_df["hit"].mean()
        avg_lift = city_df["prob_lift"].mean()
        n = len(city_df)

        st.subheader(city)
        st.metric("MAE", f"{mae:.2f}°F")
        st.metric("Top-Bucket Hit Rate", f"{hit_rate:.0%}")
        st.metric("Avg Prob Lift vs Clim", f"{avg_lift:+.1%}")
        st.caption(f"N={n}")

# ── Section 2: Market Volume Intelligence ─────────────────────────────

st.header("Market Intelligence (Polymarket Volume)")

mkt_df = load_market_volume_data()
if mkt_df is not None and not mkt_df.empty:
    mkt_cities = sorted(mkt_df["city"].unique())
    n_events = len(mkt_df)
    n_cities = len(mkt_cities)
    total_vol = mkt_df["total_volume"].sum()

    st.caption(
        f"{n_events} resolved events across {n_cities} cities | "
        f"${total_vol:,.0f} total volume | "
        "Volume favorite = bucket with most money wagered."
    )

    # Top-level metrics (all cities)
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric(
            "Market Fav Hit Rate (all)",
            f"{mkt_df['vol_fav_correct'].mean():.0%}",
            help="How often the highest-volume bucket was correct",
        )
    with c2:
        st.metric(
            "Volume-Wtd Bias (all)",
            f"{mkt_df['vol_wtd_bias'].mean():+.1f}°F",
            help="Neg = market consensus runs cold vs actual",
        )
    with c3:
        # Our model hit rate for cities we have backtest data on
        bt_cities = set(selected_cities) & set(mkt_cities)
        if bt_cities:
            model_hit = df[df["city"].isin(bt_cities)]["hit"].mean()
            st.metric("Our Model Hit Rate", f"{model_hit:.0%}")
        else:
            st.metric("Our Model Hit Rate", "N/A")
    with c4:
        st.metric("Avg Volume / Event", f"${mkt_df['total_volume'].mean():,.0f}")

    # Model vs Market comparison table — all cities
    c1, c2 = st.columns(2)

    with c1:
        st.subheader("Model vs Market: Who Picks Better?")

        compare_rows = []
        for city_label in mkt_cities:
            city_mkt = mkt_df[mkt_df["city"] == city_label]
            if city_mkt.empty:
                continue
            n = len(city_mkt)
            vol_hit = int(city_mkt["vol_fav_correct"].sum())
            vol_bias = city_mkt["vol_wtd_bias"].mean()
            vol_mae = city_mkt["vol_wtd_bias"].abs().mean()

            row = {
                "City": city_label,
                "Events": n,
                "Vol Fav Hit": f"{vol_hit}/{n} ({vol_hit/n:.0%})",
                "Vol MAE": f"{vol_mae:.1f}°F",
                "Vol Bias": f"{vol_bias:+.1f}°F",
                "Model Hit": "",
                "Model MAE": "",
                "Model Bias": "",
            }

            # Add model stats if available
            if city_label in selected_cities:
                city_bt = df[df["city"] == city_label]
                if not city_bt.empty:
                    row["Model Hit"] = f"{city_bt['hit'].mean():.0%}"
                    row["Model MAE"] = f"{city_bt['abs_error'].mean():.1f}°F"
                    row["Model Bias"] = f"{city_bt['error'].mean():+.1f}°F"

            compare_rows.append(row)

        if compare_rows:
            st.dataframe(
                pd.DataFrame(compare_rows),
                use_container_width=True, hide_index=True,
            )
            st.caption(
                "Vol Fav Hit = market's most-bet bucket was correct. "
                "Model Hit = our Bayesian model's top-bucket accuracy."
            )

    with c2:
        st.subheader("Volume Favorite Hit Rate by City")
        city_hit_data = (
            mkt_df.groupby("city")["vol_fav_correct"]
            .agg(["mean", "count"])
            .reset_index()
        )
        city_hit_data.columns = ["City", "Hit Rate", "Events"]
        city_hit_data = city_hit_data.sort_values("Hit Rate", ascending=True)
        st.bar_chart(city_hit_data, x="City", y="Hit Rate")
        st.caption(
            "Higher = market is better at picking the right bucket. "
            "Most cities are well below our model's ~35% hit rate."
        )

    # Volume share chart for a selected city
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Where the Money Goes vs Reality")
        chart_city = st.selectbox(
            "City", mkt_cities,
            index=mkt_cities.index("NYC") if "NYC" in mkt_cities else 0,
            key="vol_chart_city",
        )
        city_mkt = mkt_df[mkt_df["city"] == chart_city].sort_values("date")
        if not city_mkt.empty:
            share_data = city_mkt[["date", "vol_share_top", "vol_share_actual"]].copy()
            share_data = share_data.set_index("date")
            share_data.columns = ["Top Bucket Share", "Actual Bucket Share"]
            st.line_chart(share_data)
            st.caption(
                "Top Bucket Share = fraction of volume on the most-bet bucket. "
                "Actual Bucket Share = fraction on the winning bucket."
            )

    with c2:
        st.subheader("Volume-Weighted Bias Over Time")
        if not city_mkt.empty:
            bias_data = city_mkt[["date", "vol_wtd_bias"]].copy()
            bias_data = bias_data.set_index("date")
            bias_data.columns = ["Bias (°F)"]
            st.line_chart(bias_data)
            st.caption("Positive = market consensus was too warm. Negative = too cold.")

    # Detailed event table
    with st.expander(f"Event-by-Event Volume Analysis ({n_events} events)"):
        display_mkt = mkt_df[[
            "date", "city", "vol_favorite", "actual_bucket",
            "vol_fav_correct", "vol_wtd_bias", "total_volume",
        ]].copy()
        display_mkt["total_volume"] = display_mkt["total_volume"].map(
            lambda x: f"${x:,.0f}",
        )
        display_mkt["vol_wtd_bias"] = display_mkt["vol_wtd_bias"].map(
            lambda x: f"{x:+.1f}°F",
        )
        display_mkt = display_mkt.rename(columns={
            "vol_favorite": "Vol Favorite",
            "actual_bucket": "Actual",
            "vol_fav_correct": "Hit?",
            "vol_wtd_bias": "Vol Bias",
            "total_volume": "Volume",
        })
        st.dataframe(
            display_mkt.sort_values("date", ascending=False),
            use_container_width=True, hide_index=True,
        )
else:
    st.info(
        "No market volume data. Run: `python -m scripts.backfill_market_history`",
    )

# ── Section 3: Accuracy by lead ─────────────────────────────────────

st.header("Accuracy by Lead Time")

lead_stats = []
for city in selected_cities:
    for lh in sorted(selected_leads):
        subset = df[(df["city"] == city) & (df["lead_hours"] == lh)]
        if subset.empty:
            continue
        lead_stats.append({
            "City": city,
            "Lead": f"D-{lh // 24}",
            "MAE (°F)": round(subset["abs_error"].mean(), 2),
            "Hit Rate": f"{subset['hit'].mean():.0%}",
            "Bias (°F)": round(subset["error"].mean(), 2),
            "Prob Lift": f"{subset['prob_lift'].mean():+.1%}",
            "N": len(subset),
        })

if lead_stats:
    c1, c2 = st.columns(2)
    with c1:
        stats_df = pd.DataFrame(lead_stats)
        st.dataframe(stats_df, use_container_width=True, hide_index=True)

    with c2:
        # MAE by lead chart
        chart_data = df.groupby(
            [df["lead_hours"].map(lambda x: f"D-{x // 24}"), "city"]
        )["abs_error"].mean().reset_index()
        chart_data.columns = ["Lead", "City", "MAE (°F)"]
        pivot = chart_data.pivot(
            index="Lead", columns="City", values="MAE (°F)",
        )
        st.bar_chart(pivot)

# ── Section 4: Reliability diagram ──────────────────────────────────

st.header("Probability Calibration (Reliability Diagram)")
st.caption(
    "If model says 30% chance for a bucket, does it hit ~30% of the time? "
    "Points near the diagonal = well calibrated."
)

# Bin all (bucket_prob, hit) pairs
cal_rows = []
for r in results:
    actual_bucket = r["actual_bucket"]
    for label, prob in r["bucket_probs"].items():
        cal_rows.append({
            "prob": prob,
            "hit": 1 if label == actual_bucket else 0,
            "city": r["city"],
            "lead": r["lead_hours"],
        })

cal_df = pd.DataFrame(cal_rows)

# Bin into probability buckets
bins = [0, 0.05, 0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.70, 1.01]
bin_labels = [
    "0-5%", "5-10%", "10-15%", "15-20%", "20-30%",
    "30-40%", "40-50%", "50-70%", "70-100%",
]
cal_df["bin"] = pd.cut(
    cal_df["prob"], bins=bins, labels=bin_labels, right=False,
)

# Filter to bins with meaningful data
rel_data = (
    cal_df.groupby("bin", observed=True)
    .agg(predicted=("prob", "mean"), actual=("hit", "mean"), n=("hit", "count"))
    .reset_index()
)
rel_data = rel_data[rel_data["n"] >= 20]

c1, c2 = st.columns(2)
with c1:
    # Reliability chart
    chart_df = rel_data[["bin", "predicted", "actual"]].copy()
    chart_df = chart_df.set_index("bin")
    chart_df.columns = ["Predicted", "Actual"]
    st.line_chart(chart_df)
    st.caption("Diagonal = perfect calibration")

with c2:
    # Show data
    rel_display = rel_data.copy()
    rel_display["predicted"] = rel_display["predicted"].map(
        lambda x: f"{x:.1%}",
    )
    rel_display["actual"] = rel_display["actual"].map(
        lambda x: f"{x:.1%}",
    )
    st.dataframe(
        rel_display.rename(columns={
            "bin": "Prob Bin", "predicted": "Avg Predicted",
            "actual": "Actual Hit Rate", "n": "Samples",
        }),
        use_container_width=True, hide_index=True,
    )

# Per-city reliability
with st.expander("Per-City Calibration"):
    for city in selected_cities:
        city_cal = cal_df[cal_df["city"] == city]
        city_rel = (
            city_cal.groupby("bin", observed=True)
            .agg(
                predicted=("prob", "mean"),
                actual=("hit", "mean"),
                n=("hit", "count"),
            )
            .reset_index()
        )
        city_rel = city_rel[city_rel["n"] >= 10]
        if city_rel.empty:
            continue
        st.subheader(city)
        chart = city_rel[["bin", "predicted", "actual"]].set_index("bin")
        chart.columns = ["Predicted", "Actual"]
        st.line_chart(chart)

# ── Section 5: Simulated edge distribution ──────────────────────────

st.header("Simulated Edge vs Climatology")
st.caption(
    "Edge = model probability − climatological probability for the "
    "actual outcome bucket. Positive = model was more confident in "
    "the right answer than climatology."
)

c1, c2 = st.columns(2)

with c1:
    # Distribution of prob_lift
    lift_by_city = df.groupby("city")["prob_lift"].agg(
        ["mean", "median", "std", "count"],
    ).reset_index()
    lift_by_city.columns = [
        "City", "Mean Lift", "Median Lift", "Std", "N",
    ]
    lift_by_city["Mean Lift"] = lift_by_city["Mean Lift"].map(
        lambda x: f"{x:+.1%}",
    )
    lift_by_city["Median Lift"] = lift_by_city["Median Lift"].map(
        lambda x: f"{x:+.1%}",
    )
    lift_by_city["Std"] = lift_by_city["Std"].map(
        lambda x: f"{x:.1%}",
    )
    st.dataframe(lift_by_city, use_container_width=True, hide_index=True)

with c2:
    # Lift by lead
    lift_by_lead = df.groupby(
        df["lead_hours"].map(lambda x: f"D-{x // 24}")
    )["prob_lift"].mean().reset_index()
    lift_by_lead.columns = ["Lead", "Mean Prob Lift"]
    st.bar_chart(lift_by_lead, x="Lead", y="Mean Prob Lift")

# ── Section 6: Error distribution ───────────────────────────────────

st.header("Prediction Error Analysis")

c1, c2 = st.columns(2)

with c1:
    # Error histogram
    st.subheader("Error Distribution (all cities)")
    hist_data = df[["error", "city"]].copy()
    # Bin errors
    error_bins = pd.cut(
        hist_data["error"],
        bins=np.arange(-12, 13, 1),
    )
    error_counts = (
        hist_data.groupby(error_bins, observed=True)
        .size()
        .reset_index(name="count")
    )
    error_counts["error"] = error_counts["error"].astype(str)
    st.bar_chart(error_counts, x="error", y="count")
    st.caption("Error = predicted − actual (positive = too warm)")

with c2:
    # Bias by city
    st.subheader("Mean Bias by City")
    bias_data = df.groupby("city")["error"].mean().reset_index()
    bias_data.columns = ["City", "Bias (°F)"]
    st.bar_chart(bias_data, x="City", y="Bias (°F)")

# ── Section 7: Simulated P&L ────────────────────────────────────────

st.header("Simulated Trading Performance")
st.caption(
    "Simulates trades using model vs climatological pricing as proxy. "
    "A real market may price differently, so treat as directional estimate."
)

# For each prediction, simulate:
# - If model assigns >X% more prob to actual bucket than climatology,
#   a bet on that bucket at clim price would have won
sim_rows = []
for r in results:
    actual_bucket = r["actual_bucket"]
    for label, model_p in r["bucket_probs"].items():
        clim_p = r["clim_probs"].get(label, 0)
        edge = model_p - clim_p

        # Only trade if edge > 3% (D-2 threshold)
        min_edge = {0: 0.08, 24: 0.05, 48: 0.03, 72: 0.03}.get(
            r["lead_hours"], 0.05,
        )
        if abs(edge) < min_edge:
            continue

        if edge > 0:
            # YES bet: model thinks more likely than clim
            entry_price = clim_p
            won = (label == actual_bucket)
        else:
            # NO bet: model thinks less likely than clim
            entry_price = 1 - clim_p
            won = (label != actual_bucket)

        if entry_price <= 0.01 or entry_price >= 0.99:
            continue

        # Kelly fraction (quarter-kelly)
        if edge > 0:
            kelly_f = (model_p - clim_p) / (1 - clim_p)
        else:
            no_model = 1 - model_p
            no_clim = 1 - clim_p
            kelly_f = (no_model - no_clim) / (1 - no_clim)

        kelly_f = max(0, min(kelly_f, 0.25)) * 0.25  # quarter-kelly
        bet_size = kelly_f * 100  # $100 bankroll

        if bet_size < 0.50:
            continue

        payout = bet_size / entry_price if won else 0
        pnl = payout - bet_size

        sim_rows.append({
            "city": r["city"],
            "date": r["date"],
            "lead": f"D-{r['lead_hours'] // 24}",
            "bucket": label,
            "side": "YES" if edge > 0 else "NO",
            "edge": round(edge, 4),
            "entry": round(entry_price, 3),
            "bet": round(bet_size, 2),
            "won": won,
            "pnl": round(pnl, 2),
        })

if sim_rows:
    sim_df = pd.DataFrame(sim_rows)

    c1, c2, c3, c4 = st.columns(4)
    total_pnl = sim_df["pnl"].sum()
    total_bet = sim_df["bet"].sum()
    win_rate = sim_df["won"].mean()
    n_trades = len(sim_df)

    with c1:
        st.metric("Simulated P&L", f"${total_pnl:+.2f}")
    with c2:
        st.metric("Total Wagered", f"${total_bet:.2f}")
    with c3:
        roi = total_pnl / total_bet * 100 if total_bet > 0 else 0
        st.metric("ROI", f"{roi:+.1f}%")
    with c4:
        st.metric("Win Rate", f"{win_rate:.0%} ({n_trades} trades)")

    # P&L by city
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("P&L by City")
        city_pnl = sim_df.groupby("city").agg(
            pnl=("pnl", "sum"),
            trades=("pnl", "count"),
            win_rate=("won", "mean"),
        ).reset_index()
        city_pnl["pnl"] = city_pnl["pnl"].map(lambda x: f"${x:+.2f}")
        city_pnl["win_rate"] = city_pnl["win_rate"].map(
            lambda x: f"{x:.0%}",
        )
        city_pnl.columns = ["City", "P&L", "Trades", "Win Rate"]
        st.dataframe(
            city_pnl, use_container_width=True, hide_index=True,
        )

    with c2:
        st.subheader("P&L by Lead")
        lead_pnl = sim_df.groupby("lead").agg(
            pnl=("pnl", "sum"),
            trades=("pnl", "count"),
            win_rate=("won", "mean"),
        ).reset_index()
        lead_pnl["pnl"] = lead_pnl["pnl"].map(lambda x: f"${x:+.2f}")
        lead_pnl["win_rate"] = lead_pnl["win_rate"].map(
            lambda x: f"{x:.0%}",
        )
        lead_pnl.columns = ["Lead", "P&L", "Trades", "Win Rate"]
        st.dataframe(
            lead_pnl, use_container_width=True, hide_index=True,
        )

    # Cumulative P&L chart
    st.subheader("Cumulative P&L Over Time")
    sim_df_sorted = sim_df.sort_values("date")
    cum_pnl = sim_df_sorted.groupby("date")["pnl"].sum().cumsum()
    st.line_chart(cum_pnl)

    # Recent trades
    with st.expander("Trade Log (last 30)"):
        display_cols = [
            "date", "city", "lead", "bucket", "side",
            "edge", "entry", "bet", "won", "pnl",
        ]
        st.dataframe(
            sim_df.sort_values("date", ascending=False)
            .head(30)[display_cols],
            use_container_width=True, hide_index=True,
        )
else:
    st.info("No simulated trades above edge threshold.")

# ── Section 8: Day-by-day detail ────────────────────────────────────

with st.expander("Day-by-Day Predictions"):
    detail_cols = [
        "date", "city", "lead_hours", "actual", "posterior_mean",
        "error", "actual_bucket", "top_bucket", "hit",
        "model_prob_actual", "clim_prob_actual", "prob_lift",
    ]
    detail_df = df[detail_cols].copy()
    detail_df["lead_hours"] = detail_df["lead_hours"].map(
        lambda x: f"D-{x // 24}",
    )
    detail_df = detail_df.rename(columns={
        "lead_hours": "Lead",
        "posterior_mean": "Predicted",
        "actual": "Actual",
        "actual_bucket": "Actual Bkt",
        "top_bucket": "Top Bkt",
        "model_prob_actual": "Model P(actual)",
        "clim_prob_actual": "Clim P(actual)",
        "prob_lift": "Lift",
    })
    st.dataframe(
        detail_df.sort_values("date", ascending=False),
        use_container_width=True, hide_index=True,
    )
