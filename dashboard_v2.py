"""
Polymarket Weather Trading Dashboard (Dash + Plotly).

Exit strategy analysis built from actual dry-run orders + real market snapshot
price paths. Shows live pending orders from order_log and portfolio summary
from resolved dry-run orders.

Usage:
    python dashboard_v2.py
    # Opens at http://127.0.0.1:8060
"""

import json
import logging
import os
import sqlite3
import sys

import dash
import dash_bootstrap_components as dbc
import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Input, Output, callback, dash_table, dcc, html

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from models.signals import MAX_EDGE, MAX_PORTFOLIO_EXPOSURE, _get_city_tier, _short_label
from trading.risk import compute_initial_tp_sl, trailing_distance

log = logging.getLogger(__name__)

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


def load_live_portfolio():
    """Load live (non-dry-run) portfolio summary from order_log — full detail."""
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

        # Live order filter: exclude dry_run, blocked, error, skip
        LIVE_ALL = """status NOT IN ('dry_run', 'intraday_exit', 'cancelled')
              AND status NOT LIKE 'blocked:%' AND status NOT LIKE 'error:%'
              AND status NOT LIKE 'skip:%' AND status NOT LIKE 'invalidated%'"""

        # Resolved orders
        resolved = conn.execute(f"""
            SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered,
                   COALESCE(SUM(pnl), 0) as pnl,
                   SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins,
                   COALESCE(SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END), 0) as gross_wins,
                   COALESCE(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END), 0) as gross_losses
            FROM order_log
            WHERE {LIVE_ALL} AND resolved = 1
        """).fetchone()

        # Pending orders (placed but not yet filled or resolved)
        pending = conn.execute(f"""
            SELECT COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered
            FROM order_log
            WHERE {LIVE_ALL} AND (resolved IS NULL OR resolved = 0)
        """).fetchone()

        # P&L by city (resolved)
        city_rows = conn.execute(f"""
            SELECT city, COUNT(*) as n, SUM(size_usd) as wagered,
                   SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log
            WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY city ORDER BY pnl DESC
        """).fetchall()

        # P&L by market_date (resolved)
        date_rows = conn.execute(f"""
            SELECT market_date, COUNT(*) as n, SUM(size_usd) as wagered,
                   SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log
            WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY market_date ORDER BY market_date
        """).fetchall()

        # P&L by side (YES/NO)
        by_side = conn.execute(f"""
            SELECT side, COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered,
                   COALESCE(SUM(pnl), 0) as pnl,
                   SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log
            WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY side
        """).fetchall()

        # P&L by lead_hours (D-0 vs D-1)
        by_lead = conn.execute(f"""
            SELECT CASE
                     WHEN lead_hours <= 24 THEN 'D-0'
                     WHEN lead_hours <= 48 THEN 'D-1'
                     ELSE 'D-2+'
                   END as lead_bucket,
                   COUNT(*) as n, SUM(size_usd) as wagered,
                   SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log
            WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY lead_bucket ORDER BY lead_bucket
        """).fetchall()

        # All live order details (for trade table)
        all_orders = conn.execute(f"""
            SELECT id, ts, market_date, city, bucket, side, price, size_usd,
                   edge, lead_hours, order_id, status, resolved, won, pnl
            FROM order_log
            WHERE {LIVE_ALL}
            ORDER BY ts DESC
        """).fetchall()

        # Pending order details (open orders not yet filled/resolved)
        pending_orders = conn.execute(f"""
            SELECT id, ts, market_date, city, bucket, side, price, size_usd,
                   edge, lead_hours, order_id, status
            FROM order_log
            WHERE {LIVE_ALL} AND (resolved IS NULL OR resolved = 0)
            ORDER BY ts DESC
        """).fetchall()

        # P&L by city + side
        city_side_rows = conn.execute(f"""
            SELECT city, side, COUNT(*) as n, SUM(size_usd) as wagered,
                   SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
            FROM order_log
            WHERE {LIVE_ALL} AND resolved = 1
            GROUP BY city, side ORDER BY city, side
        """).fetchall()

        # Budget usage by city (only orders actually on the CLOB)
        budget_rows = conn.execute("""
            SELECT city, COUNT(*) as n, COALESCE(SUM(size_usd), 0) as deployed
            FROM order_log
            WHERE status IN ('placed', 'partial', 'filled')
            AND (resolved IS NULL OR resolved = 0)
            GROUP BY city ORDER BY deployed DESC
        """).fetchall()

        # Current positions from positions table (CLOB-reconciled)
        positions_data = []
        if "positions" in tables:
            pos_rows = conn.execute("""
                SELECT p.city, p.market_date, p.side, p.bucket, p.shares,
                       p.cost_basis, p.entry_price, p.condition_id,
                       ms.yes_price, ms.no_price
                FROM positions p
                LEFT JOIN (
                    SELECT condition_id, yes_price, no_price
                    FROM market_snapshots
                    GROUP BY condition_id HAVING MAX(fetch_ts)
                ) ms ON p.condition_id = ms.condition_id
                WHERE p.status = 'open'
                ORDER BY p.market_date DESC, p.city
            """).fetchall()
            for r in pos_rows:
                row = dict(r)
                mkt_price = (row["yes_price"] if row["side"] == "YES" else row["no_price"]) or 0
                mkt_value = row["shares"] * mkt_price
                row["mkt_price"] = mkt_price
                row["mkt_value"] = mkt_value
                row["unrealized_pnl"] = mkt_value - row["cost_basis"]
                positions_data.append(row)

        return {
            "resolved": dict(resolved) if resolved else {},
            "pending": dict(pending) if pending else {},
            "by_side": {r["side"]: dict(r) for r in by_side},
            "by_city": [dict(r) for r in city_rows],
            "by_city_side": [dict(r) for r in city_side_rows],
            "by_date": [dict(r) for r in date_rows],
            "by_lead": [dict(r) for r in by_lead],
            "all_orders": [dict(r) for r in all_orders],
            "pending_orders": [dict(r) for r in pending_orders],
            "budget_usage": [dict(r) for r in budget_rows],
            "positions": positions_data,
        }
    except Exception as e:
        log.warning("load_live_portfolio error: %s", e)
        return None
    finally:
        conn.close()


def load_live_equity_curve():
    """Load equity curve from live_equity_log."""
    conn = get_conn()
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "live_equity_log" not in tables:
            return pd.DataFrame()

        df = pd.read_sql_query("SELECT * FROM live_equity_log ORDER BY ts", conn)
        return df
    except Exception:
        return pd.DataFrame()
    finally:
        conn.close()


def load_spread_analysis():
    """Load spread log data for analysis."""
    conn = get_conn()
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "spread_log" not in tables:
            return pd.DataFrame()

        df = pd.read_sql_query("SELECT * FROM spread_log ORDER BY ts DESC", conn)
        return df
    except Exception:
        return pd.DataFrame()
    finally:
        conn.close()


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
               SUM(CASE WHEN resolution_source = 'wu_api' THEN 1 ELSE 0 END) as wu_count,
               COALESCE(SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END), 0) as gross_wins,
               COALESCE(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END), 0) as gross_losses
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

    by_side = conn.execute("""
        SELECT side, COUNT(*) as n, COALESCE(SUM(size_usd), 0) as wagered,
               COALESCE(SUM(pnl), 0) as pnl,
               SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
        FROM order_log WHERE status = 'dry_run' AND resolved = 1
        GROUP BY side
    """).fetchall()

    city_side_rows = conn.execute("""
        SELECT city, side, COUNT(*) as n, SUM(size_usd) as wagered,
               SUM(pnl) as pnl, SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) as wins
        FROM order_log WHERE status = 'dry_run' AND resolved = 1
        GROUP BY city, side ORDER BY city, side
    """).fetchall()

    # Per-order data for compounding simulation
    order_rows = conn.execute("""
        SELECT id, market_date, side, price, size_usd, won, pnl, lead_hours
        FROM order_log WHERE status = 'dry_run' AND resolved = 1
        ORDER BY market_date, id
    """).fetchall()

    conn.close()
    return {
        "resolved": dict(resolved),
        "pending": dict(pending),
        "by_side": {r["side"]: dict(r) for r in by_side},
        "by_city": [dict(r) for r in city_rows],
        "by_city_side": [dict(r) for r in city_side_rows],
        "by_date": [dict(r) for r in date_rows],
        "orders": [dict(r) for r in order_rows],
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


def load_exit_strategy_analysis():
    """Build exit strategy analysis from resolved dry-run orders + market snapshot price paths."""
    conn = get_conn()

    # Load all resolved dry-run orders
    orders = conn.execute("""
        SELECT id, ts, market_date, city, bucket, side, price, size_usd,
               edge, lead_hours, won, pnl
        FROM order_log
        WHERE status = 'dry_run' AND resolved = 1
        ORDER BY market_date, ts
    """).fetchall()

    if not orders:
        conn.close()
        return None, pd.DataFrame(), pd.DataFrame()

    orders = [dict(o) for o in orders]

    # Collect distinct (city, market_date) pairs for snapshot loading
    city_date_pairs = {(o["city"], o["market_date"]) for o in orders}

    # Pre-load market snapshots only for relevant (city, market_date) pairs
    # Key: (city, market_date, short_label) -> list of (fetch_ts, yes_price)
    snapshot_cache = {}
    for city, market_date in city_date_pairs:
        rows = conn.execute(
            """
            SELECT fetch_ts, bucket_label, yes_price
            FROM market_snapshots
            WHERE city = ? AND market_date = ?
            ORDER BY fetch_ts
            """,
            [city, market_date],
        ).fetchall()
        for r in rows:
            short = _short_label(r["bucket_label"])
            key = (city, market_date, short)
            if key not in snapshot_cache:
                snapshot_cache[key] = []
            snapshot_cache[key].append((r["fetch_ts"], r["yes_price"]))

    conn.close()

    # Process each order through the TP/SL simulation
    trade_records = []
    for o in orders:
        entry_price = o["price"]  # already token-specific
        side = o["side"]
        city = o["city"]
        market_date = o["market_date"]
        bucket = o["bucket"]
        size_usd = o["size_usd"]
        edge = o["edge"] if o["edge"] is not None else 0.05
        won = o["won"]
        order_ts = o["ts"]  # "YYYY-MM-DD HH:MM:SS"

        # Derive tier and fair value
        if entry_price < 0.10:
            tier = "lotto"
        elif entry_price <= 0.50:
            tier = "core"
        else:
            tier = "expensive"

        city_tier = _get_city_tier(city)
        fair_value = entry_price + edge

        # Apply slippage to entry
        slipped_entry = entry_price * (1 + SLIPPAGE_PCT)
        shares = size_usd / slipped_entry if slipped_entry > 0 else 0
        cost_basis = size_usd

        # Hold P&L: binary resolution
        resolution_value = 1.0 if won else 0.0
        hold_pnl = (resolution_value - slipped_entry) * shares

        # Get price path after order entry
        snap_key = (city, market_date, bucket)
        price_path = snapshot_cache.get(snap_key, [])

        # Convert order_ts to comparable format
        # order_log: "YYYY-MM-DD HH:MM:SS", snapshots: "YYYY-MM-DDTHH:MM:SSZ"
        order_ts_norm = order_ts.replace(" ", "T") + "Z" if "T" not in order_ts else order_ts

        # Filter to snapshots AFTER entry
        post_entry = [(ts, yp) for ts, yp in price_path if ts > order_ts_norm]

        # Compute TP/SL levels
        tp_price, sl_price = compute_initial_tp_sl(slipped_entry, fair_value, side)

        # Simulate exit
        exit_pnl = hold_pnl  # default: hold to resolution
        exit_type = "hold"
        exit_ts = None
        partial_exits = 0

        if tp_price > 0 or sl_price > 0:
            # Walk through price path
            trail_high = slipped_entry
            current_tp = tp_price
            current_sl = sl_price
            partial_done = False

            for snap_ts, yes_price in post_entry:
                # Convert snapshot yes_price to token price
                if side == "NO":
                    token_price = 1.0 - yes_price if yes_price is not None else None
                else:
                    token_price = yes_price

                if token_price is None:
                    continue

                # Check SL
                if current_sl > 0 and token_price <= current_sl:
                    slipped_exit = token_price * (1 - SLIPPAGE_PCT)
                    exit_pnl = (slipped_exit - slipped_entry) * shares
                    exit_type = "sl"
                    exit_ts = snap_ts
                    break

                # Check TP
                if current_tp > 0 and token_price >= current_tp:
                    if not partial_done:
                        # Partial exit: sell 75%
                        exit_shares = shares * 0.75
                        runner_shares = shares * 0.25
                        slipped_exit = token_price * (1 - SLIPPAGE_PCT)
                        partial_pnl = (slipped_exit - slipped_entry) * exit_shares
                        partial_done = True
                        partial_exits = 1

                        # Runners: hold to resolution
                        runner_pnl = (resolution_value - slipped_entry) * runner_shares
                        exit_pnl = partial_pnl + runner_pnl
                        exit_type = "tp_partial"
                        exit_ts = snap_ts
                        # Don't break — continue to see if we get a full TP
                    else:
                        # Full TP on runners
                        slipped_exit = token_price * (1 - SLIPPAGE_PCT)
                        runner_pnl = (slipped_exit - slipped_entry) * shares * 0.25
                        # Recalculate: partial was already captured
                        exit_pnl = (
                            token_price * (1 - SLIPPAGE_PCT) - slipped_entry
                        ) * shares * 0.75 + runner_pnl
                        exit_type = "tp_full"
                        exit_ts = snap_ts
                        break

                # Trailing updates
                if token_price > trail_high:
                    trail_high = token_price
                    dist = trailing_distance(token_price)

                    # Move SL to breakeven once 5c in profit
                    if token_price >= slipped_entry + 0.05:
                        current_sl = max(current_sl, slipped_entry)

                    # Trailing SL
                    trail_sl = trail_high - dist - 0.05
                    if trail_sl > current_sl:
                        current_sl = trail_sl

        trade_records.append(
            {
                "city": city,
                "date": market_date,
                "lead_hours": o["lead_hours"] or 0,
                "bucket": bucket,
                "side": side,
                "entry_price": entry_price,
                "fair_value": fair_value,
                "tier": tier,
                "city_tier": city_tier,
                "shares": round(shares, 2),
                "cost_basis": cost_basis,
                "exit_pnl": round(exit_pnl, 2),
                "hold_pnl": round(hold_pnl, 2),
                "exit_type": exit_type,
                "exit_ts": exit_ts,
                "partial_exits": partial_exits,
                "won": int(won) if won else 0,
                "edge": edge,
            }
        )

    trades_df = pd.DataFrame(trade_records)

    if trades_df.empty:
        return None, pd.DataFrame(), pd.DataFrame()

    # Build equity curve: daily exit_pnl accumulated
    daily = trades_df.groupby("date").agg(exit_pnl=("exit_pnl", "sum")).reset_index()
    daily = daily.sort_values("date")
    daily["portfolio_value"] = BANKROLL + daily["exit_pnl"].cumsum()
    daily["daily_pnl"] = daily["exit_pnl"]
    equity_df = daily[["date", "portfolio_value", "daily_pnl"]].copy()

    # Compute KPIs
    total_exit_pnl = trades_df["exit_pnl"].sum()
    total_hold_pnl = trades_df["hold_pnl"].sum()
    total_wagered = trades_df["cost_basis"].sum()

    # Max drawdown from equity curve
    peak = equity_df["portfolio_value"].cummax()
    drawdown = (equity_df["portfolio_value"] - peak) / peak * 100
    max_drawdown_pct = abs(drawdown.min()) if len(drawdown) > 0 else 0.0

    # Sharpe ratio (annualized)
    daily_pnl = equity_df["daily_pnl"]
    if len(daily_pnl) > 1 and daily_pnl.std() > 0:
        sharpe = daily_pnl.mean() / daily_pnl.std() * np.sqrt(252)
    else:
        sharpe = 0.0

    # Profit factor
    gross_wins = trades_df.loc[trades_df["exit_pnl"] > 0, "exit_pnl"].sum()
    gross_losses = trades_df.loc[trades_df["exit_pnl"] < 0, "exit_pnl"].sum()
    profit_factor = gross_wins / abs(gross_losses) if gross_losses != 0 else float("inf")

    summary = {
        "n_trades": len(trades_df),
        "total_exit_pnl": round(total_exit_pnl, 2),
        "total_hold_pnl": round(total_hold_pnl, 2),
        "total_wagered": round(total_wagered, 2),
        "max_drawdown_pct": round(max_drawdown_pct, 2),
        "sharpe": round(sharpe, 2),
        "profit_factor": round(profit_factor, 2),
        "source": "dry_run_orders",
    }

    return summary, trades_df, equity_df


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
    """Load intraday exit orders from order_log with P&L enrichment."""
    conn = get_conn()
    rows = conn.execute("""
        SELECT id, ts, market_date, city, bucket, side, price, size_usd, pnl, order_id
        FROM order_log
        WHERE status = 'intraday_exit'
        ORDER BY ts DESC
    """).fetchall()
    exits = [dict(r) for r in rows]

    # Enrich each exit with theoretical P&L from market snapshot prices
    for ex in exits:
        if ex.get("pnl") is not None:
            continue  # already has P&L

        oid = ex.get("order_id", "")
        # Try to find parent order via order_id format "intraday_XXXX"
        parent_id = None
        if oid and oid.startswith("intraday_"):
            try:
                parent_id = int(oid.split("_")[1])
            except (ValueError, IndexError):
                pass

        if parent_id is None:
            continue

        parent = conn.execute(
            "SELECT price, size_usd FROM order_log WHERE id = ?", [parent_id]
        ).fetchone()
        if not parent:
            continue

        parent_entry = parent["price"]
        parent_size = parent["size_usd"]
        parent_shares = parent_size / parent_entry if parent_entry > 0 else 0

        # Get latest snapshot price for this bucket
        city = ex.get("city", "")
        market_date = ex.get("market_date", "")
        bucket = ex.get("bucket", "")

        snap = conn.execute(
            """
            SELECT yes_price, bucket_label FROM market_snapshots
            WHERE city = ? AND market_date = ?
            ORDER BY fetch_ts DESC
            """,
            [city, market_date],
        ).fetchall()

        # Match by short label
        snap_price = None
        for s in snap:
            if _short_label(s["bucket_label"]) == bucket:
                # EXIT_NO means exiting a NO position → token price = 1 - yes_price
                # EXIT_YES means exiting a YES position → token price = yes_price
                exit_side = ex.get("side", "")
                if "NO" in exit_side:
                    snap_price = 1.0 - s["yes_price"] if s["yes_price"] is not None else None
                else:
                    snap_price = s["yes_price"]
                break

        if snap_price is not None and parent_entry > 0:
            ex["pnl"] = round((snap_price - parent_entry) * parent_shares, 2)

    conn.close()
    return exits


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
    """Build KPI cards from exit strategy analysis summary."""
    if run is None or trades_df.empty:
        return html.P(
            "No exit strategy data. Need resolved dry-run orders + market snapshots.",
            className="text-muted",
        )

    n = run["n_trades"]
    exit_pnl = run["total_exit_pnl"]
    hold_pnl = run["total_hold_pnl"]
    wagered = run["total_wagered"]
    max_dd = run["max_drawdown_pct"]
    sharpe = run["sharpe"]
    profit_factor = run["profit_factor"]

    portfolio_value = BANKROLL + exit_pnl
    bankroll_roi = exit_pnl / BANKROLL * 100
    diff = exit_pnl - hold_pnl
    wins = int(trades_df["won"].sum()) if n else 0
    win_pct = wins / n * 100 if n else 0

    pf_str = f"{profit_factor:.2f}" if profit_factor < 100 else "Inf"

    cards = [
        (
            "TP/SL Net Value",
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
            "Profit Factor",
            pf_str,
            f"Sharpe {sharpe:.2f}",
            "success" if profit_factor > 1.0 else "danger",
        ),
        (
            "Win Rate",
            f"{win_pct:.0f}%",
            f"{wins}/{n} | Max DD {max_dd:.1f}%",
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
    """Trade detail table — sortable DataTable."""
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
    display["won"] = display["won"].map(lambda x: "W" if x else "L")
    display = display.rename(
        columns={
            "city": "City",
            "date": "Date",
            "side": "Side",
            "bucket": "Bucket",
            "entry_price": "Entry",
            "cost_basis": "Size",
            "exit_type": "Exit Type",
            "hold_pnl": "Hold",
            "exit_pnl": "TP/SL",
            "won": "W/L",
            "tier": "Tier",
        }
    )

    return dash_table.DataTable(
        data=display.to_dict("records"),
        columns=[
            {"name": "City", "id": "City"},
            {"name": "Date", "id": "Date"},
            {"name": "Side", "id": "Side"},
            {"name": "Bucket", "id": "Bucket"},
            {"name": "Entry", "id": "Entry", "type": "numeric", "format": {"specifier": "$.3f"}},
            {"name": "Size", "id": "Size", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "Exit Type", "id": "Exit Type"},
            {"name": "Hold", "id": "Hold", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "TP/SL", "id": "TP/SL", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "W/L", "id": "W/L"},
            {"name": "Tier", "id": "Tier"},
        ],
        sort_by=[{"column_id": "Date", "direction": "desc"}],
        **DATATABLE_STYLE,
        style_data_conditional=[
            {"if": {"filter_query": "{TP/SL} > 0", "column_id": "TP/SL"}, "color": "#00CC96"},
            {"if": {"filter_query": "{TP/SL} < 0", "column_id": "TP/SL"}, "color": "#EF553B"},
            {"if": {"filter_query": "{Hold} > 0", "column_id": "Hold"}, "color": "#00CC96"},
            {"if": {"filter_query": "{Hold} < 0", "column_id": "Hold"}, "color": "#EF553B"},
        ],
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
    """Table of pending (unresolved) orders — sortable DataTable."""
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
                "Price": o["price"],
                "Size": o["size_usd"],
                "Edge": round((o["edge"] or 0) * 100, 1),
                "Lead": f"D-{(o['lead_hours'] or 0) // 24}",
            }
        )

    df = pd.DataFrame(rows)
    return dash_table.DataTable(
        data=df.to_dict("records"),
        columns=[
            {"name": "Date", "id": "Date"},
            {"name": "City", "id": "City"},
            {"name": "Side", "id": "Side"},
            {"name": "Bucket", "id": "Bucket"},
            {"name": "Price", "id": "Price", "type": "numeric", "format": {"specifier": "$.3f"}},
            {"name": "Size", "id": "Size", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "Edge%", "id": "Edge", "type": "numeric", "format": {"specifier": ".1f"}},
            {"name": "Lead", "id": "Lead"},
        ],
        sort_by=[{"column_id": "Date", "direction": "desc"}],
        **DATATABLE_STYLE,
    )


def _build_budget_table():
    rows = []
    for city in sorted(config.CITY_ALLOCATIONS, key=lambda c: -config.CITY_ALLOCATIONS[c]):
        alloc = config.CITY_ALLOCATIONS[city]
        budget = BANKROLL * alloc * MAX_PORTFOLIO_EXPOSURE
        rows.append({"City": city, "Alloc%": round(alloc * 100), "Budget": round(budget)})

    df = pd.DataFrame(rows)
    total = BANKROLL * MAX_PORTFOLIO_EXPOSURE
    footer = pd.DataFrame([{"City": "TOTAL", "Alloc%": 100, "Budget": round(total)}])
    df = pd.concat([df, footer], ignore_index=True)

    return dash_table.DataTable(
        data=df.to_dict("records"),
        columns=[
            {"name": "City", "id": "City"},
            {"name": "Alloc%", "id": "Alloc%", "type": "numeric", "format": {"specifier": ".0f"}},
            {"name": "Budget", "id": "Budget", "type": "numeric", "format": {"specifier": "$,.0f"}},
        ],
        sort_by=[{"column_id": "Budget", "direction": "desc"}],
        **DATATABLE_STYLE,
    )


# ── Portfolio Section (from order_log) ───────────────────────────────


def _build_portfolio_section(portfolio):
    """Build the Total Portfolio overview from dry-run order_log."""
    import math

    r = portfolio["resolved"]
    p = portfolio["pending"]
    total_orders = r["n"] + p["n"]
    total_deployed = r["wagered"] + p["wagered"]
    realized_pnl = r["pnl"]
    roi = realized_pnl / r["wagered"] * 100 if r["wagered"] else 0
    win_rate = r["wins"] / r["n"] * 100 if r["n"] else 0
    net_value = BANKROLL + realized_pnl

    # Profit factor: gross wins / abs(gross losses)
    gross_wins = r.get("gross_wins", 0) or 0
    gross_losses = r.get("gross_losses", 0) or 0
    profit_factor = gross_wins / abs(gross_losses) if gross_losses else float("inf")

    # Capital efficiency: P&L / total capital deployed (resolved + pending)
    cap_efficiency = realized_pnl / total_deployed * 100 if total_deployed else 0
    # Turnover ratio: total wagered / bankroll (how many times capital recycled)
    turnover = total_deployed / BANKROLL if BANKROLL else 0

    # Max drawdown from daily equity curve
    date_data = portfolio["by_date"]
    max_dd_pct = 0.0
    if date_data:
        equity = BANKROLL
        peak = equity
        for d in date_data:
            equity += d["pnl"]
            if equity > peak:
                peak = equity
            dd = (peak - equity) / peak if peak > 0 else 0
            if dd > max_dd_pct:
                max_dd_pct = dd
    max_dd_pct *= 100

    # Sharpe ratio (annualized, daily P&L basis)
    sharpe = 0.0
    if date_data and len(date_data) >= 2:
        daily_pnls = [d["pnl"] for d in date_data]
        mean_d = sum(daily_pnls) / len(daily_pnls)
        var_d = sum((x - mean_d) ** 2 for x in daily_pnls) / (len(daily_pnls) - 1)
        if var_d > 0:
            sharpe = (mean_d / math.sqrt(var_d)) * math.sqrt(365)

    kpi_cards = dbc.Row(
        [
            # Row 1: Key performance metrics first
            dbc.Col(
                make_kpi_card(
                    "Profit Factor",
                    f"{profit_factor:.2f}" if profit_factor != float("inf") else "INF",
                    f"${gross_wins:,.0f} won / ${abs(gross_losses):,.0f} lost",
                    "success" if profit_factor > 1 else "danger",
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
                    "Sharpe Ratio",
                    f"{sharpe:.1f}",
                    f"Annualized, {len(date_data)} trading days",
                    "success" if sharpe > 2 else ("warning" if sharpe > 1 else "danger"),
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
                    f"{roi:+.1f}% ROI on wagered",
                    "success" if realized_pnl > 0 else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Max Drawdown",
                    f"{max_dd_pct:.1f}%",
                    f"Peak-to-trough on ${BANKROLL:,.0f} bankroll",
                    "success" if max_dd_pct < 5 else ("warning" if max_dd_pct < 15 else "danger"),
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Capital Efficiency",
                    f"{cap_efficiency:.0f}%",
                    f"{turnover:.1f}x turnover on ${BANKROLL:,.0f}",
                    "success" if cap_efficiency > 50 else "info",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
        ],
        className="g-3",
    )

    # ── Net Portfolio Value + Capital Deployed row ──
    value_cards = dbc.Row(
        [
            dbc.Col(
                make_kpi_card(
                    "Net Portfolio Value",
                    f"${net_value:,.0f}",
                    f"{(net_value / BANKROLL - 1) * 100:+.1f}% total return",
                    "success" if net_value > BANKROLL else "danger",
                ),
                xs=6,
                md=3,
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
                md=3,
                className="mb-3",
            ),
        ],
        className="g-3",
    )

    # YES vs NO breakdown
    by_side = portfolio.get("by_side", {})
    yes_data = by_side.get("YES", {"n": 0, "wins": 0, "pnl": 0, "wagered": 0})
    no_data = by_side.get("NO", {"n": 0, "wins": 0, "pnl": 0, "wagered": 0})
    yes_wr = yes_data["wins"] / yes_data["n"] * 100 if yes_data["n"] else 0
    no_wr = no_data["wins"] / no_data["n"] * 100 if no_data["n"] else 0
    yes_roi = yes_data["pnl"] / yes_data["wagered"] * 100 if yes_data["wagered"] else 0
    no_roi = no_data["pnl"] / no_data["wagered"] * 100 if no_data["wagered"] else 0

    side_cards = dbc.Row(
        [
            dbc.Col(
                make_kpi_card(
                    "YES Trades",
                    fmt_dollar(yes_data["pnl"]),
                    f"{yes_data['n']} trades, {yes_wr:.0f}% win, {yes_roi:+.0f}% ROI",
                    "success" if yes_data["pnl"] > 0 else "danger",
                ),
                xs=6,
                md=3,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "NO Trades",
                    fmt_dollar(no_data["pnl"]),
                    f"{no_data['n']} trades, {no_wr:.0f}% win, {no_roi:+.0f}% ROI",
                    "success" if no_data["pnl"] > 0 else "danger",
                ),
                xs=6,
                md=3,
                className="mb-3",
            ),
        ],
        className="g-3 mt-2",
    )

    # City P&L table
    city_data = portfolio["by_city"]
    if city_data:
        city_rows = []
        for c in city_data:
            city = c["city"] or "?"
            alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
            wr = round(c["wins"] / c["n"] * 100) if c["n"] else 0
            croi = round(c["pnl"] / c["wagered"] * 100) if c["wagered"] else 0
            city_rows.append(
                {
                    "City": city,
                    "Tier": f"T{1 if alloc >= 0.08 else 2 if alloc >= 0.05 else 3 if alloc >= 0.03 else 4}",
                    "Trades": c["n"],
                    "Win%": wr,
                    "Wagered": round(c["wagered"]),
                    "P&L": round(c["pnl"]),
                    "ROI%": croi,
                }
            )

        city_df = pd.DataFrame(city_rows)
        city_table = dash_table.DataTable(
            data=city_df.to_dict("records"),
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
                {"name": "ROI%", "id": "ROI%", "type": "numeric", "format": {"specifier": ".0f"}},
            ],
            sort_by=[{"column_id": "P&L", "direction": "desc"}],
            **DATATABLE_STYLE,
            style_data_conditional=[
                {"if": {"filter_query": "{P&L} > 0", "column_id": "P&L"}, "color": "#00CC96"},
                {"if": {"filter_query": "{P&L} < 0", "column_id": "P&L"}, "color": "#EF553B"},
            ],
        )
    else:
        city_table = html.P("No city data.", className="text-muted")

    # City + Side breakdown table
    city_side_data = portfolio.get("by_city_side", [])
    if city_side_data:
        # Group by city: {city: {"YES": {...}, "NO": {...}}}
        city_side_map = {}
        for row in city_side_data:
            city = row["city"] or "?"
            side = row["side"] or "?"
            city_side_map.setdefault(city, {})[side] = row

        city_side_rows = []
        for city in sorted(city_side_map.keys()):
            alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
            tier = f"T{1 if alloc >= 0.08 else 2 if alloc >= 0.05 else 3 if alloc >= 0.03 else 4}"
            sides = city_side_map[city]
            yes = sides.get("YES", {"n": 0, "wins": 0, "pnl": 0, "wagered": 0})
            no = sides.get("NO", {"n": 0, "wins": 0, "pnl": 0, "wagered": 0})
            yes_wr = round(yes["wins"] / yes["n"] * 100) if yes["n"] else 0
            no_wr = round(no["wins"] / no["n"] * 100) if no["n"] else 0
            total_pnl = round((yes.get("pnl") or 0) + (no.get("pnl") or 0))
            city_side_rows.append(
                {
                    "City": city,
                    "Tier": tier,
                    "YES N": yes["n"],
                    "YES Win%": yes_wr,
                    "YES P&L": round(yes.get("pnl") or 0),
                    "NO N": no["n"],
                    "NO Win%": no_wr,
                    "NO P&L": round(no.get("pnl") or 0),
                    "Total P&L": total_pnl,
                }
            )

        cs_df = pd.DataFrame(city_side_rows)
        city_side_table = dash_table.DataTable(
            data=cs_df.to_dict("records"),
            columns=[
                {"name": "City", "id": "City"},
                {"name": "Tier", "id": "Tier"},
                {"name": "YES N", "id": "YES N", "type": "numeric"},
                {"name": "YES Win%", "id": "YES Win%", "type": "numeric"},
                {
                    "name": "YES P&L",
                    "id": "YES P&L",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
                {"name": "NO N", "id": "NO N", "type": "numeric"},
                {"name": "NO Win%", "id": "NO Win%", "type": "numeric"},
                {
                    "name": "NO P&L",
                    "id": "NO P&L",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
                {
                    "name": "Total P&L",
                    "id": "Total P&L",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
            ],
            sort_by=[{"column_id": "Total P&L", "direction": "desc"}],
            **DATATABLE_STYLE,
            style_data_conditional=[
                {
                    "if": {"filter_query": "{Total P&L} > 0", "column_id": "Total P&L"},
                    "color": "#00CC96",
                },
                {
                    "if": {"filter_query": "{Total P&L} < 0", "column_id": "Total P&L"},
                    "color": "#EF553B",
                },
                {
                    "if": {"filter_query": "{YES P&L} > 0", "column_id": "YES P&L"},
                    "color": "#00CC96",
                },
                {
                    "if": {"filter_query": "{YES P&L} < 0", "column_id": "YES P&L"},
                    "color": "#EF553B",
                },
                {"if": {"filter_query": "{NO P&L} > 0", "column_id": "NO P&L"}, "color": "#00CC96"},
                {"if": {"filter_query": "{NO P&L} < 0", "column_id": "NO P&L"}, "color": "#EF553B"},
            ],
        )
    else:
        city_side_table = html.P("No city-side data.", className="text-muted")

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

    # ── Compounding Scenarios ──
    compounding_section = _build_compounding_section(portfolio, date_data)

    return html.Div(
        [
            html.H5("Dry-Run Portfolio (order_log)", className="section-header"),
            kpi_cards,
            value_cards,
            side_cards,
            dbc.Row(
                [
                    dbc.Col(pnl_chart, xs=12, lg=7, className="mb-3"),
                    dbc.Col(city_table, xs=12, lg=5, className="mb-3"),
                ],
                className="mt-3",
            ),
            html.H6("City Performance by Side", className="section-header mt-4"),
            dbc.Row(
                [
                    dbc.Col(city_side_table, xs=12, className="mb-3"),
                ],
                className="mt-2",
            ),
            compounding_section,
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
        ]
    )


def _simulate_compound(orders_by_date, dates, bankroll, compound_rate, trade_filter):
    """Simulate P&L with optional compounding. Returns metrics dict."""
    import math

    equity = bankroll
    equity_curve = [("Start", equity)]
    daily_pnls = []
    peak = equity
    max_dd = 0
    gross_win = 0
    gross_loss = 0
    total_trades = 0
    total_wins = 0

    for d in dates:
        day_trades = [t for t in orders_by_date.get(d, []) if trade_filter(t)]
        if not day_trades:
            continue

        if compound_rate == 0:
            scale = 1.0
        else:
            raw_scale = equity / bankroll
            scale = 1.0 + compound_rate * (raw_scale - 1.0)
            scale = max(0.1, scale)

        day_pnl = 0
        for t in day_trades:
            scaled_pnl = t["pnl"] * scale
            day_pnl += scaled_pnl
            total_trades += 1
            if t["won"]:
                total_wins += 1
            if scaled_pnl > 0:
                gross_win += scaled_pnl
            else:
                gross_loss += abs(scaled_pnl)

        equity += day_pnl
        equity_curve.append((d, equity))
        daily_pnls.append(day_pnl)

        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak if peak > 0 else 0
        if dd > max_dd:
            max_dd = dd

    pf = gross_win / gross_loss if gross_loss > 0 else float("inf")
    total_pnl = equity - bankroll
    roi_val = total_pnl / bankroll * 100

    sharpe_val = 0
    if len(daily_pnls) >= 2:
        mean = sum(daily_pnls) / len(daily_pnls)
        var = sum((x - mean) ** 2 for x in daily_pnls) / (len(daily_pnls) - 1)
        if var > 0:
            sharpe_val = (mean / math.sqrt(var)) * math.sqrt(365)

    return {
        "equity": equity,
        "pnl": total_pnl,
        "roi": roi_val,
        "trades": total_trades,
        "wins": total_wins,
        "win_rate": total_wins / total_trades * 100 if total_trades else 0,
        "pf": pf,
        "sharpe": sharpe_val,
        "max_dd": max_dd * 100,
        "equity_curve": equity_curve,
    }


def _build_compounding_section(portfolio, date_data):
    """Build compounding scenarios comparison with equity curve chart."""
    from collections import defaultdict

    orders = portfolio.get("orders", [])
    if not orders or not date_data:
        return html.Div()

    orders_by_date = defaultdict(list)
    for o in orders:
        orders_by_date[o["market_date"]].append(o)
    dates = sorted(orders_by_date.keys())

    def is_d0(t):
        lh = t.get("lead_hours")
        return lh is not None and lh <= 24

    def not_lotto(t):
        return t["price"] >= 0.10

    scenarios = [
        ("Fixed $10K", 0.0, lambda t: True),
        ("Full Compound", 1.0, lambda t: True),
        ("50% Reinvest", 0.5, lambda t: True),
        ("D-0 Only (Compound)", 1.0, is_d0),
        ("D-0 Only (Fixed)", 0.0, is_d0),
        ("No Lotto (Compound)", 1.0, not_lotto),
    ]

    results = []
    for name, rate, filt in scenarios:
        res = _simulate_compound(orders_by_date, dates, BANKROLL, rate, filt)
        res["name"] = name
        results.append(res)

    # Scenario comparison table
    table_data = []
    for res in results:
        pf_str = f"{res['pf']:.2f}" if res["pf"] != float("inf") else "INF"
        table_data.append(
            {
                "Scenario": res["name"],
                "Equity": round(res["equity"]),
                "P&L": round(res["pnl"]),
                "ROI": round(res["roi"], 1),
                "PF": pf_str,
                "Sharpe": round(res["sharpe"], 1),
                "Max DD": f"{res['max_dd']:.1f}%",
                "Trades": res["trades"],
                "Win%": round(res["win_rate"], 1),
            }
        )

    scenario_table = dash_table.DataTable(
        data=table_data,
        columns=[
            {"name": "Scenario", "id": "Scenario"},
            {"name": "Equity", "id": "Equity", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "P&L", "id": "P&L", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "ROI%", "id": "ROI", "type": "numeric", "format": {"specifier": ".1f"}},
            {"name": "PF", "id": "PF"},
            {"name": "Sharpe", "id": "Sharpe"},
            {"name": "Max DD", "id": "Max DD"},
            {"name": "Trades", "id": "Trades", "type": "numeric"},
            {"name": "Win%", "id": "Win%", "type": "numeric"},
        ],
        **DATATABLE_STYLE,
        style_data_conditional=[
            {"if": {"filter_query": "{P&L} > 0", "column_id": "P&L"}, "color": "#00CC96"},
            {"if": {"filter_query": "{P&L} < 0", "column_id": "P&L"}, "color": "#EF553B"},
        ],
    )

    # Equity curve chart
    fig = go.Figure()
    colors = ["#636EFA", "#00CC96", "#EF553B", "#AB63FA", "#FFA15A", "#FF6692"]
    for i, res in enumerate(results):
        curve = res["equity_curve"]
        fig.add_trace(
            go.Scatter(
                x=[c[0] for c in curve],
                y=[c[1] for c in curve],
                name=res["name"],
                mode="lines+markers",
                line=dict(color=colors[i % len(colors)], width=2),
                marker=dict(size=5),
            )
        )
    _apply_layout(
        fig, "Compounding Scenarios — Equity Curves", height=400, yaxis_title="Equity ($)"
    )

    return html.Div(
        [
            html.H6("Compounding Scenarios", className="section-header mt-4"),
            dbc.Row(
                [
                    dbc.Col(
                        dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                        xs=12,
                        lg=7,
                        className="mb-3",
                    ),
                    dbc.Col(scenario_table, xs=12, lg=5, className="mb-3"),
                ],
                className="mt-2",
            ),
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
    """Per-city calibration table — sortable DataTable."""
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
    city_cal["win_pct"] = (city_cal["wins"] / city_cal["n"] * 100).round(0)
    city_cal["roi"] = (city_cal["pnl"] / city_cal["wagered"] * 100).round(0)
    city_cal["avg_edge_pct"] = (city_cal["avg_edge"] * 100).round(1)
    city_cal["pnl"] = city_cal["pnl"].round(0)

    display = city_cal[["city", "n", "win_pct", "avg_edge_pct", "pnl", "roi"]].copy()
    display.columns = ["City", "N", "Win%", "Avg Edge%", "P&L", "ROI%"]

    return dash_table.DataTable(
        data=display.to_dict("records"),
        columns=[
            {"name": "City", "id": "City"},
            {"name": "N", "id": "N", "type": "numeric"},
            {"name": "Win%", "id": "Win%", "type": "numeric"},
            {
                "name": "Avg Edge%",
                "id": "Avg Edge%",
                "type": "numeric",
                "format": {"specifier": ".1f"},
            },
            {"name": "P&L", "id": "P&L", "type": "numeric", "format": {"specifier": "$,.0f"}},
            {"name": "ROI%", "id": "ROI%", "type": "numeric", "format": {"specifier": ".0f"}},
        ],
        sort_by=[{"column_id": "P&L", "direction": "desc"}],
        **DATATABLE_STYLE,
        style_data_conditional=[
            {"if": {"filter_query": "{P&L} > 0", "column_id": "P&L"}, "color": "#00CC96"},
            {"if": {"filter_query": "{P&L} < 0", "column_id": "P&L"}, "color": "#EF553B"},
        ],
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
    """Delta calibration detail table — sortable DataTable."""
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
                "Delta": round(d["delta"], 3),
                "Cal?": "YES" if d["delta_calibrated"] else "no",
                "N": d["delta_n"],
                "Sigma0": round(sigma0, 2),
                "Spread": round(d["mean_spread"], 1),
                "RB(D0)": round(rb0, 2),
                "RB(D1)": round(rb24, 2),
            }
        )

    df = pd.DataFrame(rows)
    return dash_table.DataTable(
        data=df.to_dict("records"),
        columns=[
            {"name": "City", "id": "City"},
            {"name": "Delta", "id": "Delta", "type": "numeric", "format": {"specifier": ".3f"}},
            {"name": "Cal?", "id": "Cal?"},
            {"name": "N", "id": "N", "type": "numeric"},
            {"name": "Sigma0", "id": "Sigma0", "type": "numeric", "format": {"specifier": ".2f"}},
            {"name": "Spread", "id": "Spread", "type": "numeric", "format": {"specifier": ".1f"}},
            {"name": "RB(D0)", "id": "RB(D0)", "type": "numeric", "format": {"specifier": ".2f"}},
            {"name": "RB(D1)", "id": "RB(D1)", "type": "numeric", "format": {"specifier": ".2f"}},
        ],
        sort_by=[{"column_id": "N", "direction": "desc"}],
        **DATATABLE_STYLE,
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


def _load_intraday_matrix():
    """Run the 4-scenario intraday exit simulation matrix."""
    from scripts.sim_intraday_exits import simulate_city

    cities = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]
    scenarios = [
        ("Both OFF", False, False),
        ("YES only", True, False),
        ("NO only", False, True),
        ("Both ON", True, True),
    ]

    rows = []
    for label, yes_flag, no_flag in scenarios:
        all_results = []
        for city in cities:
            if city not in config.CITIES:
                continue
            results = simulate_city(city, verbose=False, yes_truncated=yes_flag, no_floor=no_flag)
            all_results.extend(results)

        triggered = [r for r in all_results if r["exit_triggered"]]
        hold_total = sum(r["hold_pnl"] for r in all_results)
        exit_total = sum(
            r["exit_pnl"] if r["exit_triggered"] else r["hold_pnl"] for r in all_results
        )
        n_exits_t = len(triggered)
        n_saved = sum(1 for r in triggered if r["pnl_diff"] > 0)

        yes_exits = [r for r in triggered if r["exit_reason"] == "YES_truncated"]
        no_exits = [r for r in triggered if r["exit_reason"] == "NO_floor"]

        rows.append(
            {
                "Scenario": label,
                "D-0 Orders": len(all_results),
                "Exits": n_exits_t,
                "Saved": f"{n_saved}/{n_exits_t}" if n_exits_t else "0/0",
                "Hold P&L": round(hold_total),
                "With Exits P&L": round(exit_total),
                "Net EV": round(exit_total - hold_total),
                "YES Exits": len(yes_exits),
                "YES EV": round(sum(r["pnl_diff"] for r in yes_exits)),
                "NO Exits": len(no_exits),
                "NO EV": round(sum(r["pnl_diff"] for r in no_exits)),
            }
        )

    return rows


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
                    "Price": e.get("price"),
                    "Size": e.get("size_usd"),
                    "P&L": e.get("pnl"),
                }
            )
        ex_df = pd.DataFrame(exit_rows)
        exit_table = dash_table.DataTable(
            data=ex_df.to_dict("records"),
            columns=[
                {"name": "Date", "id": "Date"},
                {"name": "City", "id": "City"},
                {"name": "Bucket", "id": "Bucket"},
                {"name": "Side", "id": "Side"},
                {
                    "name": "Price",
                    "id": "Price",
                    "type": "numeric",
                    "format": {"specifier": "$.2f"},
                },
                {"name": "Size", "id": "Size", "type": "numeric", "format": {"specifier": "$,.0f"}},
                {"name": "P&L", "id": "P&L", "type": "numeric", "format": {"specifier": "$,.2f"}},
            ],
            sort_by=[{"column_id": "Date", "direction": "desc"}],
            **DATATABLE_STYLE,
            style_data_conditional=[
                {"if": {"filter_query": "{P&L} > 0", "column_id": "P&L"}, "color": "#00CC96"},
                {"if": {"filter_query": "{P&L} < 0", "column_id": "P&L"}, "color": "#EF553B"},
            ],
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

    # Scenario matrix simulation
    try:
        matrix_rows = _load_intraday_matrix()
        matrix_df = pd.DataFrame(matrix_rows)
        best = max(matrix_rows, key=lambda r: r["Net EV"])
        matrix_table = dash_table.DataTable(
            data=matrix_df.to_dict("records"),
            columns=[
                {"name": "Scenario", "id": "Scenario"},
                {"name": "D-0 Orders", "id": "D-0 Orders", "type": "numeric"},
                {"name": "Exits", "id": "Exits", "type": "numeric"},
                {"name": "Saved", "id": "Saved"},
                {
                    "name": "Hold P&L",
                    "id": "Hold P&L",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
                {
                    "name": "With Exits P&L",
                    "id": "With Exits P&L",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
                {
                    "name": "Net EV",
                    "id": "Net EV",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
                {"name": "YES Exits", "id": "YES Exits", "type": "numeric"},
                {
                    "name": "YES EV",
                    "id": "YES EV",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
                {"name": "NO Exits", "id": "NO Exits", "type": "numeric"},
                {
                    "name": "NO EV",
                    "id": "NO EV",
                    "type": "numeric",
                    "format": {"specifier": "$,.0f"},
                },
            ],
            **DATATABLE_STYLE,
            style_data_conditional=[
                {"if": {"filter_query": "{Net EV} > 0", "column_id": "Net EV"}, "color": "#00CC96"},
                {"if": {"filter_query": "{Net EV} < 0", "column_id": "Net EV"}, "color": "#EF553B"},
                {"if": {"filter_query": "{YES EV} > 0", "column_id": "YES EV"}, "color": "#00CC96"},
                {"if": {"filter_query": "{YES EV} < 0", "column_id": "YES EV"}, "color": "#EF553B"},
                {"if": {"filter_query": "{NO EV} > 0", "column_id": "NO EV"}, "color": "#00CC96"},
                {"if": {"filter_query": "{NO EV} < 0", "column_id": "NO EV"}, "color": "#EF553B"},
            ],
        )
        matrix_section = html.Div(
            [
                html.H6("Exit Flag Scenario Matrix", className="section-header mt-3"),
                html.P(
                    f"Simulation on {matrix_rows[0]['D-0 Orders']} resolved D-0 orders | "
                    f"Best: {best['Scenario']} (Net EV ${best['Net EV']:+,})",
                    className="text-muted small mb-2",
                ),
                matrix_table,
            ]
        )
    except Exception:
        matrix_section = html.Div()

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
            matrix_section,
            html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}),
        ]
    )


# ── Live Trading Tab Builder ──────────────────────────────────────────


def _build_live_tab(live_portfolio, equity_df, spread_df):
    """Build the Live Trading tab contents — always shows all sections."""
    import math

    from config import LIVE_BANKROLL_START, LIVE_DAILY_LOSS_PCT

    sections = []
    _no_data = html.P("Awaiting live data...", className="text-muted ms-2 mb-2")

    r = live_portfolio.get("resolved", {}) if live_portfolio else {}
    p = live_portfolio.get("pending", {}) if live_portfolio else {}

    n_resolved = r.get("n", 0)
    total_pnl = r.get("pnl", 0) or 0
    wagered = r.get("wagered", 0) or 0
    wins = r.get("wins", 0) or 0
    gross_wins = r.get("gross_wins", 0) or 0
    gross_losses = r.get("gross_losses", 0) or 0
    n_pending = p.get("n", 0)
    pending_wagered = p.get("wagered", 0) or 0

    win_rate = (wins / n_resolved * 100) if n_resolved > 0 else 0
    profit_factor = abs(gross_wins / gross_losses) if gross_losses else float("inf")
    total_equity = LIVE_BANKROLL_START + total_pnl
    roi = (total_pnl / wagered * 100) if wagered else 0
    total_deployed = wagered + pending_wagered
    cap_efficiency = total_pnl / total_deployed * 100 if total_deployed else 0
    daily_loss_cap = total_equity * LIVE_DAILY_LOSS_PCT

    # Max drawdown + Sharpe from date data
    date_data = live_portfolio.get("by_date", []) if live_portfolio else []
    max_dd_pct = 0.0
    sharpe = 0.0
    if date_data:
        equity_running = LIVE_BANKROLL_START
        peak = equity_running
        for d in date_data:
            equity_running += d["pnl"]
            if equity_running > peak:
                peak = equity_running
            dd = (peak - equity_running) / peak if peak > 0 else 0
            if dd > max_dd_pct:
                max_dd_pct = dd
        max_dd_pct *= 100
        if len(date_data) >= 2:
            daily_pnls = [d["pnl"] for d in date_data]
            mean_d = sum(daily_pnls) / len(daily_pnls)
            var_d = sum((x - mean_d) ** 2 for x in daily_pnls) / (len(daily_pnls) - 1)
            if var_d > 0:
                sharpe = (mean_d / math.sqrt(var_d)) * math.sqrt(365)

    all_orders = live_portfolio.get("all_orders", []) if live_portfolio else []
    n_total_orders = len(all_orders)

    # ═══════════════════════════════════════════════════════════════════
    # HEADER
    # ═══════════════════════════════════════════════════════════════════
    sections.append(
        html.H5(
            f"Live Trading — ${LIVE_BANKROLL_START:,.0f} (Compounding, {LIVE_DAILY_LOSS_PCT:.0%} daily loss cap)",
            className="section-header",
        )
    )

    # ═══════════════════════════════════════════════════════════════════
    # 1. KPI CARDS
    # ═══════════════════════════════════════════════════════════════════
    kpi_cards = dbc.Row(
        [
            dbc.Col(
                make_kpi_card(
                    "Total Equity",
                    f"${total_equity:,.2f}",
                    f"{(total_equity / LIVE_BANKROLL_START - 1) * 100:+.1f}% ROI"
                    if LIVE_BANKROLL_START > 0
                    else "",
                    "success" if total_equity >= LIVE_BANKROLL_START else "danger",
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Realized P&L",
                    fmt_dollar(total_pnl),
                    f"{roi:+.1f}% ROI on wagered" if wagered else "No resolved",
                    "success" if total_pnl >= 0 else "danger",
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
                    "Sharpe Ratio",
                    f"{sharpe:.1f}" if date_data else "N/A",
                    f"Annualized, {len(date_data)} days",
                    "success" if sharpe > 2 else ("warning" if sharpe > 1 else "info"),
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
            dbc.Col(
                make_kpi_card(
                    "Max Drawdown",
                    f"{max_dd_pct:.1f}%",
                    f"Daily loss cap: -${daily_loss_cap:,.0f}",
                    "success" if max_dd_pct < 5 else ("warning" if max_dd_pct < 15 else "danger"),
                ),
                xs=6,
                sm=4,
                md=2,
                className="mb-3",
            ),
        ],
        className="mb-2",
    )
    sections.append(kpi_cards)

    # Status summary
    status_items = [
        f"Total Orders: {n_total_orders}",
        f"Pending: {n_pending} (${pending_wagered:,.0f})",
        f"Resolved: {n_resolved} (${wagered:,.0f})",
        f"Cap Eff: {cap_efficiency:.0f}%",
    ]
    sections.append(html.P(" | ".join(status_items), className="text-muted mb-3"))

    # ═══════════════════════════════════════════════════════════════════
    # 2. EQUITY CURVE
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("Equity Curve", className="mt-3 mb-2"))
    has_equity = isinstance(equity_df, pd.DataFrame) and not equity_df.empty
    if has_equity:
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
            **CHART_LAYOUT,
            title="Equity Curve (Compounding)",
            yaxis_title="USD",
            yaxis_tickprefix="$",
        )
        sections.append(
            dbc.Row(
                dbc.Col(
                    dcc.Graph(figure=fig, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                    xs=12,
                    className="mb-3",
                )
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 3. STRATEGY BREAKDOWN — P&L BY DATE
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("P&L by Market Date", className="mt-3 mb-2"))
    if date_data:
        date_df = pd.DataFrame(date_data)
        date_df["cum_pnl"] = date_df["pnl"].cumsum()
        fig_date = go.Figure()
        fig_date.add_trace(
            go.Bar(
                x=date_df["market_date"],
                y=date_df["pnl"],
                name="Daily P&L",
                marker_color=["#00CC96" if v >= 0 else "#EF553B" for v in date_df["pnl"]],
                opacity=0.7,
            )
        )
        fig_date.add_trace(
            go.Scatter(
                x=date_df["market_date"],
                y=date_df["cum_pnl"],
                name="Cumulative",
                mode="lines+markers",
                line=dict(color="#636EFA", width=2),
                yaxis="y2",
            )
        )
        fig_date.update_layout(
            **CHART_LAYOUT,
            title="P&L by Market Date",
            yaxis=dict(title="Daily P&L ($)", side="left"),
            yaxis2=dict(title="Cumulative P&L ($)", side="right", overlaying="y"),
            barmode="overlay",
        )
        sections.append(
            dbc.Row(
                dbc.Col(
                    dcc.Graph(figure=fig_date, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                    xs=12,
                    className="mb-3",
                )
            )
        )
        date_table_df = date_df[["market_date", "n", "wagered", "pnl", "wins"]].copy()
        date_table_df["win_rate"] = (date_table_df["wins"] / date_table_df["n"] * 100).round(0)
        sections.append(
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
                style_data_conditional=[
                    {"if": {"filter_query": "{pnl} > 0", "column_id": "pnl"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{pnl} < 0", "column_id": "pnl"}, "color": "#EF553B"},
                ],
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 4. STRATEGY BREAKDOWN — P&L BY CITY
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("P&L by City", className="mt-3 mb-2"))
    by_city = live_portfolio.get("by_city", []) if live_portfolio else []
    if by_city:
        city_df = pd.DataFrame(by_city)
        city_df["win_rate"] = (city_df["wins"] / city_df["n"] * 100).round(0)
        city_df["roi"] = (city_df["pnl"] / city_df["wagered"] * 100).round(1)
        sections.append(
            dash_table.DataTable(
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
                    {
                        "name": "ROI%",
                        "id": "roi",
                        "type": "numeric",
                        "format": {"specifier": "+.1f"},
                    },
                    {"name": "Wins", "id": "wins"},
                    {
                        "name": "Win%",
                        "id": "win_rate",
                        "type": "numeric",
                        "format": {"specifier": ".0f"},
                    },
                ],
                sort_by=[{"column_id": "pnl", "direction": "desc"}],
                **DATATABLE_STYLE,
                style_data_conditional=[
                    {"if": {"filter_query": "{pnl} > 0", "column_id": "pnl"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{pnl} < 0", "column_id": "pnl"}, "color": "#EF553B"},
                    {"if": {"filter_query": "{roi} > 0", "column_id": "roi"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{roi} < 0", "column_id": "roi"}, "color": "#EF553B"},
                ],
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 5. CITY PERFORMANCE BY SIDE (YES/NO per city)
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("City Performance by Side", className="mt-3 mb-2"))
    by_city_side = live_portfolio.get("by_city_side", []) if live_portfolio else []
    if by_city_side:
        cs_df = pd.DataFrame(by_city_side)
        cs_df["win_rate"] = (cs_df["wins"] / cs_df["n"] * 100).round(0)
        cs_df["roi"] = (cs_df["pnl"] / cs_df["wagered"] * 100).round(1)
        sections.append(
            dash_table.DataTable(
                data=cs_df.to_dict("records"),
                columns=[
                    {"name": "City", "id": "city"},
                    {"name": "Side", "id": "side"},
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
                    {
                        "name": "ROI%",
                        "id": "roi",
                        "type": "numeric",
                        "format": {"specifier": "+.1f"},
                    },
                    {"name": "Wins", "id": "wins"},
                    {
                        "name": "Win%",
                        "id": "win_rate",
                        "type": "numeric",
                        "format": {"specifier": ".0f"},
                    },
                ],
                sort_by=[{"column_id": "city", "direction": "asc"}],
                **DATATABLE_STYLE,
                style_data_conditional=[
                    {"if": {"filter_query": "{pnl} > 0", "column_id": "pnl"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{pnl} < 0", "column_id": "pnl"}, "color": "#EF553B"},
                    {"if": {"filter_query": "{roi} > 0", "column_id": "roi"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{roi} < 0", "column_id": "roi"}, "color": "#EF553B"},
                ],
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 6. SIDE BREAKDOWN (YES vs NO totals)
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("YES vs NO Breakdown", className="mt-3 mb-2"))
    by_side = live_portfolio.get("by_side", {}) if live_portfolio else {}
    if by_side:
        side_rows = []
        for side_name in ["YES", "NO"]:
            s = by_side.get(side_name, {})
            if s:
                sn = s.get("n", 0)
                sw = s.get("wins", 0)
                swag = s.get("wagered", 0) or 0
                spnl = s.get("pnl", 0) or 0
                side_rows.append(
                    {
                        "Side": side_name,
                        "Orders": sn,
                        "Wagered": swag,
                        "P&L": spnl,
                        "ROI%": round(spnl / swag * 100, 1) if swag else 0,
                        "Wins": sw,
                        "Win%": round(sw / sn * 100) if sn else 0,
                    }
                )
        if side_rows:
            sections.append(
                dash_table.DataTable(
                    data=side_rows,
                    columns=[
                        {"name": "Side", "id": "Side"},
                        {"name": "Orders", "id": "Orders"},
                        {
                            "name": "Wagered",
                            "id": "Wagered",
                            "type": "numeric",
                            "format": dash_table.FormatTemplate.money(0),
                        },
                        {
                            "name": "P&L",
                            "id": "P&L",
                            "type": "numeric",
                            "format": dash_table.FormatTemplate.money(2),
                        },
                        {
                            "name": "ROI%",
                            "id": "ROI%",
                            "type": "numeric",
                            "format": {"specifier": "+.1f"},
                        },
                        {"name": "Wins", "id": "Wins"},
                        {
                            "name": "Win%",
                            "id": "Win%",
                            "type": "numeric",
                            "format": {"specifier": ".0f"},
                        },
                    ],
                    **DATATABLE_STYLE,
                    style_data_conditional=[
                        {
                            "if": {"filter_query": "{P&L} > 0", "column_id": "P&L"},
                            "color": "#00CC96",
                        },
                        {
                            "if": {"filter_query": "{P&L} < 0", "column_id": "P&L"},
                            "color": "#EF553B",
                        },
                    ],
                )
            )
        else:
            sections.append(_no_data)
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 7. P&L BY LEAD TIME / TIER (D-0 / D-1)
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("P&L by Lead Time", className="mt-3 mb-2"))
    by_lead = live_portfolio.get("by_lead", []) if live_portfolio else []
    if by_lead:
        lead_rows = []
        for ld in by_lead:
            ln = ld.get("n", 0)
            lw = ld.get("wins", 0)
            lwag = ld.get("wagered", 0) or 0
            lpnl = ld.get("pnl", 0) or 0
            lead_rows.append(
                {
                    "Lead": ld["lead_bucket"],
                    "Orders": ln,
                    "Wagered": lwag,
                    "P&L": lpnl,
                    "ROI%": round(lpnl / lwag * 100, 1) if lwag else 0,
                    "Wins": lw,
                    "Win%": round(lw / ln * 100) if ln else 0,
                }
            )
        sections.append(
            dash_table.DataTable(
                data=lead_rows,
                columns=[
                    {"name": "Lead", "id": "Lead"},
                    {"name": "Orders", "id": "Orders"},
                    {
                        "name": "Wagered",
                        "id": "Wagered",
                        "type": "numeric",
                        "format": dash_table.FormatTemplate.money(0),
                    },
                    {
                        "name": "P&L",
                        "id": "P&L",
                        "type": "numeric",
                        "format": dash_table.FormatTemplate.money(2),
                    },
                    {
                        "name": "ROI%",
                        "id": "ROI%",
                        "type": "numeric",
                        "format": {"specifier": "+.1f"},
                    },
                    {"name": "Wins", "id": "Wins"},
                    {
                        "name": "Win%",
                        "id": "Win%",
                        "type": "numeric",
                        "format": {"specifier": ".0f"},
                    },
                ],
                **DATATABLE_STYLE,
                style_data_conditional=[
                    {"if": {"filter_query": "{P&L} > 0", "column_id": "P&L"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{P&L} < 0", "column_id": "P&L"}, "color": "#EF553B"},
                ],
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 8. BUDGET ALLOCATION & USAGE
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("Budget Allocation & Usage", className="mt-3 mb-2"))
    sections.append(_build_live_budget_table(LIVE_BANKROLL_START, live_portfolio))

    # ═══════════════════════════════════════════════════════════════════
    # 9. CURRENT POSITIONS (from CLOB-reconciled positions table)
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    positions = live_portfolio.get("positions", []) if live_portfolio else []
    total_cost = sum(p["cost_basis"] for p in positions)
    total_mkt = sum(p["mkt_value"] for p in positions)
    total_pnl = total_mkt - total_cost
    pnl_color = "#00CC96" if total_pnl >= 0 else "#EF553B"
    sections.append(
        html.H6(
            [
                f"Current Positions ({len(positions)}) — ",
                html.Span(f"Cost ${total_cost:.2f}", style={"color": "#AAAAAA"}),
                " | ",
                html.Span(f"Value ${total_mkt:.2f}", style={"color": "#AAAAAA"}),
                " | ",
                html.Span(f"P&L ${total_pnl:+.2f}", style={"color": pnl_color}),
            ],
            className="mt-3 mb-2",
        )
    )
    if positions:
        pos_df = pd.DataFrame(positions)
        sections.append(
            dash_table.DataTable(
                data=pos_df.to_dict("records"),
                columns=[
                    {"name": "Date", "id": "market_date"},
                    {"name": "City", "id": "city"},
                    {"name": "Side", "id": "side"},
                    {"name": "Bucket", "id": "bucket"},
                    {
                        "name": "Shares",
                        "id": "shares",
                        "type": "numeric",
                        "format": {"specifier": ",.1f"},
                    },
                    {
                        "name": "Entry",
                        "id": "entry_price",
                        "type": "numeric",
                        "format": {"specifier": "$.4f"},
                    },
                    {
                        "name": "Mkt Price",
                        "id": "mkt_price",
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
                        "name": "Mkt Value",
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
                sort_by=[{"column_id": "unrealized_pnl", "direction": "desc"}],
                **DATATABLE_STYLE,
                page_size=30,
                style_data_conditional=[
                    {
                        "if": {
                            "filter_query": "{unrealized_pnl} > 0",
                            "column_id": "unrealized_pnl",
                        },
                        "color": "#00CC96",
                    },
                    {
                        "if": {
                            "filter_query": "{unrealized_pnl} < 0",
                            "column_id": "unrealized_pnl",
                        },
                        "color": "#EF553B",
                    },
                ],
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 10. PENDING ORDERS (open, not yet filled/resolved)
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    pending_orders = live_portfolio.get("pending_orders", []) if live_portfolio else []
    sections.append(html.H6(f"Pending Orders ({len(pending_orders)})", className="mt-3 mb-2"))
    if pending_orders:
        po_df = pd.DataFrame(pending_orders)
        sections.append(
            dash_table.DataTable(
                data=po_df.to_dict("records"),
                columns=[
                    {"name": "Time", "id": "ts"},
                    {"name": "Date", "id": "market_date"},
                    {"name": "City", "id": "city"},
                    {"name": "Bucket", "id": "bucket"},
                    {"name": "Side", "id": "side"},
                    {
                        "name": "Price",
                        "id": "price",
                        "type": "numeric",
                        "format": {"specifier": "$.3f"},
                    },
                    {
                        "name": "Size",
                        "id": "size_usd",
                        "type": "numeric",
                        "format": dash_table.FormatTemplate.money(2),
                    },
                    {
                        "name": "Edge",
                        "id": "edge",
                        "type": "numeric",
                        "format": {"specifier": "+.1%"},
                    },
                    {"name": "Lead (h)", "id": "lead_hours"},
                    {"name": "Status", "id": "status"},
                ],
                sort_by=[{"column_id": "ts", "direction": "desc"}],
                **DATATABLE_STYLE,
                page_size=15,
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 11. ALL TRADE DETAILS
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6(f"All Live Orders ({n_total_orders})", className="mt-3 mb-2"))
    if all_orders:
        ao_df = pd.DataFrame(all_orders)
        ao_df["result"] = ao_df.apply(
            lambda row: "W" if row.get("won") == 1 else ("L" if row.get("resolved") == 1 else "—"),
            axis=1,
        )
        sections.append(
            dash_table.DataTable(
                data=ao_df.to_dict("records"),
                columns=[
                    {"name": "Time", "id": "ts"},
                    {"name": "Date", "id": "market_date"},
                    {"name": "City", "id": "city"},
                    {"name": "Bucket", "id": "bucket"},
                    {"name": "Side", "id": "side"},
                    {
                        "name": "Limit",
                        "id": "price",
                        "type": "numeric",
                        "format": {"specifier": "$.3f"},
                    },
                    {
                        "name": "Size",
                        "id": "size_usd",
                        "type": "numeric",
                        "format": dash_table.FormatTemplate.money(2),
                    },
                    {
                        "name": "Edge",
                        "id": "edge",
                        "type": "numeric",
                        "format": {"specifier": "+.1%"},
                    },
                    {"name": "Lead (h)", "id": "lead_hours"},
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
                style_data_conditional=[
                    {"if": {"filter_query": "{pnl} > 0", "column_id": "pnl"}, "color": "#00CC96"},
                    {"if": {"filter_query": "{pnl} < 0", "column_id": "pnl"}, "color": "#EF553B"},
                    {
                        "if": {"filter_query": "{result} = W", "column_id": "result"},
                        "color": "#00CC96",
                    },
                    {
                        "if": {"filter_query": "{result} = L", "column_id": "result"},
                        "color": "#EF553B",
                    },
                ],
            )
        )
    else:
        sections.append(_no_data)

    # ═══════════════════════════════════════════════════════════════════
    # 11. SPREAD & SLIPPAGE ANALYSIS
    # ═══════════════════════════════════════════════════════════════════
    sections.append(html.Hr(style={"borderColor": "rgba(255,255,255,0.1)"}))
    sections.append(html.H6("Spread & Slippage Analysis", className="mt-3 mb-2"))
    if isinstance(spread_df, pd.DataFrame) and not spread_df.empty:
        filled = spread_df[spread_df["status"] == "filled"]
        n_placed = len(spread_df)
        n_filled = len(filled)
        avg_spread = spread_df["spread"].mean() if "spread" in spread_df.columns else 0
        avg_slippage = (
            filled["slippage"].mean() if not filled.empty and "slippage" in filled.columns else 0
        )
        spread_kpis = dbc.Row(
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
                                f"{n_filled}/{n_placed}" if n_placed else "N/A",
                                className="kpi-value",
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
        sections.append(spread_kpis)

        if "city" in spread_df.columns:
            city_spread = (
                spread_df.groupby("city")
                .agg(
                    avg_spread=("spread", "mean"),
                    avg_slippage=("slippage", "mean"),
                    count=("id", "count"),
                )
                .reset_index()
                .sort_values("avg_spread", ascending=False)
            )
            if not city_spread.empty:
                fig_spread = px.bar(
                    city_spread,
                    x="city",
                    y="avg_spread",
                    title="Average Spread by City",
                    color_discrete_sequence=["#636EFA"],
                )
                fig_spread.update_layout(**CHART_LAYOUT, yaxis_tickprefix="$")
                sections.append(
                    dbc.Row(
                        dbc.Col(
                            dcc.Graph(figure=fig_spread, config=GRAPH_CONFIG, style=GRAPH_STYLE),
                            xs=12,
                            md=6,
                            className="mb-3",
                        )
                    )
                )

        recent = spread_df.head(20)
        if not recent.empty:
            display_cols = [
                "ts",
                "city",
                "bucket",
                "side",
                "signal_price",
                "fill_price",
                "slippage",
                "spread",
                "status",
            ]
            avail_cols = [c for c in display_cols if c in recent.columns]
            recent_display = recent[avail_cols].copy()
            for col in ["signal_price", "fill_price", "slippage", "spread"]:
                if col in recent_display.columns:
                    recent_display[col] = recent_display[col].apply(
                        lambda x: f"${x:.4f}" if pd.notna(x) else "—"
                    )
            sections.append(html.H6("Recent Spread Log", className="mt-3 mb-2"))
            sections.append(
                dash_table.DataTable(
                    data=recent_display.to_dict("records"),
                    columns=[{"name": c.replace("_", " ").title(), "id": c} for c in avail_cols],
                    **DATATABLE_STYLE,
                    page_size=10,
                )
            )
    else:
        sections.append(_no_data)

    return html.Div(sections, className="p-2")


def _build_live_budget_table(bankroll, live_portfolio=None):
    """Budget allocation table for live trading."""
    from config import LIVE_EXCLUDED_CITIES

    budget_usage = {}
    if live_portfolio and live_portfolio.get("budget_usage"):
        budget_usage = {r["city"]: r for r in live_portfolio["budget_usage"]}

    rows = []
    total_budget = bankroll * 0.80
    for city in sorted(config.CITY_ALLOCATIONS, key=lambda c: -config.CITY_ALLOCATIONS[c]):
        if city in LIVE_EXCLUDED_CITIES:
            continue
        alloc = config.CITY_ALLOCATIONS[city]
        budget = bankroll * alloc * 0.80
        usage = budget_usage.get(city, {})
        deployed = usage.get("deployed", 0)
        n_orders = usage.get("n", 0)
        rows.append(
            {
                "City": city,
                "Alloc%": round(alloc * 100),
                "Budget": round(budget),
                "Deployed": round(deployed),
                "Orders": n_orders,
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
EXIT_SUMMARY, EXIT_TRADES, EXIT_EQUITY = load_exit_strategy_analysis()
CALIBRATION = load_calibration_data()
DELTA_CAL = load_delta_calibration()
INTRADAY_EXITS = load_intraday_exits()
LIVE_PORTFOLIO = load_live_portfolio()
LIVE_EQUITY = load_live_equity_curve()
SPREAD_DATA = load_spread_analysis()


def load_xgb_comparison():
    """Load OLS vs XGBoost comparison data from xgb_signal_log."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "xgb_signal_log" not in tables:
            return None
        df = pd.read_sql_query(
            """
            SELECT * FROM xgb_signal_log ORDER BY ts
        """,
            conn,
        )
        return df if not df.empty else None
    except Exception:
        return None
    finally:
        conn.close()


def _build_xgb_tab(df):
    """Build OLS vs XGBoost comparison tab."""
    if df is None or df.empty:
        return html.Div(
            [
                html.H5("OLS vs XGBoost — Shadow Comparison", className="mt-3"),
                html.P(
                    "No XGBoost shadow data yet. Signals will appear after the next autoexec cycle.",
                    className="text-muted",
                ),
            ]
        )

    sections = []
    sections.append(html.H5("OLS vs XGBoost — Shadow Comparison", className="mt-3 mb-3"))

    # Resolved subset for P&L comparison
    resolved = df[df["resolved"] == 1].copy()
    actionable = df[df["side"].isin(["YES", "NO"])].copy()
    total = len(df)
    n_resolved = len(resolved)
    n_actionable = len(actionable)

    # KPI cards
    xgb_pnl = resolved["pnl"].sum() if n_resolved > 0 else 0
    xgb_wins = int(resolved["won"].sum()) if n_resolved > 0 else 0
    xgb_win_rate = (xgb_wins / n_resolved * 100) if n_resolved > 0 else 0

    # Agreement rate: how often XGBoost and OLS agree on side
    has_both = actionable[actionable["ols_side"].notna()].copy()
    if len(has_both) > 0:
        agree = (has_both["side"] == has_both["ols_side"]).sum()
        agreement_pct = agree / len(has_both) * 100
    else:
        agreement_pct = 0

    # Mean predictions
    n_cities = df["city"].nunique()
    n_dates = df["market_date"].nunique()

    def _kpi(title, value, subtitle=""):
        return dbc.Col(
            dbc.Card(
                dbc.CardBody(
                    [
                        html.P(title, className="text-muted mb-1", style={"fontSize": "0.8rem"}),
                        html.H4(value, className="mb-0 text-info"),
                        html.Small(subtitle, className="text-muted") if subtitle else None,
                    ]
                ),
                className="kpi-card",
            ),
            xs=6,
            md=2,
        )

    sections.append(
        dbc.Row(
            [
                _kpi("Shadow Signals", f"{total:,}", f"{n_actionable} actionable"),
                _kpi("Resolved", f"{n_resolved}", f"{xgb_wins} wins ({xgb_win_rate:.0f}%)"),
                _kpi("XGB Hypo P&L", f"${xgb_pnl:+,.0f}", "if traded"),
                _kpi("Agreement", f"{agreement_pct:.0f}%", "XGB agrees with OLS"),
                _kpi("Cities", f"{n_cities}", f"{n_dates} dates"),
            ],
            className="mb-4",
        )
    )

    # Cumulative P&L chart (if resolved data exists)
    if n_resolved > 0:
        resolved_sorted = resolved.sort_values("ts")
        resolved_sorted["xgb_cum_pnl"] = resolved_sorted["pnl"].cumsum()

        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=list(range(len(resolved_sorted))),
                y=resolved_sorted["xgb_cum_pnl"],
                mode="lines",
                name="XGBoost (hypothetical)",
                line=dict(color="#FF6692"),
            )
        )
        fig.update_layout(
            title="XGBoost Hypothetical Cumulative P&L",
            xaxis_title="Signal #",
            yaxis_title="Cumulative P&L ($)",
            **CHART_LAYOUT,
        )
        sections.append(dcc.Graph(figure=fig, config=GRAPH_CONFIG, style={"height": "350px"}))

    # Per-city comparison table
    if n_resolved > 0 and "ols_edge" in resolved.columns:
        city_stats = []
        for city in sorted(resolved["city"].unique()):
            cr = resolved[resolved["city"] == city]
            xgb_w = int(cr["won"].sum())
            xgb_n = len(cr)
            xgb_wr = xgb_w / xgb_n * 100 if xgb_n > 0 else 0
            xgb_p = cr["pnl"].sum()
            city_stats.append(
                {
                    "City": city,
                    "Signals": xgb_n,
                    "XGB Wins": xgb_w,
                    "XGB Win%": f"{xgb_wr:.0f}%",
                    "XGB P&L": f"${xgb_p:+,.0f}",
                }
            )

        if city_stats:
            sections.append(html.H6("Per-City XGBoost Performance", className="mt-4 mb-2"))
            sections.append(
                dash_table.DataTable(
                    data=city_stats,
                    columns=[{"name": k, "id": k} for k in city_stats[0].keys()],
                    **DATATABLE_STYLE,
                )
            )

    # Scatter: XGBoost edge vs OLS edge
    if len(has_both) > 0 and "ols_edge" in has_both.columns:
        scatter_df = has_both[has_both["ols_edge"].notna()].copy()
        if len(scatter_df) > 0:
            fig2 = px.scatter(
                scatter_df,
                x="ols_edge",
                y="edge",
                color="city",
                hover_data=["bucket", "market_date", "side", "ols_side"],
                labels={"ols_edge": "OLS Edge", "edge": "XGBoost Edge"},
                title="XGBoost vs OLS Edge (per signal)",
            )
            fig2.add_shape(
                type="line", x0=-1, y0=-1, x1=1, y1=1, line=dict(dash="dash", color="gray")
            )
            fig2.update_layout(**CHART_LAYOUT, height=400)
            sections.append(dcc.Graph(figure=fig2, config=GRAPH_CONFIG, style={"height": "400px"}))

    # Disagreement table
    if len(has_both) > 0:
        disagree = has_both[has_both["side"] != has_both["ols_side"]].copy()
        if len(disagree) > 0:
            disagree_data = []
            for _, row in disagree.head(50).iterrows():
                disagree_data.append(
                    {
                        "Date": row["market_date"],
                        "City": row["city"],
                        "Bucket": row["bucket"],
                        "XGB Side": row["side"],
                        "XGB Edge": f"{row['edge']:+.1%}" if pd.notna(row["edge"]) else "",
                        "OLS Side": row["ols_side"],
                        "OLS Edge": f"{row['ols_edge']:+.1%}" if pd.notna(row["ols_edge"]) else "",
                        "Won": "Yes"
                        if row.get("won") == 1
                        else ("No" if row.get("won") == 0 else "-"),
                    }
                )
            sections.append(
                html.H6(f"Signal Disagreements ({len(disagree)} total)", className="mt-4 mb-2")
            )
            sections.append(
                dash_table.DataTable(
                    data=disagree_data,
                    columns=[{"name": k, "id": k} for k in disagree_data[0].keys()],
                    page_size=20,
                    **DATATABLE_STYLE,
                )
            )

    # Mean prediction comparison
    if "xgb_mean" in df.columns and "ols_mean" in df.columns:
        both_means = df[df["xgb_mean"].notna() & df["ols_mean"].notna()].copy()
        if len(both_means) > 0:
            # Deduplicate to one row per (city, market_date)
            means_dedup = both_means.drop_duplicates(subset=["city", "market_date"])
            mean_diff = (means_dedup["xgb_mean"] - means_dedup["ols_mean"]).abs().mean()
            sections.append(
                html.P(
                    f"Mean prediction difference: {mean_diff:.2f}° "
                    f"(across {len(means_dedup)} city-dates)",
                    className="text-muted mt-3",
                )
            )

    return html.Div(sections)


XGB_COMPARISON = load_xgb_comparison()


def build_layout():
    # Reload data on every page view — no stale globals
    global \
        PORTFOLIO, \
        PENDING, \
        EXIT_SUMMARY, \
        EXIT_TRADES, \
        EXIT_EQUITY, \
        CALIBRATION, \
        DELTA_CAL, \
        INTRADAY_EXITS, \
        LIVE_PORTFOLIO, \
        LIVE_EQUITY, \
        SPREAD_DATA, \
        XGB_COMPARISON
    PORTFOLIO = load_portfolio_summary()
    PENDING = load_pending_orders()
    EXIT_SUMMARY, EXIT_TRADES, EXIT_EQUITY = load_exit_strategy_analysis()
    CALIBRATION = load_calibration_data()
    DELTA_CAL = load_delta_calibration()
    INTRADAY_EXITS = load_intraday_exits()
    LIVE_PORTFOLIO = load_live_portfolio()
    LIVE_EQUITY = load_live_equity_curve()
    SPREAD_DATA = load_spread_analysis()
    XGB_COMPARISON = load_xgb_comparison()

    n_exit = EXIT_SUMMARY["n_trades"] if EXIT_SUMMARY else 0
    n_pending = len(PENDING)
    r = PORTFOLIO["resolved"]

    from datetime import datetime, timezone

    last_update = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")

    # Build the dry-run tab content (existing layout)
    dry_run_content = html.Div(
        [
            # ── Dry-Run Portfolio (from order_log) ──
            _build_portfolio_section(PORTFOLIO),
            # ── Exit Strategy Analysis ──
            html.H5("Exit Strategy Analysis (Actual Orders)", className="section-header"),
            html.P(
                f"Source: {n_exit} resolved dry-run orders + market snapshot price paths"
                f" | Slippage {SLIPPAGE_PCT:.0%}",
                className="text-muted small mb-2",
            ),
            _build_sim_kpi_row(EXIT_SUMMARY, EXIT_TRADES),
            # ── Equity Curve ──
            dbc.Row(
                [
                    dbc.Col(
                        dcc.Graph(
                            figure=_build_equity_curve(EXIT_EQUITY),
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
            html.H5("Exit Strategy Breakdown", className="section-header"),
            dbc.Tabs(
                [
                    dbc.Tab(
                        [
                            dcc.Graph(
                                figure=_build_sim_date_chart(EXIT_TRADES),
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
                                            figure=_build_sim_city_chart(EXIT_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=7,
                                    ),
                                    dbc.Col(
                                        html.Div(
                                            _build_sim_city_table(EXIT_TRADES), className="mt-3"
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
                                                for c in sorted(EXIT_TRADES["city"].unique())
                                            ]
                                            if not EXIT_TRADES.empty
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
                                            figure=_build_sim_side_chart(EXIT_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_sim_exit_type_chart(EXIT_TRADES),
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
                                            figure=_build_sim_tier_chart(EXIT_TRADES),
                                            config=GRAPH_CONFIG,
                                            style=GRAPH_STYLE,
                                        ),
                                        xs=12,
                                        lg=6,
                                    ),
                                    dbc.Col(
                                        dcc.Graph(
                                            figure=_build_sim_lead_chart(EXIT_TRADES),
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
                            html.Div(_build_sim_trade_table(EXIT_TRADES), className="mt-3"),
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
                                        _build_concentration_section(EXIT_TRADES),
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
                                "Re-analyze Exits",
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
        ]
    )  # end dry_run_content

    # Build live tab content
    live_content = _build_live_tab(LIVE_PORTFOLIO, LIVE_EQUITY, SPREAD_DATA)
    xgb_content = _build_xgb_tab(XGB_COMPARISON)

    return dbc.Container(
        [
            # Auto-refresh every 5 minutes
            dcc.Interval(id="auto-refresh", interval=5 * 60 * 1000, n_intervals=0),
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
                                f"{r['n']} resolved orders | {n_exit} exit analysis trades | "
                                f"{n_pending} pending  |  Updated {last_update}",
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
            # ── Top-level Tabs: Dry Run / Live ──
            dbc.Tabs(
                [
                    dbc.Tab(dry_run_content, label=f"Dry Run (${BANKROLL:,.0f})"),
                    dbc.Tab(
                        live_content, label=f"Live Trading (${config.LIVE_BANKROLL_START:,.0f})"
                    ),
                    dbc.Tab(xgb_content, label="OLS vs XGBoost"),
                ],
                className="mb-3",
            ),
        ],
        fluid=True,
        style={"maxWidth": "1400px", "margin": "0 auto"},
    )


app.layout = build_layout  # Function ref — Dash calls it on every page load


# ── Callbacks ────────────────────────────────────────────────────────


# Auto-refresh: browser reloads every 5 min → build_layout() re-runs with fresh DB data
app.clientside_callback(
    "function(n) { if(n > 0) { window.location.reload(); } return false; }",
    Output("auto-refresh", "disabled"),
    Input("auto-refresh", "n_intervals"),
)


@callback(
    Output("rerun-status", "children"),
    Input("rerun-sim-btn", "n_clicks"),
    prevent_initial_call=True,
)
def rerun_exit_analysis(n_clicks):
    """Re-analyze exits — data is recomputed on page load, so just prompt refresh."""
    if not n_clicks:
        return ""
    return "Refresh the page to re-analyze with latest data."


@callback(
    Output("city-pnl-chart", "figure"),
    Input("city-filter", "value"),
)
def update_city_pnl_chart(city):
    """Show cumulative P&L over time for selected city (or all)."""
    try:
        if EXIT_TRADES is None or EXIT_TRADES.empty:
            return go.Figure()
    except Exception:
        return go.Figure()

    df = EXIT_TRADES.copy()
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
