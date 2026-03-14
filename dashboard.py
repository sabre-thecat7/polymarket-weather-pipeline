"""
Polymarket Weather Trading Dashboard — Live Operations.

Sections:
  1. System Status (scheduler, pipeline, autoexec mode)
  2. Portfolio Overview (deployed capital, exposure, risk)
  3. City Grid (21 cities, tiers, model status, trade toggles)
  4. Active Signals (per-city tradeable dates + signal table)
  5. Open Positions (grouped by city with TP/SL)
  6. Dry-Run P&L (resolved orders, cumulative chart)
  7. Model Health (calibration, accuracy, bias, weights)

Usage:
    streamlit run dashboard.py
"""

import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime

import numpy as np
import pandas as pd
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402

st.set_page_config(
    page_title="Polymarket Weather Trading",
    page_icon="🌡️",
    layout="wide",
    initial_sidebar_state="collapsed",
)

US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]
INTL_CITIES = [c for c in config.CITIES if c not in US_CITIES]
ALL_CITIES = list(config.CITIES.keys())

# Staleness thresholds (minutes) — matches scheduler intervals
STALE_THRESHOLDS = {"forecast": 90, "ensemble": 420, "station": 90, "market": 45}

BANKROLL = config.BANKROLL


# ── DB helpers ───────────────────────────────────────────────────────


def _conn():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _toggle_trade_enabled(city, enabled):
    conn = _conn()
    try:
        existing = conn.execute(
            "SELECT city FROM calibration_state WHERE city = ?", [city]
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE calibration_state SET trade_enabled = ? WHERE city = ?",
                [1 if enabled else 0, city],
            )
        else:
            conn.execute(
                "INSERT INTO calibration_state (city, trade_enabled) VALUES (?, ?)",
                [city, 1 if enabled else 0],
            )
        conn.commit()
    finally:
        conn.close()


def _is_trade_enabled(city, cal_data):
    for c in cal_data:
        if c["city"] == city:
            db_val = c.get("trade_enabled")
            if db_val is not None:
                return bool(db_val)
            break
    return config.CITIES.get(city, {}).get("trade_enabled", False)


# ── Cached data loaders ─────────────────────────────────────────────


@st.cache_data(ttl=30)
def load_calibration_state():
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM calibration_state").fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


@st.cache_data(ttl=30)
def load_city_features():
    from models.bayesian_temp import BayesianTempModel

    features = {}
    for city_name in config.CITIES:
        try:
            m = BayesianTempModel(city=city_name)
            features[city_name] = m.detect_features()
        except Exception:
            features[city_name] = {}
    return features


@st.cache_data(ttl=15)
def load_collector_status():
    conn = _conn()
    try:
        collectors = {}
        for name in ["forecast", "ensemble", "station", "market"]:
            row = conn.execute(
                "SELECT ts, status, rows_inserted FROM collector_log "
                "WHERE collector = ? ORDER BY ts DESC LIMIT 1",
                [name],
            ).fetchone()
            if row:
                minutes = conn.execute(
                    "SELECT CAST((julianday('now') - julianday(?)) * 1440 AS INTEGER)",
                    [row["ts"]],
                ).fetchone()[0]
                collectors[name] = {
                    "ts": row["ts"],
                    "status": row["status"],
                    "rows": row["rows_inserted"],
                    "minutes_ago": minutes,
                }
            else:
                collectors[name] = {"status": "never", "minutes_ago": 99999}
        return collectors
    finally:
        conn.close()


@st.cache_data(ttl=15)
def load_positions():
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM positions WHERE status IN ('pending', 'open') "
            "ORDER BY city, market_date, bucket"
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


@st.cache_data(ttl=15)
def load_dry_pnl():
    conn = _conn()
    try:
        rows = conn.execute("SELECT * FROM order_log ORDER BY id").fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


@st.cache_data(ttl=15)
def load_resolved_positions():
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT p.market_date, p.city, p.bucket, p.side,
                   p.entry_price, p.shares, p.cost_basis, p.status,
                   e.exit_type, e.exit_price, e.pnl, e.ts as exit_ts
            FROM positions p
            LEFT JOIN exits e ON e.position_id = p.id
            WHERE p.status IN ('closed', 'resolved')
            ORDER BY e.ts DESC
            LIMIT 50
        """).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


@st.cache_data(ttl=15)
def load_autoexec_runs():
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT ts, collector, status, message, rows_inserted
            FROM collector_log
            WHERE collector LIKE 'autoexec_%'
            ORDER BY ts DESC LIMIT 20
        """).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


@st.cache_data(ttl=60)
def generate_city_signals(city, target_date, lead_hours):
    try:
        from models.signals import generate_signals

        return generate_signals(target_date, lead_hours, city=city)
    except Exception as e:
        return {"error": str(e)}


# ── Helpers ──────────────────────────────────────────────────────────


def _format_age(minutes):
    if minutes < 1:
        return "<1m"
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h {minutes % 60}m"
    return f"{minutes // 1440}d"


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


def _city_budget(city):
    return BANKROLL * _alloc_pct(city)


def _color_for_value(val, good_thresh, warn_thresh, invert=False):
    """Return CSS color. If invert=True, lower is better."""
    if invert:
        if val <= good_thresh:
            return "#22c55e"
        if val <= warn_thresh:
            return "#eab308"
        return "#ef4444"
    else:
        if val >= good_thresh:
            return "#22c55e"
        if val >= warn_thresh:
            return "#eab308"
        return "#ef4444"


def _pnl_color(val):
    if val > 0:
        return "#22c55e"
    if val < 0:
        return "#ef4444"
    return "#3b82f6"


# ── Section 1: System Status ────────────────────────────────────────


def render_header():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    st.title("Polymarket Weather Trading")
    st.caption(f"{len(ALL_CITIES)} cities | {now}")

    collectors = load_collector_status()
    c1, c2, c3, c4 = st.columns(4)

    with c1:
        result = subprocess.run(
            ["pgrep", "-f", "scheduler.py"],
            capture_output=True,
            text=True,
            check=False,
        )
        pids = [p for p in result.stdout.strip().split("\n") if p]
        if pids:
            st.metric("Scheduler", "Running", delta=f"PID {pids[0]}")
        else:
            st.metric("Scheduler", "STOPPED", delta="Not running", delta_color="inverse")

    with c2:
        mode = os.environ.get("AUTOEXEC_MODE", "dry").upper()
        st.metric("Autoexec Mode", mode)

    with c3:
        stale = sum(
            1
            for name, c in collectors.items()
            if c.get("minutes_ago", 99999) > STALE_THRESHOLDS.get(name, 120)
        )
        if stale == 0:
            st.metric("Pipeline", "Healthy", delta="All fresh")
        else:
            st.metric("Pipeline", f"{stale} Stale", delta=f"{stale} behind", delta_color="inverse")

    with c4:
        positions = load_positions()
        total_deployed = sum(p.get("cost_basis", 0) for p in positions)
        max_exposure = BANKROLL * 0.40
        pct = total_deployed / max_exposure * 100 if max_exposure else 0
        st.metric(
            "Exposure",
            f"${total_deployed:,.0f} / ${max_exposure:,.0f}",
            delta=f"{pct:.0f}% used",
            delta_color="normal" if pct < 80 else "inverse",
        )


# ── Section 2: Pipeline Detail ──────────────────────────────────────


def render_pipeline():
    with st.expander("Pipeline Status", expanded=False):
        collectors = load_collector_status()
        cols = st.columns(len(collectors))
        for col, (name, info) in zip(cols, collectors.items()):
            with col:
                age = _format_age(info.get("minutes_ago", 99999))
                ok = info.get("status") == "ok"
                threshold = STALE_THRESHOLDS.get(name, 120)
                is_stale = info.get("minutes_ago", 99999) > threshold
                st.metric(
                    name.capitalize(),
                    age + " ago",
                    delta=(f"{info.get('rows', 0)} rows" if ok else "ERROR"),
                    delta_color="normal" if ok and not is_stale else "inverse",
                )
                if is_stale:
                    st.caption(f"Threshold: {threshold}m")


# ── Section 3: City Grid ────────────────────────────────────────────


def render_city_grid():
    st.header("City Overview")

    cal_data = load_calibration_state()
    features = load_city_features()

    # Summary by tier
    tier_counts = {"T1": 0, "T2": 0, "T3": 0, "T4": 0}
    tier_budget = {"T1": 0, "T2": 0, "T3": 0, "T4": 0}
    for city in ALL_CITIES:
        t = _alloc_tier(city)
        tier_counts[t] += 1
        tier_budget[t] += _city_budget(city)

    tc = st.columns(4)
    for i, (tier, count) in enumerate(tier_counts.items()):
        with tc[i]:
            st.metric(tier, f"{count} cities", delta=f"${tier_budget[tier]:,.0f} budget")

    # City cards
    for label, city_list in [("US Cities", US_CITIES), ("International Cities", INTL_CITIES)]:
        st.subheader(label)
        for row_start in range(0, len(city_list), 6):
            row_cities = city_list[row_start : row_start + 6]
            cols = st.columns(6)
            for i, city_name in enumerate(row_cities):
                cal = next((c for c in cal_data if c["city"] == city_name), None)
                feat = features.get(city_name, {})
                with cols[i]:
                    _render_city_card(city_name, cal, feat, cal_data)


def _render_city_card(city_name, cal, feat, cal_data):
    tier = _alloc_tier(city_name)
    alloc = _alloc_pct(city_name)
    enabled = _is_trade_enabled(city_name, cal_data)

    # Status icon
    has_model = cal is not None and feat.get("can_fit")
    if has_model and enabled:
        icon = "🟢"
    elif has_model:
        icon = "🟡"
    elif feat.get("nwp"):
        icon = "🔵"
    else:
        icon = "⚪"

    st.markdown(f"**{icon} {city_name}**")
    st.caption(f"{tier} · {alloc:.0%} · ${_city_budget(city_name):,.0f}")

    if has_model:
        new_val = st.toggle("Trade", value=enabled, key=f"trade_{city_name}")
        if new_val != enabled:
            _toggle_trade_enabled(city_name, new_val)
            st.cache_data.clear()
            st.rerun()

    if cal:
        std_by_lead = json.loads(cal.get("residual_std_by_lead", "{}") or "{}")
        sigma_d0 = std_by_lead.get("0", cal.get("residual_std", 0))
        rb = json.loads(cal.get("rolling_bias", "{}") or "{}")
        avg_bias = np.mean(list(rb.values())) if rb else 0
        delta_icon = "✓" if cal.get("delta_calibrated") else "prior"
        n = cal.get("n_samples", 0)

        st.markdown(
            f"T{cal.get('tier', '?')} · N={n} · σ₀={sigma_d0:.1f}  \n"
            f"δ={cal.get('delta', 0):.3f} ({delta_icon}) · bias={avg_bias:+.1f}°F"
        )
    else:
        nwp = feat.get("nwp_rows", 0)
        actuals = feat.get("actuals_count", 0)
        can_fit = feat.get("can_fit", False)
        st.markdown(
            f"NWP: {nwp:,} · Actuals: {actuals}/{config.MIN_CALIBRATION_SAMPLES}  \n"
            f"Can fit: {'Yes' if can_fit else 'No'}"
        )


# ── Section 4: Active Signals ───────────────────────────────────────


def render_signals():
    st.header("Active Signals")

    from trading.autoexec import EDGE_BY_LEAD, get_tradeable_dates

    cal_data = load_calibration_state()
    trade_cities = [name for name in ALL_CITIES if _is_trade_enabled(name, cal_data)]

    if not trade_cities:
        st.info("No cities with trading enabled.")
        return

    tabs = st.tabs(trade_cities)
    for tab, city in zip(tabs, trade_cities):
        with tab:
            _render_city_signals(city, EDGE_BY_LEAD, get_tradeable_dates)


def _render_city_signals(city, edge_by_lead, get_tradeable_dates_fn):
    dates = get_tradeable_dates_fn(city=city)
    if not dates:
        st.warning(f"No tradeable dates for {city}")
        return

    lead_cols = st.columns(len(dates))
    for col, d in zip(lead_cols, dates):
        target = d["market_date"]
        lead = d["lead_hours"]
        min_edge = edge_by_lead.get(lead, 0.08)

        with col:
            st.subheader(f"{d['lead_label']} — {target}")
            st.caption(f"Min edge: {min_edge:.0%}")

            result = generate_city_signals(city, target, lead)
            if "error" in result:
                st.error(result["error"])
                continue

            mi = result.get("model_info", {})
            st.metric(
                "Forecast",
                f"{mi.get('posterior_mean', 0):.1f}°F",
                delta=f"± {mi.get('posterior_std', 0):.1f}°F",
                delta_color="off",
            )

            spread = mi.get("ensemble_spread")
            if spread:
                st.caption(f"Spread: {spread:.1f}°F · σ×{mi.get('sigma_scaling', 1.0):.2f}")
            bias_corr = mi.get("bias_correction", 0)
            if bias_corr:
                st.caption(f"Bias correction: {bias_corr:+.1f}°F")

            signals = result.get("signals", [])
            actionable = [
                s for s in signals if s["side"] in ("YES", "NO") and abs(s["edge"]) >= min_edge
            ]
            if actionable:
                sig_df = pd.DataFrame(
                    [
                        {
                            "Bucket": s["bucket"],
                            "Model": f"{s['our_prob']:.0%}",
                            "Mkt": f"{s['mkt_prob']:.0%}",
                            "Edge": f"{s['edge']:+.1%}",
                            "Side": s["side"],
                            "$": f"${s['size_usd']:.0f}",
                            "Tier": s["tier"],
                        }
                        for s in actionable
                    ]
                )
                st.dataframe(sig_df, use_container_width=True, hide_index=True)
            else:
                st.caption("No signals above threshold")

    # Portfolio gauge for this city
    st.divider()
    positions = load_positions()
    city_positions = [p for p in positions if p.get("city") == city]
    deployed = sum(p.get("cost_basis", 0) for p in city_positions)
    budget = _city_budget(city)
    remaining = budget - deployed

    c1, c2, c3 = st.columns(3)
    with c1:
        pct = deployed / budget * 100 if budget else 0
        st.metric(
            f"Budget ({_alloc_tier(city)} · {_alloc_pct(city):.0%})",
            f"${deployed:.2f} / ${budget:.0f}",
            delta=f"${remaining:.0f} remaining",
            delta_color="normal" if pct < 80 else "inverse",
        )
    with c2:
        st.metric("Open Positions", len(city_positions))
    with c3:
        n_models = len(config.CITIES[city].get("nwp_models", config.NWP_MODELS))
        st.metric("NWP Models", n_models)

    if city_positions:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Date": p["market_date"],
                        "Bucket": p["bucket"],
                        "Side": p["side"],
                        "Entry": f"{p['entry_price']:.2f}",
                        "Shares": f"{p['shares']:.0f}",
                        "Cost": f"${p['cost_basis']:.2f}",
                        "TP": f"{p['tp_price']:.2f}" if p.get("tp_price") else "—",
                        "SL": f"{p['sl_price']:.2f}" if p.get("sl_price") else "—",
                        "Status": p["status"],
                    }
                    for p in city_positions
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )


# ── Section 5a: Exit Strategy Comparison ───────────────────────────


SLIPPAGE_PCT = 0.02  # 2% slippage (half typical bid-ask spread)


def _simulate_exit_on_snapshots(order, snapshots, no_expiry=False):
    """Simulate TP/SL exit for a single dry-run order using snapshot prices.

    Critical: only uses snapshots AFTER order placement time to prevent
    look-ahead bias. Entry price is the order's recorded price + slippage.

    Args:
        no_expiry: If True, remaining shares exit at last snapshot price
            instead of binary resolution. Simulates selling before expiry.
    """
    from trading.risk import compute_initial_tp_sl, trailing_distance

    # order_log.price is TOKEN-SPECIFIC: YES price for YES, NO price for NO
    entry_raw = order["price"]
    side = order["side"]
    size = order["size_usd"]
    order_ts = order.get("ts", "")

    entry = entry_raw * (1 + SLIPPAGE_PCT)  # Slippage worsens entry
    entry = min(entry, 0.99)

    if entry < 0.01 or entry > 0.99:
        return None

    slippage_cost = entry - entry_raw

    # Fair value: entry + edge (edge is already signed correctly in order_log)
    edge = abs(order.get("edge") or 0.10)
    fair_value = min(entry + edge, 0.95)

    tp, sl = compute_initial_tp_sl(entry, fair_value, side)

    shares = size / entry if entry > 0 else 0
    if shares < 1:
        return None

    # Filter snapshots to only those AFTER order placement.
    # Normalize timestamps: order_log uses "YYYY-MM-DD HH:MM:SS",
    # market_snapshots uses "YYYY-MM-DDTHH:MM:SSZ". Replace space with T for comparison.
    order_ts_norm = order_ts.replace(" ", "T") if order_ts else ""
    post_entry = (
        [s for s in snapshots if s.get("fetch_ts", "").replace("Z", "") > order_ts_norm]
        if order_ts_norm
        else snapshots
    )
    if len(post_entry) < 3:
        return None

    trail_high = entry
    trail_sl = sl
    exit_type = "hold"
    remaining_shares = shares
    exit_pnl = 0.0
    partial_exits = 0
    last_token_price = entry  # Track last valid price for no-expiry exit

    for snap in post_entry:
        bucket_price = snap.get("price")
        if bucket_price is None or bucket_price <= 0 or bucket_price >= 1.0:
            continue

        # Convert to our token price
        if side == "NO":
            token_price = 1.0 - bucket_price
        else:
            token_price = bucket_price

        last_token_price = token_price

        # SL check (before TP — protect capital first)
        # sl=0 means disabled (lotto tier)
        if sl and token_price <= trail_sl and remaining_shares > 0:
            # Apply slippage on exit too
            exit_p = token_price * (1 - SLIPPAGE_PCT)
            exit_pnl += (exit_p - entry) * remaining_shares
            remaining_shares = 0
            exit_type = "sl"
            break

        # TP check with partial exits
        if token_price >= tp and remaining_shares > 0:
            exit_p = token_price * (1 - SLIPPAGE_PCT)  # Slippage on sell
            if partial_exits == 0:
                # First TP: sell 75%, keep 25% as runners
                exit_shares = remaining_shares * 0.75
                exit_pnl += (exit_p - entry) * exit_shares
                remaining_shares -= exit_shares
                partial_exits += 1
                exit_type = "tp_partial"
                # Set runner targets
                tp = min(token_price + 0.10, 0.95)
                trail_sl = max(entry, trail_sl) if sl else 0  # Move SL to breakeven (if SL enabled)
            else:
                # Runner TP: exit remaining
                exit_pnl += (exit_p - entry) * remaining_shares
                remaining_shares = 0
                exit_type = "tp_full"
                break

        # Trailing stop update (only if SL enabled)
        if sl and token_price > trail_high:
            trail_high = token_price
            dist = trailing_distance(token_price)
            new_trail = trail_high - dist
            if new_trail > trail_sl:
                trail_sl = new_trail
            if token_price > entry + 0.05 and trail_sl < entry:
                trail_sl = entry  # Move SL to breakeven

    # Handle remaining shares
    hold_pnl = order.get("pnl", 0)
    if remaining_shares > 0:
        if no_expiry:
            # Exit at last snapshot price (sell before expiry) with slippage
            exit_p = last_token_price * (1 - SLIPPAGE_PCT)
            exit_pnl += (exit_p - entry) * remaining_shares
        else:
            # Resolution payout for remaining shares (binary outcome)
            won = order.get("won", 0)
            resolution_price = 1.0 if won else 0.0
            exit_pnl += (resolution_price - entry) * remaining_shares

    return {
        "city": order.get("city", "?"),
        "date": order["market_date"],
        "side": side,
        "bucket": order["bucket"],
        "entry_price": round(entry, 4),
        "size_usd": size,
        "exit_type": exit_type,
        "exit_pnl": round(exit_pnl, 2),
        "hold_pnl": round(hold_pnl, 2),
        "pnl_diff": round(exit_pnl - hold_pnl, 2),
        "slippage": round(slippage_cost * shares, 2),
    }


def _render_exit_strategy(resolved):
    """Render TP/SL vs Hold-to-Resolution comparison for dry-run orders.

    Shows three strategies:
      1. Hold to resolution (binary outcome)
      2. TP/SL with resolution (remaining shares resolve at 0/1)
      3. TP/SL no-expiry (remaining shares sell at last market price)

    Includes 2% slippage on all entries and exits.
    Lotto trades (<10¢ entry) have SL disabled per tier policy.
    """
    if not resolved or len(resolved) < 3:
        return

    from models.signals import _short_label

    st.subheader("Exit Strategy: TP/SL vs Hold")
    st.caption(
        f"Simulates TP/SL exits using real 10-min snapshots. "
        f"{SLIPPAGE_PCT:.0%} slippage on entry/exit. Lotto (<10¢) has no SL."
    )

    conn = _conn()
    try:
        # Pre-build a lookup: (city, date, short_bucket) -> list of snapshot prices
        snap_cache = {}
        all_snaps = conn.execute(
            """
            SELECT city, market_date, bucket_label, fetch_ts, yes_price
            FROM market_snapshots
            ORDER BY fetch_ts
            """
        ).fetchall()

        for s in all_snaps:
            short = _short_label(s["bucket_label"])
            key = (s["city"], s["market_date"], short)
            if key not in snap_cache:
                snap_cache[key] = []
            snap_cache[key].append({"fetch_ts": s["fetch_ts"], "price": s["yes_price"]})

        trades_expiry = []  # TP/SL with binary resolution for runners
        trades_no_expiry = []  # TP/SL with market exit for runners
        for order in resolved:
            city = order.get("city", "NYC")
            mdate = order["market_date"]
            bucket = order["bucket"]

            snap_list = snap_cache.get((city, mdate, bucket), [])

            # Need snapshots after order placement time
            order_ts = order.get("ts", "")
            order_ts_norm = order_ts.replace(" ", "T") if order_ts else ""
            post_entry = (
                [s for s in snap_list if s["fetch_ts"].replace("Z", "") > order_ts_norm]
                if order_ts_norm
                else snap_list
            )

            if len(post_entry) < 5:
                continue

            result_expiry = _simulate_exit_on_snapshots(order, snap_list, no_expiry=False)
            result_no_expiry = _simulate_exit_on_snapshots(order, snap_list, no_expiry=True)
            if result_expiry:
                trades_expiry.append(result_expiry)
            if result_no_expiry:
                trades_no_expiry.append(result_no_expiry)
    finally:
        conn.close()

    if len(trades_expiry) < 3:
        st.info(
            f"Need more data: {len(trades_expiry)} orders have snapshot coverage. "
            "Accumulating as snapshots are collected every 10 min."
        )
        return

    df = pd.DataFrame(trades_expiry)
    df_ne = pd.DataFrame(trades_no_expiry) if trades_no_expiry else pd.DataFrame()

    # Top-line: 3-strategy comparison
    c1, c2, c3, c4, c5 = st.columns(5)
    total_exit = df["exit_pnl"].sum()
    total_hold = df["hold_pnl"].sum()
    total_no_expiry = df_ne["exit_pnl"].sum() if len(df_ne) else 0
    total_slippage = df["slippage"].sum()

    with c1:
        st.metric("Trades", len(df))
    with c2:
        st.metric("Hold P&L", f"${total_hold:+,.2f}")
    with c3:
        st.metric("TP/SL (resolve)", f"${total_exit:+,.2f}")
    with c4:
        st.metric("TP/SL (no-expiry)", f"${total_no_expiry:+,.2f}")
    with c5:
        st.metric("Total Slippage", f"-${total_slippage:,.2f}")

    tab_type, tab_side, tab_city, tab_detail = st.tabs(
        ["By Exit Type", "By Side", "By City", "Trade Detail"]
    )

    with tab_type:
        et = (
            df.groupby("exit_type")
            .agg(
                n=("exit_pnl", "count"),
                pnl=("exit_pnl", "sum"),
                hold=("hold_pnl", "sum"),
                slip=("slippage", "sum"),
            )
            .reset_index()
            .sort_values("pnl", ascending=False)
        )
        et["avg"] = et["pnl"] / et["n"]
        et_display = et.copy()
        et_display["pnl"] = et_display["pnl"].map(lambda x: f"${x:+,.2f}")
        et_display["hold"] = et_display["hold"].map(lambda x: f"${x:+,.2f}")
        et_display["avg"] = et_display["avg"].map(lambda x: f"${x:+,.2f}")
        et_display["slip"] = et_display["slip"].map(lambda x: f"-${x:,.2f}")
        et_display.columns = ["Exit Type", "Trades", "TP/SL P&L", "Hold P&L", "Avg", "Slippage"]
        st.dataframe(et_display, use_container_width=True, hide_index=True)

    with tab_side:
        # Build side comparison with all 3 strategies
        rows = []
        for side in ["YES", "NO"]:
            s_df = df[df["side"] == side]
            s_ne = df_ne[df_ne["side"] == side] if len(df_ne) else pd.DataFrame()
            if len(s_df) == 0:
                continue
            rows.append(
                {
                    "Side": side,
                    "Trades": len(s_df),
                    "Hold P&L": f"${s_df['hold_pnl'].sum():+,.2f}",
                    "TP/SL (resolve)": f"${s_df['exit_pnl'].sum():+,.2f}",
                    "TP/SL (no-expiry)": f"${s_ne['exit_pnl'].sum():+,.2f}" if len(s_ne) else "N/A",
                    "Slippage": f"-${s_df['slippage'].sum():,.2f}",
                }
            )
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    with tab_city:
        city_data = (
            df.groupby("city")
            .agg(
                n=("exit_pnl", "count"),
                exit_pnl=("exit_pnl", "sum"),
                hold_pnl=("hold_pnl", "sum"),
                slip=("slippage", "sum"),
            )
            .reset_index()
        )
        city_data["diff"] = city_data["exit_pnl"] - city_data["hold_pnl"]
        city_data["winner"] = city_data["diff"].map(lambda x: "TP/SL" if x > 0 else "Hold")
        city_data = city_data.sort_values("diff", ascending=False)
        cd = city_data.copy()
        cd["exit_pnl"] = cd["exit_pnl"].map(lambda x: f"${x:+,.2f}")
        cd["hold_pnl"] = cd["hold_pnl"].map(lambda x: f"${x:+,.2f}")
        cd["diff"] = cd["diff"].map(lambda x: f"${x:+,.2f}")
        cd["slip"] = cd["slip"].map(lambda x: f"-${x:,.2f}")
        cd.columns = ["City", "Trades", "TP/SL P&L", "Hold P&L", "Slippage", "Diff", "Winner"]
        st.dataframe(cd, use_container_width=True, hide_index=True)

    with tab_detail:
        detail = df[
            [
                "city",
                "date",
                "side",
                "bucket",
                "entry_price",
                "exit_type",
                "size_usd",
                "exit_pnl",
                "hold_pnl",
                "pnl_diff",
                "slippage",
            ]
        ].copy()
        detail["entry_price"] = detail["entry_price"].map(lambda x: f"${x:.2f}")
        detail["exit_pnl"] = detail["exit_pnl"].map(lambda x: f"${x:+,.2f}")
        detail["hold_pnl"] = detail["hold_pnl"].map(lambda x: f"${x:+,.2f}")
        detail["pnl_diff"] = detail["pnl_diff"].map(lambda x: f"${x:+,.2f}")
        detail["slippage"] = detail["slippage"].map(lambda x: f"-${x:.2f}")
        detail.columns = [
            "City",
            "Date",
            "Side",
            "Bucket",
            "Entry",
            "Exit Type",
            "Size",
            "TP/SL P&L",
            "Hold P&L",
            "Diff",
            "Slippage",
        ]
        st.dataframe(
            detail.sort_values("Date", ascending=False),
            use_container_width=True,
            hide_index=True,
        )


# ── Section 5: Dry-Run P&L ──────────────────────────────────────────


def render_dry_pnl():
    st.header("Dry-Run P&L")

    rows = load_dry_pnl()
    if not rows:
        st.info("No dry-run orders yet.")
        return

    resolved = [r for r in rows if r.get("resolved")]
    pending = len(rows) - len(resolved)

    if not resolved:
        st.info(f"{len(rows)} dry-run orders pending resolution.")
        return

    # Overall metrics
    wins = sum(1 for r in resolved if r.get("won"))
    losses = len(resolved) - wins
    total_pnl = sum(r["pnl"] for r in resolved)
    total_wagered = sum(r["size_usd"] for r in resolved)
    roi = (total_pnl / total_wagered * 100) if total_wagered > 0 else 0

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Total P&L", f"${total_pnl:+.2f}", delta=f"ROI: {roi:+.1f}%")
    with c2:
        wr = wins / len(resolved) if resolved else 0
        st.metric("Win Rate", f"{wr:.0%}", delta=f"{wins}W / {losses}L")
    with c3:
        st.metric("Wagered", f"${total_wagered:,.2f}")
    with c4:
        st.metric("Orders", f"{len(resolved)} / {len(rows)}", delta=f"{pending} pending")

    pending_orders = [r for r in rows if not r.get("resolved")]

    tab_city, tab_side, tab_recent, tab_pending = st.tabs(
        ["By City", "By Side", "Recent Orders", f"Pending ({len(pending_orders)})"]
    )

    with tab_city:
        _render_pnl_by_city(resolved)

    with tab_side:
        _render_pnl_by_side(resolved)

    with tab_recent:
        _render_recent_orders(resolved)

    with tab_pending:
        _render_pending_orders(pending_orders)

    # Cumulative P&L chart
    dates = sorted(set(r["market_date"] for r in resolved))
    if dates:
        cum = 0
        cum_data = []
        for d in dates:
            dpnl = sum(r["pnl"] for r in resolved if r["market_date"] == d)
            cum += dpnl
            cum_data.append({"Date": d, "Cumulative P&L ($)": round(cum, 2)})
        st.line_chart(pd.DataFrame(cum_data).set_index("Date"))

    # TP/SL exit strategy comparison
    _render_exit_strategy(resolved)


def _render_pnl_by_city(resolved):
    cities = sorted(set(r.get("city") or "NYC" for r in resolved))
    html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    for hdr in ["City", "Tier", "Trades", "W/L", "Win%", "P&L", "Wagered", "ROI"]:
        html += f'<th style="text-align:left; padding:6px 8px;">{hdr}</th>'
    html += "</tr>"

    for city in cities:
        cr = [r for r in resolved if (r.get("city") or "NYC") == city]
        cw = sum(1 for r in cr if r.get("won"))
        cl = len(cr) - cw
        cpnl = sum(r["pnl"] for r in cr)
        cwag = sum(r["size_usd"] for r in cr)
        croi = cpnl / cwag * 100 if cwag > 0 else 0
        color = _pnl_color(cpnl)

        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:4px 8px; font-weight:bold;">{city}</td>'
        html += f'<td style="padding:4px 8px; color:#94a3b8;">{_alloc_tier(city)} ({_alloc_pct(city):.0%})</td>'
        html += f'<td style="padding:4px 8px;">{len(cr)}</td>'
        html += f'<td style="padding:4px 8px;"><span style="color:#22c55e">{cw}W</span> / <span style="color:#ef4444">{cl}L</span></td>'
        html += f'<td style="padding:4px 8px;">{cw / len(cr):.0%}</td>'
        html += f'<td style="padding:4px 8px; color:{color}; font-weight:bold;">${cpnl:+.2f}</td>'
        html += f'<td style="padding:4px 8px;">${cwag:.2f}</td>'
        html += f'<td style="padding:4px 8px; color:{color}; font-weight:bold;">{croi:+.1f}%</td>'
        html += "</tr>"

    html += "</table>"
    st.markdown(html, unsafe_allow_html=True)


def _render_pnl_by_side(resolved):
    html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    for hdr in ["Side", "Trades", "W/L", "Win%", "P&L", "Wagered", "ROI"]:
        html += f'<th style="text-align:left; padding:6px 8px;">{hdr}</th>'
    html += "</tr>"

    for side in ["YES", "NO"]:
        sr = [r for r in resolved if r["side"] == side]
        if not sr:
            continue
        sw = sum(1 for r in sr if r.get("won"))
        sl = len(sr) - sw
        spnl = sum(r["pnl"] for r in sr)
        swag = sum(r["size_usd"] for r in sr)
        sroi = spnl / swag * 100 if swag > 0 else 0
        color = _pnl_color(spnl)

        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:4px 8px; font-weight:bold;">{side}</td>'
        html += f'<td style="padding:4px 8px;">{len(sr)}</td>'
        html += f'<td style="padding:4px 8px;"><span style="color:#22c55e">{sw}W</span> / <span style="color:#ef4444">{sl}L</span></td>'
        html += f'<td style="padding:4px 8px;">{sw / len(sr):.0%}</td>'
        html += f'<td style="padding:4px 8px; color:{color}; font-weight:bold;">${spnl:+.2f}</td>'
        html += f'<td style="padding:4px 8px;">${swag:.2f}</td>'
        html += f'<td style="padding:4px 8px; color:{color}; font-weight:bold;">{sroi:+.1f}%</td>'
        html += "</tr>"

    # Total row
    tw = sum(1 for r in resolved if r.get("won"))
    tl = len(resolved) - tw
    tpnl = sum(r["pnl"] for r in resolved)
    twag = sum(r["size_usd"] for r in resolved)
    troi = tpnl / twag * 100 if twag > 0 else 0
    color = _pnl_color(tpnl)

    html += '<tr style="border-top:2px solid #444; font-weight:bold;">'
    html += '<td style="padding:4px 8px;">TOTAL</td>'
    html += f'<td style="padding:4px 8px;">{len(resolved)}</td>'
    html += f'<td style="padding:4px 8px;"><span style="color:#22c55e">{tw}W</span> / <span style="color:#ef4444">{tl}L</span></td>'
    html += f'<td style="padding:4px 8px;">{tw / len(resolved):.0%}</td>'
    html += f'<td style="padding:4px 8px; color:{color};">${tpnl:+.2f}</td>'
    html += f'<td style="padding:4px 8px;">${twag:.2f}</td>'
    html += f'<td style="padding:4px 8px; color:{color};">{troi:+.1f}%</td>'
    html += "</tr></table>"
    st.markdown(html, unsafe_allow_html=True)


def _render_recent_orders(resolved):
    recent = list(reversed(resolved[-30:]))
    html = '<table style="width:100%; border-collapse:collapse; font-size:13px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    for hdr in ["Date", "City", "Side", "Bucket", "Price", "Size", "Result", "P&L", "Actual"]:
        html += f'<th style="text-align:left; padding:5px 6px;">{hdr}</th>'
    html += "</tr>"

    for r in recent:
        won = r.get("won")
        pnl_val = r.get("pnl", 0)
        color = _pnl_color(pnl_val)
        result_text = "WIN" if won else "LOSS"

        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:3px 6px;">{r["market_date"]}</td>'
        html += f'<td style="padding:3px 6px;">{r.get("city") or "NYC"}</td>'
        html += f'<td style="padding:3px 6px;">{r["side"]}</td>'
        html += f'<td style="padding:3px 6px;">{r["bucket"]}</td>'
        html += f'<td style="padding:3px 6px;">${r["price"]:.2f}</td>'
        html += f'<td style="padding:3px 6px;">${r["size_usd"]:.2f}</td>'
        html += f'<td style="padding:3px 6px; color:{color}; font-weight:bold;">{result_text}</td>'
        html += (
            f'<td style="padding:3px 6px; color:{color}; font-weight:bold;">${pnl_val:+.2f}</td>'
        )
        actual = f"{r['actual_temp']:.0f}°F" if r.get("actual_temp") else "—"
        html += f'<td style="padding:3px 6px;">{actual}</td>'
        html += "</tr>"

    html += "</table>"
    st.markdown(html, unsafe_allow_html=True)


def _render_pending_orders(pending):
    if not pending:
        st.info("No pending orders.")
        return

    # Group by market_date
    dates = sorted(set(r["market_date"] for r in pending))

    # Load latest snapshot prices for unrealized P&L
    conn = _conn()
    try:
        snap_prices = {}
        for r in pending:
            key = (r["city"], r["market_date"], r["bucket"])
            if key not in snap_prices:
                row = conn.execute(
                    """SELECT yes_price FROM market_snapshots
                       WHERE city = ? AND market_date = ?
                         AND bucket_label LIKE ?
                       ORDER BY fetch_ts DESC LIMIT 1""",
                    (r["city"], r["market_date"], f"%{r['bucket']}%"),
                ).fetchone()
                snap_prices[key] = row[0] if row else None
    finally:
        conn.close()

    total_size = sum(r["size_usd"] for r in pending)
    total_unrealized = 0
    enriched = []
    for r in pending:
        key = (r["city"], r["market_date"], r["bucket"])
        yes_px = snap_prices.get(key)
        if yes_px is not None:
            curr = yes_px if r["side"] == "YES" else round(1 - yes_px, 3)
            move = curr - r["price"]
            shares = r["size_usd"] / r["price"] if r["price"] > 0 else 0
            unrealized = shares * move
            total_unrealized += unrealized
        else:
            curr = None
            move = None
            unrealized = None
        enriched.append({**r, "curr": curr, "move": move, "unrealized": unrealized})

    c1, c2, c3 = st.columns(3)
    with c1:
        color = "normal" if total_unrealized >= 0 else "inverse"
        st.metric("Unrealized P&L", f"${total_unrealized:+,.0f}", delta_color=color)
    with c2:
        st.metric("Pending Orders", len(pending))
    with c3:
        st.metric("Capital Deployed", f"${total_size:,.0f}")

    for d in dates:
        day_orders = [r for r in enriched if r["market_date"] == d]
        day_pnl = sum(r["unrealized"] or 0 for r in day_orders)
        st.subheader(f"{d}  ({len(day_orders)} orders, ${day_pnl:+,.0f} unrealized)")

        html = '<table style="width:100%; border-collapse:collapse; font-size:13px;">'
        html += '<tr style="border-bottom:2px solid #444;">'
        for hdr in ["City", "Side", "Bucket", "Entry", "Current", "Move", "Size", "Unreal. P&L"]:
            html += f'<th style="text-align:left; padding:5px 6px;">{hdr}</th>'
        html += "</tr>"

        for r in sorted(day_orders, key=lambda x: (x["city"], x["bucket"])):
            if r["curr"] is not None:
                move_val = r["move"]
                color = (
                    "#4CAF50" if move_val > 0.005 else ("#F44336" if move_val < -0.005 else "#888")
                )
                curr_str = f"${r['curr']:.3f}"
                move_str = f"{move_val:+.3f}"
                upnl = r["unrealized"]
                upnl_str = f"${upnl:+,.0f}"
                upnl_color = "#4CAF50" if upnl > 0 else ("#F44336" if upnl < 0 else "#888")
            else:
                color = "#888"
                curr_str = "—"
                move_str = "—"
                upnl_str = "—"
                upnl_color = "#888"

            html += '<tr style="border-bottom:1px solid #333;">'
            html += f'<td style="padding:3px 6px;">{r.get("city", "")}</td>'
            html += f'<td style="padding:3px 6px;">{r["side"]}</td>'
            html += f'<td style="padding:3px 6px;">{r["bucket"]}</td>'
            html += f'<td style="padding:3px 6px;">${r["price"]:.3f}</td>'
            html += f'<td style="padding:3px 6px; color:{color};">{curr_str}</td>'
            html += f'<td style="padding:3px 6px; color:{color}; font-weight:bold;">{move_str}</td>'
            html += f'<td style="padding:3px 6px;">${r["size_usd"]:.0f}</td>'
            html += f'<td style="padding:3px 6px; color:{upnl_color}; font-weight:bold;">{upnl_str}</td>'
            html += "</tr>"

        html += "</table>"
        st.markdown(html, unsafe_allow_html=True)


# ── Section 6: Backtest Performance ─────────────────────────────────


def render_backtest():
    st.header("Backtest Performance")

    conn = _conn()
    try:
        check = conn.execute("SELECT COUNT(*) FROM backtest_results").fetchone()[0]
        if check == 0:
            st.info("No backtest results. Run: `python -m scripts.backtester`")
            return

        last_run = conn.execute("SELECT MAX(run_ts) FROM backtest_results").fetchone()[0]

        rows = conn.execute("""
            SELECT city, lead_hours,
                   COUNT(*) as n,
                   SUM(hit) as hits,
                   AVG(abs_error) as mae,
                   AVG(error) as bias,
                   AVG(prob_lift) as avg_lift
            FROM backtest_results
            GROUP BY city, lead_hours
            ORDER BY city, lead_hours
        """).fetchall()
    finally:
        conn.close()

    if not rows:
        return

    st.caption(f"Last backtest: {last_run[:16] if last_run else 'Never'} | {check:,} predictions")

    # Build data dict
    data = {}
    for r in rows:
        city, lead = r[0], r[1]
        if city not in data:
            data[city] = {}
        data[city][lead] = {"n": r[2], "hits": r[3], "mae": r[4], "bias": r[5], "lift": r[6]}

    # Sort by D-0 hit rate descending
    city_order = []
    for city in data:
        d0 = data[city].get(0)
        d0_hr = d0["hits"] / d0["n"] if d0 and d0["n"] > 0 else 0
        total_n = sum(d["n"] for d in data[city].values())
        total_hits = sum(d["hits"] for d in data[city].values())
        overall_hr = total_hits / total_n if total_n > 0 else 0
        city_order.append((city, d0_hr, overall_hr))
    city_order.sort(key=lambda x: x[1], reverse=True)

    # Hit rate table
    html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    html += '<th style="text-align:left; padding:6px 8px;">#</th>'
    html += '<th style="text-align:left; padding:6px 8px;">City</th>'
    html += '<th style="text-align:center; padding:6px 8px;">Tier</th>'
    for lh in [0, 24, 48]:
        html += f'<th style="text-align:center; padding:6px 8px;">D-{lh // 24}</th>'
    html += '<th style="text-align:center; padding:6px 8px; font-weight:bold;">All</th>'
    html += "</tr>"

    for i, (city, d0_hr, overall_hr) in enumerate(city_order):
        is_intl = city in INTL_CITIES
        region = "🌍" if is_intl else "🇺🇸"
        city_data = data.get(city, {})

        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:4px 8px; color:#888;">{i + 1}</td>'
        html += f'<td style="padding:4px 8px; font-weight:bold;">{region} {city}</td>'
        html += f'<td style="text-align:center; padding:4px 8px; color:#94a3b8; font-size:12px;">{_alloc_tier(city)} ({_alloc_pct(city):.0%})</td>'

        for lh in [0, 24, 48]:
            d = city_data.get(lh)
            if d and d["n"] > 0:
                hr = d["hits"] / d["n"]
                color = _color_for_value(hr, 0.65, 0.45)
                html += (
                    f'<td style="text-align:center; padding:4px 8px; '
                    f'color:{color}; font-weight:bold;">'
                    f'{hr:.0%} <span style="font-weight:normal; '
                    f'font-size:11px; color:#888;">({d["n"]})</span></td>'
                )
            else:
                html += '<td style="text-align:center; color:#666;">—</td>'

        ov_color = _color_for_value(overall_hr, 0.65, 0.45)
        html += f'<td style="text-align:center; padding:4px 8px; color:{ov_color}; font-weight:bold;">{overall_hr:.0%}</td>'
        html += "</tr>"

    html += "</table>"
    st.markdown(html, unsafe_allow_html=True)
    st.caption("Sorted by D-0 hit rate. Green ≥65% | Yellow ≥45% | Red <45%")


# ── Section 7: Model Health ─────────────────────────────────────────


def render_model_health():
    st.header("Model Health")

    cal_data = load_calibration_state()
    cal_data = [c for c in cal_data if c.get("n_samples", 0) > 0]
    if not cal_data:
        st.info("No fitted models yet.")
        return

    tab_cal, tab_acc, tab_bias, tab_wts = st.tabs(
        ["Calibration", "Accuracy", "Bias Drift", "Weights"]
    )

    with tab_cal:
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("δ Calibration Progress")
            for cal in cal_data:
                n = cal.get("delta_n", 0)
                target = config.MIN_CALIBRATION_SAMPLES
                pct = min(n / target, 1.0)
                if cal.get("delta_calibrated"):
                    st.success(f"**{cal['city']}**: δ={cal['delta']:.4f} (N={n})")
                else:
                    st.progress(
                        pct,
                        text=f"**{cal['city']}**: N={n}/{target} — δ={cal['delta']:.3f} (prior)",
                    )

        with c2:
            st.subheader("Dry-Run Days")
            conn = _conn()
            try:
                dry_runs = conn.execute(
                    "SELECT COUNT(DISTINCT DATE(ts)) FROM collector_log WHERE collector LIKE 'autoexec_%'"
                ).fetchone()[0]
            finally:
                conn.close()
            target_days = 14
            pct = min(dry_runs / target_days, 1.0)
            st.progress(pct, text=f"{dry_runs} / {target_days} days")
            if dry_runs >= target_days:
                st.success("Ready for live review")
            else:
                st.info(f"~{target_days - dry_runs} more days")

    with tab_acc:
        st.subheader("Residual σ by Lead (lower = better)")
        acc_rows = []
        for cal in cal_data:
            std_by_lead = json.loads(cal.get("residual_std_by_lead", "{}") or "{}")
            for lh_str, sigma in std_by_lead.items():
                acc_rows.append(
                    {"City": cal["city"], "Lead": f"D-{int(lh_str) // 24}", "σ (°F)": sigma}
                )
        if acc_rows:
            df = pd.DataFrame(acc_rows)
            st.bar_chart(df.pivot(index="Lead", columns="City", values="σ (°F)"))
            st.dataframe(
                df.pivot(index="City", columns="Lead", values="σ (°F)").style.format("{:.2f}"),
                use_container_width=True,
            )

    with tab_bias:
        st.subheader("Rolling Bias (last 30 days)")
        bias_rows = []
        for cal in cal_data:
            rb = json.loads(cal.get("rolling_bias", "{}") or "{}")
            rn = json.loads(cal.get("rolling_n", "{}") or "{}")
            for lh_str, bias in rb.items():
                n = rn.get(lh_str, 0)
                if n > 0:
                    bias_rows.append(
                        {
                            "City": cal["city"],
                            "Lead": f"D-{int(lh_str) // 24}",
                            "Bias (°F)": bias,
                            "N": n,
                        }
                    )
        if bias_rows:
            df = pd.DataFrame(bias_rows)
            avg = df.groupby("City")["Bias (°F)"].mean().reset_index()
            c1, c2 = st.columns(2)
            with c1:
                st.bar_chart(avg, x="City", y="Bias (°F)")
            with c2:
                st.dataframe(df, use_container_width=True, hide_index=True)

            # Flag active corrections
            active = df[(df["Bias (°F)"].abs() > 0.5) & (df["N"] >= 5)]
            if not active.empty:
                parts = ", ".join(
                    f"{r['City']} {r['Lead']} ({r['Bias (°F)']:+.2f}°F)"
                    for _, r in active.iterrows()
                )
                st.warning(f"Active corrections: {parts}")

    with tab_wts:
        st.subheader("NWP Model Weights by Lead")
        for cal in cal_data:
            coefs = json.loads(cal.get("regression_coefs", "{}") or "{}")
            beta = coefs.get("beta", {})
            gamma = coefs.get("gamma", {})
            if not beta:
                continue
            with st.expander(cal["city"]):
                weight_rows = []
                for m in beta:
                    b = beta[m]
                    g = gamma.get(m, 0)
                    for lh in [0, 24, 48]:
                        weight_rows.append(
                            {
                                "Model": m,
                                "Lead": f"D-{lh // 24}",
                                "Weight": b + g * (lh / 24),
                            }
                        )
                wdf = pd.DataFrame(weight_rows)
                pivot = wdf.pivot(index="Model", columns="Lead", values="Weight")
                st.dataframe(pivot.style.format("{:+.4f}"), use_container_width=True)
                st.caption(f"Intercept: {cal.get('intercept', 0):+.3f}")


# ── Section 8: Resolution Feed ──────────────────────────────────────


def render_resolutions():
    st.header("Resolution Feed")
    resolved = load_resolved_positions()

    if not resolved:
        st.subheader("Recent Autoexec Runs")
        runs = load_autoexec_runs()
        if runs:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Time": r["ts"][5:16] if r["ts"] else "?",
                            "Mode": r["collector"].replace("autoexec_", "").upper(),
                            "Status": r["status"],
                            "Orders": r["rows_inserted"],
                            "Details": r.get("message", ""),
                        }
                        for r in runs
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("No autoexec runs logged.")
        return

    html = '<table style="width:100%; border-collapse:collapse; font-size:14px;">'
    html += '<tr style="border-bottom:2px solid #444;">'
    for hdr in ["Date", "City", "Bucket", "Side", "Entry", "Exit", "P&L", "Type"]:
        html += f'<th style="text-align:left; padding:6px 8px;">{hdr}</th>'
    html += "</tr>"

    for r in resolved:
        pnl_val = r.get("pnl") or 0
        color = _pnl_color(pnl_val)
        html += '<tr style="border-bottom:1px solid #333;">'
        html += f'<td style="padding:4px 8px;">{r["market_date"]}</td>'
        html += f'<td style="padding:4px 8px;">{r["city"]}</td>'
        html += f'<td style="padding:4px 8px;">{r["bucket"]}</td>'
        html += f'<td style="padding:4px 8px;">{r["side"]}</td>'
        html += f'<td style="padding:4px 8px;">{r["entry_price"]:.2f}</td>'
        html += f'<td style="padding:4px 8px;">{r["exit_price"]:.2f if r.get("exit_price") else "—"}</td>'
        html += (
            f'<td style="padding:4px 8px; color:{color}; font-weight:bold;">${pnl_val:+.2f}</td>'
        )
        html += f'<td style="padding:4px 8px;">{r.get("exit_type", "—")}</td>'
        html += "</tr>"

    html += "</table>"
    st.markdown(html, unsafe_allow_html=True)


# ── Main ─────────────────────────────────────────────────────────────


def main():
    render_header()
    render_pipeline()
    st.divider()
    render_city_grid()
    st.divider()
    render_signals()
    st.divider()
    render_dry_pnl()
    st.divider()
    render_backtest()
    st.divider()
    render_model_health()
    st.divider()
    render_resolutions()

    with st.sidebar:
        if st.button("Refresh Data"):
            st.cache_data.clear()
            st.rerun()
        st.divider()
        st.caption("[Open Backtester](http://localhost:8502)")


if __name__ == "__main__":
    main()
