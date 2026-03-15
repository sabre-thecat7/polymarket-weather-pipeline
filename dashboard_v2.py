"""
Polymarket Weather Trading Dashboard (Dash + Plotly).

Reads simulation results from portfolio_sim DB tables (sim_runs, sim_trades,
sim_equity_curve) for consistent P&L analysis. Shows live pending orders
from order_log and portfolio summary from resolved dry-run orders.

Usage:
    python dashboard_v2.py
    # Opens at http://127.0.0.1:8060
"""

import json
import os
import sqlite3
import sys

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Input, Output, callback, dash_table, dcc, html

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from models.signals import MAX_EDGE, MAX_PORTFOLIO_EXPOSURE

# ── Constants ────────────────────────────────────────────────────────

DB_PATH = config.DB_PATH
BANKROLL = config.BANKROLL
SLIPPAGE_PCT = 0.02

COLORS = {
    "Hold": "#636EFA",
    "TP/SL": "#00CC96",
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
    background: rgba(255,255,255,0.03);
    transition: transform 0.2s;
}
.kpi-card:hover { transform: translateY(-2px); }
.kpi-value { font-size: 1.5rem; font-weight: 700; }
.kpi-label { font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.05em; }
.kpi-sub { font-size: 0.75rem; margin-top: 4px; }
.section-header { margin-top: 1.5rem; margin-bottom: 1rem; }
"""


# ── Data Loading ─────────────────────────────────────────────────────


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def load_portfolio_summary():
    """Load total portfolio state: resolved + pending orders from order_log."""
    conn = get_conn()

    # Ensure resolution_source column exists
    cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
    if "resolution_source" not in cols:
        conn.execute("ALTER TABLE order_log ADD COLUMN resolution_source TEXT")
        conn.commit()

    resolved = conn.execute("""
        SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered,
               COALESCE(SUM(pnl), 0) as pnl,
               SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins,
               SUM(CASE WHEN resolution_source = 'wu_api' THEN 1 ELSE 0 END) as wu_count
        FROM order_log WHERE status = 'dry_run' AND resolved = 1
    """).fetchone()

    pending = conn.execute("""
        SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered
        FROM order_log WHERE status = 'dry_run' AND (resolved IS NULL OR resolved = 0)
    """).fetchone()

    city_rows = conn.execute("""
        SELECT city, COUNT(*) as n, SUM(size_usd) as wagered,
               SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
        FROM order_log WHERE status = 'dry_run' AND resolved = 1
        GROUP BY city ORDER BY pnl DESC
    """).fetchall()

    date_rows = conn.execute("""
        SELECT market_date, COUNT(*) as n, SUM(pnl) as pnl
        FROM order_log WHERE status = 'dry_run' AND resolved = 1
        GROUP BY market_date ORDER BY market_date
    """).fetchall()

    conn.close()
    return {
        "resolved": dict(resolved),
        "pending": dict(pending),
        "by_city": [dict(r) for r in city_rows],
        "by_date": [dict(r) for r in date_rows],
    }


def load_pending_orders():
    """Load pending (unresolved) dry-run orders."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT id, ts, market_date, city, bucket, side, price, size_usd,
               edge, lead_hours
        FROM order_log
        WHERE status = 'dry_run' AND (resolved IS NULL OR resolved = 0)
        ORDER BY market_date DESC, ts DESC
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def load_sim_baseline():
    """Load the latest baseline portfolio sim run from DB."""
    conn = get_conn()

    # Check if sim tables exist
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "sim_runs" not in tables:
        conn.close()
        return None, pd.DataFrame(), pd.DataFrame()

    # Get latest baseline run
    run = conn.execute("""
        SELECT * FROM sim_runs WHERE is_baseline = 1 ORDER BY run_ts DESC LIMIT 1
    """).fetchone()
    if not run:
        # Fall back to latest run
        run = conn.execute("SELECT * FROM sim_runs ORDER BY run_ts DESC LIMIT 1").fetchone()
    if not run:
        conn.close()
        return None, pd.DataFrame(), pd.DataFrame()

    run = dict(run)
    run_id = run["run_id"]

    # Load trades
    trades_df = pd.read_sql_query(
        "SELECT * FROM sim_trades WHERE run_id = ? ORDER BY date, city",
        conn,
        params=[run_id],
    )

    # Load equity curve
    eq_df = pd.read_sql_query(
        "SELECT * FROM sim_equity_curve WHERE run_id = ? ORDER BY date",
        conn,
        params=[run_id],
    )

    conn.close()
    return run, trades_df, eq_df


def load_calibration_data():
    """Load model edge vs actual win rate calibration data."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT city, side, edge, won, pnl, size_usd, market_date, bucket
        FROM order_log
        WHERE status = 'dry_run' AND resolved = 1 AND edge IS NOT NULL
        ORDER BY market_date
    """).fetchall()
    conn.close()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([dict(r) for r in rows])


def load_delta_calibration():
    """Load ensemble delta calibration state for all cities."""
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT city, delta, delta_n, delta_calibrated, mean_spread,
                   rolling_bias, rolling_n, n_samples, residual_std,
                   residual_std_by_lead, last_updated
            FROM calibration_state ORDER BY city
        """).fetchall()
    except Exception:
        conn.close()
        return []
    conn.close()
    return [dict(r) for r in rows]


def load_intraday_exits():
    """Load intraday exit orders from order_log."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT id, ts, market_date, city, bucket, side, price, size_usd, pnl
        FROM order_log
        WHERE status = 'intraday_exit'
        ORDER BY ts DESC
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Helpers ──────────────────────────────────────────────────────────


def fmt_dollar(v):
    return f"${v:+,.0f}" if abs(v) >= 1 else f"${v:+,.2f}"


def fmt_pct(v):
    return f"{v:+.1f}%"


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


def _apply_layout(fig, title=None, height=420, **kwargs):
    fig.update_layout(**CHART_LAYOUT, height=height, title=title, **kwargs)
    return fig


# ── Sim KPI Row ──────────────────────────────────────────────────────


def _build_sim_kpi_row(run, trades_df):
    """Build KPI cards from portfolio sim summary."""
    if run is None or trades_df.empty:
        return html.P(
            "No simulation data. Run: python -m scripts.portfolio_sim", className="text-muted"
        )

    n = run["n_trades"]
    exit_pnl = run["total_exit_pnl"]
    hold_pnl = run["total_hold_pnl"]
    wagered = run["total_wagered"]
    max_dd = run["max_drawdown_pct"]
    sharpe = run["sharpe"]

    bankroll_roi = exit_pnl / BANKROLL * 100
    diff = exit_pnl - hold_pnl
    win_pct = trades_df["won"].sum() / n * 100 if n else 0
    portfolio_value = BANKROLL + exit_pnl

    cards = [
        (
            "Portfolio Value",
            f"${portfolio_value:,.0f}",
            f"{bankroll_roi:+.0f}% on ${BANKROLL:,.0f}",
            "success" if portfolio_value > BANKROLL else "danger",
        ),
        (
            "TP/SL P&L",
            fmt_dollar(exit_pnl),
            f"{n} trades, ${wagered:,.0f} turnover",
            "success" if exit_pnl > 0 else "danger",
        ),
        (
            "Hold P&L",
            fmt_dollar(hold_pnl),
            f"${hold_pnl / BANKROLL * 100:+.0f}% on bankroll",
            "success" if hold_pnl > 0 else "danger",
        ),
        (
            "TP/SL vs Hold",
            fmt_dollar(diff),
            "TP/SL advantage" if diff >= 0 else "Hold advantage",
            "success" if diff >= 0 else "danger",
        ),
        (
            "Max Drawdown",
            f"{max_dd:.1f}%",
            f"Sharpe {sharpe:.2f}",
            "warning" if max_dd > 10 else "info",
        ),
        (
            "Win Rate",
            f"{win_pct:.0f}%",
            f"{trades_df['won'].sum()}/{n}",
            "success" if win_pct > 50 else "warning",
        ),
    ]

    return dbc.Row(
        [dbc.Col(make_kpi_card(*c), xs=6, sm=4, md=2, className="mb-3") for c in cards],
        className="g-3",
    )


# ── Chart Builders (from sim DB) ────────────────────────────────────


def _build_equity_curve(eq_df):
    """Equity curve with daily P&L bars. Skips flat pre-trading period."""
    if eq_df.empty:
        return go.Figure()

    # Skip days with no trading activity (flat $10K pre-data period)
    active = eq_df[eq_df["daily_pnl"] != 0]
    if active.empty:
        return go.Figure()
    first_active = active["date"].iloc[0]
    eq_df = eq_df[eq_df["date"] >= first_active].copy()

    # Prepend Mar 5 starting point at $10K bankroll
    start_date = "2026-03-05"
    if eq_df["date"].iloc[0] != start_date:
        start_row = pd.DataFrame(
            [{"date": start_date, "portfolio_value": BANKROLL, "daily_pnl": 0}]
        )
        eq_df = pd.concat([start_row, eq_df], ignore_index=True)

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=eq_df["date"],
            y=eq_df["daily_pnl"],
            name="Daily P&L",
            marker_color=["#00CC96" if v >= 0 else "#EF553B" for v in eq_df["daily_pnl"]],
            opacity=0.5,
            yaxis="y2",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=eq_df["date"],
            y=eq_df["portfolio_value"],
            name="Portfolio Value",
            mode="lines+markers",
            line=dict(color="#636EFA", width=3),
        )
    )
    fig.update_layout(
        **CHART_LAYOUT,
        height=420,
        title="Equity Curve",
        yaxis=dict(title="Portfolio Value ($)", side="left"),
        yaxis2=dict(title="Daily P&L ($)", side="right", overlaying="y"),
        barmode="overlay",
    )
    return fig


def _build_sim_date_chart(trades_df):
    """P&L by date: TP/SL vs Hold."""
    if trades_df.empty:
        return go.Figure()

    by_date = (
        trades_df.groupby("date")
        .agg(
            exit_pnl=("exit_pnl", "sum"),
            hold_pnl=("hold_pnl", "sum"),
        )
        .reset_index()
    )

    rows = []
    for _, r in by_date.iterrows():
        rows.append({"Date": r["date"], "Strategy": "Hold", "P&L": r["hold_pnl"]})
        rows.append({"Date": r["date"], "Strategy": "TP/SL", "P&L": r["exit_pnl"]})

    fig = px.bar(
        pd.DataFrame(rows),
        x="Date",
        y="P&L",
        color="Strategy",
        barmode="group",
        color_discrete_map=COLORS,
    )
    return _apply_layout(fig, "P&L by Market Date")


def _build_sim_city_chart(trades_df):
    """P&L by city: TP/SL vs Hold."""
    if trades_df.empty:
        return go.Figure()

    by_city = (
        trades_df.groupby("city")
        .agg(
            exit_pnl=("exit_pnl", "sum"),
            hold_pnl=("hold_pnl", "sum"),
        )
        .reset_index()
        .sort_values("exit_pnl", ascending=False)
    )

    rows = []
    for _, r in by_city.iterrows():
        rows.append({"City": r["city"], "Strategy": "Hold", "P&L": r["hold_pnl"]})
        rows.append({"City": r["city"], "Strategy": "TP/SL", "P&L": r["exit_pnl"]})

    fig = px.bar(
        pd.DataFrame(rows),
        x="City",
        y="P&L",
        color="Strategy",
        barmode="group",
        color_discrete_map=COLORS,
    )
    return _apply_layout(fig, "P&L by City")


def _build_sim_side_chart(trades_df):
    """P&L by side (YES/NO)."""
    if trades_df.empty:
        return go.Figure()

    rows = []
    for side in ["YES", "NO"]:
        s = trades_df[trades_df["side"] == side]
        if s.empty:
            continue
        rows.append({"Side": f"{side} ({len(s)})", "Strategy": "Hold", "P&L": s["hold_pnl"].sum()})
        rows.append({"Side": f"{side} ({len(s)})", "Strategy": "TP/SL", "P&L": s["exit_pnl"].sum()})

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


def _build_sim_exit_type_chart(trades_df):
    """P&L by exit type."""
    if trades_df.empty:
        return go.Figure()

    grp = (
        trades_df.groupby("exit_type")
        .agg(
            n=("exit_pnl", "count"),
            exit_pnl=("exit_pnl", "sum"),
            hold_pnl=("hold_pnl", "sum"),
        )
        .reset_index()
    )

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="TP/SL P&L",
            x=grp["exit_type"],
            y=grp["exit_pnl"],
            text=[f"${v:+,.0f}" for v in grp["exit_pnl"]],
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


def _build_sim_tier_chart(trades_df):
    """P&L by position tier (lotto/core/expensive)."""
    if trades_df.empty:
        return go.Figure()

    grp = (
        trades_df.groupby("tier")
        .agg(
            n=("exit_pnl", "count"),
            exit_pnl=("exit_pnl", "sum"),
            hold_pnl=("hold_pnl", "sum"),
            cost=("cost_basis", "sum"),
        )
        .reset_index()
    )

    rows = []
    for _, r in grp.iterrows():
        rows.append(
            {
                "Tier": f"{r['tier']} ({r['n']})",
                "Strategy": "TP/SL",
                "P&L": r["exit_pnl"],
            }
        )
        rows.append(
            {
                "Tier": f"{r['tier']} ({r['n']})",
                "Strategy": "Hold",
                "P&L": r["hold_pnl"],
            }
        )

    fig = px.bar(
        pd.DataFrame(rows),
        x="Tier",
        y="P&L",
        color="Strategy",
        barmode="group",
        text="P&L",
        color_discrete_map=COLORS,
    )
    fig.update_traces(texttemplate="$%{text:,.0f}", textposition="outside")
    return _apply_layout(fig, "P&L by Position Tier", height=380)


def _build_sim_lead_chart(trades_df):
    """P&L by lead time (D-0, D-1, D-2, D-3)."""
    if trades_df.empty:
        return go.Figure()

    rows = []
    for lead in sorted(trades_df["lead_hours"].dropna().unique()):
        lt = trades_df[trades_df["lead_hours"] == lead]
        label = f"D-{int(lead) // 24}"
        rows.append({"Lead": label, "Strategy": "TP/SL", "P&L": lt["exit_pnl"].sum()})
        rows.append({"Lead": label, "Strategy": "Hold", "P&L": lt["hold_pnl"].sum()})

    fig = px.bar(
        pd.DataFrame(rows),
        x="Lead",
        y="P&L",
        color="Strategy",
        barmode="group",
        text="P&L",
        color_discrete_map=COLORS,
    )
    fig.update_traces(texttemplate="$%{text:,.0f}", textposition="outside")
    return _apply_layout(fig, "P&L by Lead Time", height=380)


# ── Tables ───────────────────────────────────────────────────────────


def _build_sim_trade_table(trades_df):
    """Trade detail table from sim_trades."""
    if trades_df.empty:
        return html.P("No trade data available.", className="text-muted")

    display = trades_df[
        [
            "city",
            "date",
            "side",
            "bucket",
            "entry_price",
            "cost_basis",
            "exit_type",
            "hold_pnl",
            "exit_pnl",
            "won",
            "tier",
        ]
    ].copy()

    display = display.sort_values("date", ascending=False)
    display["entry_price"] = display["entry_price"].map(lambda x: f"${x:.3f}")
    display["cost_basis"] = display["cost_basis"].map(lambda x: f"${x:,.0f}")
    display["hold_pnl"] = display["hold_pnl"].map(lambda x: f"${x:+,.0f}")
    display["exit_pnl"] = display["exit_pnl"].map(lambda x: f"${x:+,.0f}")
    display["won"] = display["won"].map(lambda x: "W" if x else "L")

    display.columns = [
        "City",
        "Date",
        "Side",
        "Bucket",
        "Entry",
        "Size",
        "Exit Type",
        "Hold",
        "TP/SL",
        "W/L",
        "Tier",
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


def _build_sim_city_table(trades_df):
    """City breakdown table from sim trades — sortable DataTable."""
    if trades_df.empty:
        return html.P("No data.", className="text-muted")

    rows = []
    for city in sorted(trades_df["city"].unique()):
        ct = trades_df[trades_df["city"] == city]
        exit_pnl = ct["exit_pnl"].sum()
        cost = ct["cost_basis"].sum()
        wins = int(ct["won"].sum())
        n = len(ct)
        win_pct = round(wins / n * 100) if n else 0
        roi = round(exit_pnl / cost * 100) if cost else 0
        tier = ct["city_tier"].iloc[0] if "city_tier" in ct.columns else "-"
        rows.append(
            {
                "City": city,
                "Tier": tier,
                "Trades": n,
                "Win%": win_pct,
                "Wagered": round(cost),
                "P&L": round(exit_pnl),
                "ROI": roi,
            }
        )

    df = pd.DataFrame(rows)
    return dash_table.DataTable(
        data=df.to_dict("records"),
        columns=[
            {"name": "City", "id": "City"},
            {"name": "Tier", "id": "Tier"},
            {"name": "Trades", "id": "Trades", "type": "numeric"},
            {"name": "Win%", "id": "Win%", "type": "numeric"},
            {
                "name": "Wagered",
                "id": "Wagered",
                "type": "numeric",
                "format": {"specifier": "$,.0f"},
            },
            {"name": "P&L", "id": "P&L", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "ROI", "id": "ROI", "type": "numeric", "format": {"specifier": ",.0f"}},
        ],
        sort_action="native",
        sort_by=[{"column_id": "P&L", "direction": "desc"}],
        style_table={"overflowX": "auto"},
        style_header={
            "backgroundColor": "#1a1a2e",
            "color": "white",
            "fontWeight": "bold",
            "textAlign": "center",
        },
        style_cell={
            "backgroundColor": "#16213e",
            "color": "white",
            "textAlign": "center",
            "padding": "6px 10px",
            "fontSize": "0.85rem",
        },
        style_data_conditional=[
            {
                "if": {"filter_query": "{P&L} > 0", "column_id": "P&L"},
                "color": "#00CC96",
            },
            {
                "if": {"filter_query": "{P&L} < 0", "column_id": "P&L"},
                "color": "#EF553B",
            },
            {
                "if": {"filter_query": "{ROI} > 0", "column_id": "ROI"},
                "color": "#00CC96",
            },
            {
                "if": {"filter_query": "{ROI} < 0", "column_id": "ROI"},
                "color": "#EF553B",
            },
        ],
    )


def _build_pending_table(pending_orders):
    """Table of pending (unresolved) orders."""
    if not pending_orders:
        return html.P("No pending orders.", className="text-muted")

    rows = []
    for o in pending_orders:
        rows.append(
            {
                "Date": o["market_date"],
                "City": o["city"] or "?",
                "Side": o["side"],
                "Bucket": o["bucket"],
                "Price": f"${o['price']:.3f}",
                "Size": f"${o['size_usd']:,.0f}",
                "Edge": f"{(o['edge'] or 0) * 100:.1f}%",
                "Lead": f"D-{(o['lead_hours'] or 0) // 24}",
            }
        )

    return dbc.Table.from_dataframe(
        pd.DataFrame(rows),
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


# ── Portfolio Section (from order_log) ───────────────────────────────


def _build_portfolio_section(portfolio):
    """Build the Total Portfolio overview from dry-run order_log."""
    r = portfolio["resolved"]
    p = portfolio["pending"]
    total_orders = r["n"] + p["n"]
    total_deployed = r["wagered"] + p["wagered"]
    realized_pnl = r["pnl"]
    roi = realized_pnl / r["wagered"] * 100 if r["wagered"] else 0
    win_rate = r["wins"] / r["n"] * 100 if r["n"] else 0
    net_value = BANKROLL + realized_pnl
    wu_pct = r["wu_count"] / r["n"] * 100 if r["n"] else 0

    kpi_cards = dbc.Row(
        [
            dbc.Col(
                make_kpi_card(
                    "Starting Bankroll", f"${BANKROLL:,.0f}", "config.BANKROLL", "primary"
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Realized P&L",
                    fmt_dollar(realized_pnl),
                    f"{roi:+.1f}% ROI",
                    "success" if realized_pnl > 0 else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Net Portfolio Value",
                    f"${net_value:,.0f}",
                    f"{(net_value / BANKROLL - 1) * 100:+.1f}% total return",
                    "success" if net_value > BANKROLL else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Capital Deployed",
                    f"${total_deployed:,.0f}",
                    f"{total_orders} orders ({r['n']} resolved, {p['n']} pending)",
                    "info",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Win Rate",
                    f"{win_rate:.0f}%",
                    f"{r['wins']}/{r['n']} resolved",
                    "success" if win_rate > 40 else "warning",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Resolution Source",
                    f"WU API {wu_pct:.0f}%",
                    f"{r['wu_count']}/{r['n']} via WU",
                    "info",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
        ],
        className="g-3",
    )

    # City P&L table
    city_data = portfolio["by_city"]
    if city_data:
        city_rows = []
        for c in city_data:
            city = c["city"] or "?"
            alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
            wr = c["wins"] / c["n"] * 100 if c["n"] else 0
            croi = c["pnl"] / c["wagered"] * 100 if c["wagered"] else 0
            city_rows.append(
                {
                    "City": city,
                    "Tier": f"T{1 if alloc >= 0.08 else 2 if alloc >= 0.05 else 3 if alloc >= 0.03 else 4}",
                    "Trades": c["n"],
                    "Win%": f"{wr:.0f}%",
                    "Wagered": f"${c['wagered']:,.0f}",
                    "P&L": f"${c['pnl']:+,.0f}",
                    "ROI": f"{croi:+.0f}%",
                }
            )

        city_table = dbc.Table.from_dataframe(
            pd.DataFrame(city_rows),
            striped=True,
            bordered=True,
            hover=True,
            color="dark",
            responsive=True,
            size="sm",
        )
    else:
        city_table = html.P("No city data.", className="text-muted")

    # Cumulative P&L chart by date
    date_data = portfolio["by_date"]
    if date_data:
        cum = 0
        cum_rows = []
        for d in date_data:
            cum += d["pnl"]
            cum_rows.append(
                {"Date": d["market_date"], "Cumulative P&L": cum, "Daily P&L": d["pnl"]}
            )

        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                x=[r["Date"] for r in cum_rows],
                y=[r["Daily P&L"] for r in cum_rows],
                name="Daily",
                marker_color=["#00CC96" if r["Daily P&L"] >= 0 else "#EF553B" for r in cum_rows],
                opacity=0.5,
            )
        )
        fig.add_trace(
            go.Scatter(
                x=[r["Date"] for r in cum_rows],
                y=[r["Cumulative P&L"] for r in cum_rows],
                name="Cumulative",
                mode="lines+markers",
                line=dict(color="#636EFA", width=3),
            )
        )
        _apply_layout(
            fig, "Dry-Run P&L (WU-Resolved)", height=350, yaxis_title="P&L ($)", barmode="overlay"
        )
        pnl_chart = dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE)
    else:
        pnl_chart = html.P("No date data.", className="text-muted")

    return html.Div(
        [
            html.H5("Dry-Run Portfolio (order_log)", className="section-header"),
            kpi_cards,
            dbc.Row(
                [
                    dbc.Col(pnl_chart, xs=12, lg=7, className="mb-3"),
                    dbc.Col(city_table, xs=12, lg=5, className="mb-3"),
                ],
                className="mt-3",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
        ]
    )


# ── Concentration Analysis ───────────────────────────────────────────


def _build_concentration_section(trades_df):
    """P&L concentration analysis."""
    if trades_df.empty:
        return html.Div()

    total_pnl = trades_df["exit_pnl"].sum()
    if total_pnl <= 0:
        return html.Div()

    sorted_trades = trades_df.sort_values("exit_pnl", ascending=False)
    items = []
    for label, count in [("Top 5", 5), ("Top 10", 10), ("Top 20", 20)]:
        if count > len(sorted_trades):
            count = len(sorted_trades)
        top_pnl = sorted_trades.head(count)["exit_pnl"].sum()
        pct = top_pnl / total_pnl * 100 if total_pnl else 0
        items.append(f"{label}: ${top_pnl:,.0f} ({pct:.0f}% of total)")

    return html.Div(
        [
            html.H6("P&L Concentration", className="mt-2 mb-2"),
            html.Ul([html.Li(item, className="text-muted small") for item in items]),
        ]
    )


# ── Calibration & Intraday Exits ─────────────────────────────────────


def _build_calibration_chart(cal_df):
    """Model edge vs actual win rate — are we calibrated?"""
    if cal_df.empty:
        return html.P("No calibration data.", className="text-muted")

    # Bin by edge ranges
    bins = [(-1, -0.05), (-0.05, 0), (0, 0.03), (0.03, 0.05), (0.05, 0.08), (0.08, 0.15)]
    labels = ["<-5%", "-5–0%", "0–3%", "3–5%", "5–8%", "8%+"]
    rows = []
    for (lo, hi), label in zip(bins, labels):
        subset = cal_df[(cal_df["edge"] >= lo) & (cal_df["edge"] < hi)]
        if len(subset) == 0:
            continue
        rows.append(
            {
                "Edge Bin": label,
                "N": len(subset),
                "Win%": subset["won"].mean() * 100,
                "Avg Edge": subset["edge"].mean() * 100,
                "P&L": subset["pnl"].sum(),
            }
        )

    if not rows:
        return html.P("No calibration data.", className="text-muted")

    bin_df = pd.DataFrame(rows)

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=bin_df["Edge Bin"],
            y=bin_df["Win%"],
            name="Actual Win%",
            marker_color=["#00CC96" if w > 40 else "#EF553B" for w in bin_df["Win%"]],
            text=[f"{w:.0f}% (n={n})" for w, n in zip(bin_df["Win%"], bin_df["N"])],
            textposition="outside",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=bin_df["Edge Bin"],
            y=[50] * len(bin_df),
            name="50% baseline",
            mode="lines",
            line=dict(color="rgba(255,255,255,0.3)", dash="dot"),
        )
    )
    _apply_layout(
        fig,
        "Model Edge vs Actual Win Rate",
        height=320,
        yaxis_title="Win %",
        xaxis_title="Model Edge Bucket",
    )
    return dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE)


def _build_calibration_city_table(cal_df):
    """Per-city calibration table."""
    if cal_df.empty:
        return html.P("No data.", className="text-muted")

    city_cal = (
        cal_df.groupby("city")
        .agg(
            n=("won", "count"),
            wins=("won", "sum"),
            avg_edge=("edge", "mean"),
            pnl=("pnl", "sum"),
            wagered=("size_usd", "sum"),
        )
        .reset_index()
    )
    city_cal["win_pct"] = city_cal["wins"] / city_cal["n"] * 100
    city_cal["roi"] = city_cal["pnl"] / city_cal["wagered"] * 100
    city_cal = city_cal.sort_values("pnl", ascending=False)

    display = city_cal[["city", "n", "win_pct", "avg_edge", "pnl", "roi"]].copy()
    display.columns = ["City", "N", "Win%", "Avg Edge", "P&L", "ROI"]
    display["Win%"] = display["Win%"].apply(lambda x: f"{x:.0f}%")
    display["Avg Edge"] = display["Avg Edge"].apply(lambda x: f"{x * 100:.1f}%")
    display["P&L"] = display["P&L"].apply(lambda x: f"${x:+,.0f}")
    display["ROI"] = display["ROI"].apply(lambda x: f"{x:+.0f}%")

    return dbc.Table.from_dataframe(
        display,
        striped=True,
        bordered=True,
        hover=True,
        color="dark",
        responsive=True,
        size="sm",
    )


def _build_delta_chart(delta_data):
    """Bar chart of delta calibration status per city."""
    if not delta_data:
        return html.P("No delta calibration data.", className="text-muted")

    cities = [d["city"] for d in delta_data]
    deltas = [d["delta"] for d in delta_data]
    samples = [d["delta_n"] for d in delta_data]
    calibrated = [d["delta_calibrated"] for d in delta_data]

    colors = ["#00CC96" if c else "#636EFA" for c in calibrated]
    text = [f"{d:.2f} (n={n})" for d, n in zip(deltas, samples)]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=cities,
            y=samples,
            name="Ensemble Samples",
            marker_color=colors,
            text=text,
            textposition="outside",
        )
    )
    # Threshold line at 30
    fig.add_hline(
        y=30,
        line_dash="dot",
        line_color="rgba(255,255,255,0.4)",
        annotation_text="MIN_SAMPLES=30",
        annotation_position="top right",
    )
    _apply_layout(
        fig,
        "Ensemble Delta Calibration (green=calibrated, blue=default)",
        height=320,
        yaxis_title="Paired Samples",
        xaxis_title="City",
    )
    fig.update_layout(xaxis_tickangle=-45)
    return dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE)


def _build_delta_table(delta_data):
    """Delta calibration detail table."""
    if not delta_data:
        return html.P("No data.", className="text-muted")

    rows = []
    for d in delta_data:
        rb = json.loads(d["rolling_bias"]) if d.get("rolling_bias") else {}
        std_by_lead = json.loads(d["residual_std_by_lead"]) if d.get("residual_std_by_lead") else {}

        rb0 = rb.get("0", 0)
        rb24 = rb.get("24", 0)
        sigma0 = std_by_lead.get("0", d.get("residual_std", 0))

        rows.append(
            {
                "City": d["city"],
                "delta": f"{d['delta']:.3f}",
                "Cal?": "YES" if d["delta_calibrated"] else "no",
                "N": d["delta_n"],
                "sigma0": f"{sigma0:.2f}",
                "Spread": f"{d['mean_spread']:.1f}",
                "RB(D0)": f"{rb0:+.2f}",
                "RB(D1)": f"{rb24:+.2f}",
            }
        )

    return dbc.Table.from_dataframe(
        pd.DataFrame(rows),
        striped=True,
        bordered=True,
        hover=True,
        color="dark",
        responsive=True,
        size="sm",
    )


def _build_calibration_section(cal_df, delta_data):
    """Full calibration section with edge chart, city table, and delta status."""
    n_calibrated = sum(1 for d in delta_data if d.get("delta_calibrated"))
    n_total = len(delta_data)

    return html.Div(
        [
            html.H5("Model Calibration", className="section-header"),
            html.P(
                f"{len(cal_df)} resolved orders with edge data" if not cal_df.empty else "No data",
                className="text-muted small mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(_build_calibration_chart(cal_df), xs=12, lg=7, className="mb-3"),
                    dbc.Col(_build_calibration_city_table(cal_df), xs=12, lg=5, className="mb-3"),
                ],
                className="mt-2",
            ),
            # Delta calibration
            html.H5(
                [
                    "Ensemble Delta Calibration ",
                    dbc.Badge(f"{n_calibrated}/{n_total} calibrated", color="info"),
                ],
                className="section-header",
            ),
            html.P(
                "sigma = sigma_base x (1 + delta x spread/mean_spread) | "
                "Need >= 30 ensemble samples per city | "
                "DEFAULT_DELTA = 0.15, MAX_DELTA = 0.50",
                className="text-muted small mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(_build_delta_chart(delta_data), xs=12, lg=7, className="mb-3"),
                    dbc.Col(_build_delta_table(delta_data), xs=12, lg=5, className="mb-3"),
                ],
                className="mt-2",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
        ]
    )


def _build_intraday_exit_section(exits, cal_df):
    """Intraday position management section."""
    n_exits = len(exits)

    exit_table = html.P("No intraday exits logged yet.", className="text-muted")
    if exits:
        exit_rows = []
        for e in exits[:50]:  # Show last 50
            exit_rows.append(
                {
                    "Date": e.get("market_date", ""),
                    "City": e.get("city", ""),
                    "Bucket": e.get("bucket", ""),
                    "Side": (e.get("side") or "")[:10],
                    "Price": f"${e['price']:.2f}" if e.get("price") else "",
                    "Size": f"${e['size_usd']:.0f}" if e.get("size_usd") else "",
                    "P&L": f"${e['pnl']:+.2f}" if e.get("pnl") else "",
                }
            )
        exit_table = dbc.Table.from_dataframe(
            pd.DataFrame(exit_rows),
            striped=True,
            bordered=True,
            hover=True,
            color="dark",
            responsive=True,
            size="sm",
        )

    status_badge = dbc.Badge(
        "NO_floor DISABLED" if not config.CITIES else "NO_floor DISABLED",
        color="warning",
        className="me-2",
    )
    try:
        from config import INTRADAY_NO_FLOOR_EXIT

        if INTRADAY_NO_FLOOR_EXIT:
            status_badge = dbc.Badge("NO_floor ENABLED", color="success", className="me-2")
        else:
            status_badge = dbc.Badge("NO_floor DISABLED", color="warning", className="me-2")
    except ImportError:
        pass

    return html.Div(
        [
            html.H5(
                [
                    "Intraday Position Management ",
                    status_badge,
                    dbc.Badge("YES_truncated ACTIVE", color="success"),
                ],
                className="section-header",
            ),
            html.P(
                f"{n_exits} intraday exits logged | "
                "YES_truncated: always +EV | NO_floor: disabled (simulation shows -EV)",
                className="text-muted small mb-2",
            ),
            exit_table,
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
        ]
    )


# ── Dash App ─────────────────────────────────────────────────────────

app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.DARKLY],
    title="Polymarket Weather Trading",
    meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}],
)

# Initialize globals (refreshed on each page view in build_layout)
PORTFOLIO = load_portfolio_summary()
PENDING = load_pending_orders()
SIM_RUN, SIM_TRADES, SIM_EQUITY = load_sim_baseline()
CALIBRATION = load_calibration_data()
DELTA_CAL = load_delta_calibration()
INTRADAY_EXITS = load_intraday_exits()


def build_layout():
    # Reload data on every page view — no stale globals
    global \
        PORTFOLIO, \
        PENDING, \
        SIM_RUN, \
        SIM_TRADES, \
        SIM_EQUITY, \
        CALIBRATION, \
        DELTA_CAL, \
        INTRADAY_EXITS
    PORTFOLIO = load_portfolio_summary()
    PENDING = load_pending_orders()
    SIM_RUN, SIM_TRADES, SIM_EQUITY = load_sim_baseline()
    CALIBRATION = load_calibration_data()
    DELTA_CAL = load_delta_calibration()
    INTRADAY_EXITS = load_intraday_exits()

    n_sim = SIM_RUN["n_trades"] if SIM_RUN else 0
    n_pending = len(PENDING)
    r = PORTFOLIO["resolved"]

    # Parse sim params
    params = {}
    if SIM_RUN and SIM_RUN.get("params"):
        params = json.loads(SIM_RUN["params"])

    return dbc.Container(
        [
            # CSS
            html.Div(style={"display": "none"}, id="_css"),
            dcc.Markdown(f"<style>{CUSTOM_CSS}</style>", dangerously_allow_html=True),
            # ── Header ──
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.H3("Weather Trading Dashboard", className="mb-0 mt-3"),
                            html.P(
                                f"{r['n']} resolved orders | {n_sim} sim trades | {n_pending} pending",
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
                                        f"  |  MAX_EDGE {MAX_EDGE:.0%}", className="text-muted"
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
            # ── Dry-Run Portfolio (from order_log) ──
            _build_portfolio_section(PORTFOLIO),
            # ── Portfolio Sim Results ──
            html.H5("Portfolio Simulation", className="section-header"),
            html.P(
                f"Source: sim run {SIM_RUN['run_id'] if SIM_RUN else 'N/A'} "
                f"({SIM_RUN['run_ts'][:16] if SIM_RUN else 'N/A'})"
                + (f" | Slippage {params.get('slippage', 0):.0%}" if params else ""),
                className="text-muted small mb-2",
            ),
            _build_sim_kpi_row(SIM_RUN, SIM_TRADES),
            # ── Equity Curve ──
            dbc.Row(
                [
                    dbc.Col(
                        dcc.Graph(
                            figure=_build_equity_curve(SIM_EQUITY),
                            config=GRAPH_CONFIG,
                            style=GRAPH_STYLE,
                        ),
                        xs=12,
                        className="mb-3",
                    ),
                ],
                className="mt-3",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Breakdown Tabs ──
            html.H5("Sim Breakdown", className="section-header"),
            dbc.Tabs(
                [
                    dbc.Tab(
                        [
                            dcc.Graph(
                                figure=_build_sim_date_chart(SIM_TRADES),
                                config=GRAPH_CONFIG,
                                style=GRAPH_STYLE,
                            ),
                        ],
                        label="By Date",
                    ),
                    dbc.Tab(
                        [
                            dbc.Row(
                                [
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_sim_city_chart(SIM_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=7,
                                    ),
                                    dbc.Col(
                                        html.Div(
                                            _build_sim_city_table(SIM_TRADES), className="mt-3"
                                        ),
                                        xs=12,
                                        lg=5,
                                    ),
                                ]
                            ),
                            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
                            # City filter for per-city P&L over time
                            dbc.Row(
                                [
                                    dbc.Col(
                                        dcc.Dropdown(
                                            id="city-filter",
                                            options=[{"label": "All Cities", "value": "ALL"}]
                                            + [
                                                {"label": c, "value": c}
                                                for c in sorted(SIM_TRADES["city"].unique())
                                            ]
                                            if not SIM_TRADES.empty
                                            else [],
                                            value="ALL",
                                            clearable=False,
                                            style={
                                                "backgroundColor": "#16213e",
                                                "color": "#000",
                                            },
                                        ),
                                        xs=12,
                                        md=4,
                                        className="mb-3",
                                    ),
                                ],
                            ),
                            dbc.Row(
                                [
                                    dbc.Col(
                                        dcc.Graph(
                                            id="city-pnl-chart",
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                    ),
                                ],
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
                                            figure=_build_sim_side_chart(SIM_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_sim_exit_type_chart(SIM_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                ]
                            ),
                        ],
                        label="Side / Exit Type",
                    ),
                    dbc.Tab(
                        [
                            dbc.Row(
                                [
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_sim_tier_chart(SIM_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_sim_lead_chart(SIM_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                ]
                            ),
                        ],
                        label="Tier / Lead Time",
                    ),
                    dbc.Tab(
                        [
                            html.Div(_build_sim_trade_table(SIM_TRADES), className="mt-3"),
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
                                    dbc.Col(
                                        _build_concentration_section(SIM_TRADES),
                                        xs=12,
                                        md=6,
                                        lg=4,
                                        className="mt-3",
                                    ),
                                ]
                            ),
                        ],
                        label="Budgets / Concentration",
                    ),
                ],
                className="mt-2",
            ),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Model Calibration ──
            _build_calibration_section(CALIBRATION, DELTA_CAL),
            # ── Intraday Position Management ──
            _build_intraday_exit_section(INTRADAY_EXITS, CALIBRATION),
            # ── Pending Orders ──
            html.H5("Pending Orders", className="section-header"),
            html.P(
                f"{n_pending} unresolved dry-run orders",
                className="text-muted small mb-2",
            ),
            _build_pending_table(PENDING),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
            # ── Refresh Button ──
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Button(
                                "Re-run Portfolio Sim",
                                id="rerun-sim-btn",
                                color="primary",
                                className="me-2",
                            ),
                            html.Span(id="rerun-status", className="text-muted small"),
                        ],
                        xs=12,
                        className="mb-4 text-center",
                    ),
                ]
            ),
            html.Div(className="mb-4"),
        ],
        fluid=True,
        style={"maxWidth": "1400px", "margin": "0 auto"},
    )


app.layout = build_layout()


# ── Callbacks ────────────────────────────────────────────────────────


@callback(
    Output("rerun-status", "children"),
    Input("rerun-sim-btn", "n_clicks"),
    prevent_initial_call=True,
)
def rerun_portfolio_sim(n_clicks):
    """Re-run the portfolio simulator and update the DB."""
    if not n_clicks:
        return ""

    import subprocess

    try:
        result = subprocess.run(
            [sys.executable, "-m", "scripts.portfolio_sim"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )
        if result.returncode == 0:
            # Extract last line for summary
            lines = result.stdout.strip().split("\n")
            saved_line = [line for line in lines if "Saved" in line]
            msg = saved_line[-1] if saved_line else "Sim complete"
            return f"Done! {msg} — Refresh page to see results."
        else:
            return f"Error: {result.stderr[-200:]}"
    except subprocess.TimeoutExpired:
        return "Timeout — sim took > 120s"
    except Exception as e:
        return f"Error: {e}"


@callback(
    Output("city-pnl-chart", "figure"),
    Input("city-filter", "value"),
)
def update_city_pnl_chart(city):
    """Show cumulative P&L over time for selected city (or all)."""
    try:
        if SIM_TRADES is None or SIM_TRADES.empty:
            return go.Figure()
    except Exception:
        return go.Figure()

    df = SIM_TRADES.copy()
    if city and city != "ALL":
        df = df[df["city"] == city]

    if df.empty:
        return go.Figure()

    # Cumulative P&L by date — sim_trades uses "date" column
    date_col = "market_date" if "market_date" in df.columns else "date"
    by_date = (
        df.groupby(date_col)
        .agg(exit_pnl=("exit_pnl", "sum"), hold_pnl=("hold_pnl", "sum"), n=("exit_pnl", "count"))
        .reset_index()
        .rename(columns={date_col: "date"})
        .sort_values("date")
    )
    by_date["cum_exit"] = by_date["exit_pnl"].cumsum()
    by_date["cum_hold"] = by_date["hold_pnl"].cumsum()

    title = f"Cumulative P&L — {city}" if city != "ALL" else "Cumulative P&L — All Cities"

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=by_date["date"],
            y=by_date["cum_exit"],
            name="TP/SL",
            mode="lines+markers",
            line=dict(color="#00CC96", width=3),
        )
    )
    fig.add_trace(
        go.Scatter(
            x=by_date["date"],
            y=by_date["cum_hold"],
            name="Hold",
            mode="lines+markers",
            line=dict(color="#636EFA", width=2, dash="dot"),
        )
    )
    fig.add_trace(
        go.Bar(
            x=by_date["date"],
            y=by_date["exit_pnl"],
            name="Daily P&L",
            marker_color=["#00CC96" if v >= 0 else "#EF553B" for v in by_date["exit_pnl"]],
            opacity=0.3,
            yaxis="y2",
        )
    )
    fig.update_layout(
        **CHART_LAYOUT,
        height=400,
        title=title,
        yaxis=dict(title="Cumulative P&L ($)", side="left"),
        yaxis2=dict(title="Daily P&L ($)", side="right", overlaying="y"),
        barmode="overlay",
    )
    return fig


if __name__ == "__main__":
    app.run(debug=True, port=8060)
