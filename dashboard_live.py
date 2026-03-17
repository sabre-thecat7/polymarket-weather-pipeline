"""
Live Trading Dashboard — Standalone Dash app for live Polymarket positions.

Reads from Data API (source of truth) + order_log DB for trade history.
Decoupled from dashboard_v2.py dry-run analysis.

Usage:
    python dashboard_live.py
    # Opens at http://127.0.0.1:8061
"""

import logging
import os
import sqlite3
import sys

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import dash_table, dcc, html

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config

log = logging.getLogger(__name__)

# ── Constants ────────────────────────────────────────────────────────

DB_PATH = config.DB_PATH
LIVE_BANKROLL_START = config.LIVE_BANKROLL_START
LIVE_DAILY_LOSS_PCT = config.LIVE_DAILY_LOSS_PCT

GRAPH_CONFIG = {"responsive": True, "displayModeBar": False}
GRAPH_STYLE = {"width": "100%", "height": "100%"}
DATATABLE_STYLE = dict(
    sort_action="native",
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
)
CHART_LAYOUT = dict(
    template="plotly_dark",
    margin=dict(l=40, r=20, t=40, b=40),
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    font=dict(size=12),
)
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
PNL_CONDITIONAL = [
    {"if": {"filter_query": "{pnl} > 0", "column_id": "pnl"}, "color": "#00CC96"},
    {"if": {"filter_query": "{pnl} < 0", "column_id": "pnl"}, "color": "#EF553B"},
]
ROI_CONDITIONAL = [
    {"if": {"filter_query": "{roi} > 0", "column_id": "roi"}, "color": "#00CC96"},
    {"if": {"filter_query": "{roi} < 0", "column_id": "roi"}, "color": "#EF553B"},
]

_no_data = html.P("Awaiting live data...", className="text-muted ms-2 mb-2")


# ── Helpers ──────────────────────────────────────────────────────────


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def fmt_dollar(v):
    return f"${v:+,.0f}" if abs(v) >= 1 else f"${v:+,.2f}"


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


def _hr():
    return html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"})


# ── Data Loading ─────────────────────────────────────────────────────


def load_data_api_positions():
    """Load live positions, closed positions, and portfolio value from Data API."""
    try:
        from trading.data_api import DataAPIClient

        api = DataAPIClient()
        api_positions = api.get_positions()
        portfolio_value = api.get_portfolio_value()

        positions = []
        total_unrealized_pnl = 0.0
        for p in api_positions:
            size = float(p.get("size", 0))
            if size <= 0:
                continue
            avg_price = float(p.get("avgPrice", 0))
            cur_price = float(p.get("curPrice", 0))
            cur_value = float(p.get("currentValue", 0))
            cash_pnl = float(p.get("cashPnl", 0))
            cost_basis = size * avg_price
            unrealized = cur_value - cost_basis
            total_unrealized_pnl += unrealized
            positions.append(
                {
                    "side": p.get("outcome", "").upper(),
                    "title": (p.get("title", "") or "")[:60],
                    "shares": size,
                    "cost_basis": cost_basis,
                    "entry_price": avg_price,
                    "cur_price": cur_price,
                    "mkt_value": cur_value,
                    "unrealized_pnl": unrealized,
                    "cashPnl": cash_pnl,
                    "condition_id": p.get("conditionId", ""),
                    "redeemable": p.get("redeemable", False),
                }
            )

        # Closed positions — realized P&L
        closed = api.get_closed_positions(limit=200)
        realized_pnl = sum(float(c.get("realizedPnl", 0)) for c in closed)

        # Daily loss from activity feed
        daily_loss = api.get_daily_loss()

        return {
            "positions": positions,
            "portfolio_value": portfolio_value,
            "n_positions": len(positions),
            "total_cost": sum(p["cost_basis"] for p in positions),
            "total_value": sum(p["mkt_value"] for p in positions),
            "unrealized_pnl": total_unrealized_pnl,
            "realized_pnl": realized_pnl,
            "n_closed": len(closed),
            "daily_loss": daily_loss,
        }
    except Exception as e:
        log.warning("Data API load failed: %s", e)
        return None


def load_order_history():
    """Load live order history from order_log DB."""
    conn = get_conn()
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "order_log" not in tables:
            return None

        cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
        if "pnl" not in cols:
            return None

        LIVE_ALL = """status NOT IN ('dry_run', 'intraday_exit', 'cancelled')
              AND status NOT LIKE 'blocked:%' AND status NOT LIKE 'error:%'
              AND status NOT LIKE 'skip:%' AND status NOT LIKE 'invalidated%'"""

        resolved = conn.execute(f"""
            SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered,
                   COALESCE(SUM(pnl), 0) as pnl,
                   SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins,
                   COALESCE(SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END), 0) as gross_wins,
                   COALESCE(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END), 0) as gross_losses
            FROM order_log WHERE {LIVE_ALL} AND resolved = 1
        """).fetchone()

        pending = conn.execute(f"""
            SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered
            FROM order_log WHERE {LIVE_ALL} AND (resolved IS NULL OR resolved = 0)
        """).fetchone()

        by_city = conn.execute(f"""
            SELECT city, COUNT(*) as n, SUM(size_usd) as wagered,
                   SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY city ORDER BY pnl DESC
        """).fetchall()

        by_date = conn.execute(f"""
            SELECT market_date, COUNT(*) as n, SUM(size_usd) as wagered,
                   SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY market_date ORDER BY market_date
        """).fetchall()

        by_side = conn.execute(f"""
            SELECT side, COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered,
                   COALESCE(SUM(pnl), 0) as pnl,
                   SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY side
        """).fetchall()

        all_orders = conn.execute(f"""
            SELECT id, ts, market_date, city, bucket, side, price, size_usd,
                   edge, lead_hours, order_id, status, resolved, won, pnl
            FROM order_log WHERE {LIVE_ALL} ORDER BY ts DESC
        """).fetchall()

        pending_orders = conn.execute(f"""
            SELECT id, ts, market_date, city, bucket, side, price, size_usd,
                   edge, lead_hours, order_id, status
            FROM order_log WHERE {LIVE_ALL} AND (resolved IS NULL OR resolved = 0)
            ORDER BY ts DESC
        """).fetchall()

        budget_rows = conn.execute("""
            SELECT city, COUNT(*) as n, COALESCE(SUM(size_usd), 0) as deployed
            FROM order_log
            WHERE status IN ('placed', 'partial', 'filled')
            AND (resolved IS NULL OR resolved = 0)
            GROUP BY city ORDER BY deployed DESC
        """).fetchall()

        return {
            "resolved": dict(resolved) if resolved else {},
            "pending": dict(pending) if pending else {},
            "by_side": {r["side"]: dict(r) for r in by_side},
            "by_city": [dict(r) for r in by_city],
            "by_date": [dict(r) for r in by_date],
            "all_orders": [dict(r) for r in all_orders],
            "pending_orders": [dict(r) for r in pending_orders],
            "budget_usage": [dict(r) for r in budget_rows],
        }
    except Exception as e:
        log.warning("load_order_history error: %s", e)
        return None
    finally:
        conn.close()


def load_equity_curve():
    """Load equity curve from live_equity_log."""
    conn = get_conn()
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "live_equity_log" not in tables:
            return pd.DataFrame()
        return pd.read_sql_query("SELECT * FROM live_equity_log ORDER BY ts", conn)
    except Exception:
        return pd.DataFrame()
    finally:
        conn.close()


def load_spread_data():
    """Load spread log data."""
    conn = get_conn()
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "spread_log" not in tables:
            return pd.DataFrame()
        return pd.read_sql_query("SELECT * FROM spread_log ORDER BY ts DESC", conn)
    except Exception:
        return pd.DataFrame()
    finally:
        conn.close()


# ── Layout Builders ──────────────────────────────────────────────────


def _build_positions_section(api_data):
    """Build current positions from Data API."""
    if not api_data:
        return html.Div(
            [
                html.H6("Current Positions (Data API)", className="mt-3 mb-2"),
                html.P("Data API unavailable", className="text-muted"),
            ]
        )

    positions = api_data["positions"]
    total_cost = api_data["total_cost"]
    total_value = api_data["total_value"]
    portfolio_value = api_data["portfolio_value"]
    unrealized = total_value - total_cost

    pnl_color = "#00CC96" if unrealized >= 0 else "#EF553B"

    header = html.H6(
        [
            f"Current Positions ({len(positions)}) — ",
            html.Span(f"Cost ${total_cost:,.2f}", style={"color": "#AAAAAA"}),
            " | ",
            html.Span(f"Value ${total_value:,.2f}", style={"color": "#AAAAAA"}),
            " | ",
            html.Span(f"P&L ${unrealized:+,.2f}", style={"color": pnl_color}),
            " | ",
            html.Span(f"Portfolio ${portfolio_value:,.2f}", style={"color": "#636EFA"}),
        ],
        className="mt-3 mb-2",
    )

    if not positions:
        return html.Div([header, _no_data])

    pos_df = pd.DataFrame(positions)
    table = dash_table.DataTable(
        data=pos_df.to_dict("records"),
        columns=[
            {"name": "Side", "id": "side"},
            {"name": "Market", "id": "title"},
            {"name": "Shares", "id": "shares", "type": "numeric", "format": {"specifier": ",.1f"}},
            {
                "name": "Entry",
                "id": "entry_price",
                "type": "numeric",
                "format": {"specifier": "$.4f"},
            },
            {
                "name": "Current",
                "id": "cur_price",
                "type": "numeric",
                "format": {"specifier": "$.4f"},
            },
            {
                "name": "Cost",
                "id": "cost_basis",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(2),
            },
            {
                "name": "Value",
                "id": "mkt_value",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(2),
            },
            {
                "name": "P&L",
                "id": "unrealized_pnl",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(2),
            },
        ],
        sort_by=[{"column_id": "mkt_value", "direction": "desc"}],
        **DATATABLE_STYLE,
        page_size=40,
        style_data_conditional=[
            {
                "if": {"filter_query": "{unrealized_pnl} > 0", "column_id": "unrealized_pnl"},
                "color": "#00CC96",
            },
            {
                "if": {"filter_query": "{unrealized_pnl} < 0", "column_id": "unrealized_pnl"},
                "color": "#EF553B",
            },
        ],
    )

    return html.Div([header, table])


def _build_kpi_cards(api_data, order_data, wallet_cash):
    """Build the KPI card row using Data API as source of truth."""
    # ── Data API metrics (source of truth) ──
    position_value = api_data.get("total_value", 0) if api_data else 0
    position_cost = api_data.get("total_cost", 0) if api_data else 0
    unrealized_pnl = api_data.get("unrealized_pnl", 0) if api_data else 0
    realized_pnl = api_data.get("realized_pnl", 0) if api_data else 0
    n_closed = api_data.get("n_closed", 0) if api_data else 0
    n_open = api_data.get("n_positions", 0) if api_data else 0
    daily_pnl = api_data.get("daily_loss", 0) if api_data else 0

    # Total equity = wallet cash + position market value
    cash = wallet_cash or 0
    total_equity = cash + position_value

    # ── DB metrics (order-level detail for win rate, profit factor) ──
    r = order_data.get("resolved", {}) if order_data else {}
    p = order_data.get("pending", {}) if order_data else {}

    n_resolved = r.get("n", 0)
    wagered = r.get("wagered", 0) or 0
    wins = r.get("wins", 0) or 0
    gross_wins = r.get("gross_wins", 0) or 0
    gross_losses = r.get("gross_losses", 0) or 0
    n_pending = p.get("n", 0)
    pending_wagered = p.get("wagered", 0) or 0

    win_rate = (wins / n_resolved * 100) if n_resolved > 0 else 0
    profit_factor = abs(gross_wins / gross_losses) if gross_losses else float("inf")
    roi = (realized_pnl / LIVE_BANKROLL_START * 100) if LIVE_BANKROLL_START else 0

    all_orders = order_data.get("all_orders", []) if order_data else []

    cards = dbc.Row(
        [
            dbc.Col(
                make_kpi_card(
                    "Total Portfolio",
                    f"${total_equity:,.2f}",
                    f"Cash ${cash:,.0f} + Positions ${position_value:,.0f}",
                    "success" if total_equity >= LIVE_BANKROLL_START else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Unrealized P&L",
                    fmt_dollar(unrealized_pnl),
                    f"{n_open} open positions, cost ${position_cost:,.0f}",
                    "success" if unrealized_pnl >= 0 else "danger",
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
                    f"{n_closed} closed, {roi:+.1f}% ROI" if n_closed else "No closed positions",
                    "success" if realized_pnl >= 0 else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Today's P&L",
                    fmt_dollar(daily_pnl),
                    "From Data API activity feed",
                    "success" if daily_pnl >= 0 else "danger",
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
                    f"{wins}W / {n_resolved - wins}L ({n_resolved} resolved)",
                    "success" if win_rate > 40 else ("warning" if n_resolved > 0 else "info"),
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Profit Factor",
                    f"{profit_factor:.2f}" if profit_factor < 100 else "N/A",
                    f"+${gross_wins:,.0f} / -${abs(gross_losses):,.0f}",
                    "success" if profit_factor > 1 else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
        ],
        className="mb-2",
    )

    status_items = [
        f"Total Orders: {len(all_orders)}",
        f"Pending: {n_pending} (${pending_wagered:,.0f})",
        f"Resolved: {n_resolved} (${wagered:,.0f})",
    ]

    return html.Div([cards, html.P(" | ".join(status_items), className="text-muted mb-3")])


def _build_equity_curve(equity_df):
    """Build equity curve chart."""
    if not isinstance(equity_df, pd.DataFrame) or equity_df.empty:
        return _no_data

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=equity_df["ts"],
            y=equity_df["total_equity"],
            mode="lines+markers",
            name="Total Equity",
            line=dict(color="#636EFA", width=2),
        )
    )
    if "effective_bankroll" in equity_df.columns:
        fig.add_trace(
            go.Scatter(
                x=equity_df["ts"],
                y=equity_df["effective_bankroll"],
                mode="lines",
                name="Effective Bankroll",
                line=dict(color="#00CC96", width=1, dash="dash"),
            )
        )
    fig.update_layout(
        **CHART_LAYOUT, title="Equity Curve (Compounding)", yaxis_title="USD", yaxis_tickprefix="$"
    )
    return dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE)


def _build_pnl_by_date(order_data):
    """Build P&L by market date chart + table."""
    date_data = order_data.get("by_date", []) if order_data else []
    if not date_data:
        return _no_data

    date_df = pd.DataFrame(date_data)
    date_df["cum_pnl"] = date_df["pnl"].cumsum()
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=date_df["market_date"],
            y=date_df["pnl"],
            name="Daily P&L",
            marker_color=["#00CC96" if v >= 0 else "#EF553B" for v in date_df["pnl"]],
            opacity=0.7,
        )
    )
    fig.add_trace(
        go.Scatter(
            x=date_df["market_date"],
            y=date_df["cum_pnl"],
            name="Cumulative",
            mode="lines+markers",
            line=dict(color="#636EFA", width=2),
            yaxis="y2",
        )
    )
    fig.update_layout(
        **CHART_LAYOUT,
        title="P&L by Market Date",
        yaxis=dict(title="Daily P&L ($)", side="left"),
        yaxis2=dict(title="Cumulative P&L ($)", side="right", overlaying="y"),
    )

    date_table_df = date_df[["market_date", "n", "wagered", "pnl", "wins"]].copy()
    date_table_df["win_rate"] = (date_table_df["wins"] / date_table_df["n"] * 100).round(0)

    return html.Div(
        [
            dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE),
            dash_table.DataTable(
                data=date_table_df.to_dict("records"),
                columns=[
                    {"name": "Date", "id": "market_date"},
                    {"name": "Orders", "id": "n"},
                    {
                        "name": "Wagered",
                        "id": "wagered",
                        "type": "numeric",
                        "format": dash_table.FormatTemplate.money(0),
                    },
                    {
                        "name": "P&L",
                        "id": "pnl",
                        "type": "numeric",
                        "format": dash_table.FormatTemplate.money(2),
                    },
                    {"name": "Wins", "id": "wins"},
                    {
                        "name": "Win%",
                        "id": "win_rate",
                        "type": "numeric",
                        "format": {"specifier": ".0f"},
                    },
                ],
                sort_by=[{"column_id": "market_date", "direction": "desc"}],
                **DATATABLE_STYLE,
                style_data_conditional=PNL_CONDITIONAL,
            ),
        ]
    )


def _build_city_table(order_data):
    """Build P&L by city table."""
    by_city = order_data.get("by_city", []) if order_data else []
    if not by_city:
        return _no_data

    city_df = pd.DataFrame(by_city)
    city_df["win_rate"] = (city_df["wins"] / city_df["n"] * 100).round(0)
    city_df["roi"] = (city_df["pnl"] / city_df["wagered"] * 100).round(1)

    return dash_table.DataTable(
        data=city_df.to_dict("records"),
        columns=[
            {"name": "City", "id": "city"},
            {"name": "Orders", "id": "n"},
            {
                "name": "Wagered",
                "id": "wagered",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(0),
            },
            {
                "name": "P&L",
                "id": "pnl",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(2),
            },
            {"name": "ROI%", "id": "roi", "type": "numeric", "format": {"specifier": "+.1f"}},
            {"name": "Wins", "id": "wins"},
            {"name": "Win%", "id": "win_rate", "type": "numeric", "format": {"specifier": ".0f"}},
        ],
        sort_by=[{"column_id": "pnl", "direction": "desc"}],
        **DATATABLE_STYLE,
        style_data_conditional=PNL_CONDITIONAL + ROI_CONDITIONAL,
    )


def _build_budget_table(order_data):
    """Budget allocation table."""
    from config import LIVE_EXCLUDED_CITIES

    budget_usage = {}
    if order_data and order_data.get("budget_usage"):
        budget_usage = {r["city"]: r for r in order_data["budget_usage"]}

    rows = []
    total_budget = LIVE_BANKROLL_START * 0.80
    for city in sorted(config.CITY_ALLOCATIONS, key=lambda c: -config.CITY_ALLOCATIONS[c]):
        if city in LIVE_EXCLUDED_CITIES:
            continue
        alloc = config.CITY_ALLOCATIONS[city]
        budget = LIVE_BANKROLL_START * alloc * 0.80
        usage = budget_usage.get(city, {})
        deployed = usage.get("deployed", 0)
        rows.append(
            {
                "City": city,
                "Alloc%": round(alloc * 100),
                "Budget": round(budget),
                "Deployed": round(deployed),
                "Orders": usage.get("n", 0),
                "Remaining": round(budget - deployed),
            }
        )

    df = pd.DataFrame(rows)
    total_deployed = df["Deployed"].sum() if not df.empty else 0
    footer = pd.DataFrame(
        [
            {
                "City": "TOTAL",
                "Alloc%": 100,
                "Budget": round(total_budget),
                "Deployed": round(total_deployed),
                "Orders": df["Orders"].sum() if not df.empty else 0,
                "Remaining": round(total_budget - total_deployed),
            }
        ]
    )
    df = pd.concat([df, footer], ignore_index=True)

    return dash_table.DataTable(
        data=df.to_dict("records"),
        columns=[
            {"name": "City", "id": "City"},
            {"name": "Alloc%", "id": "Alloc%", "type": "numeric", "format": {"specifier": ".0f"}},
            {
                "name": "Budget",
                "id": "Budget",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(0),
            },
            {
                "name": "Deployed",
                "id": "Deployed",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(0),
            },
            {"name": "Orders", "id": "Orders"},
            {
                "name": "Remaining",
                "id": "Remaining",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(0),
            },
        ],
        sort_by=[{"column_id": "Budget", "direction": "desc"}],
        **DATATABLE_STYLE,
    )


def _build_orders_table(order_data):
    """Build all orders table."""
    all_orders = order_data.get("all_orders", []) if order_data else []
    if not all_orders:
        return _no_data

    ao_df = pd.DataFrame(all_orders)
    ao_df["result"] = ao_df.apply(
        lambda row: "W" if row.get("won") == 1 else ("L" if row.get("resolved") == 1 else "—"),
        axis=1,
    )
    return dash_table.DataTable(
        data=ao_df.to_dict("records"),
        columns=[
            {"name": "Time", "id": "ts"},
            {"name": "Date", "id": "market_date"},
            {"name": "City", "id": "city"},
            {"name": "Bucket", "id": "bucket"},
            {"name": "Side", "id": "side"},
            {"name": "Price", "id": "price", "type": "numeric", "format": {"specifier": "$.3f"}},
            {
                "name": "Size",
                "id": "size_usd",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(2),
            },
            {
                "name": "P&L",
                "id": "pnl",
                "type": "numeric",
                "format": dash_table.FormatTemplate.money(2),
            },
            {"name": "W/L", "id": "result"},
            {"name": "Status", "id": "status"},
        ],
        sort_by=[{"column_id": "ts", "direction": "desc"}],
        **DATATABLE_STYLE,
        page_size=25,
        style_data_conditional=PNL_CONDITIONAL
        + [
            {"if": {"filter_query": "{result} = W", "column_id": "result"}, "color": "#00CC96"},
            {"if": {"filter_query": "{result} = L", "column_id": "result"}, "color": "#EF553B"},
        ],
    )


def _build_spread_section(spread_df):
    """Build spread & slippage analysis."""
    if not isinstance(spread_df, pd.DataFrame) or spread_df.empty:
        return _no_data

    filled = spread_df[spread_df["status"] == "filled"]
    n_placed = len(spread_df)
    n_filled = len(filled)
    avg_spread = spread_df["spread"].mean() if "spread" in spread_df.columns else 0
    avg_slippage = (
        filled["slippage"].mean() if not filled.empty and "slippage" in filled.columns else 0
    )

    kpis = dbc.Row(
        [
            dbc.Col(
                html.Div(
                    [
                        html.Div("Avg Spread", className="kpi-label text-muted"),
                        html.Div(
                            f"${avg_spread:.3f}" if avg_spread else "N/A", className="kpi-value"
                        ),
                    ],
                    className="kpi-card p-3 text-center",
                ),
                xs=6,
                md=3,
            ),
            dbc.Col(
                html.Div(
                    [
                        html.Div("Avg Slippage", className="kpi-label text-muted"),
                        html.Div(
                            f"${avg_slippage:+.4f}" if avg_slippage else "N/A",
                            className="kpi-value",
                            style={
                                "color": "#FF6B6B"
                                if avg_slippage and avg_slippage > 0
                                else "#00CC96"
                            },
                        ),
                    ],
                    className="kpi-card p-3 text-center",
                ),
                xs=6,
                md=3,
            ),
            dbc.Col(
                html.Div(
                    [
                        html.Div("Fill Rate", className="kpi-label text-muted"),
                        html.Div(
                            f"{n_filled}/{n_placed}" if n_placed else "N/A", className="kpi-value"
                        ),
                    ],
                    className="kpi-card p-3 text-center",
                ),
                xs=6,
                md=3,
            ),
        ],
        className="mb-3",
    )

    sections = [kpis]

    if "city" in spread_df.columns:
        city_spread = (
            spread_df.groupby("city")
            .agg(avg_spread=("spread", "mean"), count=("spread", "count"))
            .reset_index()
            .sort_values("avg_spread", ascending=False)
        )
        if not city_spread.empty:
            fig = px.bar(
                city_spread,
                x="city",
                y="avg_spread",
                title="Average Spread by City",
                color_discrete_sequence=["#636EFA"],
            )
            fig.update_layout(**CHART_LAYOUT, yaxis_tickprefix="$")
            sections.append(dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE))

    return html.Div(sections)


# ── Main Layout ──────────────────────────────────────────────────────


def build_layout():
    """Build the full dashboard layout."""
    api_data = load_data_api_positions()
    order_data = load_order_history()
    equity_df = load_equity_curve()
    spread_df = load_spread_data()

    wallet_cash = None
    try:
        from trading.equity import get_effective_bankroll
        from trading.executor import _get_clob_client

        client = _get_clob_client()
        eq = get_effective_bankroll(client)
        wallet_cash = eq.get("wallet_balance")
    except Exception as e:
        log.warning("Wallet balance fetch failed: %s", e)

    # Header with portfolio total from Data API
    cash = wallet_cash or 0
    pos_val = api_data["total_value"] if api_data else 0
    total = cash + pos_val
    header_badge = f"${total:,.0f} (Cash ${cash:,.0f} + Positions ${pos_val:,.0f})"

    return dbc.Container(
        [
            dcc.Store(id="refresh-trigger"),
            dcc.Markdown(f"<style>{CUSTOM_CSS}</style>", dangerously_allow_html=True),
            html.H4(
                [
                    "Live Trading ",
                    dbc.Badge(header_badge, color="info", className="ms-2"),
                ],
                className="mt-3 mb-3",
            ),
            # 1. KPI Cards (Data API source of truth)
            _build_kpi_cards(api_data, order_data, wallet_cash),
            # 2. Current Positions (Data API)
            _hr(),
            _build_positions_section(api_data),
            # 3. Equity Curve
            _hr(),
            html.H6("Equity Curve", className="mt-3 mb-2"),
            _build_equity_curve(equity_df),
            # 4. P&L by Date
            _hr(),
            html.H6("P&L by Market Date", className="mt-3 mb-2"),
            _build_pnl_by_date(order_data),
            # 5. P&L by City
            _hr(),
            html.H6("P&L by City", className="mt-3 mb-2"),
            _build_city_table(order_data),
            # 6. Budget
            _hr(),
            html.H6("Budget Allocation & Usage", className="mt-3 mb-2"),
            _build_budget_table(order_data),
            # 7. All Orders
            _hr(),
            html.H6(
                f"All Live Orders ({len(order_data.get('all_orders', [])) if order_data else 0})",
                className="mt-3 mb-2",
            ),
            _build_orders_table(order_data),
            # 8. Spread Analysis
            _hr(),
            html.H6("Spread & Slippage Analysis", className="mt-3 mb-2"),
            _build_spread_section(spread_df),
            html.Div(style={"height": "60px"}),  # footer spacing
        ],
        fluid=True,
        className="p-3",
    )


# ── Dash App ─────────────────────────────────────────────────────────

app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.DARKLY],
    title="Live Trading Dashboard",
    meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}],
)

app.layout = build_layout

if __name__ == "__main__":
    config.setup_logging()
    print("Live Trading Dashboard: http://127.0.0.1:8061")
    app.run(debug=False, host="127.0.0.1", port=8061)
