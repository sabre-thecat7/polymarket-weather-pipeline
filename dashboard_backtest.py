"""
Backtest dashboard for Polymarket weather trading.

Visualizes model accuracy, calibration, simulated edge,
and market volume intelligence across all 18 cities.

Usage:
    streamlit run dashboard_backtest.py
"""

import os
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

ALL_CITIES = list(config.CITIES.keys())
US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]
INTL_CITIES = [c for c in ALL_CITIES if c not in US_CITIES]


def _is_intl(city):
    return city in INTL_CITIES


def _mae_display(mae_f, city):
    """Format MAE with correct unit for city."""
    if _is_intl(city):
        return f"{mae_f * 5 / 9:.2f}°C"
    return f"{mae_f:.2f}°F"


def _error_display(err_f, city):
    """Format error/bias with correct unit for city."""
    if _is_intl(city):
        return f"{err_f * 5 / 9:+.2f}°C"
    return f"{err_f:+.2f}°F"


@st.cache_data(ttl=60)
def load_backtest_results():
    """Load pre-computed backtest results from DB."""
    from scripts.backtester import get_last_run_ts, load_results

    return load_results(), get_last_run_ts()


@st.cache_data(ttl=3600)
def load_market_volume_data():
    """Load historical Polymarket volume data from market_history table."""
    import sqlite3

    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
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

        vol_fav = max(markets, key=lambda m: m["volume"] or 0)

        vol_wtd_temp = sum((m["bucket_mid"] or 0) * (m["volume"] or 0) for m in markets) / total_vol

        winners = [m for m in markets if m["yes_resolved"] == 1.0]
        if not winners:
            continue
        actual = winners[0]

        vol_share_top = (vol_fav["volume"] or 0) / total_vol
        vol_share_actual = (actual["volume"] or 0) / total_vol

        events.append(
            {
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
            }
        )

    return pd.DataFrame(events) if events else None


def rerun_backtest(cities):
    """Re-run backtest for selected cities, save to DB, clear cache."""
    from scripts.backtester import run_all_cities, save_results

    results = run_all_cities(cities)
    save_results(results)
    st.cache_data.clear()


# ── Sidebar controls ────────────────────────────────────────────────

with st.sidebar:
    st.header("Backtest Settings")

    city_preset = st.radio(
        "City Group",
        ["All 18", "US Only", "International Only", "Custom"],
        horizontal=True,
    )
    if city_preset == "All 18":
        selected_cities = ALL_CITIES
    elif city_preset == "US Only":
        selected_cities = US_CITIES
    elif city_preset == "International Only":
        selected_cities = INTL_CITIES
    else:
        selected_cities = st.multiselect(
            "Cities",
            ALL_CITIES,
            default=ALL_CITIES,
        )

    selected_leads = st.multiselect(
        "Lead Times",
        [0, 24, 48, 72],
        default=[0, 24, 48, 72],
        format_func=lambda x: f"D-{x // 24}",
    )
    st.divider()
    if st.button("🔄 Re-run Backtest", help="Re-fits models and re-runs all predictions"):
        with st.spinner(f"Running backtest across {len(selected_cities)} cities..."):
            rerun_backtest(selected_cities)
        st.rerun()
    st.caption("Or run from CLI: `python -m scripts.backtester`")

if not selected_cities:
    st.warning("Select at least one city.")
    st.stop()

# Load from DB
results, last_run = load_backtest_results()
if not results:
    st.warning(
        "No backtest results in DB. Click 'Re-run Backtest' or run: `python -m scripts.backtester`"
    )
    st.stop()

# Filter by selected cities and leads
results = [r for r in results if r["city"] in selected_cities and r["lead_hours"] in selected_leads]
if not results:
    st.warning("No results for selected filters.")
    st.stop()

df = pd.DataFrame(results)

# ── Header ───────────────────────────────────────────────────────────

st.title("📊 Model Backtest")
n_us = sum(1 for c in df["city"].unique() if c in US_CITIES)
n_intl = sum(1 for c in df["city"].unique() if c in INTL_CITIES)
run_info = f"Last run: {last_run[:16]}" if last_run else "Never run"
st.caption(
    f"{len(results)} predictions | "
    f"{df['date'].nunique()} dates | "
    f"{n_us} US + {n_intl} intl cities | "
    f"Leads: {', '.join(f'D-{lead // 24}' for lead in sorted(selected_leads))} | "
    f"{run_info}"
)

# ── Section 1: Summary metrics ──────────────────────────────────────

st.header("Performance Summary")

# Lead filter for summary
summary_lead = st.radio(
    "Show performance at:",
    ["All Leads", "D-0 Only", "D-1 Only", "D-2 Only"],
    horizontal=True,
    key="summary_lead_filter",
)
lead_filter_map = {"All Leads": None, "D-0 Only": 0, "D-1 Only": 24, "D-2 Only": 48}
lead_filter = lead_filter_map[summary_lead]

summary_df = df if lead_filter is None else df[df["lead_hours"] == lead_filter]

# Build summary table with color coding
summary_rows = []
for city in selected_cities:
    city_df = summary_df[summary_df["city"] == city]
    if city_df.empty:
        continue
    mae = city_df["abs_error"].mean()
    hit_rate = city_df["hit"].mean()
    avg_lift = city_df["prob_lift"].mean()
    bias = city_df["error"].mean()
    n = len(city_df)
    summary_rows.append(
        {
            "city": city,
            "mae": mae,
            "hit_rate": hit_rate,
            "lift": avg_lift,
            "bias": bias,
            "n": n,
        }
    )

if summary_rows:
    # HTML table with color coding
    html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    for hdr in ["City", "Hit Rate", "MAE", "Bias", "Prob Lift", "N"]:
        html += f'<th style="text-align:left; padding:6px 8px;">{hdr}</th>'
    html += "</tr>"

    # Sort by hit rate descending
    summary_rows.sort(key=lambda x: x["hit_rate"], reverse=True)

    for i, row in enumerate(summary_rows):
        is_intl = _is_intl(row["city"])
        # Separator
        if i > 0 and _is_intl(row["city"]) != _is_intl(summary_rows[i - 1]["city"]):
            html += '<tr><td colspan="6" style="padding:2px; border-top:2px solid #555;"></td></tr>'

        hr = row["hit_rate"]
        hr_color = "#22c55e" if hr >= 0.65 else "#eab308" if hr >= 0.45 else "#ef4444"

        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:4px 8px; font-weight:bold;">{row["city"]}</td>'
        html += f'<td style="padding:4px 8px; color:{hr_color}; font-weight:bold;">{hr:.0%}</td>'
        html += f'<td style="padding:4px 8px;">{_mae_display(row["mae"], row["city"])}</td>'
        html += f'<td style="padding:4px 8px;">{_error_display(row["bias"], row["city"])}</td>'
        html += f'<td style="padding:4px 8px;">{row["lift"]:+.1%}</td>'
        html += f'<td style="padding:4px 8px; color:#888;">{row["n"]}</td>'
        html += "</tr>"

    html += "</table>"
    st.markdown(html, unsafe_allow_html=True)

# ── Section 2: Hit Rate by Lead (all cities) ─────────────────────────

st.header("Hit Rate by Lead Time")

hit_html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
hit_html += '<tr style="border-bottom:2px solid #444;">'
hit_html += '<th style="text-align:left; padding:6px 8px;">City</th>'
for lh in [0, 24, 48, 72]:
    hit_html += f'<th style="text-align:center; padding:6px 8px;">D-{lh // 24}</th>'
hit_html += '<th style="text-align:center; padding:6px 8px; font-weight:bold;">Overall</th>'
hit_html += "</tr>"

ordered_cities = [c for c in US_CITIES if c in df["city"].unique()] + [
    c for c in INTL_CITIES if c in df["city"].unique()
]

for i, city in enumerate(ordered_cities):
    # Separator between US and intl
    if i > 0 and _is_intl(city) and not _is_intl(ordered_cities[i - 1]):
        hit_html += '<tr><td colspan="6" style="padding:2px; border-top:2px solid #555;"></td></tr>'

    city_df = df[df["city"] == city]
    total_hr = city_df["hit"].mean() if not city_df.empty else 0

    hit_html += '<tr style="border-bottom:1px solid #333;">'
    hit_html += f'<td style="padding:4px 8px; font-weight:bold;">{city}</td>'

    for lh in [0, 24, 48, 72]:
        lead_df = city_df[city_df["lead_hours"] == lh]
        if not lead_df.empty:
            hr = lead_df["hit"].mean()
            n = len(lead_df)
            color = "#22c55e" if hr >= 0.65 else "#eab308" if hr >= 0.45 else "#ef4444"
            hit_html += (
                f'<td style="text-align:center; padding:4px 8px; '
                f'color:{color}; font-weight:bold;">'
                f'{hr:.0%} <span style="font-weight:normal; '
                f'font-size:11px; color:#888;">({n})</span></td>'
            )
        else:
            hit_html += '<td style="text-align:center; color:#666;">—</td>'

    ov_color = "#22c55e" if total_hr >= 0.65 else "#eab308" if total_hr >= 0.45 else "#ef4444"
    hit_html += (
        f'<td style="text-align:center; padding:4px 8px; '
        f'color:{ov_color}; font-weight:bold;">{total_hr:.0%}</td>'
    )
    hit_html += "</tr>"

hit_html += "</table>"
st.markdown(hit_html, unsafe_allow_html=True)
st.caption("Green ≥65% | Yellow ≥45% | Red <45%")

# ── Section 3: Market Volume Intelligence ─────────────────────────────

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
        bt_cities = set(selected_cities) & set(mkt_cities)
        if bt_cities:
            model_hit = df[df["city"].isin(bt_cities)]["hit"].mean()
            st.metric("Our Model Hit Rate", f"{model_hit:.0%}")
        else:
            st.metric("Our Model Hit Rate", "N/A")
    with c4:
        st.metric("Avg Volume / Event", f"${mkt_df['total_volume'].mean():,.0f}")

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
                "Vol Fav Hit": f"{vol_hit}/{n} ({vol_hit / n:.0%})",
                "Vol MAE": f"{vol_mae:.1f}°F",
                "Vol Bias": f"{vol_bias:+.1f}°F",
                "Model Hit": "",
                "Model MAE": "",
                "Model Bias": "",
            }

            if city_label in selected_cities:
                city_bt = df[df["city"] == city_label]
                if not city_bt.empty:
                    row["Model Hit"] = f"{city_bt['hit'].mean():.0%}"
                    row["Model MAE"] = _mae_display(city_bt["abs_error"].mean(), city_label)
                    row["Model Bias"] = _error_display(city_bt["error"].mean(), city_label)

            compare_rows.append(row)

        if compare_rows:
            st.dataframe(
                pd.DataFrame(compare_rows),
                use_container_width=True,
                hide_index=True,
            )
            st.caption(
                "Vol Fav Hit = market's most-bet bucket was correct. "
                "Model Hit = our Bayesian model's top-bucket accuracy."
            )

    with c2:
        st.subheader("Volume Favorite Hit Rate by City")
        city_hit_data = (
            mkt_df.groupby("city")["vol_fav_correct"].agg(["mean", "count"]).reset_index()
        )
        city_hit_data.columns = ["City", "Hit Rate", "Events"]
        city_hit_data = city_hit_data.sort_values("Hit Rate", ascending=True)
        st.bar_chart(city_hit_data, x="City", y="Hit Rate")

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Where the Money Goes vs Reality")
        chart_city = st.selectbox(
            "City",
            mkt_cities,
            index=mkt_cities.index("NYC") if "NYC" in mkt_cities else 0,
            key="vol_chart_city",
        )
        city_mkt = mkt_df[mkt_df["city"] == chart_city].sort_values("date")
        if not city_mkt.empty:
            share_data = city_mkt[["date", "vol_share_top", "vol_share_actual"]].copy()
            share_data = share_data.set_index("date")
            share_data.columns = ["Top Bucket Share", "Actual Bucket Share"]
            st.line_chart(share_data)

    with c2:
        st.subheader("Volume-Weighted Bias Over Time")
        if not city_mkt.empty:
            bias_data = city_mkt[["date", "vol_wtd_bias"]].copy()
            bias_data = bias_data.set_index("date")
            bias_data.columns = ["Bias (°F)"]
            st.line_chart(bias_data)

    with st.expander(f"Event-by-Event Volume Analysis ({n_events} events)"):
        display_mkt = mkt_df[
            [
                "date",
                "city",
                "vol_favorite",
                "actual_bucket",
                "vol_fav_correct",
                "vol_wtd_bias",
                "total_volume",
            ]
        ].copy()
        display_mkt["total_volume"] = display_mkt["total_volume"].map(
            lambda x: f"${x:,.0f}",
        )
        display_mkt["vol_wtd_bias"] = display_mkt["vol_wtd_bias"].map(
            lambda x: f"{x:+.1f}°F",
        )
        display_mkt = display_mkt.rename(
            columns={
                "vol_favorite": "Vol Favorite",
                "actual_bucket": "Actual",
                "vol_fav_correct": "Hit?",
                "vol_wtd_bias": "Vol Bias",
                "total_volume": "Volume",
            }
        )
        st.dataframe(
            display_mkt.sort_values("date", ascending=False),
            use_container_width=True,
            hide_index=True,
        )
else:
    st.info(
        "No market volume data. Run: `python -m scripts.backfill_market_history`",
    )

# ── Section 4: Accuracy by lead ─────────────────────────────────────

st.header("Accuracy by Lead Time")

lead_stats = []
for city in selected_cities:
    for lh in sorted(selected_leads):
        subset = df[(df["city"] == city) & (df["lead_hours"] == lh)]
        if subset.empty:
            continue
        lead_stats.append(
            {
                "City": city,
                "Lead": f"D-{lh // 24}",
                "MAE": _mae_display(subset["abs_error"].mean(), city),
                "Hit Rate": f"{subset['hit'].mean():.0%}",
                "Bias": _error_display(subset["error"].mean(), city),
                "Prob Lift": f"{subset['prob_lift'].mean():+.1%}",
                "N": len(subset),
            }
        )

if lead_stats:
    c1, c2 = st.columns(2)
    with c1:
        stats_df = pd.DataFrame(lead_stats)
        st.dataframe(stats_df, use_container_width=True, hide_index=True)

    with c2:
        chart_data = (
            df.groupby([df["lead_hours"].map(lambda x: f"D-{x // 24}"), "city"])["abs_error"]
            .mean()
            .reset_index()
        )
        chart_data.columns = ["Lead", "City", "MAE (°F)"]
        pivot = chart_data.pivot(
            index="Lead",
            columns="City",
            values="MAE (°F)",
        )
        st.bar_chart(pivot)

# ── Section 5: Reliability diagram ──────────────────────────────────

st.header("Probability Calibration (Reliability Diagram)")
st.caption(
    "If model says 30% chance for a bucket, does it hit ~30% of the time? "
    "Points near the diagonal = well calibrated."
)

cal_rows = []
for r in results:
    actual_bucket = r["actual_bucket"]
    for label, prob in r["bucket_probs"].items():
        cal_rows.append(
            {
                "prob": prob,
                "hit": 1 if label == actual_bucket else 0,
                "city": r["city"],
                "lead": r["lead_hours"],
            }
        )

cal_df = pd.DataFrame(cal_rows)

bins = [0, 0.05, 0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.70, 1.01]
bin_labels = [
    "0-5%",
    "5-10%",
    "10-15%",
    "15-20%",
    "20-30%",
    "30-40%",
    "40-50%",
    "50-70%",
    "70-100%",
]
cal_df["bin"] = pd.cut(
    cal_df["prob"],
    bins=bins,
    labels=bin_labels,
    right=False,
)

rel_data = (
    cal_df.groupby("bin", observed=True)
    .agg(predicted=("prob", "mean"), actual=("hit", "mean"), n=("hit", "count"))
    .reset_index()
)
rel_data = rel_data[rel_data["n"] >= 20]

c1, c2 = st.columns(2)
with c1:
    chart_df = rel_data[["bin", "predicted", "actual"]].copy()
    chart_df = chart_df.set_index("bin")
    chart_df.columns = ["Predicted", "Actual"]
    st.line_chart(chart_df)
    st.caption("Diagonal = perfect calibration")

with c2:
    rel_display = rel_data.copy()
    rel_display["predicted"] = rel_display["predicted"].map(
        lambda x: f"{x:.1%}",
    )
    rel_display["actual"] = rel_display["actual"].map(
        lambda x: f"{x:.1%}",
    )
    st.dataframe(
        rel_display.rename(
            columns={
                "bin": "Prob Bin",
                "predicted": "Avg Predicted",
                "actual": "Actual Hit Rate",
                "n": "Samples",
            }
        ),
        use_container_width=True,
        hide_index=True,
    )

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

# ── Section 6: Simulated edge distribution ──────────────────────────

st.header("Simulated Edge vs Climatology")
st.caption(
    "Edge = model probability − climatological probability for the "
    "actual outcome bucket. Positive = model was more confident in "
    "the right answer than climatology."
)

c1, c2 = st.columns(2)

with c1:
    lift_by_city = (
        df.groupby("city")["prob_lift"]
        .agg(
            ["mean", "median", "std", "count"],
        )
        .reset_index()
    )
    lift_by_city.columns = [
        "City",
        "Mean Lift",
        "Median Lift",
        "Std",
        "N",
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
    lift_by_lead = (
        df.groupby(df["lead_hours"].map(lambda x: f"D-{x // 24}"))["prob_lift"].mean().reset_index()
    )
    lift_by_lead.columns = ["Lead", "Mean Prob Lift"]
    st.bar_chart(lift_by_lead, x="Lead", y="Mean Prob Lift")

# ── Section 7: Error distribution ───────────────────────────────────

st.header("Prediction Error Analysis")

c1, c2 = st.columns(2)

with c1:
    st.subheader("Error Distribution (all cities)")
    hist_data = df[["error", "city"]].copy()
    error_bins = pd.cut(
        hist_data["error"],
        bins=np.arange(-12, 13, 1),
    )
    error_counts = hist_data.groupby(error_bins, observed=True).size().reset_index(name="count")
    error_counts["error"] = error_counts["error"].astype(str)
    st.bar_chart(error_counts, x="error", y="count")
    st.caption("Error = predicted − actual in °F (positive = too warm)")

with c2:
    st.subheader("Mean Bias by City")
    bias_data = df.groupby("city")["error"].mean().reset_index()
    bias_data.columns = ["City", "Bias (°F)"]
    st.bar_chart(bias_data, x="City", y="Bias (°F)")

# ── Section 8: Simulated P&L ────────────────────────────────────────

SIM_BANKROLL = 10_000
SIM_MAX_DAILY_DEPLOYED = SIM_BANKROLL * 0.25  # 25% max exposure
SIM_MAX_POSITIONS_PER_DATE = 2  # max trades per (city, market_date)
SIM_BET_SIZE = 25.0  # flat bet size (realistic for this bankroll)

st.header("Simulated Trading Performance")
st.warning(
    "⚠️ **Simulated only** — uses estimated market prices (not real Polymarket prices). "
    "Actual edge depends on market efficiency. See edge_analysis.py for model-vs-market comparison. "
    "Dry-run P&L on the main dashboard is the real validation."
)
st.caption(
    f"Flat ${SIM_BET_SIZE:.0f} bets, ${SIM_BANKROLL:,} bankroll, "
    f"{SIM_MAX_DAILY_DEPLOYED / SIM_BANKROLL:.0%} max daily exposure, "
    f"best-edge per prediction, {SIM_MAX_POSITIONS_PER_DATE} max per city/date, "
    f"D-0 priority. Market price estimated as clim + 70% of model edge."
)

sim_rows = []
daily_deployed = {}  # date -> total $ deployed
date_city_positions = {}  # (date, city) -> count

# D-0 first so highest-conviction signals get budget priority
sorted_results = sorted(results, key=lambda r: (r["date"], r["lead_hours"], r["city"]))

for r in sorted_results:
    actual_bucket = r["actual_bucket"]
    date = r["date"]
    city = r["city"]

    # Find the single best-edge bucket for this prediction
    best = None
    best_abs_edge = 0

    for label, model_p in r["bucket_probs"].items():
        clim_p = r["clim_probs"].get(label, 0)
        edge = model_p - clim_p

        min_edge = {0: 0.08, 24: 0.05, 48: 0.03, 72: 0.03}.get(
            r["lead_hours"],
            0.05,
        )
        if abs(edge) < min_edge:
            continue

        # Entry price = model probability (our best estimate of fair value).
        # Our EDGE is model_p - market_p. Since we don't have historical
        # market prices, we assume market ≈ model - edge/2 (market captures
        # some but not all of the info our model has).
        # This means profit per trade = edge/2 * shares, not the full
        # (1 - entry) * shares payout that inflates backtests.
        if edge > 0:
            # YES bet: market_price ≈ model_p - edge_captured
            # Conservative: assume market captures 70% of model-clim gap
            market_est = clim_p + 0.7 * (model_p - clim_p)
            entry_price = market_est
            won = label == actual_bucket
        else:
            market_est = clim_p + 0.7 * (model_p - clim_p)
            entry_price = 1 - market_est
            won = label != actual_bucket

        if entry_price <= 0.05 or entry_price >= 0.95:
            continue

        if abs(edge) > best_abs_edge:
            best_abs_edge = abs(edge)
            best = {
                "label": label,
                "edge": edge,
                "entry_price": entry_price,
                "won": won,
            }

    if best is None:
        continue

    # Portfolio constraints
    deployed_today = daily_deployed.get(date, 0)
    if deployed_today + SIM_BET_SIZE > SIM_MAX_DAILY_DEPLOYED:
        continue

    pos_key = (date, city)
    if date_city_positions.get(pos_key, 0) >= SIM_MAX_POSITIONS_PER_DATE:
        continue

    # P&L: binary option, $1/share resolution
    shares = SIM_BET_SIZE / best["entry_price"]
    payout = shares if best["won"] else 0
    pnl = payout - SIM_BET_SIZE
    if pnl > 0:
        pnl *= 0.98  # 2% fee on profits

    daily_deployed[date] = deployed_today + SIM_BET_SIZE
    date_city_positions[pos_key] = date_city_positions.get(pos_key, 0) + 1

    sim_rows.append(
        {
            "city": city,
            "date": date,
            "lead": f"D-{r['lead_hours'] // 24}",
            "bucket": best["label"],
            "side": "YES" if best["edge"] > 0 else "NO",
            "edge": round(best["edge"], 4),
            "entry": round(best["entry_price"], 3),
            "bet": SIM_BET_SIZE,
            "won": best["won"],
            "pnl": round(pnl, 2),
        }
    )

if sim_rows:
    sim_df = pd.DataFrame(sim_rows)

    c1, c2, c3, c4 = st.columns(4)
    total_pnl = sim_df["pnl"].sum()
    total_bet = sim_df["bet"].sum()
    win_rate = sim_df["won"].mean()
    n_trades = len(sim_df)

    with c1:
        pnl_color = "normal" if total_pnl >= 0 else "inverse"
        st.metric("Simulated P&L", f"${total_pnl:+,.2f}")
    with c2:
        st.metric("Total Wagered", f"${total_bet:,.2f}")
    with c3:
        roi = total_pnl / total_bet * 100 if total_bet > 0 else 0
        st.metric("ROI", f"{roi:+.1f}%")
    with c4:
        st.metric("Win Rate", f"{win_rate:.0%} ({n_trades} trades)")

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("P&L by City")
        city_pnl = (
            sim_df.groupby("city")
            .agg(
                pnl=("pnl", "sum"),
                trades=("pnl", "count"),
                win_rate=("won", "mean"),
            )
            .reset_index()
        )
        city_pnl["pnl"] = city_pnl["pnl"].map(lambda x: f"${x:+,.2f}")
        city_pnl["win_rate"] = city_pnl["win_rate"].map(
            lambda x: f"{x:.0%}",
        )
        city_pnl.columns = ["City", "P&L", "Trades", "Win Rate"]
        st.dataframe(
            city_pnl,
            use_container_width=True,
            hide_index=True,
        )

    with c2:
        st.subheader("P&L by Lead")
        lead_pnl = (
            sim_df.groupby("lead")
            .agg(
                pnl=("pnl", "sum"),
                trades=("pnl", "count"),
                win_rate=("won", "mean"),
            )
            .reset_index()
        )
        lead_pnl["pnl"] = lead_pnl["pnl"].map(lambda x: f"${x:+,.2f}")
        lead_pnl["win_rate"] = lead_pnl["win_rate"].map(
            lambda x: f"{x:.0%}",
        )
        lead_pnl.columns = ["Lead", "P&L", "Trades", "Win Rate"]
        st.dataframe(
            lead_pnl,
            use_container_width=True,
            hide_index=True,
        )

    # YES vs NO breakdown
    st.subheader("P&L by Side")
    side_pnl = (
        sim_df.groupby("side")
        .agg(
            pnl=("pnl", "sum"),
            trades=("pnl", "count"),
            win_rate=("won", "mean"),
            avg_bet=("bet", "mean"),
        )
        .reset_index()
    )
    side_pnl["roi"] = (
        sim_df.groupby("side")
        .apply(lambda g: g["pnl"].sum() / g["bet"].sum() * 100 if g["bet"].sum() > 0 else 0)
        .values
    )
    side_pnl["pnl"] = side_pnl["pnl"].map(lambda x: f"${x:+,.2f}")
    side_pnl["win_rate"] = side_pnl["win_rate"].map(lambda x: f"{x:.0%}")
    side_pnl["avg_bet"] = side_pnl["avg_bet"].map(lambda x: f"${x:.2f}")
    side_pnl["roi"] = side_pnl["roi"].map(lambda x: f"{x:+.1f}%")
    side_pnl.columns = ["Side", "P&L", "Trades", "Win Rate", "Avg Bet", "ROI"]
    st.dataframe(side_pnl, use_container_width=True, hide_index=True)

    # Cumulative P&L chart
    st.subheader("Cumulative P&L Over Time")
    sim_df_sorted = sim_df.sort_values("date")
    cum_pnl = sim_df_sorted.groupby("date")["pnl"].sum().cumsum()
    st.line_chart(cum_pnl)

    with st.expander("Trade Log (last 50)"):
        display_cols = [
            "date",
            "city",
            "lead",
            "bucket",
            "side",
            "edge",
            "entry",
            "bet",
            "won",
            "pnl",
        ]
        st.dataframe(
            sim_df.sort_values("date", ascending=False).head(50)[display_cols],
            use_container_width=True,
            hide_index=True,
        )
else:
    st.info("No simulated trades above edge threshold.")

# ── Section 9: Day-by-day detail ────────────────────────────────────

with st.expander("Day-by-Day Predictions"):
    detail_cols = [
        "date",
        "city",
        "lead_hours",
        "actual",
        "posterior_mean",
        "error",
        "actual_bucket",
        "top_bucket",
        "hit",
        "model_prob_actual",
        "clim_prob_actual",
        "prob_lift",
    ]
    detail_df = df[detail_cols].copy()
    detail_df["lead_hours"] = detail_df["lead_hours"].map(
        lambda x: f"D-{x // 24}",
    )
    detail_df = detail_df.rename(
        columns={
            "lead_hours": "Lead",
            "posterior_mean": "Predicted",
            "actual": "Actual",
            "actual_bucket": "Actual Bkt",
            "top_bucket": "Top Bkt",
            "model_prob_actual": "Model P(actual)",
            "clim_prob_actual": "Clim P(actual)",
            "prob_lift": "Lift",
        }
    )
    st.dataframe(
        detail_df.sort_values("date", ascending=False),
        use_container_width=True,
        hide_index=True,
    )
