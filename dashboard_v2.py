"""
Polymarket Weather Trading Dashboard (Dash + Plotly).

Three-strategy comparison: Hold vs TP/SL (resolve) vs TP/SL (no-expiry).
Includes clean budget simulation (per-city caps) and corrected slippage.

Usage:
    python dashboard_v2.py
    # Opens at http://127.0.0.1:8060
"""

import os
import sqlite3
import sys
from collections import defaultdict

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Input, Output, State, callback, dcc, html

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from models.signals import MAX_PORTFOLIO_EXPOSURE, _short_label
from trading.risk import compute_initial_tp_sl, trailing_distance

# ── Constants ────────────────────────────────────────────────────────

SLIPPAGE_PCT = 0.02
DB_PATH = config.DB_PATH
BANKROLL = config.BANKROLL

COLORS = {
    "Hold": "#636EFA",
    "TP/SL (resolve)": "#00CC96",
    "TP/SL (no-expiry)": "#EF553B",
}
GRAPH_CONFIG = {"responsive": True, "displayModeBar": False}
GRAPH_STYLE = {"width": "100%", "height": "100%"}
CHART_LAYOUT = dict(
    template="plotly_dark",
    margin=dict(l=40, r=20, t=40, b=40),
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    font=dict(size=12),
)

# ── Custom CSS ───────────────────────────────────────────────────────

CUSTOM_CSS = """
.kpi-card {
    border: 1px solid rgba(255,255,255,0.1);
    border-radius: 8px;
    transition: transform 0.15s;
    height: 100%;
}
.kpi-card:hover {
    transform: translateY(-2px);
    border-color: rgba(255,255,255,0.25);
}
.kpi-value { font-size: 1.6rem; font-weight: 700; margin: 4px 0; }
.kpi-label { font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.5px; }
.kpi-sub { font-size: 0.8rem; }
.section-header {
    border-left: 3px solid #636EFA;
    padding-left: 12px;
    margin-bottom: 16px;
}
.dash-table-container { font-size: 0.85rem; }
"""

# ── Data Loading ─────────────────────────────────────────────────────


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def load_resolved_orders():
    conn = get_conn()
    rows = conn.execute("""
        SELECT id, ts, market_date, city, bucket, side, price, size_usd,
               edge, lead_hours, resolved, won, pnl, actual_temp, actual_bucket
        FROM order_log
        WHERE status = 'dry_run' AND resolved = 1
        ORDER BY ts, id
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def load_snapshot_cache():
    conn = get_conn()
    all_snaps = conn.execute("""
        SELECT city, market_date, bucket_label, fetch_ts, yes_price
        FROM market_snapshots ORDER BY fetch_ts
    """).fetchall()
    conn.close()

    cache = {}
    for s in all_snaps:
        short = _short_label(s["bucket_label"])
        key = (s["city"], s["market_date"], short)
        if key not in cache:
            cache[key] = []
        cache[key].append({"fetch_ts": s["fetch_ts"], "price": s["yes_price"]})
    return cache


# ── Exit Strategy Simulation (CORRECTED) ─────────────────────────────


def simulate_exit(order, snapshots, no_expiry=False):
    """Simulate TP/SL exit with corrected token-specific entry price."""
    entry_raw = order["price"]
    side = order["side"]
    size = order["size_usd"]
    order_ts = order.get("ts", "")

    entry = entry_raw * (1 + SLIPPAGE_PCT)
    entry = min(entry, 0.99)
    if entry < 0.01 or entry > 0.99:
        return None

    slippage_cost = entry - entry_raw
    edge = abs(order.get("edge") or 0.10)
    fair_value = min(entry + edge, 0.95)
    tp, sl = compute_initial_tp_sl(entry, fair_value, side)

    shares = size / entry if entry > 0 else 0
    if shares < 1:
        return None

    order_ts_norm = order_ts.replace(" ", "T") if order_ts else ""
    post_entry = (
        [s for s in snapshots if s["fetch_ts"].replace("Z", "") > order_ts_norm]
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
    last_token_price = entry

    for snap in post_entry:
        bucket_price = snap.get("price")
        if bucket_price is None or bucket_price <= 0 or bucket_price >= 1.0:
            continue
        token_price = (1.0 - bucket_price) if side == "NO" else bucket_price
        last_token_price = token_price

        if sl and token_price <= trail_sl and remaining_shares > 0:
            exit_p = token_price * (1 - SLIPPAGE_PCT)
            exit_pnl += (exit_p - entry) * remaining_shares
            remaining_shares = 0
            exit_type = "sl"
            break

        if token_price >= tp and remaining_shares > 0:
            exit_p = token_price * (1 - SLIPPAGE_PCT)
            if partial_exits == 0:
                exit_shares = remaining_shares * 0.75
                exit_pnl += (exit_p - entry) * exit_shares
                remaining_shares -= exit_shares
                partial_exits += 1
                exit_type = "tp_partial"
                tp = min(token_price + 0.10, 0.95)
                trail_sl = max(entry, trail_sl) if sl else 0
            else:
                exit_pnl += (exit_p - entry) * remaining_shares
                remaining_shares = 0
                exit_type = "tp_full"
                break

        if sl and token_price > trail_high:
            trail_high = token_price
            dist = trailing_distance(token_price)
            new_trail = trail_high - dist
            if new_trail > trail_sl:
                trail_sl = new_trail
            if token_price > entry + 0.05 and trail_sl < entry:
                trail_sl = entry

    hold_pnl = order.get("pnl", 0)
    if remaining_shares > 0:
        if no_expiry:
            exit_p = last_token_price * (1 - SLIPPAGE_PCT)
            exit_pnl += (exit_p - entry) * remaining_shares
        else:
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
        "slippage": round(slippage_cost * shares, 2),
        "won": order.get("won", 0),
        "edge": order.get("edge", 0),
    }


# ── Clean Budget Simulation ─────────────────────────────────────────


def simulate_clean_budgets(orders):
    """Replay orders with per-city budget caps."""
    city_budgets = {
        city: BANKROLL * alloc * MAX_PORTFOLIO_EXPOSURE
        for city, alloc in config.CITY_ALLOCATIONS.items()
    }
    spent = defaultdict(float)
    batches = defaultdict(list)
    for order in orders:
        batches[order["ts"]].append(order)

    sim_orders = []
    for ts in sorted(batches.keys()):
        batch = sorted(batches[ts], key=lambda o: abs(o["edge"] or 0), reverse=True)
        for order in batch:
            city = order["city"] or "NYC"
            key = (city, order["market_date"])
            budget = city_budgets.get(city, BANKROLL * 0.02 * MAX_PORTFOLIO_EXPOSURE)
            remaining = max(0.0, budget - spent[key])
            if remaining <= 0:
                continue
            capped_size = min(order["size_usd"], remaining)
            if capped_size < 1.0:
                continue

            scale = capped_size / order["size_usd"]
            sim_order = dict(order)
            sim_order["sim_size_usd"] = round(capped_size, 2)
            sim_order["sim_pnl"] = round(order["pnl"] * scale, 2)
            sim_order["size_usd"] = round(capped_size, 2)
            sim_order["was_capped"] = scale < 1.0
            sim_orders.append(sim_order)
            spent[key] += capped_size

    return sim_orders


# ── Build all data ───────────────────────────────────────────────────


def build_data():
    orders = load_resolved_orders()
    snap_cache = load_snapshot_cache()

    def run_exit_sim(order_list, label):
        results_resolve = []
        results_noexpiry = []
        for order in order_list:
            city = order.get("city", "NYC")
            snap_list = snap_cache.get((city, order["market_date"], order["bucket"]), [])
            r1 = simulate_exit(order, snap_list, no_expiry=False)
            r2 = simulate_exit(order, snap_list, no_expiry=True)
            if r1:
                r1["dataset"] = label
                results_resolve.append(r1)
            if r2:
                r2["dataset"] = label
                results_noexpiry.append(r2)
        return results_resolve, results_noexpiry

    buggy_resolve, buggy_noexpiry = run_exit_sim(orders, "Original")
    clean_orders = simulate_clean_budgets(orders)
    clean_resolve, clean_noexpiry = run_exit_sim(clean_orders, "Clean")

    return {
        "orders": orders,
        "clean_orders": clean_orders,
        "buggy_resolve": pd.DataFrame(buggy_resolve) if buggy_resolve else pd.DataFrame(),
        "buggy_noexpiry": pd.DataFrame(buggy_noexpiry) if buggy_noexpiry else pd.DataFrame(),
        "clean_resolve": pd.DataFrame(clean_resolve) if clean_resolve else pd.DataFrame(),
        "clean_noexpiry": pd.DataFrame(clean_noexpiry) if clean_noexpiry else pd.DataFrame(),
    }


# ── Helpers ──────────────────────────────────────────────────────────


def strategy_summary(df_resolve, df_noexpiry, label):
    if df_resolve.empty:
        return {}
    n = len(df_resolve)
    hold_pnl = df_resolve["hold_pnl"].sum()
    resolve_pnl = df_resolve["exit_pnl"].sum()
    noexpiry_pnl = df_noexpiry["exit_pnl"].sum() if not df_noexpiry.empty else 0
    wagered = df_resolve["size_usd"].sum()
    slippage = df_resolve["slippage"].sum()
    wins = df_resolve["won"].sum()

    return {
        "label": label,
        "trades": n,
        "wagered": wagered,
        "hold_pnl": hold_pnl,
        "hold_roi": hold_pnl / wagered * 100 if wagered else 0,
        "resolve_pnl": resolve_pnl,
        "resolve_roi": resolve_pnl / wagered * 100 if wagered else 0,
        "noexpiry_pnl": noexpiry_pnl,
        "noexpiry_roi": noexpiry_pnl / wagered * 100 if wagered else 0,
        "slippage": slippage,
        "win_rate": wins / n * 100 if n else 0,
    }


def fmt_dollar(v):
    return f"${v:+,.0f}" if abs(v) >= 1 else f"${v:+,.2f}"


def fmt_pct(v):
    return f"{v:+.1f}%"


# ── KPI Card ─────────────────────────────────────────────────────────


def make_kpi_card(title, value, subtitle=None, color="primary"):
    color_map = {
        "success": "#00CC96",
        "danger": "#EF553B",
        "info": "#636EFA",
        "warning": "#FFA15A",
        "primary": "#AB63FA",
    }
    accent = color_map.get(color, "#636EFA")
    return dbc.Card(
        [
            dbc.CardBody(
                [
                    html.Div(title, className="kpi-label text-muted"),
                    html.Div(value, className="kpi-value", style={"color": accent}),
                    html.Div(subtitle, className="kpi-sub text-muted") if subtitle else None,
                ],
                style={"padding": "16px"},
            ),
        ],
        className="kpi-card",
        style={"borderTop": f"3px solid {accent}"},
    )


def make_kpi_row(s):
    """Build a responsive KPI row from a strategy summary dict."""
    if not s:
        return html.P("No data")

    best_name, best_val = "Hold", s["hold_pnl"]
    for name, key in [("TP/SL Resolve", "resolve_pnl"), ("TP/SL No-Expiry", "noexpiry_pnl")]:
        if s[key] > best_val:
            best_name, best_val = name, s[key]

    cards = [
        ("Trades", str(s["trades"]), f"${s['wagered']:,.0f} wagered", "primary"),
        (
            "Hold P&L",
            fmt_dollar(s["hold_pnl"]),
            fmt_pct(s["hold_roi"]) + " ROI",
            "success" if s["hold_pnl"] > 0 else "danger",
        ),
        (
            "TP/SL (resolve)",
            fmt_dollar(s["resolve_pnl"]),
            fmt_pct(s["resolve_roi"]) + " ROI",
            "success" if s["resolve_pnl"] > 0 else "danger",
        ),
        (
            "TP/SL (no-expiry)",
            fmt_dollar(s["noexpiry_pnl"]),
            fmt_pct(s["noexpiry_roi"]) + " ROI",
            "success" if s["noexpiry_pnl"] > 0 else "danger",
        ),
        ("Slippage", f"-${s['slippage']:,.0f}", f"{s['win_rate']:.0f}% win rate", "warning"),
        ("Best Strategy", best_name, fmt_dollar(best_val), "info"),
    ]

    return dbc.Row(
        [dbc.Col(make_kpi_card(*c), xs=6, sm=4, md=3, lg=2, className="mb-3") for c in cards],
        className="g-3",
    )


# ── Chart Builders ───────────────────────────────────────────────────


def _apply_layout(fig, title=None, height=420, **kwargs):
    fig.update_layout(**CHART_LAYOUT, height=height, title=title, **kwargs)
    return fig


def _build_strategy_comparison(buggy, clean):
    rows = []
    for s, label in [(buggy, "Original"), (clean, "Clean")]:
        if s:
            rows.append(
                {"Dataset": label, "Strategy": "Hold", "P&L": s["hold_pnl"], "ROI": s["hold_roi"]}
            )
            rows.append(
                {
                    "Dataset": label,
                    "Strategy": "TP/SL (resolve)",
                    "P&L": s["resolve_pnl"],
                    "ROI": s["resolve_roi"],
                }
            )
            rows.append(
                {
                    "Dataset": label,
                    "Strategy": "TP/SL (no-expiry)",
                    "P&L": s["noexpiry_pnl"],
                    "ROI": s["noexpiry_roi"],
                }
            )

    df = pd.DataFrame(rows)

    fig_pnl = px.bar(
        df,
        x="Dataset",
        y="P&L",
        color="Strategy",
        barmode="group",
        text="P&L",
        color_discrete_map=COLORS,
    )
    fig_pnl.update_traces(texttemplate="$%{text:,.0f}", textposition="outside")
    _apply_layout(fig_pnl, "P&L by Strategy", yaxis_title="P&L ($)")

    fig_roi = px.bar(
        df,
        x="Dataset",
        y="ROI",
        color="Strategy",
        barmode="group",
        text="ROI",
        color_discrete_map=COLORS,
    )
    fig_roi.update_traces(texttemplate="%{text:.0f}%", textposition="outside")
    _apply_layout(fig_roi, "ROI by Strategy", yaxis_title="ROI (%)")

    return fig_pnl, fig_roi


def _build_date_chart(df_r, df_ne):
    if df_r.empty:
        return go.Figure()
    rows = []
    for date in sorted(df_r["date"].unique()):
        d_r = df_r[df_r["date"] == date]
        d_ne = df_ne[df_ne["date"] == date] if not df_ne.empty else pd.DataFrame()
        rows.append({"Date": date, "Strategy": "Hold", "P&L": d_r["hold_pnl"].sum()})
        rows.append({"Date": date, "Strategy": "TP/SL (resolve)", "P&L": d_r["exit_pnl"].sum()})
        if not d_ne.empty:
            rows.append(
                {"Date": date, "Strategy": "TP/SL (no-expiry)", "P&L": d_ne["exit_pnl"].sum()}
            )

    fig = px.bar(
        pd.DataFrame(rows),
        x="Date",
        y="P&L",
        color="Strategy",
        barmode="group",
        color_discrete_map=COLORS,
    )
    return _apply_layout(fig, "P&L by Market Date")


def _build_city_chart(df_r, df_ne):
    if df_r.empty:
        return go.Figure()
    rows = []
    for city in sorted(df_r["city"].unique()):
        c_r = df_r[df_r["city"] == city]
        c_ne = df_ne[df_ne["city"] == city] if not df_ne.empty else pd.DataFrame()
        rows.append({"City": city, "Strategy": "Hold", "P&L": c_r["hold_pnl"].sum()})
        rows.append({"City": city, "Strategy": "TP/SL (resolve)", "P&L": c_r["exit_pnl"].sum()})
        if not c_ne.empty:
            rows.append(
                {"City": city, "Strategy": "TP/SL (no-expiry)", "P&L": c_ne["exit_pnl"].sum()}
            )

    fig = px.bar(
        pd.DataFrame(rows),
        x="City",
        y="P&L",
        color="Strategy",
        barmode="group",
        color_discrete_map=COLORS,
    )
    return _apply_layout(fig, "P&L by City")


def _build_side_chart(df_r, df_ne):
    if df_r.empty:
        return go.Figure()
    rows = []
    for side in ["YES", "NO"]:
        s_r = df_r[df_r["side"] == side]
        s_ne = df_ne[df_ne["side"] == side] if not df_ne.empty else pd.DataFrame()
        if s_r.empty:
            continue
        rows.append({"Side": side, "Strategy": "Hold", "P&L": s_r["hold_pnl"].sum()})
        rows.append({"Side": side, "Strategy": "TP/SL (resolve)", "P&L": s_r["exit_pnl"].sum()})
        if not s_ne.empty:
            rows.append(
                {"Side": side, "Strategy": "TP/SL (no-expiry)", "P&L": s_ne["exit_pnl"].sum()}
            )

    fig = px.bar(
        pd.DataFrame(rows),
        x="Side",
        y="P&L",
        color="Strategy",
        barmode="group",
        text="P&L",
        color_discrete_map=COLORS,
    )
    fig.update_traces(texttemplate="$%{text:,.0f}", textposition="outside")
    return _apply_layout(fig, "P&L by Side", height=380)


def _build_exit_type_chart(df_r):
    if df_r.empty:
        return go.Figure()
    grp = (
        df_r.groupby("exit_type")
        .agg(
            trades=("exit_pnl", "count"),
            pnl=("exit_pnl", "sum"),
            hold_pnl=("hold_pnl", "sum"),
        )
        .reset_index()
    )

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="TP/SL P&L",
            x=grp["exit_type"],
            y=grp["pnl"],
            text=[f"${v:+,.0f}" for v in grp["pnl"]],
            textposition="outside",
            marker_color="#00CC96",
        )
    )
    fig.add_trace(
        go.Bar(
            name="Hold P&L",
            x=grp["exit_type"],
            y=grp["hold_pnl"],
            text=[f"${v:+,.0f}" for v in grp["hold_pnl"]],
            textposition="outside",
            marker_color="#636EFA",
        )
    )
    return _apply_layout(
        fig, "P&L by Exit Type", barmode="group", yaxis_title="P&L ($)", height=380
    )


# ── Tables ───────────────────────────────────────────────────────────


def _build_trade_table(df_r, df_ne):
    if df_r.empty:
        return html.P("No trade data available.", className="text-muted")

    display = df_r[
        [
            "city",
            "date",
            "side",
            "bucket",
            "entry_price",
            "size_usd",
            "exit_type",
            "hold_pnl",
            "exit_pnl",
            "slippage",
            "won",
        ]
    ].copy()
    display.rename(columns={"exit_pnl": "resolve_pnl"}, inplace=True)

    if not df_ne.empty:
        ne_pnl = df_ne[["city", "date", "side", "bucket", "exit_pnl"]].copy()
        ne_pnl.rename(columns={"exit_pnl": "noexpiry_pnl"}, inplace=True)
        display = display.merge(ne_pnl, on=["city", "date", "side", "bucket"], how="left")
    else:
        display["noexpiry_pnl"] = 0

    display = display.sort_values("date", ascending=False)
    display["entry_price"] = display["entry_price"].map(lambda x: f"${x:.2f}")
    display["size_usd"] = display["size_usd"].map(lambda x: f"${x:,.0f}")
    display["hold_pnl"] = display["hold_pnl"].map(lambda x: f"${x:+,.0f}")
    display["resolve_pnl"] = display["resolve_pnl"].map(lambda x: f"${x:+,.0f}")
    display["noexpiry_pnl"] = display["noexpiry_pnl"].map(
        lambda x: f"${x:+,.0f}" if pd.notna(x) else "N/A"
    )
    display["slippage"] = display["slippage"].map(lambda x: f"-${x:.1f}")
    display["won"] = display["won"].map(lambda x: "W" if x else "L")

    display.columns = [
        "City",
        "Date",
        "Side",
        "Bucket",
        "Entry",
        "Size",
        "Exit",
        "Hold",
        "Resolve",
        "Slip",
        "W/L",
        "No-Exp",
    ]

    return dbc.Table.from_dataframe(
        display,
        striped=True,
        bordered=True,
        hover=True,
        color="dark",
        responsive=True,
        size="sm",
    )


def _build_budget_table():
    rows = []
    for city in sorted(config.CITY_ALLOCATIONS, key=lambda c: -config.CITY_ALLOCATIONS[c]):
        alloc = config.CITY_ALLOCATIONS[city]
        budget = BANKROLL * alloc * MAX_PORTFOLIO_EXPOSURE
        rows.append({"City": city, "Alloc": f"{alloc:.0%}", "Budget": f"${budget:,.0f}"})

    df = pd.DataFrame(rows)
    total = BANKROLL * MAX_PORTFOLIO_EXPOSURE
    footer = pd.DataFrame([{"City": "TOTAL", "Alloc": "100%", "Budget": f"${total:,.0f}"}])
    df = pd.concat([df, footer])

    return dbc.Table.from_dataframe(
        df,
        striped=True,
        bordered=True,
        hover=True,
        color="dark",
        responsive=True,
        size="sm",
    )


# ── Strategy Optimizer ────────────────────────────────────────────────


def run_strategy_sim(orders, snap_cache, sl_core, sl_exp, tp_edge, tp_sell, enable_tp, enable_sl):
    """Simulate exit strategy with custom parameters on given orders."""
    total_exit = 0.0
    total_hold = 0.0
    n = 0
    by_type = defaultdict(int)
    by_side = {"YES": {"exit": 0.0, "hold": 0.0, "n": 0}, "NO": {"exit": 0.0, "hold": 0.0, "n": 0}}
    by_date = defaultdict(lambda: {"exit": 0.0, "hold": 0.0, "n": 0})
    sl_detail = {"would_win": 0, "correct_cut": 0, "pnl_saved": 0.0, "pnl_lost": 0.0}

    for order in orders:
        entry_raw = order["price"]
        side = order["side"]
        size = order["size_usd"]
        order_ts = order.get("ts", "")

        entry = entry_raw * (1 + SLIPPAGE_PCT)
        entry = min(entry, 0.99)
        if entry < 0.01 or entry > 0.99:
            continue

        edge = abs(order.get("edge") or 0.10)
        shares = size / entry if entry > 0 else 0
        if shares < 1:
            continue

        # Custom TP/SL levels
        if entry < 0.10:
            tp, sl = 0.0, 0.0  # Lotto: always hold
        elif entry > 0.50:
            sl = max(entry * sl_exp, 0.01) if (enable_sl and sl_exp > 0) else 0
            tp = min(entry + tp_edge * edge, 0.95) if (enable_tp and tp_edge > 0) else 0
        else:
            sl = max(entry * sl_core, 0.01) if (enable_sl and sl_core > 0) else 0
            tp = min(entry + tp_edge * edge, 0.95) if (enable_tp and tp_edge > 0) else 0

        order_ts_norm = order_ts.replace(" ", "T") if order_ts else ""
        snap_list = snap_cache.get(
            (order.get("city", "NYC"), order["market_date"], order["bucket"]), []
        )
        post_entry = (
            [s for s in snap_list if s["fetch_ts"].replace("Z", "") > order_ts_norm]
            if order_ts_norm
            else snap_list
        )
        if len(post_entry) < 3:
            continue

        trail_high = entry
        trail_sl = sl
        exit_type = "hold"
        remaining_shares = shares
        exit_pnl = 0.0
        partial_exits = 0

        for snap in post_entry:
            bp = snap.get("price")
            if bp is None or bp <= 0 or bp >= 1.0:
                continue
            token_price = (1.0 - bp) if side == "NO" else bp

            if sl and token_price <= trail_sl and remaining_shares > 0:
                exit_p = token_price * (1 - SLIPPAGE_PCT)
                exit_pnl += (exit_p - entry) * remaining_shares
                remaining_shares = 0
                exit_type = "sl"
                break

            if tp and token_price >= tp and remaining_shares > 0:
                exit_p = token_price * (1 - SLIPPAGE_PCT)
                if partial_exits == 0:
                    exit_shares = remaining_shares * tp_sell
                    exit_pnl += (exit_p - entry) * exit_shares
                    remaining_shares -= exit_shares
                    partial_exits += 1
                    exit_type = "tp_partial"
                    tp = min(token_price + 0.10, 0.95)
                    trail_sl = max(entry, trail_sl) if sl else 0
                else:
                    exit_pnl += (exit_p - entry) * remaining_shares
                    remaining_shares = 0
                    exit_type = "tp_full"
                    break

            if sl and token_price > trail_high:
                trail_high = token_price
                dist = trailing_distance(token_price)
                new_trail = trail_high - dist
                if new_trail > trail_sl:
                    trail_sl = new_trail
                if token_price > entry + 0.05 and trail_sl < entry:
                    trail_sl = entry

        hold_pnl = order.get("pnl", 0)
        if remaining_shares > 0:
            won = order.get("won", 0)
            resolution_price = 1.0 if won else 0.0
            exit_pnl += (resolution_price - entry) * remaining_shares

        # Track SL quality
        if exit_type == "sl":
            if order.get("won", 0):
                sl_detail["would_win"] += 1
                sl_detail["pnl_lost"] += hold_pnl - exit_pnl
            else:
                sl_detail["correct_cut"] += 1
                sl_detail["pnl_saved"] += exit_pnl - hold_pnl

        by_type[exit_type] += 1
        by_side[side]["exit"] += exit_pnl
        by_side[side]["hold"] += hold_pnl
        by_side[side]["n"] += 1
        by_date[order["market_date"]]["exit"] += exit_pnl
        by_date[order["market_date"]]["hold"] += hold_pnl
        by_date[order["market_date"]]["n"] += 1
        total_exit += exit_pnl
        total_hold += hold_pnl
        n += 1

    return {
        "total_exit": total_exit,
        "total_hold": total_hold,
        "n": n,
        "by_type": dict(by_type),
        "by_side": dict(by_side),
        "by_date": dict(by_date),
        "sl_detail": sl_detail,
    }


def _build_preset_table(orders, snap_cache):
    """Run preset parameter sweep and return a DataFrame."""
    presets = [
        ("Pure Hold (no TP/SL)", 0.30, 0.50, 0.60, 0.75, False, False),
        ("SL only (30/50%)", 0.30, 0.50, 0.60, 0.75, False, True),
        ("SL only wider (20/40%)", 0.20, 0.40, 0.60, 0.75, False, True),
        ("SL only tighter (40/60%)", 0.40, 0.60, 0.60, 0.75, False, True),
        ("SL expensive only", 0.00, 0.50, 0.60, 0.75, False, True),
        ("Current (SL30/50 + TP60 sell75%)", 0.30, 0.50, 0.60, 0.75, True, True),
        ("TP80% sell25% + SL30/50", 0.30, 0.50, 0.80, 0.25, True, True),
        ("TP90% sell25% + SL30/50", 0.30, 0.50, 0.90, 0.25, True, True),
        ("TP only (60% sell75%, no SL)", 0.30, 0.50, 0.60, 0.75, True, False),
    ]

    rows = []
    for label, sl_c, sl_e, tp_e, tp_s, en_tp, en_sl in presets:
        r = run_strategy_sim(orders, snap_cache, sl_c, sl_e, tp_e, tp_s, en_tp, en_sl)
        diff = r["total_exit"] - r["total_hold"]
        n_sl = r["by_type"].get("sl", 0)
        n_tp = r["by_type"].get("tp_full", 0) + r["by_type"].get("tp_partial", 0)
        n_hold = r["by_type"].get("hold", 0)
        rows.append(
            {
                "Strategy": label,
                "P&L": f"${r['total_exit']:+,.0f}",
                "vs Hold": f"${diff:+,.0f}",
                "SL Exits": n_sl,
                "TP Exits": n_tp,
                "Held": n_hold,
                "_pnl": r["total_exit"],
            }
        )

    df = pd.DataFrame(rows)
    best_idx = df["_pnl"].idxmax()
    df = df.drop(columns=["_pnl"])
    return df, best_idx


# ── Dash App ─────────────────────────────────────────────────────────

app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.DARKLY],
    title="Polymarket Weather Trading",
    meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}],
)

DATA = build_data()
# Pre-cache snapshot data for optimizer
SNAP_CACHE = load_snapshot_cache()


def build_layout():
    d = DATA
    buggy = strategy_summary(d["buggy_resolve"], d["buggy_noexpiry"], "Original")
    clean = strategy_summary(d["clean_resolve"], d["clean_noexpiry"], "Clean")

    n_orders = len(d["orders"])
    n_dates = len(set(o["market_date"] for o in d["orders"]))
    n_cities = len(set(o.get("city", "NYC") for o in d["orders"]))

    df_r = d["clean_resolve"]
    df_ne = d["clean_noexpiry"]

    fig_pnl, fig_roi = _build_strategy_comparison(buggy, clean)

    return dbc.Container(
        [
            # Inject custom CSS
            html.Div(style={"display": "none"}, id="_css"),
            dcc.Markdown(f"<style>{CUSTOM_CSS}</style>", dangerously_allow_html=True),
            # ── Header ──
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.H3("Weather Trading Dashboard", className="mb-0 mt-3"),
                            html.P(
                                f"{n_orders} resolved orders across {n_dates} dates, {n_cities} cities",
                                className="text-muted mb-0",
                            ),
                        ],
                        xs=12,
                        md=8,
                    ),
                    dbc.Col(
                        [
                            html.Div(
                                [
                                    html.Span("Bankroll ", className="text-muted"),
                                    html.Span(f"${BANKROLL:,.0f}", className="text-info fw-bold"),
                                    html.Span(
                                        f"  |  Exposure {MAX_PORTFOLIO_EXPOSURE:.0%}",
                                        className="text-muted",
                                    ),
                                    html.Span(
                                        f"  |  Slippage {SLIPPAGE_PCT:.0%}", className="text-muted"
                                    ),
                                ],
                                className="text-end mt-3",
                            ),
                        ],
                        xs=12,
                        md=4,
                    ),
                ],
                className="mb-3",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Clean Dataset (primary) ──
            html.Div(
                [
                    html.H5("Clean Simulation", className="section-header"),
                    html.P(
                        "Per-city budget caps applied. Represents real strategy performance.",
                        className="text-muted small mb-3",
                    ),
                ]
            ),
            make_kpi_row(clean),
            # ── Strategy Comparison Charts ──
            dbc.Row(
                [
                    dbc.Col(
                        dcc.Graph(figure=fig_pnl, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                        xs=12,
                        lg=6,
                        className="mb-3",
                    ),
                    dbc.Col(
                        dcc.Graph(figure=fig_roi, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                        xs=12,
                        lg=6,
                        className="mb-3",
                    ),
                ],
                className="mt-3",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Breakdown Tabs ──
            html.H5("Breakdown", className="section-header"),
            dbc.Tabs(
                [
                    dbc.Tab(
                        [
                            dcc.Graph(
                                figure=_build_date_chart(df_r, df_ne),
                                config=GRAPH_CONFIG,
                                style=GRAPH_STYLE,
                            ),
                        ],
                        label="By Date",
                        tab_style={"marginLeft": "0"},
                    ),
                    dbc.Tab(
                        [
                            dcc.Graph(
                                figure=_build_city_chart(df_r, df_ne),
                                config=GRAPH_CONFIG,
                                style=GRAPH_STYLE,
                            ),
                        ],
                        label="By City",
                    ),
                    dbc.Tab(
                        [
                            dbc.Row(
                                [
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_side_chart(df_r, df_ne),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_exit_type_chart(df_r),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                ]
                            ),
                        ],
                        label="By Side / Exit Type",
                    ),
                    dbc.Tab(
                        [
                            html.Div(_build_trade_table(df_r, df_ne), className="mt-3"),
                        ],
                        label="Trade Detail",
                    ),
                    dbc.Tab(
                        [
                            dbc.Row(
                                [
                                    dbc.Col(
                                        html.Div(_build_budget_table(), className="mt-3"),
                                        xs=12,
                                        md=6,
                                        lg=4,
                                    ),
                                ]
                            ),
                        ],
                        label="City Budgets",
                    ),
                ],
                className="mt-2",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Strategy Optimizer ──
            html.H5("Strategy Optimizer", className="section-header"),
            html.P(
                "Test different TP/SL configurations against historical trades.",
                className="text-muted small mb-3",
            ),
            # Preset sweep table
            html.Div(id="preset-table-container", className="mb-4"),
            # Interactive controls
            dbc.Card(
                [
                    dbc.CardBody(
                        [
                            html.H6("Custom Configuration", className="mb-3"),
                            dbc.Row(
                                [
                                    dbc.Col(
                                        [
                                            html.Label(
                                                "SL Core (10-50c)", className="small text-muted"
                                            ),
                                            dcc.Slider(
                                                id="sl-core",
                                                min=0,
                                                max=0.60,
                                                step=0.05,
                                                value=0.30,
                                                marks={
                                                    0: "Off",
                                                    0.15: "15%",
                                                    0.30: "30%",
                                                    0.45: "45%",
                                                    0.60: "60%",
                                                },
                                                tooltip={"placement": "bottom"},
                                            ),
                                        ],
                                        xs=12,
                                        md=3,
                                        className="mb-3",
                                    ),
                                    dbc.Col(
                                        [
                                            html.Label(
                                                "SL Expensive (>50c)", className="small text-muted"
                                            ),
                                            dcc.Slider(
                                                id="sl-exp",
                                                min=0,
                                                max=0.70,
                                                step=0.05,
                                                value=0.50,
                                                marks={
                                                    0: "Off",
                                                    0.20: "20%",
                                                    0.35: "35%",
                                                    0.50: "50%",
                                                    0.70: "70%",
                                                },
                                                tooltip={"placement": "bottom"},
                                            ),
                                        ],
                                        xs=12,
                                        md=3,
                                        className="mb-3",
                                    ),
                                    dbc.Col(
                                        [
                                            html.Label(
                                                "TP Edge Capture", className="small text-muted"
                                            ),
                                            dcc.Slider(
                                                id="tp-edge",
                                                min=0,
                                                max=1.0,
                                                step=0.1,
                                                value=0.60,
                                                marks={
                                                    0: "Off",
                                                    0.3: "30%",
                                                    0.6: "60%",
                                                    0.8: "80%",
                                                    1.0: "100%",
                                                },
                                                tooltip={"placement": "bottom"},
                                            ),
                                        ],
                                        xs=12,
                                        md=3,
                                        className="mb-3",
                                    ),
                                    dbc.Col(
                                        [
                                            html.Label("TP Sell %", className="small text-muted"),
                                            dcc.Slider(
                                                id="tp-sell",
                                                min=0.25,
                                                max=1.0,
                                                step=0.25,
                                                value=0.75,
                                                marks={
                                                    0.25: "25%",
                                                    0.50: "50%",
                                                    0.75: "75%",
                                                    1.0: "100%",
                                                },
                                                tooltip={"placement": "bottom"},
                                            ),
                                        ],
                                        xs=12,
                                        md=3,
                                        className="mb-3",
                                    ),
                                ]
                            ),
                            dbc.Row(
                                [
                                    dbc.Col(
                                        [
                                            dbc.Checklist(
                                                id="enable-toggles",
                                                options=[
                                                    {"label": " Enable Stop Loss", "value": "sl"},
                                                    {"label": " Enable Take Profit", "value": "tp"},
                                                ],
                                                value=["sl", "tp"],
                                                inline=True,
                                                className="mb-2",
                                            ),
                                        ],
                                        xs=12,
                                        md=6,
                                    ),
                                    dbc.Col(
                                        [
                                            dbc.Button(
                                                "Run Simulation",
                                                id="run-sim-btn",
                                                color="primary",
                                                className="me-2",
                                            ),
                                        ],
                                        xs=12,
                                        md=6,
                                        className="text-end",
                                    ),
                                ]
                            ),
                        ]
                    ),
                ],
                className="mb-3",
                style={"borderColor": "rgba(255,255,255,0.15)"},
            ),
            # Results area
            html.Div(id="sim-results", className="mb-4"),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Original (buggy) — collapsed ──
            dbc.Accordion(
                [
                    dbc.AccordionItem(
                        [
                            html.P(
                                "Pre-fix orders with exposure bug. Oversized positions inflated P&L.",
                                className="text-muted small",
                            ),
                            make_kpi_row(buggy),
                        ],
                        title="Original Orders (pre-fix, oversized)",
                    ),
                ],
                start_collapsed=True,
                className="mb-4",
            ),
        ],
        fluid=True,
        style={"maxWidth": "1400px", "margin": "0 auto"},
    )


app.layout = build_layout()


# ── Callbacks ────────────────────────────────────────────────────────


@callback(
    Output("preset-table-container", "children"),
    Input("preset-table-container", "id"),  # Fires once on load
)
def render_preset_table(_):
    orders = DATA["orders"]
    df, best_idx = _build_preset_table(orders, SNAP_CACHE)

    table = dbc.Table.from_dataframe(
        df,
        striped=True,
        bordered=True,
        hover=True,
        color="dark",
        responsive=True,
        size="sm",
    )
    return html.Div(
        [
            html.H6("Preset Strategy Comparison", className="mb-2"),
            table,
            html.P(
                "All strategies compared against the same 160 trades with snapshot coverage. "
                "Lotto tier (<10c entry) always holds to resolution regardless of settings.",
                className="text-muted small",
            ),
        ]
    )


@callback(
    Output("sim-results", "children"),
    Input("run-sim-btn", "n_clicks"),
    State("sl-core", "value"),
    State("sl-exp", "value"),
    State("tp-edge", "value"),
    State("tp-sell", "value"),
    State("enable-toggles", "value"),
    prevent_initial_call=True,
)
def run_custom_sim(n_clicks, sl_core, sl_exp, tp_edge, tp_sell, toggles):
    if not n_clicks:
        return ""

    enable_sl = "sl" in (toggles or [])
    enable_tp = "tp" in (toggles or [])
    orders = DATA["orders"]

    r = run_strategy_sim(
        orders, SNAP_CACHE, sl_core, sl_exp, tp_edge, tp_sell, enable_tp, enable_sl
    )

    diff = r["total_exit"] - r["total_hold"]
    n_sl = r["by_type"].get("sl", 0)
    n_tp = r["by_type"].get("tp_full", 0) + r["by_type"].get("tp_partial", 0)
    n_hold = r["by_type"].get("hold", 0)
    sd = r["sl_detail"]

    # Config summary
    config_parts = []
    if enable_sl:
        config_parts.append(f"SL: Core {sl_core:.0%}, Expensive {sl_exp:.0%}")
    else:
        config_parts.append("SL: OFF")
    if enable_tp:
        config_parts.append(f"TP: {tp_edge:.0%} edge, sell {tp_sell:.0%}")
    else:
        config_parts.append("TP: OFF")
    config_str = " | ".join(config_parts)

    # KPI cards
    color_exit = "success" if r["total_exit"] > 0 else "danger"
    color_diff = "success" if diff >= 0 else "danger"

    kpi = dbc.Row(
        [
            dbc.Col(
                make_kpi_card(
                    "TP/SL P&L", fmt_dollar(r["total_exit"]), f"{r['n']} trades", color_exit
                ),
                xs=6,
                md=3,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card("Hold P&L", fmt_dollar(r["total_hold"]), "Binary resolution", "info"),
                xs=6,
                md=3,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "vs Hold", fmt_dollar(diff), "better" if diff >= 0 else "worse", color_diff
                ),
                xs=6,
                md=3,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Exit Breakdown", f"{n_sl} SL / {n_tp} TP / {n_hold} Hold", f"of {r['n']} total"
                ),
                xs=6,
                md=3,
                className="mb-3",
            ),
        ],
        className="g-3",
    )

    # SL quality analysis
    sl_section = []
    if n_sl > 0:
        sl_section = [
            html.H6("SL Quality", className="mt-3 mb-2"),
            dbc.Row(
                [
                    dbc.Col(
                        make_kpi_card(
                            "Premature SL",
                            str(sd["would_win"]),
                            f"${sd['pnl_lost']:+,.0f} left on table",
                            "danger",
                        ),
                        xs=6,
                        md=3,
                        className="mb-3",
                    ),
                    dbc.Col(
                        make_kpi_card(
                            "Correct SL",
                            str(sd["correct_cut"]),
                            f"${sd['pnl_saved']:+,.0f} saved",
                            "success",
                        ),
                        xs=6,
                        md=3,
                        className="mb-3",
                    ),
                    dbc.Col(
                        make_kpi_card(
                            "SL Accuracy",
                            f"{sd['correct_cut'] / (n_sl) * 100:.0f}%" if n_sl else "N/A",
                            f"{sd['correct_cut']}/{n_sl} correct",
                        ),
                        xs=6,
                        md=3,
                        className="mb-3",
                    ),
                    dbc.Col(
                        make_kpi_card(
                            "Net SL Impact",
                            fmt_dollar(sd["pnl_saved"] - sd["pnl_lost"]),
                            "saved - lost",
                            "success" if sd["pnl_saved"] > sd["pnl_lost"] else "danger",
                        ),
                        xs=6,
                        md=3,
                        className="mb-3",
                    ),
                ],
                className="g-3",
            ),
        ]

    # By-date chart
    date_rows = []
    for date in sorted(r["by_date"]):
        dd = r["by_date"][date]
        date_rows.append({"Date": date, "Strategy": "Custom TP/SL", "P&L": dd["exit"]})
        date_rows.append({"Date": date, "Strategy": "Hold", "P&L": dd["hold"]})

    fig_date = px.bar(
        pd.DataFrame(date_rows),
        x="Date",
        y="P&L",
        color="Strategy",
        barmode="group",
        color_discrete_map={"Custom TP/SL": "#00CC96", "Hold": "#636EFA"},
    )
    _apply_layout(fig_date, "Custom Strategy vs Hold by Date", height=350)

    # By-side chart
    side_rows = []
    for side in ["YES", "NO"]:
        sd2 = r["by_side"].get(side, {"exit": 0, "hold": 0, "n": 0})
        if sd2["n"] > 0:
            side_rows.append(
                {"Side": f"{side} ({sd2['n']})", "Strategy": "Custom TP/SL", "P&L": sd2["exit"]}
            )
            side_rows.append(
                {"Side": f"{side} ({sd2['n']})", "Strategy": "Hold", "P&L": sd2["hold"]}
            )

    fig_side = px.bar(
        pd.DataFrame(side_rows),
        x="Side",
        y="P&L",
        color="Strategy",
        barmode="group",
        text="P&L",
        color_discrete_map={"Custom TP/SL": "#00CC96", "Hold": "#636EFA"},
    )
    fig_side.update_traces(texttemplate="$%{text:,.0f}", textposition="outside")
    _apply_layout(fig_side, "By Side", height=350)

    return html.Div(
        [
            html.H6(f"Results: {config_str}", className="mb-3"),
            kpi,
            *sl_section,
            dbc.Row(
                [
                    dbc.Col(
                        dcc.Graph(figure=fig_date, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                        xs=12,
                        lg=6,
                        className="mb-3",
                    ),
                    dbc.Col(
                        dcc.Graph(figure=fig_side, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                        xs=12,
                        lg=6,
                        className="mb-3",
                    ),
                ]
            ),
        ]
    )


if __name__ == "__main__":
    app.run(debug=True, port=8060)
