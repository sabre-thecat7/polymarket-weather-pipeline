"""
Backtest & Analysis Dashboard — Polymarket Weather Trading.

Sections:
  1. Performance Summary (top-line metrics, Brier skill score)
  2. City Leaderboard (ranked by D-0 hit rate, allocation tiers)
  3. Hit Rate x Lead Matrix
  4. Walk-Forward Edge Analysis
  5. Market Intelligence (crowd vs model, volume data)
  6. Simulated P&L (with slippage, portfolio constraints)
  7. Probability Calibration (reliability diagram)
  8. Error Analysis (distribution, bias by city)
  9. Day-by-Day Detail

Usage:
    streamlit run dashboard_backtest.py
"""

import os
import sqlite3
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

BANKROLL = config.BANKROLL
SIM_BET_SIZE = 25.0
SIM_SLIPPAGE_PCT = 0.02
SIM_MAX_DAILY = BANKROLL * 0.25
SIM_MAX_PER_DATE = 2


def _is_intl(city):
    return city in INTL_CITIES


def _unit(city):
    return "°C" if _is_intl(city) else "°F"


def _scale(city):
    return 5 / 9 if _is_intl(city) else 1


def _fmt_temp(val_f, city):
    return f"{val_f * _scale(city):.2f}{_unit(city)}"


def _fmt_bias(val_f, city):
    return f"{val_f * _scale(city):+.2f}{_unit(city)}"


def _alloc_tier(city):
    alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
    if alloc >= 0.08:
        return "T1"
    if alloc >= 0.05:
        return "T2"
    if alloc >= 0.03:
        return "T3"
    return "T4"


def _alloc_pct(city):
    return config.CITY_ALLOCATIONS.get(city, 0.02)


def _hr_color(hr):
    if hr >= 0.65:
        return "#22c55e"
    if hr >= 0.45:
        return "#eab308"
    return "#ef4444"


def _mae_color(mae, is_intl):
    good = 0.6 if is_intl else 1.0
    warn = 1.0 if is_intl else 2.0
    if mae <= good:
        return "#22c55e"
    if mae <= warn:
        return "#eab308"
    return "#ef4444"


def _pnl_color(val):
    if val > 0:
        return "#22c55e"
    if val < 0:
        return "#ef4444"
    return "#3b82f6"


# ── Data Loaders ─────────────────────────────────────────────────────


@st.cache_data(ttl=60)
def load_backtest_results():
    from scripts.backtester import get_last_run_ts, load_results

    return load_results(), get_last_run_ts()


@st.cache_data(ttl=3600)
def load_market_volume():
    import sqlite3
    from collections import defaultdict

    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        check = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='market_history'"
        ).fetchone()
        if not check:
            return None

        rows = conn.execute("""
            SELECT event_slug, city, market_date, bucket, bucket_mid,
                   volume, yes_resolved
            FROM market_history
            WHERE event_closed = 1 AND bucket IS NOT NULL
            ORDER BY city, market_date
        """).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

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

        events.append(
            {
                "city": city,
                "date": date,
                "vol_favorite": vol_fav["bucket"],
                "vol_fav_mid": vol_fav["bucket_mid"],
                "actual_bucket": actual["bucket"],
                "actual_mid": actual["bucket_mid"],
                "vol_fav_correct": vol_fav["bucket"] == actual["bucket"],
                "vol_wtd_bias": vol_wtd_temp - (actual["bucket_mid"] or 0),
                "total_volume": total_vol,
            }
        )

    return pd.DataFrame(events) if events else None


def rerun_backtest(cities):
    from scripts.backtester import run_all_cities, save_results

    results = run_all_cities(cities)
    save_results(results)
    st.cache_data.clear()


# ── Sidebar ──────────────────────────────────────────────────────────

with st.sidebar:
    st.header("Settings")

    n_cities = len(ALL_CITIES)
    city_preset = st.radio(
        "City Group",
        [f"All {n_cities}", "US Only", "International", "Custom"],
        horizontal=True,
    )
    if city_preset == f"All {n_cities}":
        selected_cities = ALL_CITIES
    elif city_preset == "US Only":
        selected_cities = US_CITIES
    elif city_preset == "International":
        selected_cities = INTL_CITIES
    else:
        selected_cities = st.multiselect("Cities", ALL_CITIES, default=ALL_CITIES)

    selected_leads = st.multiselect(
        "Lead Times",
        [0, 24, 48],
        default=[0, 24, 48],
        format_func=lambda x: f"D-{x // 24}",
    )

    st.divider()
    if st.button("Re-run Backtest"):
        with st.spinner(f"Running on {len(selected_cities)} cities..."):
            rerun_backtest(selected_cities)
        st.rerun()
    st.caption("`python -m scripts.backtester`")

if not selected_cities:
    st.warning("Select at least one city.")
    st.stop()

# ── Load Data ────────────────────────────────────────────────────────

results, last_run = load_backtest_results()
if not results:
    st.warning(
        "No backtest results. Click 'Re-run Backtest' or run: `python -m scripts.backtester`"
    )
    st.stop()

results = [r for r in results if r["city"] in selected_cities and r["lead_hours"] in selected_leads]
if not results:
    st.warning("No results for selected filters.")
    st.stop()

df = pd.DataFrame(results)

# ── Header ───────────────────────────────────────────────────────────

st.title("Model Backtest & Analysis")
n_us = sum(1 for c in df["city"].unique() if c in US_CITIES)
n_intl = sum(1 for c in df["city"].unique() if c in INTL_CITIES)
run_info = f"Last run: {last_run[:16]}" if last_run else "Never"
st.caption(
    f"{len(results):,} predictions | {df['date'].nunique()} dates | "
    f"{n_us} US + {n_intl} intl cities | "
    f"Leads: {', '.join(f'D-{lh // 24}' for lh in sorted(selected_leads))} | {run_info}"
)

# ── Section 1: Performance Summary ──────────────────────────────────

st.header("Performance Summary")

lead_filter = st.radio(
    "Lead filter:",
    ["All", "D-0", "D-1", "D-2", "D-3"],
    horizontal=True,
    key="summary_lead",
)
lead_map = {"All": None, "D-0": 0, "D-1": 24, "D-2": 48, "D-3": 72}
lf = lead_map[lead_filter]
sdf = df if lf is None else df[df["lead_hours"] == lf]

if not sdf.empty:
    c1, c2, c3, c4, c5 = st.columns(5)

    with c1:
        hit = sdf["hit"].mean()
        st.metric("Hit Rate", f"{hit:.0%}", delta=f"{int(sdf['hit'].sum())}/{len(sdf)}")
    with c2:
        mae = sdf["abs_error"].mean()
        st.metric("MAE", f"{mae:.2f}°F")
    with c3:
        bias = sdf["error"].mean()
        st.metric("Bias", f"{bias:+.2f}°F")
    with c4:
        lift = sdf["prob_lift"].mean()
        st.metric("Prob Lift vs Clim", f"{lift:+.1%}")
    with c5:
        # Brier Skill Score vs climatology
        model_brier = []
        clim_brier = []
        for r in results:
            if lf is not None and r["lead_hours"] != lf:
                continue
            actual = r["actual_bucket"]
            for label, mp in r["bucket_probs"].items():
                cp = r["clim_probs"].get(label, 0)
                is_hit = 1 if label == actual else 0
                model_brier.append((mp - is_hit) ** 2)
                clim_brier.append((cp - is_hit) ** 2)
        if clim_brier:
            bss = 1 - (np.mean(model_brier) / np.mean(clim_brier))
            st.metric("Brier Skill Score", f"{bss:+.1%}")

# ── Section 2: City Leaderboard ─────────────────────────────────────

st.header("City Leaderboard")
st.caption("Ranked by D-0 hit rate. Allocation tiers based on walk-forward validation.")

city_stats = []
for city in selected_cities:
    city_df = sdf[sdf["city"] == city]
    if city_df.empty:
        continue
    d0 = city_df[city_df["lead_hours"] == 0] if lf is None else city_df
    d0_hr = d0["hit"].mean() if not d0.empty else 0
    city_stats.append(
        {
            "city": city,
            "hit_rate": city_df["hit"].mean(),
            "d0_hit": d0_hr,
            "mae": city_df["abs_error"].mean(),
            "bias": city_df["error"].mean(),
            "lift": city_df["prob_lift"].mean(),
            "n": len(city_df),
        }
    )

city_stats.sort(key=lambda x: x["d0_hit"], reverse=True)

if city_stats:
    html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    for hdr in ["#", "City", "Tier", "D-0 Hit", "Hit Rate", "MAE", "Bias", "Lift", "N"]:
        html += f'<th style="text-align:left; padding:6px 8px;">{hdr}</th>'
    html += "</tr>"

    for i, s in enumerate(city_stats):
        c = s["city"]
        intl = _is_intl(c)
        region = "🌍" if intl else "🇺🇸"
        hr_c = _hr_color(s["hit_rate"])
        d0_c = _hr_color(s["d0_hit"])
        mae_c = _mae_color(s["mae"] * _scale(c), intl)

        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:4px 8px; color:#888;">{i + 1}</td>'
        html += f'<td style="padding:4px 8px; font-weight:bold;">{region} {c}</td>'
        html += f'<td style="padding:4px 8px; color:#94a3b8;">{_alloc_tier(c)} ({_alloc_pct(c):.0%})</td>'
        html += (
            f'<td style="padding:4px 8px; color:{d0_c}; font-weight:bold;">{s["d0_hit"]:.0%}</td>'
        )
        html += f'<td style="padding:4px 8px; color:{hr_c};">{s["hit_rate"]:.0%}</td>'
        html += f'<td style="padding:4px 8px; color:{mae_c};">{_fmt_temp(s["mae"], c)}</td>'
        html += f'<td style="padding:4px 8px;">{_fmt_bias(s["bias"], c)}</td>'
        html += f'<td style="padding:4px 8px;">{s["lift"]:+.1%}</td>'
        html += f'<td style="padding:4px 8px; color:#888;">{s["n"]}</td>'
        html += "</tr>"

    html += "</table>"
    st.markdown(html, unsafe_allow_html=True)

# ── Section 3: Hit Rate x Lead Matrix ────────────────────────────────

st.header("Hit Rate by Lead Time")

ordered = [c for c in US_CITIES if c in df["city"].unique()] + [
    c for c in INTL_CITIES if c in df["city"].unique()
]

hit_html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
hit_html += '<tr style="border-bottom:2px solid #444;">'
hit_html += '<th style="text-align:left; padding:6px 8px;">City</th>'
for lh in sorted(selected_leads):
    hit_html += f'<th style="text-align:center; padding:6px 8px;">D-{lh // 24}</th>'
n_cols = len(selected_leads) + 2
hit_html += '<th style="text-align:center; padding:6px 8px; font-weight:bold;">Overall</th></tr>'

for i, city in enumerate(ordered):
    # Separator between US/intl
    if i > 0 and _is_intl(city) and not _is_intl(ordered[i - 1]):
        hit_html += (
            f'<tr><td colspan="{n_cols}" style="padding:2px; border-top:2px solid #555;"></td></tr>'
        )

    city_df = df[df["city"] == city]
    total_hr = city_df["hit"].mean() if not city_df.empty else 0

    hit_html += '<tr style="border-bottom:1px solid #333;">'
    hit_html += f'<td style="padding:4px 8px; font-weight:bold;">{city}</td>'

    for lh in sorted(selected_leads):
        lead_df = city_df[city_df["lead_hours"] == lh]
        if not lead_df.empty:
            hr = lead_df["hit"].mean()
            n = len(lead_df)
            color = _hr_color(hr)
            hit_html += (
                f'<td style="text-align:center; padding:4px 8px; color:{color}; font-weight:bold;">'
                f'{hr:.0%} <span style="font-weight:normal; font-size:11px; color:#888;">({n})</span></td>'
            )
        else:
            hit_html += '<td style="text-align:center; color:#666;">—</td>'

    ov_color = _hr_color(total_hr)
    hit_html += f'<td style="text-align:center; padding:4px 8px; color:{ov_color}; font-weight:bold;">{total_hr:.0%}</td>'
    hit_html += "</tr>"

hit_html += "</table>"
st.markdown(hit_html, unsafe_allow_html=True)
st.caption("Green ≥65% | Yellow ≥45% | Red <45%")

# ── Section 4: Walk-Forward Edge Analysis ────────────────────────────

st.header("Walk-Forward Edge Analysis")
st.caption(
    "Edge = model probability − climatological probability for the actual outcome. "
    "Positive = model was more confident in the right answer than climatology."
)

c1, c2 = st.columns(2)

with c1:
    st.subheader("Edge by City")
    lift_by_city = (
        df.groupby("city")["prob_lift"].agg(["mean", "median", "std", "count"]).reset_index()
    )
    lift_by_city.columns = ["City", "Mean Lift", "Median Lift", "Std", "N"]
    lift_by_city = lift_by_city.sort_values("Mean Lift", ascending=False)
    lift_by_city["Mean Lift"] = lift_by_city["Mean Lift"].map(lambda x: f"{x:+.1%}")
    lift_by_city["Median Lift"] = lift_by_city["Median Lift"].map(lambda x: f"{x:+.1%}")
    lift_by_city["Std"] = lift_by_city["Std"].map(lambda x: f"{x:.1%}")
    st.dataframe(lift_by_city, use_container_width=True, hide_index=True)

with c2:
    st.subheader("Edge by Lead")
    lift_by_lead = (
        df.groupby(df["lead_hours"].map(lambda x: f"D-{x // 24}"))["prob_lift"]
        .agg(["mean", "count"])
        .reset_index()
    )
    lift_by_lead.columns = ["Lead", "Mean Lift", "N"]
    st.bar_chart(lift_by_lead, x="Lead", y="Mean Lift")

    # Per-lead summary
    for lh in sorted(selected_leads):
        lead_df = df[df["lead_hours"] == lh]
        if lead_df.empty:
            continue
        mean_lift = lead_df["prob_lift"].mean()
        pct_positive = (lead_df["prob_lift"] > 0).mean()
        st.caption(
            f"D-{lh // 24}: mean edge {mean_lift:+.1%}, "
            f"{pct_positive:.0%} positive ({len(lead_df)} predictions)"
        )

# ── Section 5: Market Intelligence ──────────────────────────────────

st.header("Market Intelligence")

mkt_df = load_market_volume()
if mkt_df is not None and not mkt_df.empty:
    mkt_cities = sorted(mkt_df["city"].unique())
    n_events = len(mkt_df)
    total_vol = mkt_df["total_volume"].sum()

    st.caption(
        f"{n_events:,} resolved events | {len(mkt_cities)} cities | ${total_vol:,.0f} total volume"
    )

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Crowd Hit Rate", f"{mkt_df['vol_fav_correct'].mean():.0%}")
    with c2:
        st.metric("Crowd Bias", f"{mkt_df['vol_wtd_bias'].mean():+.1f}°F")
    with c3:
        bt_cities = set(selected_cities) & set(mkt_cities)
        if bt_cities:
            model_hit = df[df["city"].isin(bt_cities)]["hit"].mean()
            st.metric("Our Model Hit", f"{model_hit:.0%}")
    with c4:
        st.metric("Avg Volume/Event", f"${mkt_df['total_volume'].mean():,.0f}")

    c1, c2 = st.columns(2)

    with c1:
        st.subheader("Model vs Market by City")
        compare_rows = []
        for city in mkt_cities:
            city_mkt = mkt_df[mkt_df["city"] == city]
            n = len(city_mkt)
            vol_hit = int(city_mkt["vol_fav_correct"].sum())
            vol_bias = city_mkt["vol_wtd_bias"].mean()

            row = {
                "City": city,
                "Events": n,
                "Crowd Hit": f"{vol_hit}/{n} ({vol_hit / n:.0%})",
                "Crowd Bias": f"{vol_bias:+.1f}°F",
                "Model Hit": "",
                "Model MAE": "",
            }

            if city in selected_cities:
                city_bt = df[df["city"] == city]
                if not city_bt.empty:
                    row["Model Hit"] = f"{city_bt['hit'].mean():.0%}"
                    row["Model MAE"] = _fmt_temp(city_bt["abs_error"].mean(), city)

            compare_rows.append(row)

        if compare_rows:
            st.dataframe(pd.DataFrame(compare_rows), use_container_width=True, hide_index=True)

    with c2:
        st.subheader("Crowd Hit Rate by City")
        city_hit = mkt_df.groupby("city")["vol_fav_correct"].agg(["mean", "count"]).reset_index()
        city_hit.columns = ["City", "Hit Rate", "Events"]
        city_hit = city_hit.sort_values("Hit Rate", ascending=True)
        st.bar_chart(city_hit, x="City", y="Hit Rate")

    # Volume detail
    with st.expander(f"Event-by-Event ({n_events:,} events)"):
        display = mkt_df[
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
        display["total_volume"] = display["total_volume"].map(lambda x: f"${x:,.0f}")
        display["vol_wtd_bias"] = display["vol_wtd_bias"].map(lambda x: f"{x:+.1f}°F")
        display.columns = ["Date", "City", "Vol Fav", "Actual", "Hit?", "Bias", "Volume"]
        st.dataframe(
            display.sort_values("Date", ascending=False), use_container_width=True, hide_index=True
        )
else:
    st.info("No market volume data. Run: `python -m scripts.backfill_market_history`")

# ── Section 6: Simulated P&L ────────────────────────────────────────

st.header("Simulated Trading Performance")
st.warning(
    "**Simulated only** — uses estimated market prices (not real Polymarket prices). "
    "Actual edge depends on market efficiency. Dry-run P&L is the real validation."
)
st.caption(
    f"${SIM_BET_SIZE:.0f} flat bets, ${BANKROLL:,.0f} bankroll, "
    f"{SIM_MAX_DAILY / BANKROLL:.0%} max daily, "
    f"{SIM_SLIPPAGE_PCT:.0%} slippage, {SIM_MAX_PER_DATE} per city-date, "
    f"market ≈ clim + 70% model edge"
)

sim_rows = []
daily_deployed = {}
date_city_counts = {}

sorted_results = sorted(results, key=lambda r: (r["date"], r["lead_hours"], r["city"]))

for r in sorted_results:
    actual_bucket = r["actual_bucket"]
    date = r["date"]
    city = r["city"]

    best = None
    best_abs_edge = 0

    for label, model_p in r["bucket_probs"].items():
        clim_p = r["clim_probs"].get(label, 0)
        edge = model_p - clim_p
        min_edge = {0: 0.08, 24: 0.05, 48: 0.03, 72: 0.03}.get(r["lead_hours"], 0.05)

        if abs(edge) < min_edge:
            continue

        if edge > 0:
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
            best = {"label": label, "edge": edge, "entry_price": entry_price, "won": won}

    if best is None:
        continue

    if daily_deployed.get(date, 0) + SIM_BET_SIZE > SIM_MAX_DAILY:
        continue
    pos_key = (date, city)
    if date_city_counts.get(pos_key, 0) >= SIM_MAX_PER_DATE:
        continue

    eff_entry = min(best["entry_price"] * (1 + SIM_SLIPPAGE_PCT), 0.99)
    slippage = (eff_entry - best["entry_price"]) * (SIM_BET_SIZE / eff_entry)
    shares = SIM_BET_SIZE / eff_entry
    payout = shares if best["won"] else 0
    pnl = payout - SIM_BET_SIZE
    if pnl > 0:
        pnl *= 0.98  # 2% fee

    daily_deployed[date] = daily_deployed.get(date, 0) + SIM_BET_SIZE
    date_city_counts[pos_key] = date_city_counts.get(pos_key, 0) + 1

    sim_rows.append(
        {
            "city": city,
            "date": date,
            "lead": f"D-{r['lead_hours'] // 24}",
            "bucket": best["label"],
            "side": "YES" if best["edge"] > 0 else "NO",
            "edge": round(best["edge"], 4),
            "entry": round(best["entry_price"], 3),
            "eff_entry": round(eff_entry, 3),
            "slippage": round(slippage, 2),
            "bet": SIM_BET_SIZE,
            "won": best["won"],
            "pnl": round(pnl, 2),
        }
    )

if sim_rows:
    sim_df = pd.DataFrame(sim_rows)
    total_pnl = sim_df["pnl"].sum()
    total_bet = sim_df["bet"].sum()
    total_slippage = sim_df["slippage"].sum()
    win_rate = sim_df["won"].mean()
    n_trades = len(sim_df)

    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        st.metric("Sim P&L", f"${total_pnl:+,.2f}")
    with c2:
        st.metric("Wagered", f"${total_bet:,.0f}")
    with c3:
        roi = total_pnl / total_bet * 100 if total_bet else 0
        st.metric("ROI", f"{roi:+.1f}%")
    with c4:
        st.metric("Win Rate", f"{win_rate:.0%} ({n_trades})")
    with c5:
        st.metric("Slippage", f"-${total_slippage:,.2f}")

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("P&L by City")
        cpnl = (
            sim_df.groupby("city")
            .agg(pnl=("pnl", "sum"), trades=("pnl", "count"), wr=("won", "mean"))
            .reset_index()
            .sort_values("pnl", ascending=False)
        )
        cpnl["Tier"] = cpnl["city"].map(_alloc_tier)
        cpnl_display = cpnl.copy()
        cpnl_display["pnl"] = cpnl_display["pnl"].map(lambda x: f"${x:+,.2f}")
        cpnl_display["wr"] = cpnl_display["wr"].map(lambda x: f"{x:.0%}")
        cpnl_display.columns = ["City", "P&L", "Trades", "Win Rate", "Tier"]
        st.dataframe(
            cpnl_display[["City", "Tier", "Trades", "Win Rate", "P&L"]],
            use_container_width=True,
            hide_index=True,
        )

    with c2:
        st.subheader("P&L by Lead")
        lpnl = (
            sim_df.groupby("lead")
            .agg(pnl=("pnl", "sum"), trades=("pnl", "count"), wr=("won", "mean"))
            .reset_index()
        )
        lpnl["pnl"] = lpnl["pnl"].map(lambda x: f"${x:+,.2f}")
        lpnl["wr"] = lpnl["wr"].map(lambda x: f"{x:.0%}")
        lpnl.columns = ["Lead", "P&L", "Trades", "Win Rate"]
        st.dataframe(lpnl, use_container_width=True, hide_index=True)

    # YES vs NO
    st.subheader("P&L by Side")
    side_data = (
        sim_df.groupby("side")
        .agg(
            pnl=("pnl", "sum"), trades=("pnl", "count"), wr=("won", "mean"), wagered=("bet", "sum")
        )
        .reset_index()
    )
    side_data["roi"] = side_data.apply(
        lambda r: r["pnl"] / r["wagered"] * 100 if r["wagered"] > 0 else 0, axis=1
    )
    side_data["pnl"] = side_data["pnl"].map(lambda x: f"${x:+,.2f}")
    side_data["wr"] = side_data["wr"].map(lambda x: f"{x:.0%}")
    side_data["wagered"] = side_data["wagered"].map(lambda x: f"${x:,.0f}")
    side_data["roi"] = side_data["roi"].map(lambda x: f"{x:+.1f}%")
    side_data.columns = ["Side", "P&L", "Trades", "Win Rate", "Wagered", "ROI"]
    st.dataframe(side_data, use_container_width=True, hide_index=True)

    # Cumulative chart
    st.subheader("Cumulative P&L")
    cum = sim_df.sort_values("date").groupby("date")["pnl"].sum().cumsum()
    st.line_chart(cum)

    with st.expander("Trade Log (last 50)"):
        cols = ["date", "city", "lead", "bucket", "side", "edge", "entry", "bet", "won", "pnl"]
        st.dataframe(
            sim_df.sort_values("date", ascending=False).head(50)[cols],
            use_container_width=True,
            hide_index=True,
        )
else:
    st.info("No simulated trades above edge threshold.")

# ── Section 6b: Price-Path Exit Strategy Comparison ────────────────

st.header("Exit Strategy: TP/SL vs Hold-to-Resolution")
st.caption(
    "Uses real 10-min market snapshots to simulate intraday TP/SL exits. "
    "Compares active management vs holding to binary resolution. "
    "Data accumulates daily — rerun backtest to refresh."
)

_pp_conn = sqlite3.connect(config.DB_PATH)
_pp_conn.row_factory = sqlite3.Row

# Check how many resolved city-dates have snapshot data
_pp_check = _pp_conn.execute(
    """
    SELECT ms.city, ms.market_date, COUNT(DISTINCT ms.fetch_ts) as snaps
    FROM market_snapshots ms
    JOIN station_daily sd ON sd.date = ms.market_date
    WHERE sd.max_temp_f IS NOT NULL
    GROUP BY ms.city, ms.market_date
    HAVING snaps >= 10
    """
).fetchall()
_pp_conn.close()

n_pp_dates = len(_pp_check)
pp_cities = sorted(set(r["city"] for r in _pp_check)) if _pp_check else []

if n_pp_dates >= 3:
    try:
        from scripts.backtester import backtest_price_path_exits
        from scripts.backtester import load_results as _load_bt

        _bt_results = _load_bt()
        if selected_cities:
            _bt_results = [r for r in _bt_results if r["city"] in selected_cities]

        with st.spinner("Simulating TP/SL exits on price paths..."):
            pp_trades = backtest_price_path_exits(_bt_results, min_edge=0.05)

        if pp_trades:
            pp_df = pd.DataFrame(pp_trades)

            # Top-line comparison
            c1, c2, c3, c4, c5 = st.columns(5)
            total_exit = pp_df["exit_pnl"].sum()
            total_hold = pp_df["hold_pnl"].sum()
            exit_wr = (pp_df["exit_pnl"] > 0).mean()
            hold_wr = (pp_df["hold_pnl"] > 0).mean()

            with c1:
                st.metric("Trades", len(pp_df))
            with c2:
                st.metric("TP/SL P&L", f"${total_exit:+,.0f}")
            with c3:
                st.metric("Hold P&L", f"${total_hold:+,.0f}")
            with c4:
                diff = total_exit - total_hold
                st.metric(
                    "Difference", f"${diff:+,.0f}", delta=f"{'TP/SL' if diff > 0 else 'Hold'} wins"
                )
            with c5:
                st.metric("TP/SL Win%", f"{exit_wr:.0%}", delta=f"Hold: {hold_wr:.0%}")

            c1, c2 = st.columns(2)

            with c1:
                st.subheader("By Exit Type")
                et_data = (
                    pp_df.groupby("exit_type")
                    .agg(n=("exit_pnl", "count"), pnl=("exit_pnl", "sum"))
                    .reset_index()
                    .sort_values("pnl", ascending=False)
                )
                et_data["avg"] = et_data["pnl"] / et_data["n"]
                et_data["pnl"] = et_data["pnl"].map(lambda x: f"${x:+,.0f}")
                et_data["avg"] = et_data["avg"].map(lambda x: f"${x:+,.0f}")
                et_data.columns = ["Exit Type", "Trades", "P&L", "Avg"]
                st.dataframe(et_data, use_container_width=True, hide_index=True)

            with c2:
                st.subheader("By Side")
                side_pp = (
                    pp_df.groupby("side")
                    .agg(
                        n=("exit_pnl", "count"),
                        exit_pnl=("exit_pnl", "sum"),
                        hold_pnl=("hold_pnl", "sum"),
                    )
                    .reset_index()
                )
                side_pp["diff"] = side_pp["exit_pnl"] - side_pp["hold_pnl"]
                side_pp["exit_pnl"] = side_pp["exit_pnl"].map(lambda x: f"${x:+,.0f}")
                side_pp["hold_pnl"] = side_pp["hold_pnl"].map(lambda x: f"${x:+,.0f}")
                side_pp["diff"] = side_pp["diff"].map(lambda x: f"${x:+,.0f}")
                side_pp.columns = ["Side", "Trades", "TP/SL P&L", "Hold P&L", "Diff"]
                st.dataframe(side_pp, use_container_width=True, hide_index=True)

            # By city
            st.subheader("By City: Which Strategy Wins?")
            city_pp = (
                pp_df.groupby("city")
                .agg(
                    n=("exit_pnl", "count"),
                    exit_pnl=("exit_pnl", "sum"),
                    hold_pnl=("hold_pnl", "sum"),
                )
                .reset_index()
            )
            city_pp["diff"] = city_pp["exit_pnl"] - city_pp["hold_pnl"]
            city_pp["winner"] = city_pp["diff"].map(lambda x: "TP/SL" if x > 0 else "Hold")
            city_pp = city_pp.sort_values("diff", ascending=False)
            city_pp["exit_pnl"] = city_pp["exit_pnl"].map(lambda x: f"${x:+,.0f}")
            city_pp["hold_pnl"] = city_pp["hold_pnl"].map(lambda x: f"${x:+,.0f}")
            city_pp["diff"] = city_pp["diff"].map(lambda x: f"${x:+,.0f}")
            city_pp.columns = ["City", "Trades", "TP/SL P&L", "Hold P&L", "Diff", "Winner"]
            st.dataframe(city_pp, use_container_width=True, hide_index=True)

            # Cumulative comparison
            st.subheader("Cumulative P&L: TP/SL vs Hold")
            cum_df = pp_df.sort_values("date").copy()
            cum_df["TP/SL Cumulative"] = cum_df["exit_pnl"].cumsum()
            cum_df["Hold Cumulative"] = cum_df["hold_pnl"].cumsum()
            chart_data = (
                cum_df[["date", "TP/SL Cumulative", "Hold Cumulative"]].groupby("date").last()
            )
            st.line_chart(chart_data)

            with st.expander(f"Trade Detail ({len(pp_df)} trades)"):
                detail_cols = [
                    "city",
                    "date",
                    "side",
                    "bucket",
                    "entry_price",
                    "fair_value",
                    "exit_type",
                    "size_usd",
                    "exit_pnl",
                    "hold_pnl",
                    "pnl_diff",
                ]
                detail = pp_df[detail_cols].copy()
                detail["entry_price"] = detail["entry_price"].map(lambda x: f"${x:.2f}")
                detail["fair_value"] = detail["fair_value"].map(lambda x: f"${x:.2f}")
                detail["exit_pnl"] = detail["exit_pnl"].map(lambda x: f"${x:+,.0f}")
                detail["hold_pnl"] = detail["hold_pnl"].map(lambda x: f"${x:+,.0f}")
                detail["pnl_diff"] = detail["pnl_diff"].map(lambda x: f"${x:+,.0f}")
                detail.columns = [
                    "City",
                    "Date",
                    "Side",
                    "Bucket",
                    "Entry",
                    "Fair Value",
                    "Exit Type",
                    "Size",
                    "TP/SL P&L",
                    "Hold P&L",
                    "Diff",
                ]
                st.dataframe(
                    detail.sort_values("Date", ascending=False),
                    use_container_width=True,
                    hide_index=True,
                )
        else:
            st.info("No qualifying trades found. Need more snapshot data with model edge.")
    except Exception as e:
        st.error(f"Price-path backtest error: {e}")
else:
    st.info(
        f"Need more data: {n_pp_dates} resolved city-dates with snapshots "
        f"(minimum 3). Accumulating at ~6 city-dates/day."
    )

# ── Section 7: Probability Calibration ──────────────────────────────

st.header("Probability Calibration")
st.caption(
    "If model says 30% for a bucket, does it hit ~30%? Points near the diagonal = well calibrated."
)

cal_rows = []
for r in results:
    actual = r["actual_bucket"]
    for label, prob in r["bucket_probs"].items():
        cal_rows.append({"prob": prob, "hit": 1 if label == actual else 0, "city": r["city"]})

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
cal_df["bin"] = pd.cut(cal_df["prob"], bins=bins, labels=bin_labels, right=False)

rel = (
    cal_df.groupby("bin", observed=True)
    .agg(predicted=("prob", "mean"), actual=("hit", "mean"), n=("hit", "count"))
    .reset_index()
)
rel = rel[rel["n"] >= 20]

c1, c2 = st.columns(2)
with c1:
    chart = rel[["bin", "predicted", "actual"]].set_index("bin")
    chart.columns = ["Predicted", "Actual"]
    st.line_chart(chart)
    st.caption("Diagonal = perfect calibration")

with c2:
    rel_display = rel.copy()
    rel_display["predicted"] = rel_display["predicted"].map(lambda x: f"{x:.1%}")
    rel_display["actual"] = rel_display["actual"].map(lambda x: f"{x:.1%}")
    st.dataframe(
        rel_display.rename(
            columns={"bin": "Bin", "predicted": "Predicted", "actual": "Actual", "n": "N"}
        ),
        use_container_width=True,
        hide_index=True,
    )

with st.expander("Per-City Calibration"):
    for city in selected_cities:
        city_cal = cal_df[cal_df["city"] == city]
        city_rel = (
            city_cal.groupby("bin", observed=True)
            .agg(predicted=("prob", "mean"), actual=("hit", "mean"), n=("hit", "count"))
            .reset_index()
        )
        city_rel = city_rel[city_rel["n"] >= 10]
        if city_rel.empty:
            continue
        st.subheader(city)
        chart = city_rel[["bin", "predicted", "actual"]].set_index("bin")
        chart.columns = ["Predicted", "Actual"]
        st.line_chart(chart)

# ── Section 8: Error Analysis ────────────────────────────────────────

st.header("Error Analysis")

c1, c2 = st.columns(2)

with c1:
    st.subheader("Error Distribution")
    error_bins = pd.cut(df["error"], bins=np.arange(-12, 13, 1))
    error_counts = df.groupby(error_bins, observed=True).size().reset_index(name="count")
    error_counts["error"] = error_counts["error"].astype(str)
    st.bar_chart(error_counts, x="error", y="count")
    st.caption("Error = predicted − actual (°F). Positive = too warm.")

with c2:
    st.subheader("Bias by City")
    bias_data = df.groupby("city")["error"].mean().reset_index()
    bias_data.columns = ["City", "Bias (°F)"]
    bias_data = bias_data.sort_values("Bias (°F)")
    st.bar_chart(bias_data, x="City", y="Bias (°F)")

# MAE by lead
st.subheader("Accuracy by Lead")
lead_acc = []
for city in selected_cities:
    for lh in sorted(selected_leads):
        subset = df[(df["city"] == city) & (df["lead_hours"] == lh)]
        if subset.empty:
            continue
        lead_acc.append(
            {
                "City": city,
                "Lead": f"D-{lh // 24}",
                "MAE": _fmt_temp(subset["abs_error"].mean(), city),
                "Hit": f"{subset['hit'].mean():.0%}",
                "Bias": _fmt_bias(subset["error"].mean(), city),
                "Lift": f"{subset['prob_lift'].mean():+.1%}",
                "N": len(subset),
            }
        )

if lead_acc:
    st.dataframe(pd.DataFrame(lead_acc), use_container_width=True, hide_index=True)

# ── Section 9: Day-by-Day ───────────────────────────────────────────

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
    detail = df[detail_cols].copy()
    detail["lead_hours"] = detail["lead_hours"].map(lambda x: f"D-{x // 24}")
    detail = detail.rename(
        columns={
            "lead_hours": "Lead",
            "posterior_mean": "Predicted",
            "actual": "Actual",
            "actual_bucket": "Actual Bkt",
            "top_bucket": "Top Bkt",
            "model_prob_actual": "Model P",
            "clim_prob_actual": "Clim P",
            "prob_lift": "Lift",
        }
    )
    st.dataframe(
        detail.sort_values("date", ascending=False), use_container_width=True, hide_index=True
    )
