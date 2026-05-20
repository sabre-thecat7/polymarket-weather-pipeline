"""OPS Observability — metrics collection, P&L snapshots, alerting.

Collects ~20 KPIs every 15 minutes, persists to ops_metrics table,
checks thresholds, fires alerts (macOS + Telegram).

Tables: ops_metrics, ops_alerts, pnl_daily.
Wired into v2/main.py as an async task.
"""

import asyncio
import json
import logging
import os
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

from db_router import get_conn
from v2.exit_monitor import LAST_RT_TS_REDIS_KEY

log = logging.getLogger(__name__)

# ── Schema ────────────────────────────────────────────────────────

_CREATE_OPS_METRICS = """
CREATE TABLE IF NOT EXISTS ops_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    -- Process health
    heartbeat_age_s REAL,
    redis_ok INTEGER,
    task_count INTEGER,
    -- Signal pipeline
    signals_15m INTEGER,
    orders_15m INTEGER,
    fills_15m INTEGER,
    cancels_15m INTEGER,
    rejects_15m INTEGER,
    -- Positions
    open_positions_dry INTEGER,
    open_positions_live INTEGER,
    -- P&L
    daily_pnl_dry REAL,
    daily_pnl_live REAL,
    cumulative_pnl_live REAL,
    -- Data freshness
    forecast_age_max_s REAL,
    station_age_max_s REAL,
    hrrr_coverage_pct REAL,
    market_snapshot_age_s REAL,
    -- Execution quality
    fill_rate_7d REAL,
    avg_slippage_7d REAL,
    clob_errors_today INTEGER,
    -- Money
    wallet_usdc REAL,
    deployed_live REAL,
    committed_live REAL,
    wallet_expected_usdc REAL,
    wallet_drift_usdc REAL,
    bankroll_live REAL,
    loss_cap_pct REAL,
    model_audit_shadow_warning_cities INTEGER,
    model_audit_shadow_warning_live_cities INTEGER,
    d0_shadow_candidates_24h INTEGER,
    d0_shadow_paper_fills_24h INTEGER,
    d0_shadow_source_age_p95_min REAL,
    d0_shadow_stale_source_count INTEGER,
    d0_shadow_settled_pf REAL,
    d0_shadow_settled_net_pnl REAL
)
"""

_CREATE_OPS_ALERTS = """
CREATE TABLE IF NOT EXISTS ops_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_key TEXT NOT NULL,
    severity TEXT NOT NULL,
    message TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    notified INTEGER DEFAULT 0
)
"""

_CREATE_PNL_DAILY = """
CREATE TABLE IF NOT EXISTS pnl_daily (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    mode TEXT NOT NULL,
    city TEXT,
    side TEXT,
    lead_bucket TEXT,
    orders_count INTEGER,
    fills_count INTEGER,
    cancels_count INTEGER,
    rejects_count INTEGER,
    pnl_realized REAL,
    win_count INTEGER,
    loss_count INTEGER,
    avg_slippage REAL,
    latency_p50 REAL,
    latency_p95 REAL,
    UNIQUE(date, mode, city, side, lead_bucket)
)
"""

_CREATE_OPS_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_ops_metrics_ts ON ops_metrics(ts)",
    "CREATE INDEX IF NOT EXISTS idx_ops_alerts_status ON ops_alerts(status)",
    "CREATE INDEX IF NOT EXISTS idx_ops_alerts_key ON ops_alerts(alert_key)",
    "CREATE INDEX IF NOT EXISTS idx_pnl_daily_date ON pnl_daily(date, mode)",
    # Performance indexes for queries in collect_metrics + dashboard (audit Finding 9,10)
    "CREATE INDEX IF NOT EXISTS idx_v2_signals_ts ON v2_signals(ts)",
    "CREATE INDEX IF NOT EXISTS idx_v2_orders_created ON v2_orders(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_v2_orders_mode_created ON v2_orders(mode, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_v2_positions_mode_status ON v2_positions(mode, status)",
]

METRICS_INTERVAL_S = 900  # 15 minutes
RETENTION_DAYS = 30
_WALLET_CACHE_TTL_S = 60
_WALLET_CACHE = {"value": None, "ts": 0.0}
_OPEN_ORDERS_CACHE_TTL_S = 60
_OPEN_ORDERS_CACHE = {"value": None, "ts": 0.0}

_OPS_METRICS_REQUIRED_COLUMNS = {
    "wallet_usdc": "REAL",
    "deployed_live": "REAL",
    "committed_live": "REAL",
    "committed_live_db": "REAL",
    "committed_live_gap_usdc": "REAL",
    "wallet_expected_usdc": "REAL",
    "wallet_drift_usdc": "REAL",
    "wallet_basis_gap_usdc": "REAL",
    "bankroll_live": "REAL",
    "loss_cap_pct": "REAL",
    "model_audit_shadow_warning_cities": "INTEGER",
    "model_audit_shadow_warning_live_cities": "INTEGER",
    "d0_shadow_candidates_24h": "INTEGER",
    "d0_shadow_paper_fills_24h": "INTEGER",
    "d0_shadow_source_age_p95_min": "REAL",
    "d0_shadow_stale_source_count": "INTEGER",
    "d0_shadow_settled_pf": "REAL",
    "d0_shadow_settled_net_pnl": "REAL",
    # YES lotto telemetry (spec 2026-04-27 — Task 9)
    "yes_lotto_open_count": "INTEGER",
    "yes_lotto_open_usd": "REAL",
    "yes_lotto_open_positions": "INTEGER",
    "yes_lotto_open_positions_usd": "REAL",
    "yes_lotto_per_city_max": "INTEGER",
    "yes_lotto_posts_1h": "INTEGER",
    "yes_lotto_fills_1h": "INTEGER",
    "yes_lotto_cancels_1h": "INTEGER",
    "yes_lotto_cap_skips_1h": "INTEGER",
    "yes_lotto_pnl_7d": "REAL",
    "yes_lotto_kill_active": "INTEGER",
    # Credentials health (spec 2026-04-26)
    "credentials_missing_count": "INTEGER",
    "credentials_missing_names": "TEXT",
    # Exit fallback telemetry (spec 2026-04-26 — Task 8)
    "exit_fallback_activations_1h": "INTEGER",
    "exit_fallback_peaks_1h": "INTEGER",
    "exit_stale_token_count": "INTEGER",
    "exit_stale_token_max_age_min": "INTEGER",
}


def ensure_ops_tables():
    """Create ops tables if they don't exist."""
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(_CREATE_OPS_METRICS)
        _ensure_ops_metrics_columns(conn)
        conn.execute(_CREATE_OPS_ALERTS)
        conn.execute(_CREATE_PNL_DAILY)
        for idx in _CREATE_OPS_INDEXES:
            conn.execute(idx)
        conn.commit()
    except Exception:
        log.exception("Failed to create ops tables")
    finally:
        if conn:
            conn.close()


def _ensure_ops_metrics_columns(conn):
    """Backfill newly added ops_metrics columns on existing DBs."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(ops_metrics)").fetchall()}
    for name, col_type in _OPS_METRICS_REQUIRED_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE ops_metrics ADD COLUMN {name} {col_type}")


def _get_wallet_usdc_cached(now_ts: float) -> float | None:
    """Fetch wallet USDC with a short cache to avoid duplicate CLOB reads."""
    if now_ts - _WALLET_CACHE["ts"] < _WALLET_CACHE_TTL_S:
        return _WALLET_CACHE["value"]

    try:
        from trading.redeem import _get_wallet_usdc as _raw_get_wallet_usdc

        _WALLET_CACHE["value"] = _raw_get_wallet_usdc()
    except Exception:
        log.warning("OPS: wallet balance fetch failed", exc_info=True)
        _WALLET_CACHE["value"] = None

    _WALLET_CACHE["ts"] = now_ts
    return _WALLET_CACHE["value"]


def _coerce_float(value) -> float | None:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _get_db_open_buy_commitment(conn) -> float:
    """Return remaining DB BUY notional for active live orders.

    This mirrors the CLOB-side committed cash calculation by subtracting recorded
    cumulative fills from each active BUY order before summing remaining notional.
    """
    order_columns = {row[1] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}
    order_action_expr = (
        "COALESCE(o.order_action, 'BUY')" if "order_action" in order_columns else "'BUY'"
    )
    order_shares_expr = (
        "COALESCE(o.shares, CASE WHEN o.price > 0 THEN o.size_usd / o.price ELSE 0 END)"
        if "shares" in order_columns
        else "CASE WHEN o.price > 0 THEN o.size_usd / o.price ELSE 0 END"
    )
    fills_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='v2_fills'"
    ).fetchone()

    if not fills_exists:
        row = conn.execute(
            f"""SELECT COALESCE(SUM(size_usd), 0) FROM v2_orders o
                   WHERE o.status IN ('new', 'sent', 'acked', 'partial') AND o.mode='live'
                     AND {order_action_expr} = 'BUY'"""
        ).fetchone()
        return float(row[0] or 0.0)

    row = conn.execute(
        f"""
        WITH filled AS (
            SELECT order_id, COALESCE(MAX(cumulative_filled), 0) AS cumulative_filled
            FROM v2_fills
            GROUP BY order_id
        )
        SELECT COALESCE(
            SUM(
                CASE
                    WHEN o.price <= 0 THEN 0
                    WHEN ({order_shares_expr}) - COALESCE(f.cumulative_filled, 0) <= 1e-9 THEN 0
                    ELSE (({order_shares_expr}) - COALESCE(f.cumulative_filled, 0)) * o.price
                END
            ),
            0
        )
        FROM v2_orders o
        LEFT JOIN filled f ON f.order_id = o.id
        WHERE o.status IN ('new', 'sent', 'acked', 'partial') AND o.mode='live'
          AND {order_action_expr} = 'BUY'
        """
    ).fetchone()
    return float(row[0] or 0.0)


def _get_open_order_metrics_cached(now_ts: float) -> dict | None:
    """Fetch open CLOB orders and compute remaining locked BUY collateral."""
    if now_ts - _OPEN_ORDERS_CACHE["ts"] < _OPEN_ORDERS_CACHE_TTL_S:
        return _OPEN_ORDERS_CACHE["value"]

    metrics = None
    try:
        from v2.clob_client import create_clob_client, get_open_orders

        client = create_clob_client()
        open_orders = get_open_orders(client)

        normalized_orders = []
        buy_remaining_usdc = 0.0
        buy_order_count = 0
        for open_order in open_orders or []:
            order_id = open_order.get("id") or open_order.get("orderID")
            side = str(open_order.get("side") or open_order.get("side_type") or "").strip().upper()
            price = _coerce_float(
                open_order.get("price")
                or open_order.get("limit_price")
                or open_order.get("limitPrice")
            )
            original_size = _coerce_float(
                open_order.get("original_size")
                or open_order.get("originalSize")
                or open_order.get("size")
                or open_order.get("quantity")
            )
            size_matched = (
                _coerce_float(open_order.get("size_matched") or open_order.get("sizeMatched"))
                or 0.0
            )
            remaining_shares = max(0.0, (original_size or 0.0) - size_matched)
            remaining_usdc = remaining_shares * price if price is not None else None
            normalized_orders.append(
                {
                    "id": str(order_id) if order_id else None,
                    "side": side,
                    "price": price,
                    "original_size": original_size,
                    "size_matched": size_matched,
                    "remaining_shares": remaining_shares,
                    "remaining_usdc": remaining_usdc,
                }
            )
            if side in {"BUY", "BID"} and remaining_usdc is not None and remaining_usdc > 1e-9:
                buy_remaining_usdc += remaining_usdc
                buy_order_count += 1

        metrics = {
            "orders": normalized_orders,
            "open_order_count": len(normalized_orders),
            "open_buy_order_count": buy_order_count,
            "committed_buy_usdc": round(buy_remaining_usdc, 2),
        }
    except Exception:
        log.warning("OPS: open-order reconcile fetch failed", exc_info=True)
        metrics = None

    _OPEN_ORDERS_CACHE["value"] = metrics
    _OPEN_ORDERS_CACHE["ts"] = now_ts
    return metrics


async def _collect_model_audit_warning_metrics(redis) -> dict[str, int]:
    """Count persisted shadow-only model-audit warnings from Redis."""
    from config import CITIES
    from v2 import config as v2cfg

    warning_cities = 0
    warning_live_cities = 0

    for city in CITIES:
        try:
            raw_audit = await redis.hget(v2cfg.KEY_MODEL_AUDIT.format(city=city), "audit_json")
        except Exception:
            continue

        if not raw_audit:
            continue

        audit_text = raw_audit.decode() if isinstance(raw_audit, bytes) else raw_audit
        try:
            audit = json.loads(audit_text)
        except (TypeError, ValueError):
            continue

        if not isinstance(audit, dict):
            continue

        warnings = audit.get("warnings") or []
        if not warnings:
            continue

        # Only count if warnings affect dispatched leads, not shadow-only
        # Shadow-only warnings are prefixed with "shadow_" and don't affect trading
        has_dispatched_warning = any(not w.startswith("shadow_") for w in warnings)
        if not has_dispatched_warning:
            continue

        warning_cities += 1
        if city in v2cfg.V2_LIVE_CITIES:
            warning_live_cities += 1

    return {
        "model_audit_shadow_warning_cities": warning_cities,
        "model_audit_shadow_warning_live_cities": warning_live_cities,
    }


# ── Metrics Collection ────────────────────────────────────────────


def _compute_yes_lotto_metrics() -> dict:
    """Compute the 11 yes_lotto_* metrics for the ops_metrics row.

    All queries scope to mode='live' (YES lotto telemetry tracks live trading).
    Open = status in ('new','sent','acked','partial') — V2 OrderState open set,
    matches v2/oms.py:173 dedup index.

    Returns flat dict ready to merge into the ops_metrics insert payload.
    """
    conn = None
    try:
        conn = get_conn("trading")
        out = {}

        # Open orders count + USD
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(size_usd), 0) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND status IN ('new', 'sent', 'acked', 'partial')"
        ).fetchone()
        out["yes_lotto_open_count"] = int(row[0]) if row else 0
        out["yes_lotto_open_usd"] = float(row[1]) if row else 0.0

        # Open positions (filled & still open) — uses v2_positions
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(cost_basis), 0) FROM v2_positions "
            "WHERE mode='live' AND side='YES' AND entry_price>0 AND entry_price<0.10 "
            "AND status='open'"
        ).fetchone()
        out["yes_lotto_open_positions"] = int(row[0]) if row else 0
        out["yes_lotto_open_positions_usd"] = float(row[1]) if row else 0.0

        # Per-city max (highest concentration)
        row = conn.execute(
            "SELECT COALESCE(MAX(c), 0) FROM ("
            "  SELECT COUNT(*) AS c FROM v2_orders "
            "  WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "  AND status IN ('new', 'sent', 'acked', 'partial') "
            "  GROUP BY city"
            ")"
        ).fetchone()
        out["yes_lotto_per_city_max"] = int(row[0]) if row else 0

        # 1-hour throughput
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND created_at > datetime('now', '-1 hour')"
        ).fetchone()
        out["yes_lotto_posts_1h"] = int(row[0]) if row else 0

        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND status='filled' "
            "AND created_at > datetime('now', '-1 hour')"
        ).fetchone()
        out["yes_lotto_fills_1h"] = int(row[0]) if row else 0

        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND status='cancelled' "
            "AND created_at > datetime('now', '-1 hour')"
        ).fetchone()
        out["yes_lotto_cancels_1h"] = int(row[0]) if row else 0

        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND reject_reason='algo_skip: yes_lotto_per_city_cap' "
            "AND created_at > datetime('now', '-1 hour')"
        ).fetchone()
        out["yes_lotto_cap_skips_1h"] = int(row[0]) if row else 0

        # 7-day rolling P&L from closed positions
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions "
            "WHERE mode='live' AND side='YES' AND entry_price>0 AND entry_price<0.10 "
            "AND status='closed' "
            "AND exit_ts > datetime('now', '-7 days')"
        ).fetchone()
        out["yes_lotto_pnl_7d"] = float(row[0]) if row else 0.0

        return out
    finally:
        if conn:
            conn.close()


def _compute_exit_fallback_metrics() -> dict:
    """Compute the 4 exit_fallback_* metrics for the ops_metrics row.

    activations_1h / peaks_1h: count v2_tp_events rows with
        trigger_source='snapshot_fallback' in the last hour, broken by event_type.
    stale_token_count: number of open live YES positions whose token's last
        realtime update is > 10 min stale. Read from Redis hash pm:exit:last_rt_ts.
    stale_token_max_age_min: max staleness across those positions, in minutes.
    """
    out = {
        "exit_fallback_activations_1h": 0,
        "exit_fallback_peaks_1h": 0,
        "exit_stale_token_count": 0,
        "exit_stale_token_max_age_min": 0,
    }

    conn = None
    open_yes_tokens: set[str] = set()
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_tp_events "
            "WHERE trigger_source='snapshot_fallback' AND event_type='activation' "
            "AND ts > datetime('now', '-1 hour')"
        ).fetchone()
        out["exit_fallback_activations_1h"] = int(row[0]) if row else 0

        row = conn.execute(
            "SELECT COUNT(*) FROM v2_tp_events "
            "WHERE trigger_source='snapshot_fallback' AND event_type='peak' "
            "AND ts > datetime('now', '-1 hour')"
        ).fetchone()
        out["exit_fallback_peaks_1h"] = int(row[0]) if row else 0

        try:
            open_yes_tokens = {
                str(row[0])
                for row in conn.execute(
                    """SELECT DISTINCT clob_token_id
                       FROM v2_positions
                       WHERE mode='live'
                         AND status='open'
                         AND side='YES'
                         AND clob_token_id IS NOT NULL
                         AND clob_token_id != ''"""
                ).fetchall()
            }
        except Exception:
            log.debug("OPS: exit stale token open-position lookup skipped", exc_info=True)
    finally:
        if conn is not None:
            conn.close()

    # Stale token metrics — read from Redis hash if available; default to 0
    try:
        import time as _time

        import redis

        r = redis.Redis(host="localhost", port=6379, db=0, decode_responses=True)
        last_rt = r.hgetall(LAST_RT_TS_REDIS_KEY)
        if last_rt and open_yes_tokens:
            now_mono = _time.monotonic()
            ages_min = []
            for token, ts_str in last_rt.items():
                if str(token) not in open_yes_tokens:
                    continue
                try:
                    age_s = now_mono - float(ts_str)
                    if age_s > 600:
                        ages_min.append(int(age_s / 60))
                except (ValueError, TypeError):
                    continue
            out["exit_stale_token_count"] = len(ages_min)
            out["exit_stale_token_max_age_min"] = max(ages_min) if ages_min else 0
    except Exception:
        pass  # Redis unavailable → leave zeros

    return out


def _check_yes_lotto_warnings(metrics: dict) -> None:
    """Emit YES_LOTTO_WARN log lines for any tripped soft thresholds.

    Six warnings (spec 2026-04-27 — Task 10):
      - lotto_count_high: open count > 20
      - lotto_exposure_high: open USD > $150
      - lotto_per_city_high: any city has >= 2 open (one before the cap fires at 3)
      - lotto_cap_skips_burst: > 5 cap skips in last hour
      - lotto_cancel_rate_high: cancels / posts > 80% in last hour (only if posts > 0)
      - lotto_pnl_drag: 7-day P&L < -$100

    Takes the already-computed metrics dict to avoid re-querying.
    """
    if metrics.get("yes_lotto_open_count", 0) > 20:
        log.warning(
            "YES_LOTTO_WARN: lotto_count_high open=%d",
            metrics["yes_lotto_open_count"],
        )
    if metrics.get("yes_lotto_open_usd", 0) > 150:
        log.warning(
            "YES_LOTTO_WARN: lotto_exposure_high usd=%.2f",
            metrics["yes_lotto_open_usd"],
        )
    if metrics.get("yes_lotto_per_city_max", 0) >= 2:
        log.warning(
            "YES_LOTTO_WARN: lotto_per_city_high max_per_city=%d",
            metrics["yes_lotto_per_city_max"],
        )
    if metrics.get("yes_lotto_cap_skips_1h", 0) > 5:
        log.warning(
            "YES_LOTTO_WARN: lotto_cap_skips_burst skips_1h=%d",
            metrics["yes_lotto_cap_skips_1h"],
        )
    posts = metrics.get("yes_lotto_posts_1h", 0)
    if posts > 0:
        cancel_rate = metrics.get("yes_lotto_cancels_1h", 0) / posts
        if cancel_rate > 0.80:
            log.warning(
                "YES_LOTTO_WARN: lotto_cancel_rate_high rate=%.1f%% (cancels=%d posts=%d)",
                cancel_rate * 100,
                metrics["yes_lotto_cancels_1h"],
                posts,
            )
    if metrics.get("yes_lotto_pnl_7d", 0) < -100:
        log.warning(
            "YES_LOTTO_WARN: lotto_pnl_drag pnl_7d=%.2f",
            metrics["yes_lotto_pnl_7d"],
        )


def _check_exit_fallback_warnings(metrics: dict) -> None:
    """Emit EXIT_FALLBACK_WARN log lines for tripped fallback thresholds.

    Two checks:
      - stale_yes_positions: count > 5 (WS health degraded)
      - persistent_stale: any single token stale > 60 min (real outage)
    """
    if metrics.get("exit_stale_token_count", 0) > 5:
        log.warning(
            "EXIT_FALLBACK_WARN: stale_yes_positions count=%d max_age=%dmin",
            metrics["exit_stale_token_count"],
            metrics.get("exit_stale_token_max_age_min", 0),
        )
    if metrics.get("exit_stale_token_max_age_min", 0) > 60:
        log.warning(
            "EXIT_FALLBACK_WARN: persistent_stale max_age=%dmin (likely real WS outage)",
            metrics["exit_stale_token_max_age_min"],
        )


def _yes_lotto_kill_active_metric() -> int:
    """Compute kill switch state as 0/1 — separate to defer the import."""
    try:
        from v2.execution import _yes_lotto_kill_active

        return 1 if _yes_lotto_kill_active(mode="live") else 0
    except Exception:
        log.debug("OPS: yes_lotto_kill_active probe failed", exc_info=True)
        return 0


def _compute_credentials_metrics() -> dict:
    """Return credentials health metrics for ops_metrics INSERT.

    Never raises — returns safe defaults on failure so ops collection keeps running.
    """
    try:
        from config.credentials import validate_required_credentials  # noqa: PLC0415

        result = validate_required_credentials("v2_runtime")
        all_missing = sorted(result["missing"] + result["warnings"])
        return {
            "credentials_missing_count": len(all_missing),
            "credentials_missing_names": ",".join(all_missing) if all_missing else "",
        }
    except Exception:
        log.debug("OPS: credentials metrics collection failed", exc_info=True)
        return {
            "credentials_missing_count": None,
            "credentials_missing_names": None,
        }


def _collect_d0_shadow_metrics(conn) -> dict:
    """Return D-0 shadow benchmark monitor fields from dedicated shadow tables."""
    defaults = {
        "d0_shadow_candidates_24h": 0,
        "d0_shadow_paper_fills_24h": 0,
        "d0_shadow_source_age_p95_min": None,
        "d0_shadow_stale_source_count": 0,
        "d0_shadow_settled_pf": None,
        "d0_shadow_settled_net_pnl": 0.0,
    }
    try:
        from wallet_analytics.d0_shadow_store import (
            compute_d0_shadow_settled_performance,
            compute_d0_shadow_summary,
            d0_shadow_tables_exist,
        )

        original_row_factory = conn.row_factory
        conn.row_factory = sqlite3.Row
        try:
            if not d0_shadow_tables_exist(conn):
                return defaults
            summary = compute_d0_shadow_summary(conn, hours=24)
            settled = compute_d0_shadow_settled_performance(conn)
        finally:
            conn.row_factory = original_row_factory
        settled_pf = settled["pf"] if settled["sample_complete"] else None
        return {
            "d0_shadow_candidates_24h": int(summary["candidate_count"]),
            "d0_shadow_paper_fills_24h": int(summary["paper_filled_count"]),
            "d0_shadow_source_age_p95_min": summary["source_age_p95_min"],
            "d0_shadow_stale_source_count": int(summary["stale_source_count"]),
            "d0_shadow_settled_pf": settled_pf,
            "d0_shadow_settled_net_pnl": float(settled["net_pnl"]),
        }
    except Exception:
        log.debug("OPS: d0 shadow metrics collection skipped", exc_info=True)
        return defaults


def _collect_db_metrics(now: datetime) -> dict:
    """Sync helper: collect all DB-sourced metrics. Runs in thread pool."""
    m: dict = {}
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        cutoff = (now - timedelta(seconds=METRICS_INTERVAL_S)).isoformat()
        today = now.strftime("%Y-%m-%d")
        tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")

        # Signals count (uses idx_v2_signals_ts)
        m["signals_15m"] = conn.execute(
            "SELECT COUNT(*) FROM v2_signals WHERE ts > ?", [cutoff]
        ).fetchone()[0]

        # Orders by status — single query instead of N+1 (audit Finding 1)
        m["orders_15m"] = 0
        m["fills_15m"] = 0
        m["cancels_15m"] = 0
        m["rejects_15m"] = 0
        for status, count in conn.execute(
            "SELECT status, COUNT(*) FROM v2_orders WHERE created_at > ? GROUP BY status",
            [cutoff],
        ).fetchall():
            m["orders_15m"] += count
            if status == "filled":
                m["fills_15m"] = count
            elif status == "cancelled":
                m["cancels_15m"] = count
            elif status == "rejected":
                m["rejects_15m"] = count

        # Positions by mode — single query (audit Finding 2)
        m["open_positions_dry"] = 0
        m["open_positions_live"] = 0
        for mode, count in conn.execute(
            "SELECT mode, COUNT(*) FROM v2_positions WHERE status='open' GROUP BY mode"
        ).fetchall():
            m[f"open_positions_{mode}"] = count

        m["deployed_live"] = float(
            conn.execute(
                "SELECT COALESCE(SUM(cost_basis), 0) FROM v2_positions WHERE status='open' AND mode='live'"
            ).fetchone()[0]
            or 0.0
        )
        committed_live_db = _get_db_open_buy_commitment(conn)
        m["committed_live_db"] = committed_live_db
        m["committed_live"] = committed_live_db
        m["committed_live_gap_usdc"] = None

        open_order_metrics = _get_open_order_metrics_cached(now.timestamp())
        if open_order_metrics is not None:
            m["committed_live"] = float(open_order_metrics["committed_buy_usdc"])
            m["committed_live_gap_usdc"] = round(committed_live_db - m["committed_live"], 2)

        # Daily P&L — range comparison instead of DATE() (audit Finding 11)
        for mode in ("dry", "live"):
            row = conn.execute(
                """SELECT COALESCE(SUM(pnl), 0) FROM v2_positions
                   WHERE status='closed' AND mode=? AND exit_ts >= ? AND exit_ts < ?""",
                [mode, today, tomorrow],
            ).fetchone()
            m[f"daily_pnl_{mode}"] = row[0] if row else 0.0

        # Cumulative live P&L
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions WHERE status='closed' AND mode='live'"
        ).fetchone()
        m["cumulative_pnl_live"] = row[0] if row else 0.0

        # Execution quality (7-day window)
        week_ago = (now - timedelta(days=7)).isoformat()
        total_7d = conn.execute(
            "SELECT COUNT(*) FROM v2_orders WHERE created_at > ? AND mode='live'",
            [week_ago],
        ).fetchone()[0]
        filled_7d = conn.execute(
            "SELECT COUNT(*) FROM v2_orders WHERE status='filled' AND created_at > ? AND mode='live'",
            [week_ago],
        ).fetchone()[0]
        m["fill_rate_7d"] = (filled_7d / total_7d * 100) if total_7d > 0 else None

        row = conn.execute(
            """SELECT AVG(ABS(simulated_fill_price - price) / NULLIF(price, 0) * 100)
               FROM v2_orders WHERE status='filled' AND simulated_fill_price IS NOT NULL
               AND created_at > ? AND mode='live'""",
            [week_ago],
        ).fetchone()
        m["avg_slippage_7d"] = row[0] if row and row[0] else 0.0

        # CLOB errors — range instead of DATE()
        m["clob_errors_today"] = conn.execute(
            """SELECT COUNT(*) FROM v2_orders
               WHERE mode='live' AND status='rejected' AND clob_order_id IS NULL
               AND created_at >= ? AND created_at < ?""",
            [today, tomorrow],
        ).fetchone()[0]

        # Money
        from v2.bankroll import effective_bankroll

        m["bankroll_live"] = effective_bankroll(mode="live")

        from v2.risk_gate import DAILY_LOSS_CAP_PCT

        daily_cap = effective_bankroll(mode="live") * DAILY_LOSS_CAP_PCT
        daily_loss = abs(min(m.get("daily_pnl_live", 0), 0))
        m["loss_cap_pct"] = (daily_loss / daily_cap * 100) if daily_cap > 0 else 0.0

        wallet_usdc = _get_wallet_usdc_cached(now.timestamp())
        m["wallet_usdc"] = wallet_usdc
        if wallet_usdc is not None:
            expected_wallet = round(
                m["bankroll_live"] - m["deployed_live"] - m["committed_live"],
                2,
            )
            m["wallet_expected_usdc"] = expected_wallet
            m["wallet_drift_usdc"] = round(wallet_usdc - expected_wallet, 2)
            m["wallet_basis_gap_usdc"] = round(
                wallet_usdc + m["deployed_live"] + m["committed_live"] - m["bankroll_live"],
                2,
            )
        else:
            m["wallet_expected_usdc"] = None
            m["wallet_drift_usdc"] = None
            m["wallet_basis_gap_usdc"] = None

        # ── Calibration health: detect flat probability distributions ──
        try:
            flat_rows = conn.execute("""
                WITH latest AS (
                    SELECT city, market_date, bucket, our_prob,
                           ROW_NUMBER() OVER (PARTITION BY city, market_date, bucket
                                              ORDER BY ts DESC) as rn
                    FROM v2_signals
                    WHERE signal_source = 'ols' AND market_date >= date('now')
                      AND variant IS NULL
                )
                SELECT city, market_date,
                       MIN(our_prob) as min_p, MAX(our_prob) as max_p,
                       COUNT(*) as n_buckets
                FROM latest WHERE rn = 1
                GROUP BY city, market_date
                HAVING n_buckets >= 3
            """).fetchall()
            flat_count = sum(1 for r in flat_rows if r[3] - r[2] < 0.05)
            m["calibration_flat_count"] = flat_count
            m["calibration_checked"] = len(flat_rows)
        except Exception:
            log.debug("OPS: calibration health check skipped")

        # ── YES lotto telemetry (spec 2026-04-27 — Task 9) ──
        try:
            yes_lotto = _compute_yes_lotto_metrics()
            yes_lotto["yes_lotto_kill_active"] = _yes_lotto_kill_active_metric()
            m.update(yes_lotto)
            _check_yes_lotto_warnings(yes_lotto)  # Task 10 — soft warnings on YES lotto thresholds
        except Exception:
            log.debug("OPS: yes_lotto metrics collection skipped", exc_info=True)

        # ── Exit fallback telemetry (spec 2026-04-26 — Task 8) ──
        try:
            exit_fallback = _compute_exit_fallback_metrics()
            m.update(exit_fallback)
            _check_exit_fallback_warnings(
                exit_fallback
            )  # Task 9 — soft warnings on fallback thresholds
        except Exception:
            log.debug("OPS: exit_fallback metrics collection skipped", exc_info=True)

        # ── Credentials health (spec 2026-04-26) ──
        try:
            m.update(_compute_credentials_metrics())
        except Exception:
            log.debug("OPS: credentials metrics collection skipped", exc_info=True)

        # ── D-0 shadow benchmark monitor ──
        m.update(_collect_d0_shadow_metrics(conn))

    except Exception:
        log.exception("OPS: DB metrics collection error")
    finally:
        if conn:
            conn.close()
    return m


async def collect_metrics(redis=None) -> dict:
    """Collect ~20 operational KPIs. Returns a dict suitable for ops_metrics INSERT.

    Reads from: Redis (heartbeat, forecast cache, obs), SQLite (orders, positions, P&L).
    Never raises — returns partial data on failure.
    """
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    m = {"ts": now_iso}

    # ── Process health ──
    try:
        if redis:
            from v2 import config as v2cfg

            hb_raw = await redis.get(v2cfg.KEY_HEARTBEAT)
            if hb_raw:
                hb_str = hb_raw.decode() if isinstance(hb_raw, bytes) else hb_raw
                hb_ts = datetime.fromisoformat(hb_str)
                if hb_ts.tzinfo is None:
                    hb_ts = hb_ts.replace(tzinfo=timezone.utc)
                m["heartbeat_age_s"] = (now - hb_ts).total_seconds()
            else:
                m["heartbeat_age_s"] = 9999.0

            pong = await redis.ping()
            m["redis_ok"] = 1 if pong else 0
        else:
            m["heartbeat_age_s"] = None
            m["redis_ok"] = 0
    except Exception:
        log.warning("OPS: failed to read heartbeat/redis")
        m["heartbeat_age_s"] = None
        m["redis_ok"] = 0

    # ── DB metrics (run in thread to avoid blocking event loop) ──
    try:
        db_metrics = await asyncio.to_thread(_collect_db_metrics, now)
        m.update(db_metrics)
    except Exception:
        log.exception("OPS: failed to collect DB metrics")

    # ── Data freshness (Redis) ──
    try:
        if redis:
            from config import CITIES
            from v2 import config as v2cfg

            # Forecast cache age
            max_forecast_age = 0.0
            sample_cities = list(CITIES.keys())[:10]
            for city in sample_cities:
                today_str = now.strftime("%Y-%m-%d")
                key = v2cfg.KEY_FORECASTS.format(city=city, date=today_str)
                ts_raw = await redis.hget(key, "ts")
                if ts_raw:
                    ts_str = ts_raw.decode() if isinstance(ts_raw, bytes) else ts_raw
                    try:
                        fts = datetime.fromisoformat(ts_str)
                        age = (now - fts).total_seconds()
                        max_forecast_age = max(max_forecast_age, age)
                    except (ValueError, TypeError):
                        pass
            m["forecast_age_max_s"] = max_forecast_age

            # Station obs age
            max_station_age = 0.0
            for city in sample_cities:
                obs_key = f"pm:obs:{city}"
                lt = await redis.hget(obs_key, "latest_time")
                if lt:
                    lt_str = lt.decode() if isinstance(lt, bytes) else lt
                    try:
                        obs_ts = datetime.fromisoformat(lt_str)
                        age = (now - obs_ts.replace(tzinfo=timezone.utc)).total_seconds()
                        max_station_age = max(max_station_age, age)
                    except (ValueError, TypeError):
                        pass
            m["station_age_max_s"] = max_station_age

            # Market snapshot age
            mkt_conn = None
            try:
                mkt_conn = get_conn("market")
                row = mkt_conn.execute("SELECT MAX(fetch_ts) FROM market_snapshots").fetchone()
                if row and row[0]:
                    mkt_ts = datetime.fromisoformat(row[0].replace("Z", "+00:00"))
                    m["market_snapshot_age_s"] = (now - mkt_ts).total_seconds()
            except Exception:
                log.warning("OPS: market snapshot freshness probe failed", exc_info=True)
            finally:
                if mkt_conn:
                    mkt_conn.close()

            m.update(await _collect_model_audit_warning_metrics(redis))
    except Exception:
        log.warning("OPS: failed to collect freshness metrics")

    # Wallet USDC (cached in dashboard)
    m.setdefault("wallet_usdc", None)
    m.setdefault("deployed_live", None)
    m.setdefault("committed_live", None)
    m.setdefault("committed_live_db", None)
    m.setdefault("committed_live_gap_usdc", None)
    m.setdefault("wallet_expected_usdc", None)
    m.setdefault("wallet_drift_usdc", None)
    m.setdefault("wallet_basis_gap_usdc", None)
    m.setdefault("hrrr_coverage_pct", None)
    m.setdefault("task_count", None)
    m.setdefault("model_audit_shadow_warning_cities", None)
    m.setdefault("model_audit_shadow_warning_live_cities", None)
    m.setdefault("d0_shadow_candidates_24h", 0)
    m.setdefault("d0_shadow_paper_fills_24h", 0)
    m.setdefault("d0_shadow_source_age_p95_min", None)
    m.setdefault("d0_shadow_stale_source_count", 0)
    m.setdefault("d0_shadow_settled_pf", None)
    m.setdefault("d0_shadow_settled_net_pnl", 0.0)
    # YES lotto telemetry (spec 2026-04-27 — Task 9)
    m.setdefault("yes_lotto_open_count", None)
    m.setdefault("yes_lotto_open_usd", None)
    m.setdefault("yes_lotto_open_positions", None)
    m.setdefault("yes_lotto_open_positions_usd", None)
    m.setdefault("yes_lotto_per_city_max", None)
    m.setdefault("yes_lotto_posts_1h", None)
    m.setdefault("yes_lotto_fills_1h", None)
    m.setdefault("yes_lotto_cancels_1h", None)
    m.setdefault("yes_lotto_cap_skips_1h", None)
    m.setdefault("yes_lotto_pnl_7d", None)
    m.setdefault("yes_lotto_kill_active", None)

    return m


def _persist_metrics(metrics: dict):
    """Write a metrics row to ops_metrics. Never raises."""
    conn = None
    cols = [
        "ts",
        "heartbeat_age_s",
        "redis_ok",
        "task_count",
        "signals_15m",
        "orders_15m",
        "fills_15m",
        "cancels_15m",
        "rejects_15m",
        "open_positions_dry",
        "open_positions_live",
        "daily_pnl_dry",
        "daily_pnl_live",
        "cumulative_pnl_live",
        "forecast_age_max_s",
        "station_age_max_s",
        "hrrr_coverage_pct",
        "market_snapshot_age_s",
        "fill_rate_7d",
        "avg_slippage_7d",
        "clob_errors_today",
        "wallet_usdc",
        "deployed_live",
        "committed_live",
        "committed_live_db",
        "committed_live_gap_usdc",
        "wallet_expected_usdc",
        "wallet_drift_usdc",
        "wallet_basis_gap_usdc",
        "bankroll_live",
        "loss_cap_pct",
        "model_audit_shadow_warning_cities",
        "model_audit_shadow_warning_live_cities",
        "d0_shadow_candidates_24h",
        "d0_shadow_paper_fills_24h",
        "d0_shadow_source_age_p95_min",
        "d0_shadow_stale_source_count",
        "d0_shadow_settled_pf",
        "d0_shadow_settled_net_pnl",
        # YES lotto telemetry (spec 2026-04-27 — Task 9)
        "yes_lotto_open_count",
        "yes_lotto_open_usd",
        "yes_lotto_open_positions",
        "yes_lotto_open_positions_usd",
        "yes_lotto_per_city_max",
        "yes_lotto_posts_1h",
        "yes_lotto_fills_1h",
        "yes_lotto_cancels_1h",
        "yes_lotto_cap_skips_1h",
        "yes_lotto_pnl_7d",
        "yes_lotto_kill_active",
    ]
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        placeholders = ", ".join(["?"] * len(cols))
        col_names = ", ".join(cols)
        values = [metrics.get(c) for c in cols]
        conn.execute(f"INSERT INTO ops_metrics ({col_names}) VALUES ({placeholders})", values)
        conn.commit()
    except Exception:
        log.warning("OPS: failed to persist metrics row")
    finally:
        if conn:
            conn.close()


def _cleanup_old_metrics():
    """Delete ops_metrics rows older than RETENTION_DAYS."""
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()
        deleted = conn.execute("DELETE FROM ops_metrics WHERE ts < ?", [cutoff]).rowcount
        conn.commit()
        if deleted > 0:
            log.info("OPS: cleaned up %d old metrics rows", deleted)
    except Exception:
        log.warning("OPS: cleanup failed")
    finally:
        if conn:
            conn.close()


# ── Alerting ──────────────────────────────────────────────────────

# Threshold definitions: (alert_key, severity, check_fn_returns_tuple)
# check_fn returns (is_breach: bool, message: str, detail: str)

_THRESHOLDS = {
    "heartbeat_stale": {
        "severity": "CRITICAL",
        "field": "heartbeat_age_s",
        "check": lambda v: (v is not None and v > 300, f"Heartbeat stale: {v:.0f}s", ""),
    },
    "redis_down": {
        "severity": "CRITICAL",
        "field": "redis_ok",
        "check": lambda v: (v == 0, "Redis unreachable", ""),
    },
    "daily_loss_cap": {
        "severity": "CRITICAL",
        "field": "loss_cap_pct",
        "check": lambda v: (v is not None and v > 80, f"Daily loss at {v:.0f}% of cap", ""),
    },
    "fill_rate_low": {
        "severity": "WARNING",
        "field": "fill_rate_7d",
        "check": lambda v: (v is not None and v < 10, f"7d fill rate {v:.0f}%", ""),
    },
    "forecast_stale": {
        "severity": "WARNING",
        "field": "forecast_age_max_s",
        "check": lambda v: (v is not None and v > 14400, f"Forecast {v / 3600:.1f}h old", ""),
    },
    "station_stale": {
        "severity": "WARNING",
        "field": "station_age_max_s",
        "check": lambda v: (v is not None and v > 7200, f"Station obs {v / 3600:.1f}h old", ""),
    },
    "market_stale": {
        "severity": "WARNING",
        "field": "market_snapshot_age_s",
        "check": lambda v: (v is not None and v > 1200, f"Market data {v / 60:.0f}min old", ""),
    },
    "clob_errors_high": {
        "severity": "WARNING",
        "field": "clob_errors_today",
        "check": lambda v: (v is not None and v > 20, f"{v} CLOB errors today", ""),
    },
    "wallet_drift_high": {
        "severity": "WARNING",
        "field": "wallet_drift_usdc",
        "check": lambda v: (
            v is not None and v < -50,
            f"Wallet cash deficit ${abs(v):.2f} vs expected free cash",
            "",
        ),
    },
    "committed_live_gap_high": {
        "severity": "WARNING",
        "field": "committed_live_gap_usdc",
        "check": lambda v: (
            v is not None and abs(v) > 50,
            f"DB/CLOB committed cash gap ${v:+.2f}",
            "",
        ),
    },
    "cumulative_pnl_negative": {
        "severity": "WARNING",
        "field": "cumulative_pnl_live",
        "check": lambda v: (v is not None and v < -50, f"Cumulative live P&L ${v:.0f}", ""),
    },
    "model_audit_shadow_warning_live": {
        "severity": "WARNING",
        "field": "model_audit_shadow_warning_live_cities",
        "check": lambda v: (
            v is not None and v > 0,
            f"{int(v)} live cities with shadow-lead model-audit warnings",
            "",
        ),
    },
    "d0_shadow_stale_sources": {
        "severity": "WARNING",
        "field": "d0_shadow_stale_source_count",
        "check": lambda v: (
            v is not None and v > 0,
            f"D-0 shadow has {int(v)} stale source candidates",
            "",
        ),
    },
    "d0_shadow_source_age_p95": {
        "severity": "WARNING",
        "field": "d0_shadow_source_age_p95_min",
        "check": lambda v: (
            v is not None and v > 75,
            f"D-0 shadow source age p95 {v:.0f}min",
            "",
        ),
    },
    "d0_shadow_settled_pf_low": {
        "severity": "WARNING",
        "field": "d0_shadow_settled_pf",
        "check": lambda v: (
            v is not None and v < 1.0,
            f"D-0 shadow settled PF {v:.2f}",
            "",
        ),
    },
}


def check_thresholds(metrics: dict) -> list[dict]:
    """Check all thresholds against current metrics. Returns list of breaches."""
    breaches = []
    for key, cfg in _THRESHOLDS.items():
        field = cfg["field"]
        value = metrics.get(field)
        if value is None:
            continue
        try:
            is_breach, message, detail = cfg["check"](value)
            if is_breach:
                breaches.append(
                    {
                        "alert_key": key,
                        "severity": cfg["severity"],
                        "message": message,
                        "detail": detail,
                    }
                )
        except Exception:
            log.warning("OPS: threshold check failed for %s", key)
    return breaches


def _upsert_alerts(breaches: list[dict]):
    """Create new alerts, resolve cleared ones. Never raises."""
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        now = datetime.now(timezone.utc).isoformat()

        # Get active alert keys
        active = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT alert_key, id FROM ops_alerts WHERE status='active'"
            ).fetchall()
        }

        breach_keys = {b["alert_key"] for b in breaches}

        # Create new alerts
        for b in breaches:
            if b["alert_key"] not in active:
                conn.execute(
                    """INSERT INTO ops_alerts (alert_key, severity, message, detail, created_at, status)
                       VALUES (?, ?, ?, ?, ?, 'active')""",
                    [b["alert_key"], b["severity"], b["message"], b["detail"], now],
                )

        # Resolve cleared alerts
        for key, alert_id in active.items():
            if key not in breach_keys:
                conn.execute(
                    "UPDATE ops_alerts SET status='resolved', resolved_at=? WHERE id=?",
                    [now, alert_id],
                )

        conn.commit()
    except Exception:
        log.warning("OPS: failed to upsert alerts")
    finally:
        if conn:
            conn.close()


def _notify_new_alerts(breaches: list[dict]):
    """Send notifications for new (un-notified) CRITICAL alerts."""
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        rows = conn.execute(
            "SELECT id, severity, message FROM ops_alerts WHERE status='active' AND notified=0"
        ).fetchall()
        for alert_id, severity, message in rows:
            _send_notification(severity, message)
            conn.execute("UPDATE ops_alerts SET notified=1 WHERE id=?", [alert_id])
        conn.commit()
    except Exception:
        log.warning("OPS: notification delivery failed")
    finally:
        if conn:
            conn.close()


def _send_notification(severity: str, message: str):
    """Send alert via macOS notification + Telegram (if configured)."""
    title = f"Polymarket {severity}"
    # Escape for AppleScript string interpolation
    safe_msg = message.replace("\\", "\\\\").replace('"', '\\"')
    safe_title = title.replace("\\", "\\\\").replace('"', '\\"')

    # macOS notification (always)
    try:
        subprocess.run(
            [
                "osascript",
                "-e",
                f'display notification "{safe_msg}" with title "{safe_title}" sound name "Basso"',
            ],
            timeout=5,
            capture_output=True,
        )
    except Exception:
        log.debug("OPS: macOS notification failed")

    # Telegram (optional)
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if bot_token and chat_id:
        try:
            import httpx

            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            httpx.post(
                url,
                json={"chat_id": chat_id, "text": f"[{severity}] {message}"},
                timeout=10,
            )
        except Exception:
            log.debug("OPS: Telegram notification failed")


# ── Daily P&L Snapshot ────────────────────────────────────────────


def daily_pnl_snapshot(target_date: str | None = None):
    """Compute and persist daily P&L attribution by city/side/lead.

    Runs once per day in the trainer cycle (after WU data arrives).
    """
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")

        if target_date is None:
            target_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")

        for mode in ("dry", "live"):
            # Per-city, per-side, per-lead breakdown
            rows = conn.execute(
                """SELECT
                    p.city,
                    p.side,
                    CASE WHEN o.lead_hours < 12 THEN 'D-0'
                        WHEN o.lead_hours <= 24 THEN 'D-1'
                         ELSE 'D-2+' END as lead_bucket,
                    COUNT(*) as orders_count,
                    SUM(CASE WHEN p.status='closed' THEN 1 ELSE 0 END) as fills_count,
                    SUM(CASE WHEN o.status='cancelled' THEN 1 ELSE 0 END) as cancels_count,
                    SUM(CASE WHEN o.status='rejected' THEN 1 ELSE 0 END) as rejects_count,
                    COALESCE(SUM(p.pnl), 0) as pnl_realized,
                    SUM(CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END) as win_count,
                    SUM(CASE WHEN p.pnl <= 0 THEN 1 ELSE 0 END) as loss_count
                FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.mode = ? AND DATE(o.created_at) = ?
                GROUP BY p.city, p.side, lead_bucket""",
                [mode, target_date],
            ).fetchall()

            for row in rows:
                city, side, lead_bucket = row[0], row[1], row[2]
                conn.execute(
                    """INSERT OR REPLACE INTO pnl_daily
                       (date, mode, city, side, lead_bucket,
                        orders_count, fills_count, cancels_count, rejects_count,
                        pnl_realized, win_count, loss_count)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [target_date, mode, city, side, lead_bucket] + list(row[3:]),
                )

            # Also compute aggregate row (city=NULL, side=NULL)
            agg = conn.execute(
                """SELECT
                    COUNT(*),
                    SUM(CASE WHEN p.status='closed' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN o.status='cancelled' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN o.status='rejected' THEN 1 ELSE 0 END),
                    COALESCE(SUM(p.pnl), 0),
                    SUM(CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END),
                    SUM(CASE WHEN p.pnl <= 0 THEN 1 ELSE 0 END)
                FROM v2_orders o
                LEFT JOIN v2_positions p ON p.order_id = o.id
                WHERE o.mode = ? AND DATE(o.created_at) = ?""",
                [mode, target_date],
            ).fetchone()

            if agg and agg[0] > 0:
                conn.execute(
                    """INSERT OR REPLACE INTO pnl_daily
                       (date, mode, city, side, lead_bucket,
                        orders_count, fills_count, cancels_count, rejects_count,
                        pnl_realized, win_count, loss_count)
                       VALUES (?, ?, '_ALL_', '_ALL_', '_ALL_', ?, ?, ?, ?, ?, ?, ?)""",
                    [target_date, mode] + list(agg),
                )

        conn.commit()
        log.info("OPS: daily P&L snapshot for %s persisted", target_date)
    except Exception:
        log.exception("OPS: daily P&L snapshot failed for %s", target_date)
    finally:
        if conn:
            conn.close()


# ── Async Loop (V2 Task) ─────────────────────────────────────────


async def ops_metrics_loop(redis=None):
    """Main async loop: collect metrics, check thresholds, alert. Runs every 15min.

    Wired into v2/main.py as an auto-restart task.
    """
    ensure_ops_tables()

    # Bootstrap: write first row immediately
    log.info(
        "OPS monitor starting (interval=%ds, retention=%dd)", METRICS_INTERVAL_S, RETENTION_DAYS
    )
    try:
        metrics = await collect_metrics(redis)
        await asyncio.to_thread(_persist_metrics, metrics)
        breaches = check_thresholds(metrics)
        await asyncio.to_thread(_upsert_alerts, breaches)
        await asyncio.to_thread(_notify_new_alerts, breaches)
        log.info(
            "OPS: bootstrap metrics collected — %d signals, %d orders, %d live positions, %d alerts",
            metrics.get("signals_15m", 0),
            metrics.get("orders_15m", 0),
            metrics.get("open_positions_live", 0),
            len(breaches),
        )
    except Exception:
        log.exception("OPS: bootstrap collection failed")

    cleanup_counter = 0
    while True:
        await asyncio.sleep(METRICS_INTERVAL_S)
        try:
            metrics = await collect_metrics(redis)
            await asyncio.to_thread(_persist_metrics, metrics)
            breaches = check_thresholds(metrics)
            await asyncio.to_thread(_upsert_alerts, breaches)
            await asyncio.to_thread(_notify_new_alerts, breaches)

            n_alerts = len(breaches)
            level = logging.WARNING if n_alerts > 0 else logging.DEBUG
            log.log(
                level,
                "OPS: metrics collected — sig=%d ord=%d fill=%d live_pos=%d alerts=%d",
                metrics.get("signals_15m", 0),
                metrics.get("orders_15m", 0),
                metrics.get("fills_15m", 0),
                metrics.get("open_positions_live", 0),
                n_alerts,
            )

            # Cleanup old rows every 24 cycles (~6h)
            cleanup_counter += 1
            if cleanup_counter >= 24:
                await asyncio.to_thread(_cleanup_old_metrics)
                cleanup_counter = 0

        except Exception:
            log.exception("OPS: metrics collection cycle failed")
