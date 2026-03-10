"""
Streamlit dashboard for Polymarket weather trading.

Usage:
    streamlit run dashboard.py
"""

import json
import os
import sqlite3
import subprocess
import sys

import numpy as np
import pandas as pd
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402

st.set_page_config(
    page_title="Polymarket Weather",
    page_icon="🌡️",
    layout="wide",
    initial_sidebar_state="collapsed",
)


# ── DB helpers ───────────────────────────────────────────────────────

def _conn():
    """Fresh DB connection."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _toggle_trade_enabled(city, enabled):
    """Write trade_enabled to calibration_state (DB runtime override)."""
    conn = _conn()
    try:
        # Upsert: update if exists, insert minimal row if not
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
    """Check trade_enabled: DB override > config default."""
    cal = next((c for c in cal_data if c["city"] == city), None)
    if cal and cal.get("trade_enabled") is not None:
        return bool(cal["trade_enabled"])
    return config.CITIES.get(city, {}).get("trade_enabled", False)


# ── Data loaders ─────────────────────────────────────────────────────

@st.cache_data(ttl=60)
def load_calibration_state():
    """Load all calibration_state rows."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM calibration_state ORDER BY city"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@st.cache_data(ttl=60)
def load_city_features():
    """Load data coverage counts per city."""
    conn = _conn()
    try:
        results = {}
        for city_name, city_cfg in config.CITIES.items():
            station = city_cfg["primary_station"]
            nwp = conn.execute(
                "SELECT COUNT(*) FROM nwp_forecasts "
                "WHERE city = ? AND high_f IS NOT NULL", [city_name]
            ).fetchone()[0]
            ensemble = conn.execute(
                "SELECT COUNT(*) FROM ensemble_forecasts WHERE city = ?",
                [city_name]
            ).fetchone()[0]
            actuals = conn.execute(
                "SELECT COUNT(*) FROM station_daily WHERE station = ? "
                "AND source IN ('iem', 'obs_rollup')", [station]
            ).fetchone()[0]
            era5 = conn.execute(
                "SELECT COUNT(*) FROM station_daily "
                "WHERE station = ? AND source = 'era5'",
                [f"{station}_ERA5"]
            ).fetchone()[0]
            hourly = conn.execute(
                "SELECT COUNT(*) FROM station_obs_hourly WHERE station = ?",
                [station]
            ).fetchone()[0]
            markets = conn.execute(
                "SELECT COUNT(DISTINCT market_date) FROM market_snapshots "
                "WHERE city = ? AND market_date >= date('now')", [city_name]
            ).fetchone()[0]
            can_fit = (
                nwp > 0
                and actuals >= config.MIN_CALIBRATION_SAMPLES
                and era5 > 0
            )
            results[city_name] = {
                "nwp": nwp, "ensemble": ensemble, "actuals": actuals,
                "era5": era5, "hourly": hourly, "markets": markets,
                "can_fit": can_fit,
            }
        return results
    finally:
        conn.close()


@st.cache_data(ttl=30)
def load_positions():
    """Load open/pending positions."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT * FROM positions "
            "WHERE status IN ('pending', 'open') "
            "ORDER BY city, market_date, bucket"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@st.cache_data(ttl=30)
def load_resolved_positions():
    """Load recently resolved/closed positions with exit info."""
    conn = _conn()
    try:
        rows = conn.execute("""
            SELECT p.city, p.market_date, p.bucket, p.side,
                   p.entry_price, p.shares, p.cost_basis, p.status,
                   e.exit_price, e.pnl, e.exit_type, e.ts as exit_ts
            FROM positions p
            LEFT JOIN exits e ON e.position_id = p.id
            WHERE p.status IN ('resolved', 'closed')
            ORDER BY p.market_date DESC
            LIMIT 20
        """).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@st.cache_data(ttl=60)
def load_collector_status():
    """Load latest status for each collector."""
    conn = _conn()
    try:
        collectors = {}
        for c in ["forecast", "ensemble", "station", "market"]:
            row = conn.execute(
                "SELECT ts, status, rows_inserted FROM collector_log "
                "WHERE collector = ? ORDER BY ts DESC LIMIT 1", [c]
            ).fetchone()
            if row:
                minutes = conn.execute(
                    "SELECT CAST((julianday('now') - julianday(?)) "
                    "* 1440 AS INTEGER)", [row["ts"]]
                ).fetchone()[0]
                collectors[c] = {
                    "ts": row["ts"], "status": row["status"],
                    "rows": row["rows_inserted"],
                    "minutes_ago": minutes,
                }
            else:
                collectors[c] = {
                    "status": "never", "minutes_ago": 99999, "rows": 0,
                }
        return collectors
    finally:
        conn.close()


@st.cache_data(ttl=30)
def load_autoexec_runs(limit=15):
    """Load recent autoexec run logs."""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT ts, collector, status, message, rows_inserted "
            "FROM collector_log WHERE collector LIKE 'autoexec_%' "
            "ORDER BY ts DESC LIMIT ?", [limit]
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@st.cache_data(ttl=30)
def load_dry_pnl():
    """Load dry-run P&L data from order_log."""
    conn = _conn()
    try:
        cols = {r[1] for r in conn.execute(
            "PRAGMA table_info(order_log)").fetchall()}
        if "resolved" not in cols or "pnl" not in cols:
            return None

        rows = conn.execute("""
            SELECT market_date, bucket, side, price, size_usd, city,
                   edge, lead_hours, resolved, won, pnl, actual_temp
            FROM order_log
            WHERE status = 'dry_run'
            ORDER BY market_date, city
        """).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@st.cache_data(ttl=30)
def generate_city_signals(city, target_date, lead_hours):
    """Generate signals for a city/date/lead."""
    try:
        from models.signals import generate_signals  # noqa: E402
        return generate_signals(target_date, lead_hours, city=city)
    except Exception as exc:
        return {"error": str(exc)}


# ── Helpers ──────────────────────────────────────────────────────────

def _city_status(city_name, cal_data, features):
    """Return (status_key, icon) for a city."""
    cal = next((c for c in cal_data if c["city"] == city_name), None)
    feat = features.get(city_name, {})
    enabled = _is_trade_enabled(city_name, cal_data)
    mode = os.environ.get("AUTOEXEC_MODE", "dry").lower()

    if enabled and mode == "live":
        return "live", "🟢"
    if enabled and mode == "dry":
        return "dry_run", "⚫"
    if cal and feat.get("can_fit"):
        return "model_ready", "🟡"
    return "collecting", "🔴"


STATUS_LABELS = {
    "live": "Live Trading",
    "dry_run": "Dry Run",
    "model_ready": "Model Ready",
    "collecting": "Collecting",
}


def _format_age(minutes):
    """Human-readable age string."""
    if minutes < 0:
        return "future?"
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h {minutes % 60}m"
    return f"{minutes // 1440}d"


# ── Sections ─────────────────────────────────────────────────────────

def render_header():
    """System status bar."""
    collectors = load_collector_status()
    c1, c2, c3, c4 = st.columns([3, 2, 2, 2])

    with c1:
        st.title("🌡️ Weather Trading")
        from datetime import datetime
        st.caption(
            f"Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )

    with c2:
        result = subprocess.run(
            ["pgrep", "-f", "scheduler.py"],
            capture_output=True, text=True, check=False,
        )
        pids = [p for p in result.stdout.strip().split("\n") if p]
        if pids:
            st.metric("Scheduler", "Running", delta=f"PID {pids[0]}")
        else:
            st.metric(
                "Scheduler", "STOPPED",
                delta="Not running", delta_color="inverse",
            )

    with c3:
        mode = os.environ.get("AUTOEXEC_MODE", "dry").upper()
        st.metric("Autoexec Mode", mode)

    with c4:
        # Per-collector staleness thresholds (matches scheduler intervals)
        stale_thresholds = {
            "forecast": 90, "ensemble": 420,
            "station": 90, "market": 45,
        }
        stale = sum(
            1 for name, c in collectors.items()
            if c.get("minutes_ago", 99999) > stale_thresholds.get(name, 120)
        )
        if stale == 0:
            st.metric(
                "Pipeline", "Healthy", delta="All collectors fresh",
            )
        else:
            st.metric(
                "Pipeline", f"{stale} Stale",
                delta=f"{stale} collectors behind",
                delta_color="inverse",
            )


def render_city_overview():
    """City cards with trade toggle."""
    st.header("City Overview")

    cal_data = load_calibration_state()
    features = load_city_features()

    us_cities = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]
    intl_cities = [c for c in config.CITIES if c not in us_cities]

    # Trade toggles
    cols = st.columns(len(us_cities))
    for i, city_name in enumerate(us_cities):
        cal = next(
            (c for c in cal_data if c["city"] == city_name), None
        )
        feat = features.get(city_name, {})
        status, icon = _city_status(city_name, cal_data, features)
        enabled = _is_trade_enabled(city_name, cal_data)

        with cols[i]:
            st.subheader(f"{icon} {city_name}")
            st.caption(STATUS_LABELS.get(status, status))

            # Trade toggle (only for fitted cities)
            has_model = cal is not None and feat.get("can_fit")
            if has_model:
                new_val = st.toggle(
                    "Trade Enabled",
                    value=enabled,
                    key=f"trade_{city_name}",
                )
                if new_val != enabled:
                    _toggle_trade_enabled(city_name, new_val)
                    st.cache_data.clear()
                    st.rerun()

            if cal:
                std_by_lead = json.loads(
                    cal.get("residual_std_by_lead", "{}")
                )
                sigma_d0 = std_by_lead.get(
                    "0", cal.get("residual_std", 0)
                )
                sigma_d2 = std_by_lead.get(
                    "48", cal.get("residual_std", 0)
                )
                rb = json.loads(cal.get("rolling_bias", "{}"))
                avg_bias = (
                    np.mean(list(rb.values())) if rb else 0
                )
                delta_icon = (
                    "✅" if cal.get("delta_calibrated") else "(prior)"
                )

                st.markdown(f"""
| | |
|:--|--:|
| **Tier** | {cal['tier']} |
| **Samples** | {cal['n_samples']} |
| **σ(D-0)** | {sigma_d0:.2f}°F |
| **σ(D-2)** | {sigma_d2:.2f}°F |
| **δ** | {cal['delta']:.3f} {delta_icon} |
| **Bias** | {avg_bias:+.1f}°F |
""")
            else:
                st.markdown(f"""
| | |
|:--|--:|
| **NWP rows** | {feat.get('nwp', 0):,} |
| **Actuals** | {feat.get('actuals', 0)} / {config.MIN_CALIBRATION_SAMPLES} |
| **ERA5** | {feat.get('era5', 0):,} |
| **Can fit** | {'✅' if feat.get('can_fit') else '❌'} |
""")

    # International cities
    with st.expander(
        f"International Cities ({len(intl_cities)})", expanded=False
    ):
        intl_rows = []
        for city_name in intl_cities:
            cfg = config.CITIES[city_name]
            feat = features.get(city_name, {})
            intl_rows.append({
                "City": city_name,
                "Models": len(cfg.get("nwp_models", config.NWP_MODELS)),
                "NWP": feat.get("nwp", 0),
                "Ensemble": feat.get("ensemble", 0),
                "Actuals": feat.get("actuals", 0),
                "ERA5": feat.get("era5", 0),
                "Markets": feat.get("markets", 0),
            })
        st.dataframe(
            pd.DataFrame(intl_rows),
            use_container_width=True, hide_index=True,
        )


def render_active_trading():
    """Signals and positions for trade-enabled cities."""
    st.header("Active Trading")

    from trading.autoexec import EDGE_BY_LEAD, get_tradeable_dates

    cal_data = load_calibration_state()
    trade_cities = [
        name for name in config.CITIES
        if _is_trade_enabled(name, cal_data)
    ]

    if not trade_cities:
        st.info("No cities with trading enabled. Toggle above to activate.")
        return

    tabs = st.tabs(trade_cities)
    for tab, city in zip(tabs, trade_cities):
        with tab:
            _render_city_signals(city, EDGE_BY_LEAD, get_tradeable_dates)


def _render_city_signals(city, edge_by_lead, get_tradeable_dates_fn):
    """Render signals for one city."""
    dates = get_tradeable_dates_fn(city=city)
    if not dates:
        st.warning(f"No tradeable dates for {city}")
        return

    # D-2, D-1, D-0 columns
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
                st.caption(
                    f"Spread: {spread:.1f}°F | "
                    f"σ×{mi.get('sigma_scaling', 1.0):.2f}"
                )
            bias_corr = mi.get("bias_correction", 0)
            if bias_corr:
                st.caption(f"Bias correction: {bias_corr:+.1f}°F")

            # Actionable signals
            signals = result.get("signals", [])
            actionable = [
                s for s in signals
                if s["side"] in ("YES", "NO")
                and abs(s["edge"]) >= min_edge
            ]
            if actionable:
                df = pd.DataFrame([{
                    "Bucket": s["bucket"],
                    "Model%": f"{s['our_prob']:.0%}",
                    "Mkt%": f"{s['mkt_prob']:.0%}",
                    "Edge": f"{s['edge']:+.1%}",
                    "Side": s["side"],
                    "$": f"${s['size_usd']:.2f}",
                    "Tier": s["tier"],
                } for s in actionable])
                st.dataframe(
                    df, use_container_width=True, hide_index=True,
                )
            else:
                st.caption("No signals above threshold")

    # Portfolio gauge
    st.divider()
    positions = load_positions()
    city_positions = [p for p in positions if p.get("city") == city]
    deployed = sum(p.get("cost_basis", 0) for p in city_positions)
    max_exposure = 25.0

    c1, c2, c3 = st.columns(3)
    with c1:
        pct = deployed / max_exposure * 100 if max_exposure else 0
        st.metric(
            "Deployed", f"${deployed:.2f}",
            delta=f"{pct:.0f}% of ${max_exposure:.0f}",
        )
    with c2:
        conn = _conn()
        try:
            today_pnl = conn.execute(
                "SELECT COALESCE(SUM(pnl), 0) FROM exits "
                "WHERE ts >= date('now')"
            ).fetchone()[0]
        finally:
            conn.close()
        delta_label = (
            "profit" if today_pnl > 0
            else ("loss" if today_pnl < 0 else "flat")
        )
        st.metric(
            "Today P&L", f"${today_pnl:.2f}",
            delta=delta_label,
            delta_color="normal" if today_pnl >= 0 else "inverse",
        )
    with c3:
        st.metric("Open Positions", len(city_positions))

    # Positions table
    if city_positions:
        st.dataframe(
            pd.DataFrame([{
                "Date": p["market_date"],
                "Bucket": p["bucket"],
                "Side": p["side"],
                "Entry": f"{p['entry_price']:.2f}",
                "Shares": f"{p['shares']:.0f}",
                "Cost": f"${p['cost_basis']:.2f}",
                "TP": (
                    f"{p['tp_price']:.2f}" if p.get("tp_price") else "—"
                ),
                "SL": (
                    f"{p['sl_price']:.2f}" if p.get("sl_price") else "—"
                ),
                "Status": p["status"],
            } for p in city_positions]),
            use_container_width=True, hide_index=True,
        )


def render_model_health():
    """Calibration, accuracy, bias, weights tabs."""
    st.header("Model Health")

    cal_data = load_calibration_state()
    cal_data = [c for c in cal_data if c.get("n_samples", 0) > 0]
    if not cal_data:
        st.info("No fitted models yet.")
        return

    tab_cal, tab_acc, tab_bias, tab_wts = st.tabs([
        "Calibration", "Accuracy", "Bias Drift", "Model Weights",
    ])

    with tab_cal:
        _render_calibration(cal_data)
    with tab_acc:
        _render_accuracy(cal_data)
    with tab_bias:
        _render_bias_drift(cal_data)
    with tab_wts:
        _render_weights(cal_data)


def _render_calibration(cal_data):
    """δ calibration progress and dry-run days."""
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("δ Calibration Progress")
        for cal in cal_data:
            n = cal.get("delta_n", 0)
            target = 30
            pct = min(n / target, 1.0)
            if cal.get("delta_calibrated"):
                st.success(
                    f"**{cal['city']}**: δ={cal['delta']:.4f} "
                    f"(calibrated, N={n})"
                )
            else:
                st.progress(
                    pct,
                    text=(
                        f"**{cal['city']}**: N={n}/{target} — "
                        f"δ={cal['delta']:.3f} (prior)"
                    ),
                )

    with c2:
        st.subheader("Dry-Run Validation")
        conn = _conn()
        try:
            dry_runs = conn.execute(
                "SELECT COUNT(DISTINCT DATE(ts)) FROM collector_log "
                "WHERE collector LIKE 'autoexec_%'"
            ).fetchone()[0]
        finally:
            conn.close()
        target_days = 14
        pct = min(dry_runs / target_days, 1.0)
        st.progress(
            pct,
            text=f"{dry_runs} / {target_days} days of dry-run data",
        )
        remaining = target_days - dry_runs
        if remaining > 0:
            st.info(f"~{remaining} more days before go-live review")
        else:
            st.success("Ready for live validation review")


def _render_accuracy(cal_data):
    """Per-lead residual σ chart and table."""
    st.subheader("Per-Lead Residual σ (lower = more accurate)")
    rows = []
    for cal in cal_data:
        std_by_lead = json.loads(
            cal.get("residual_std_by_lead", "{}")
        )
        for lh_str, sigma in std_by_lead.items():
            rows.append({
                "City": cal["city"],
                "Lead": f"D-{int(lh_str) // 24}",
                "σ (°F)": sigma,
            })
    if not rows:
        st.info("No accuracy data yet.")
        return

    df = pd.DataFrame(rows)
    st.bar_chart(
        df.pivot(index="Lead", columns="City", values="σ (°F)")
    )
    st.dataframe(
        df.pivot(index="City", columns="Lead", values="σ (°F)")
        .style.format("{:.2f}"),
        use_container_width=True,
    )


def _render_bias_drift(cal_data):
    """Rolling bias by city and lead."""
    st.subheader("Rolling Bias by City & Lead (last 30 days)")
    rows = []
    for cal in cal_data:
        rb = json.loads(cal.get("rolling_bias", "{}"))
        rn = json.loads(cal.get("rolling_n", "{}"))
        for lh_str, bias in rb.items():
            n = rn.get(lh_str, 0)
            if n > 0:
                rows.append({
                    "City": cal["city"],
                    "Lead": f"D-{int(lh_str) // 24}",
                    "Bias (°F)": bias,
                    "N": n,
                    "Active": abs(bias) > 0.5 and n >= 5,
                })
    if not rows:
        st.info("No rolling bias data yet.")
        return

    df = pd.DataFrame(rows)
    avg_bias = df.groupby("City")["Bias (°F)"].mean().reset_index()
    avg_bias.columns = ["City", "Avg Bias (°F)"]

    c1, c2 = st.columns(2)
    with c1:
        st.bar_chart(avg_bias, x="City", y="Avg Bias (°F)")
    with c2:
        st.dataframe(df, use_container_width=True, hide_index=True)

    active = df[df["Active"]]
    if not active.empty:
        parts = ", ".join(
            f"{r['City']} {r['Lead']} ({r['Bias (°F)']:+.2f}°F)"
            for _, r in active.iterrows()
        )
        st.warning(f"Active bias corrections: {parts}")


def _render_weights(cal_data):
    """Effective model weights by lead."""
    st.subheader("Effective Model Weights by Lead")
    for cal in cal_data:
        coefs = json.loads(cal.get("regression_coefs", "{}"))
        beta = coefs.get("beta", {})
        gamma = coefs.get("gamma", {})
        if not beta:
            continue

        with st.expander(cal["city"], expanded=(cal["city"] == "NYC")):
            weight_rows = []
            for m in beta:
                b = beta[m]
                g = gamma.get(m, 0)
                for lh in [0, 24, 48, 72]:
                    weight_rows.append({
                        "Model": m,
                        "Lead": f"D-{lh // 24}",
                        "Weight": b + g * (lh / 24),
                    })
            wdf = pd.DataFrame(weight_rows)
            pivot = wdf.pivot(
                index="Model", columns="Lead", values="Weight"
            )
            st.dataframe(
                pivot.style.format("{:+.4f}"),
                use_container_width=True,
            )
            st.caption(f"Intercept: {cal.get('intercept', 0):+.3f}")


def render_dry_pnl():
    """Dry-run P&L tracker section."""
    st.header("Dry-Run P&L")

    rows = load_dry_pnl()
    if not rows:
        st.info("No dry-run orders yet.")
        return

    total = len(rows)
    resolved = [r for r in rows if r.get("resolved")]
    pending = total - len(resolved)

    if not resolved:
        st.info(f"{total} dry-run orders pending resolution.")
        return

    # Overall metrics
    wins = sum(1 for r in resolved if r.get("won"))
    losses = len(resolved) - wins
    total_pnl = sum(r["pnl"] for r in resolved)
    total_wagered = sum(r["size_usd"] for r in resolved)
    roi = (total_pnl / total_wagered * 100) if total_wagered > 0 else 0

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Total P&L", f"${total_pnl:+.2f}",
                  delta=f"ROI: {roi:+.1f}%")
    with c2:
        wr = wins / len(resolved) if resolved else 0
        st.metric("Win Rate", f"{wr:.0%}",
                  delta=f"{wins}W / {losses}L")
    with c3:
        st.metric("Wagered", f"${total_wagered:.2f}")
    with c4:
        st.metric("Orders", f"{len(resolved)} / {total}",
                  delta=f"{pending} pending")

    tab_city, tab_side, tab_recent = st.tabs([
        "By City", "By Side", "Recent Orders"
    ])

    with tab_city:
        cities = sorted(set(r.get("city") or "NYC" for r in resolved))
        city_rows = []
        for city in cities:
            cr = [r for r in resolved if (r.get("city") or "NYC") == city]
            cw = sum(1 for r in cr if r.get("won"))
            cpnl = sum(r["pnl"] for r in cr)
            cwag = sum(r["size_usd"] for r in cr)
            croi = cpnl / cwag * 100 if cwag > 0 else 0
            city_rows.append({
                "City": city,
                "Trades": len(cr),
                "W": cw,
                "L": len(cr) - cw,
                "Win%": f"{cw/len(cr):.0%}" if cr else "—",
                "P&L": f"${cpnl:+.2f}",
                "Wagered": f"${cwag:.2f}",
                "ROI": f"{croi:+.1f}%",
            })
        st.dataframe(pd.DataFrame(city_rows),
                     use_container_width=True, hide_index=True)

    with tab_side:
        c1, c2 = st.columns(2)
        for col, side in zip([c1, c2], ["YES", "NO"]):
            with col:
                sr = [r for r in resolved if r["side"] == side]
                if not sr:
                    st.caption(f"No {side} trades")
                    continue
                sw = sum(1 for r in sr if r.get("won"))
                spnl = sum(r["pnl"] for r in sr)
                swag = sum(r["size_usd"] for r in sr)
                sroi = spnl / swag * 100 if swag > 0 else 0
                st.subheader(f"{side} Trades")
                st.metric("P&L", f"${spnl:+.2f}",
                          delta=f"ROI: {sroi:+.1f}%")
                st.metric("Win Rate",
                          f"{sw}/{len(sr)} ({sw/len(sr):.0%})")

    with tab_recent:
        recent = resolved[-20:]
        st.dataframe(pd.DataFrame([{
            "Date": r["market_date"],
            "City": r.get("city") or "NYC",
            "Side": r["side"],
            "Bucket": r["bucket"],
            "Price": f"${r['price']:.2f}",
            "Size": f"${r['size_usd']:.2f}",
            "Won": "W" if r.get("won") else "L",
            "P&L": f"${r['pnl']:+.2f}",
            "Actual": (f"{r['actual_temp']:.0f}°F"
                       if r.get("actual_temp") else "—"),
        } for r in reversed(recent)]),
                     use_container_width=True, hide_index=True)

    # Cumulative P&L chart by date
    dates = sorted(set(r["market_date"] for r in resolved))
    cum_data = []
    cum = 0
    for d in dates:
        dr = [r for r in resolved if r["market_date"] == d]
        dpnl = sum(r["pnl"] for r in dr)
        cum += dpnl
        cum_data.append({"Date": d, "Cumulative P&L ($)": round(cum, 2)})
    if cum_data:
        st.line_chart(pd.DataFrame(cum_data).set_index("Date"))


def render_resolution_feed():
    """Resolved trades or recent autoexec log."""
    st.header("Resolution Feed")
    resolved = load_resolved_positions()

    if not resolved:
        st.info(
            "No resolved positions yet. "
            "Waiting for first market resolutions."
        )
        st.subheader("Recent Autoexec Runs")
        runs = load_autoexec_runs()
        if runs:
            st.dataframe(
                pd.DataFrame([{
                    "Time": r["ts"][5:16] if r["ts"] else "?",
                    "Mode": r["collector"].replace(
                        "autoexec_", ""
                    ).upper(),
                    "Status": r["status"],
                    "Orders": r["rows_inserted"],
                    "Details": r.get("message", ""),
                } for r in runs]),
                use_container_width=True, hide_index=True,
            )
        return

    # Resolved trades table
    st.dataframe(
        pd.DataFrame([{
            "Date": r["market_date"],
            "City": r["city"],
            "Bucket": r["bucket"],
            "Side": r["side"],
            "Entry": f"{r['entry_price']:.2f}",
            "Exit": (
                f"{r['exit_price']:.2f}" if r.get("exit_price") else "—"
            ),
            "P&L": f"${(r.get('pnl') or 0):+.2f}",
            "Result": (
                "✅ WIN" if (r.get("pnl") or 0) > 0
                else "❌ LOSS" if (r.get("pnl") or 0) < 0
                else "—"
            ),
            "Type": r.get("exit_type", "—"),
        } for r in resolved]),
        use_container_width=True, hide_index=True,
    )

    total_pnl = sum(r.get("pnl") or 0 for r in resolved)
    wins = sum(1 for r in resolved if (r.get("pnl") or 0) > 0)
    losses = sum(1 for r in resolved if (r.get("pnl") or 0) < 0)
    n_total = wins + losses
    if n_total > 0:
        c1, c2, c3 = st.columns(3)
        with c1:
            st.metric("Total P&L", f"${total_pnl:+.2f}")
        with c2:
            st.metric("Win Rate", f"{wins / n_total:.0%}")
        with c3:
            st.metric("Record", f"{wins}W - {losses}L")


def render_pipeline_status():
    """Collector freshness in an expander."""
    with st.expander("Pipeline Status", expanded=False):
        collectors = load_collector_status()
        cols = st.columns(len(collectors))
        for col, (name, info) in zip(cols, collectors.items()):
            with col:
                age = _format_age(info.get("minutes_ago", 99999))
                ok = info.get("status") == "ok"
                st.metric(
                    name.capitalize(),
                    age + " ago",
                    delta=(
                        f"{info.get('rows', 0)} rows" if ok else "ERROR"
                    ),
                    delta_color="normal" if ok else "inverse",
                )


# ── Main ─────────────────────────────────────────────────────────────

def main():
    """Dashboard entry point."""
    render_header()
    render_pipeline_status()
    st.divider()
    render_city_overview()
    st.divider()
    render_active_trading()
    st.divider()
    render_dry_pnl()
    st.divider()
    render_model_health()
    st.divider()
    render_resolution_feed()

    with st.sidebar:
        if st.button("🔄 Refresh Data"):
            st.cache_data.clear()
            st.rerun()
        st.divider()
        st.caption("📊 [Open Backtester](http://localhost:8502)")


if __name__ == "__main__":
    main()
