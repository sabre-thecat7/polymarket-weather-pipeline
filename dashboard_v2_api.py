"""V2 Trading Dashboard — FastAPI backend.

Serves JSON endpoints for the V2 dry-run/live trading dashboard.
Queries v2_orders, v2_positions, v2_fills + Redis for live prices.

Usage:
    uvicorn dashboard_v2_api:app --port 8070
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from db_router import get_conn
from scripts.report_d0_xgb_running_max_metrics import (
    build_report_from_conn as build_d0_xgb_report,
)
from scripts.report_d1_yes_lotto_metrics import (
    build_report_from_conn as build_d1_yes_lotto_report,
)
from scripts.validate_v2_execution import (
    collect_dry_live_segment_gap,
    collect_xgb_shadow_coverage,
)
from split_db_reads import get_wu_latest_date
from v2 import config as v2cfg
from wallet_analytics.d0_shadow_store import (
    compute_d0_shadow_summary,
    d0_shadow_tables_exist,
    load_recent_d0_shadow_candidates,
)
from wallet_analytics.edge_lab import build_wallet_edge_payload
from wallet_analytics.service import (
    DEFAULT_WALLET,
    WalletAnalyticsError,
    build_wallet_analytics_payload,
)

log = logging.getLogger(__name__)

app = FastAPI(title="V2 Trading Dashboard")


TP_EXIT_REASONS = (
    "tp_fixed_harvest",
    "tp_trailing",
    "tp_manual_visibility_test",
    "tp_live_verification",
)
TP_EXIT_REASONS_SQL = ", ".join(f"'{reason}'" for reason in TP_EXIT_REASONS)
TP_CLOB_PROOF_STATUSES = (
    "acked",
    "partial",
    "filled",
    "closed",
)
TP_CLOB_PROOF_STATUSES_SQL = ", ".join(f"'{status}'" for status in TP_CLOB_PROOF_STATUSES)


# Strategy J clean slate — read dynamically so dashboard picks up config
# changes without restart
def _epoch(mode: str = "dry") -> str:
    return v2cfg.DRY_EPOCH_DATE if mode == "dry" else "2000-01-01"


def _table_columns(conn, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _v2_order_columns(conn) -> set[str]:
    return _table_columns(conn, "v2_orders")


def _has_v2_order_column(columns: set[str], column: str) -> bool:
    return column in columns


def _buy_order_filter(columns: set[str], alias: str = "o") -> str:
    if not _has_v2_order_column(columns, "order_action"):
        return "'BUY' = 'BUY'"
    return f"COALESCE({alias}.order_action, 'BUY') = 'BUY'"


def _reject_reason_expr(columns: set[str], alias: str = "o") -> str:
    if not _has_v2_order_column(columns, "reject_reason"):
        return "'unknown'"
    return f"{alias}.reject_reason"


def _lead_bucket_sql(columns: set[str], alias: str = "o") -> str:
    if not _has_v2_order_column(columns, "lead_hours"):
        return "'unknown'"
    return (
        f"CASE "
        f"WHEN {alias}.lead_hours IS NULL THEN 'unknown' "
        f"WHEN {alias}.lead_hours < 12 THEN 'D-0' "
        f"WHEN {alias}.lead_hours BETWEEN 12 AND 24 THEN 'D-1' "
        f"WHEN {alias}.lead_hours > 24 AND {alias}.lead_hours <= 48 THEN 'D-2' "
        f"ELSE 'other' END"
    )


def _lead_filter(columns: set[str], clause: str) -> str:
    if not _has_v2_order_column(columns, "lead_hours"):
        return "0"
    return clause


def _lead_select_expr(columns: set[str], alias: str = "o") -> str:
    if not _has_v2_order_column(columns, "lead_hours"):
        return "NULL AS lead_hours"
    return f"{alias}.lead_hours"


def _execution_algo_select_expr(columns: set[str], alias: str = "o") -> str:
    if not _has_v2_order_column(columns, "execution_algo"):
        return "NULL AS execution_algo"
    return f"{alias}.execution_algo"


def _d0_xgb_strategy_select_expr(columns: set[str], alias: str = "o") -> str:
    if not _has_v2_order_column(columns, "d0_xgb_strategy_label"):
        return "NULL AS d0_xgb_strategy_label"
    return f"{alias}.d0_xgb_strategy_label"


def _tp_exit_reason_filter(columns: set[str], alias: str) -> str:
    if "exit_reason" not in columns:
        return ""
    return f"AND {alias}.exit_reason IN ({TP_EXIT_REASONS_SQL})"


def _tp_live_mode_expr(columns: set[str], alias: str) -> str:
    if "mode" not in columns:
        return "0"
    return f"LOWER(COALESCE({alias}.mode, '')) = 'live'"


def _tp_clob_identity_expr(columns: set[str], alias: str) -> str:
    if "clob_order_id" in columns:
        return f"NULLIF(TRIM(COALESCE({alias}.clob_order_id, '')), '') IS NOT NULL"
    return "0"


def _tp_clob_proof_expr(columns: set[str], alias: str) -> str:
    if "status" not in columns:
        return "0"
    return (
        f"{_tp_clob_identity_expr(columns, alias)} "
        f"AND LOWER(COALESCE({alias}.status, '')) IN ({TP_CLOB_PROOF_STATUSES_SQL})"
    )


def _tp_order_rollup_sql(columns: set[str]) -> str:
    if {"order_action", "source_position_id"}.issubset(columns):
        status_expr = "LOWER(COALESCE(o.status, ''))" if "status" in columns else "''"
        exit_reason_filter = _tp_exit_reason_filter(columns, "o")
        live_sell_expr = (
            f"{_tp_live_mode_expr(columns, 'o')} AND UPPER(COALESCE(o.order_action, '')) = 'SELL'"
        )
        live_clob_sell_expr = f"{live_sell_expr} AND {_tp_clob_proof_expr(columns, 'o')}"
        live_clob_cancelled_expr = f"{live_sell_expr} AND {_tp_clob_identity_expr(columns, 'o')}"
        return f"""
            LEFT JOIN (
                SELECT o.source_position_id AS position_id,
                       COUNT(*) AS tp_sell_order_count,
                       SUM(CASE WHEN {status_expr} IN
                           ('filled', 'closed', 'resolved', 'settled')
                           THEN 1 ELSE 0 END) AS tp_filled_sell_count,
                       SUM(CASE WHEN {live_sell_expr}
                           THEN 1 ELSE 0 END) AS tp_live_sell_attempt_count,
                       SUM(CASE WHEN {live_clob_sell_expr}
                           THEN 1 ELSE 0 END) AS tp_live_clob_sell_count,
                       SUM(CASE WHEN {live_clob_sell_expr}
                                  AND {status_expr} IN ('new', 'sent', 'acked', 'partial')
                           THEN 1 ELSE 0 END) AS tp_live_posted_sell_count,
                       SUM(CASE WHEN {live_clob_sell_expr}
                                  AND {status_expr} IN ('filled', 'closed', 'resolved', 'settled')
                           THEN 1 ELSE 0 END) AS tp_live_filled_sell_count,
                       SUM(CASE WHEN {live_clob_cancelled_expr}
                                  AND {status_expr} = 'cancelled'
                           THEN 1 ELSE 0 END) AS tp_live_cancelled_sell_count,
                       SUM(CASE WHEN {live_sell_expr}
                                  AND {status_expr} = 'rejected'
                           THEN 1 ELSE 0 END) AS tp_live_rejected_sell_count
                FROM v2_orders o
                WHERE UPPER(COALESCE(o.order_action, '')) = 'SELL'
                  AND o.source_position_id IS NOT NULL
                  {exit_reason_filter}
                GROUP BY o.source_position_id
            ) tp ON tp.position_id = p.id
            """

    return """
            LEFT JOIN (
                SELECT NULL AS position_id,
                       0 AS tp_sell_order_count,
                       0 AS tp_filled_sell_count,
                       0 AS tp_live_sell_attempt_count,
                       0 AS tp_live_clob_sell_count,
                       0 AS tp_live_posted_sell_count,
                       0 AS tp_live_filled_sell_count,
                       0 AS tp_live_cancelled_sell_count,
                       0 AS tp_live_rejected_sell_count
                WHERE 0
            ) tp ON tp.position_id = p.id
            """


def _tp_event_rollup_sql(columns: set[str]) -> str:
    if "position_id" in columns:
        event_type_filter = (
            "AND e.event_type IN ('activation', 'exit_attempt', 'exit_order')"
            if "event_type" in columns
            else ""
        )
        exit_reason_filter = (
            f"AND (e.exit_reason IN ({TP_EXIT_REASONS_SQL}) OR e.exit_reason IS NULL)"
            if "exit_reason" in columns
            else ""
        )
        live_trigger_expr = (
            f"{_tp_live_mode_expr(columns, 'e')} {event_type_filter} {exit_reason_filter}"
        )
        return f"""
            LEFT JOIN (
                SELECT e.position_id AS position_id,
                       SUM(CASE WHEN {live_trigger_expr}
                           THEN 1 ELSE 0 END) AS tp_live_trigger_count
                FROM v2_tp_events e
                GROUP BY e.position_id
            ) tpe ON tpe.position_id = p.id
            """

    return """
            LEFT JOIN (
                SELECT NULL AS position_id,
                       0 AS tp_live_trigger_count
                WHERE 0
            ) tpe ON tpe.position_id = p.id
            """


def _tp_dashboard_status(
    *,
    mode: str,
    tp_activation,
    tp_activated,
    tp_sell_order_count: int,
    tp_live_clob_sell_count: int,
    tp_live_trigger_count: int,
    tp_live_posted_sell_count: int = 0,
    tp_live_filled_sell_count: int = 0,
    tp_live_cancelled_sell_count: int = 0,
    tp_live_rejected_sell_count: int = 0,
) -> str:
    if tp_live_filled_sell_count > 0:
        return "SELL_FILLED"
    if tp_live_posted_sell_count > 0:
        return "SELL_POSTED"
    if tp_live_cancelled_sell_count > 0:
        return "SELL_CANCELLED"
    if tp_live_rejected_sell_count > 0:
        return "SELL_REJECTED"
    if mode == "live" and (tp_live_trigger_count > 0 or bool(tp_activated)):
        return "TP_TRACKED"
    if mode != "live" and tp_sell_order_count > 0:
        return "DRY_TP_FILLED"
    if tp_activation is None:
        return "NOT_CONFIGURED"
    if tp_activated:
        return "TP_TRIGGERED"
    return "ARMED"


def _lead_label(lead_hours) -> str:
    try:
        lead = int(lead_hours)
    except (TypeError, ValueError):
        return "unknown"
    if lead < 12:
        return "D-0"
    if 12 <= lead <= 24:
        return "D-1"
    if 24 < lead <= 48:
        return "D-2"
    return f"{lead}h"


def _entry_strategy(signal_source: str | None, execution_algo: str | None) -> str:
    source = (signal_source or "ols").strip().lower()
    algo = (execution_algo or "").strip().lower()
    passive_algo = (getattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME", "") or "").strip().lower()
    if source in {"running_max", "d0_running_max", "d0_shadow", "d0_shadow_running_max"}:
        return "running_max"
    if algo == "d0_xgb_running_max_limit_escalation":
        return "d0_xgb_running_max"
    if passive_algo and algo == passive_algo:
        return "passive_no_empty_book"
    return source or "ols"


def _d0_xgb_strategy_display(label: str | None) -> str | None:
    normalized = (label or "").strip()
    if not normalized:
        return None
    return normalized.replace("_", " ").upper()


D0_SHADOW_DASHBOARD_HOURS = 48
D0_SHADOW_DASHBOARD_LIMIT = 500


def _d0_shadow_overlay_enabled(mode) -> bool:
    return mode == "dry"


def _safe_float(value, default=0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _loss_cap_dashboard_values(daily_pnl: float, bankroll: float) -> dict:
    from v2.risk_gate import DAILY_LOSS_CAP_ENABLED, DAILY_LOSS_CAP_PCT

    if not DAILY_LOSS_CAP_ENABLED:
        return {
            "daily_loss_cap_enabled": False,
            "loss_cap": 0.0,
            "daily_loss_cap": 0.0,
            "pnl_pct_of_cap": 0.0,
        }

    loss_cap = round(bankroll * DAILY_LOSS_CAP_PCT, 2)
    pnl_pct = round((abs(daily_pnl) / loss_cap * 100) if daily_pnl < 0 and loss_cap > 0 else 0, 1)
    return {
        "daily_loss_cap_enabled": True,
        "loss_cap": loss_cap,
        "daily_loss_cap": -loss_cap,
        "pnl_pct_of_cap": pnl_pct,
    }


def _daily_pnl_health_check(daily_pnl: float, bankroll: float) -> tuple[str, str, str]:
    from v2.risk_gate import DAILY_LOSS_CAP_ENABLED

    loss_pct = abs(daily_pnl) / max(bankroll, 1) if daily_pnl < 0 else 0
    if loss_pct > 0.15:
        detail = f"Daily loss {loss_pct:.0%} of bankroll"
        if DAILY_LOSS_CAP_ENABLED:
            detail += " - approaching cap"
        return "FAIL", f"${daily_pnl:.0f}", detail
    if loss_pct > 0.10:
        return "WARN", f"${daily_pnl:.0f}", f"Daily loss {loss_pct:.0%} of bankroll"
    return "PASS", f"${daily_pnl:.0f}", ""


def _load_d0_shadow_overlay_candidates(
    conn,
    mode,
    hours: int = D0_SHADOW_DASHBOARD_HOURS,
    limit: int = D0_SHADOW_DASHBOARD_LIMIT,
) -> list[dict]:
    if not _d0_shadow_overlay_enabled(mode):
        return []
    if not d0_shadow_tables_exist(conn):
        return []
    return load_recent_d0_shadow_candidates(conn, hours=hours, limit=limit)


def _d0_shadow_status(row) -> str:
    return "filled" if row.get("paper_status") == "paper_filled" else "rejected"


def _d0_shadow_reject_reason(row) -> str | None:
    if _d0_shadow_status(row) == "filled":
        return None
    return row.get("paper_fill_reason") or row.get("paper_status") or "d0_shadow_no_fill"


def _d0_shadow_entry_price(row) -> float:
    return _safe_float(row.get("paper_fill_price"), _safe_float(row.get("entry_price")))


def _d0_shadow_notional(row) -> float:
    if _d0_shadow_status(row) != "filled":
        return 0.0
    fallback = _d0_shadow_entry_price(row) * _safe_float(row.get("paper_fill_shares"))
    return round(_safe_float(row.get("paper_notional"), fallback), 2)


def _d0_shadow_order_row(row) -> dict:
    status = _d0_shadow_status(row)
    order_id = f"d0-shadow-{row.get('id')}"
    entry_price = _d0_shadow_entry_price(row)
    shares = _safe_float(row.get("paper_fill_shares")) if status == "filled" else 0.0
    return {
        "id": order_id,
        "order_id": order_id,
        "ts": row.get("quote_fetch_ts") or row.get("replay_ts"),
        "city": row.get("city"),
        "market_date": row.get("market_date"),
        "bucket": row.get("bucket"),
        "side": row.get("side"),
        "price": round(entry_price, 4),
        "size_usd": _d0_shadow_notional(row),
        "shares": shares,
        "edge": 0.0,
        "signal_source": "running_max",
        "status": status,
        "mode": "dry",
        "lead_hours": 0,
        "lead_label": "D-0",
        "simulated_fill_price": round(entry_price, 4) if status == "filled" else None,
        "reject_reason": _d0_shadow_reject_reason(row),
        "order_action": "BUY" if status == "filled" else "SKIP",
        "execution_algo": "d0_shadow",
        "entry_strategy": "running_max",
        "synthetic": True,
        "source_table": "d0_shadow_candidates",
        "paper_status": row.get("paper_status"),
        "paper_fill_reason": row.get("paper_fill_reason"),
        "candidate_class": row.get("candidate_class"),
        "observed_running_max": _safe_float(row.get("observed_running_max")),
        "observed_max_source": row.get("observed_max_source"),
        "observed_max_age_min": _safe_float(row.get("observed_max_age_min")),
        "price_band": row.get("price_band"),
        "source_confidence": row.get("source_confidence"),
    }


def _d0_shadow_position_row(row: dict) -> dict | None:
    if row.get("paper_status") != "paper_filled":
        return None
    if row.get("settled_status") != "unresolved":
        return None
    entry_price = _d0_shadow_entry_price(row)
    shares = _safe_float(row.get("paper_fill_shares"))
    cost_basis = _d0_shadow_notional(row)
    position_id = f"d0-shadow-{row.get('id')}"
    return {
        "id": position_id,
        "order_id": position_id,
        "city": row.get("city"),
        "market_date": row.get("market_date"),
        "bucket": row.get("bucket"),
        "side": row.get("side"),
        "entry_price": round(entry_price, 3),
        "current_price": round(entry_price, 3),
        "shares": round(shares, 0),
        "cost_basis": round(cost_basis, 2),
        "current_value": round(cost_basis, 2),
        "unrealized_pnl": 0,
        "pct_change": 0,
        "exit_strategy": "running_max",
        "tp_activation": None,
        "tp_pullback": None,
        "tp_take_pct": None,
        "tp_activation_price": None,
        "tp_activated": False,
        "trail_peak": None,
        "tp_trigger": None,
        "partial_pnl": 0,
        "lead": "D-0",
        "entry_strategy": "running_max",
        "signal_source": "running_max",
        "synthetic": True,
        "source_table": "d0_shadow_candidates",
        "paper_status": row.get("paper_status"),
        "candidate_class": row.get("candidate_class"),
        "observed_running_max": row.get("observed_running_max"),
        "observed_max_source": row.get("observed_max_source"),
        "observed_max_age_min": row.get("observed_max_age_min"),
    }


def _d0_shadow_trade_row(row: dict) -> dict:
    is_fill = row.get("paper_status") == "paper_filled"
    is_settled_fill = is_fill and row.get("settled_status") == "settled"
    entry_price = _d0_shadow_entry_price(row)
    shares = _safe_float(row.get("paper_fill_shares")) if is_fill else 0.0
    cost_basis = _d0_shadow_notional(row) if is_fill else 0.0
    realized = _safe_float(row.get("net_pnl")) if is_settled_fill else 0.0
    status = "closed" if is_settled_fill else "open" if is_fill else "skipped"
    return {
        "id": f"d0-shadow-{row.get('id')}",
        "city": row.get("city"),
        "market_date": row.get("market_date"),
        "bucket": row.get("bucket"),
        "side": row.get("side"),
        "lead": "D-0",
        "source": "running_max",
        "entry_price": round(entry_price, 3),
        "target_price": round(entry_price, 3),
        "simulated_fill": round(entry_price, 4) if is_fill else None,
        "slippage": None,
        "slippage_pct": None,
        "current_price": round(entry_price, 3) if is_fill else None,
        "shares": round(shares, 0),
        "cost_basis": round(cost_basis, 2),
        "edge": 0.0,
        "realized_pnl": round(realized, 2),
        "partial_tp_pnl": 0,
        "unrealized_pnl": 0,
        "total_pnl": round(realized, 2),
        "exit_strategy": "running_max",
        "tp_activated": False,
        "status": status,
        "exit_price": 1.0
        if is_settled_fill and row.get("settled_win")
        else 0.0
        if is_settled_fill
        else None,
        "resolution_source": "wu_daily" if is_settled_fill else None,
        "order_time": row.get("quote_fetch_ts") or row.get("replay_ts"),
        "entry_strategy": "running_max",
        "signal_source": "running_max",
        "synthetic": True,
        "source_table": "d0_shadow_candidates",
        "paper_status": row.get("paper_status"),
        "skip_reason": _d0_shadow_reject_reason(row),
        "candidate_class": row.get("candidate_class"),
        "observed_running_max": row.get("observed_running_max"),
        "observed_max_source": row.get("observed_max_source"),
        "observed_max_age_min": row.get("observed_max_age_min"),
    }


def _d0_shadow_dashboard_kpis(conn: sqlite3.Connection, *, mode: str) -> dict:
    defaults = {
        "d0_shadow_candidates_24h": 0,
        "d0_shadow_paper_fills_24h": 0,
        "d0_shadow_no_fills_24h": 0,
        "d0_shadow_fill_rate_24h": 0.0,
        "d0_shadow_source_age_p95_min": None,
        "d0_shadow_stale_source_count": 0,
        "d0_shadow_reason_counts_24h": [],
        "d0_shadow_reject_reasons_24h": [],
        "d0_shadow_city_counts_24h": [],
    }
    if not _d0_shadow_overlay_enabled(mode):
        return defaults
    if not d0_shadow_tables_exist(conn):
        return defaults
    summary = compute_d0_shadow_summary(conn, hours=24)
    return {
        "d0_shadow_candidates_24h": int(summary["candidate_count"]),
        "d0_shadow_paper_fills_24h": int(summary["paper_filled_count"]),
        "d0_shadow_no_fills_24h": int(summary.get("no_fill_count", 0)),
        "d0_shadow_fill_rate_24h": float(summary.get("paper_fill_rate", 0.0)),
        "d0_shadow_source_age_p95_min": summary["source_age_p95_min"],
        "d0_shadow_stale_source_count": int(summary["stale_source_count"]),
        "d0_shadow_reason_counts_24h": [
            {"reason": reason, "count": count}
            for reason, count in summary.get("reason_counts", {}).items()
        ],
        "d0_shadow_reject_reasons_24h": [
            {"reason": reason, "count": count}
            for reason, count in summary.get("no_fill_reason_counts", {}).items()
        ],
        "d0_shadow_city_counts_24h": [
            {"city": city, "count": count} for city, count in summary.get("city_counts", {}).items()
        ],
    }


# Serve static files
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _get_db():
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    return conn


def _get_market_db():
    conn = get_conn("market")
    conn.row_factory = sqlite3.Row
    return conn


def _get_wallet_usdc():
    """Get live wallet USDC balance (cached 60s to avoid API spam)."""
    import time

    now = time.monotonic()
    if hasattr(_get_wallet_usdc, "_cache") and now - _get_wallet_usdc._ts < 60:
        return _get_wallet_usdc._cache
    try:
        from trading.redeem import _get_wallet_usdc as _raw

        val = _raw()
        _get_wallet_usdc._cache = val
        _get_wallet_usdc._ts = now
        return val
    except Exception:
        return None


_get_wallet_usdc._cache = None
_get_wallet_usdc._ts = 0


def _get_redis():
    import redis

    return redis.Redis.from_url(v2cfg.REDIS_URL, decode_responses=True)


def _serialize_segment_gap_summary(segment_summary: dict[str, object]) -> dict[str, object]:
    segments = []
    for segment in segment_summary.get("segments", []):
        item = dict(segment)
        item["reject_reasons"] = [dict(reason) for reason in segment.get("reject_reasons", [])]
        segments.append(item)

    dry_only_keys = []
    for city, market_date, bucket, side, lead_hours, tier in segment_summary.get(
        "dry_only_keys", []
    ):
        dry_only_keys.append(
            {
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "side": side,
                "lead_hours": lead_hours,
                "lead_label": f"D-{lead_hours // 24}"
                if lead_hours in (0, 24, 48)
                else f"{lead_hours}h",
                "tier": tier,
            }
        )

    return {"segments": segments, "dry_only_keys": dry_only_keys}


def _serialize_xgb_shadow_summary(shadow_summary: dict[str, object]) -> dict[str, object]:
    leads = [dict(lead) for lead in shadow_summary.get("leads", [])]

    missing_shadow_keys = []
    for lead_hours, city, market_date, bucket, side in shadow_summary.get(
        "missing_shadow_keys", []
    ):
        missing_shadow_keys.append(
            {
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "side": side,
                "lead_hours": lead_hours,
                "lead_label": f"D-{lead_hours // 24}"
                if lead_hours in (0, 24, 48)
                else f"{lead_hours}h",
            }
        )

    return {"leads": leads, "missing_shadow_keys": missing_shadow_keys}


# ── Endpoints ─────────────────────────────────────────────────


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC_DIR, "dashboard.html"))


@app.get("/wallet")
def wallet_analytics_page():
    return FileResponse(os.path.join(STATIC_DIR, "wallet_analytics.html"))


@app.get("/wallet-edge")
def wallet_edge_page():
    return FileResponse(os.path.join(STATIC_DIR, "wallet_edge.html"))


@app.get("/wallet-edge/groups")
def wallet_edge_groups_page():
    return FileResponse(os.path.join(STATIC_DIR, "wallet_edge.html"))


@app.get("/api/wallet-analytics")
async def wallet_analytics(
    wallet: str = DEFAULT_WALLET,
    refresh: bool = False,
    max_trades: int = 1000,
    max_activity: int = 500,
    max_positions: int = 1000,
    max_closed: int = 500,
):
    try:
        return build_wallet_analytics_payload(
            wallet=wallet,
            refresh=refresh,
            max_trades=max_trades,
            max_activity=max_activity,
            max_positions=max_positions,
            max_closed=max_closed,
        )
    except WalletAnalyticsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/wallet-edge")
async def wallet_edge(
    wallet: str = DEFAULT_WALLET,
    signal_source: str = "xgb",
    max_trades: int = Query(3200, ge=1, le=5000),
):
    try:
        return build_wallet_edge_payload(
            wallet=wallet,
            signal_source=signal_source,
            max_trades=max_trades,
        )
    except WalletAnalyticsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/wallet-edge/groups")
async def wallet_edge_groups(
    wallet: str = DEFAULT_WALLET,
    signal_source: str = "xgb",
    max_trades: int = Query(3200, ge=1, le=5000),
):
    payload = await wallet_edge(wallet=wallet, signal_source=signal_source, max_trades=max_trades)
    return {
        "wallet": payload["wallet"],
        "generated_at": payload["generated_at"],
        "scope": payload["scope"],
        "summary": payload["summary"],
        "groups": payload["groups"],
        "disagreement_cases": payload["disagreement_cases"],
        "notes": payload["notes"],
    }


def _execution_quality(conn, mode: str) -> dict:
    """Compute execution quality metrics for the summary endpoint (#75-77)."""
    try:
        # Fill type breakdown: at_signal (limit) vs at_ask (within tolerance) vs capped
        fill_types = conn.execute(
            """SELECT
                SUM(CASE WHEN ABS(p.entry_price - o.price) < 0.002 THEN 1 ELSE 0 END) as at_signal,
                SUM(CASE WHEN ABS(p.entry_price - o.simulated_fill_price) < 0.002
                         AND ABS(p.entry_price - o.price) >= 0.002 THEN 1 ELSE 0 END) as at_ask,
                SUM(CASE WHEN ABS(p.entry_price - o.price) >= 0.002
                         AND ABS(p.entry_price - o.simulated_fill_price) >= 0.002 THEN 1 ELSE 0 END) as capped,
                COUNT(*) as total
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.mode = ? AND o.simulated_fill_price IS NOT NULL
            AND p.market_date >= ?""",
            [mode, _epoch(mode)],
        ).fetchone()

        total = fill_types["total"] or 1

        # Entry slippage cost (informational): sum of (raw_ask - signal_price) * shares
        epoch = _epoch(mode)
        entry_slip = (
            conn.execute(
                """SELECT ROUND(COALESCE(SUM(
                (COALESCE(o.simulated_fill_price, o.price) - o.price) * p.shares
            ), 0), 2)
            FROM v2_positions p JOIN v2_orders o ON o.id = p.order_id
            WHERE p.mode = ? AND o.simulated_fill_price IS NOT NULL
            AND p.market_date >= ?""",
                [mode, epoch],
            ).fetchone()[0]
            or 0
        )

        # Best case P&L: what if all entries filled at signal price (no slippage)?
        # actual_pnl + (entry_price - signal_price) * shares = saved slippage per position
        best_case_pnl = round(
            conn.execute(
                """SELECT COALESCE(SUM(
                    CASE WHEN p.status = 'closed' THEN
                        p.pnl + (p.entry_price - o.price) * p.shares
                    ELSE 0 END
                ), 0)
                FROM v2_positions p JOIN v2_orders o ON o.id = p.order_id
                WHERE p.mode = ? AND p.market_date >= ? AND p.status = 'closed'""",
                [mode, epoch],
            ).fetchone()[0],
            2,
        )

        # Pessimistic P&L: what if all entries filled at raw book ask (max slippage)?
        # actual_pnl - (raw_ask - entry_price) * shares = extra slippage per position
        pessimistic_pnl = round(
            conn.execute(
                """SELECT COALESCE(SUM(
                    CASE WHEN p.status = 'closed' THEN
                        p.pnl - (COALESCE(o.simulated_fill_price, o.price) - p.entry_price) * p.shares
                    ELSE 0 END
                ), 0)
                FROM v2_positions p JOIN v2_orders o ON o.id = p.order_id
                WHERE p.mode = ? AND p.market_date >= ? AND p.status = 'closed'""",
                [mode, epoch],
            ).fetchone()[0],
            2,
        )

        return {
            "fill_at_signal": fill_types["at_signal"] or 0,
            "fill_at_ask": fill_types["at_ask"] or 0,
            "fill_capped": fill_types["capped"] or 0,
            "fill_total": total,
            "fill_limit_pct": round((fill_types["at_signal"] or 0) / total * 100, 1),
            "entry_slippage_cost": round(entry_slip, 2),
            "best_case_pnl": best_case_pnl,
            "pessimistic_pnl": pessimistic_pnl,
            "pnl_haircut_pct": round((best_case_pnl - pessimistic_pnl) / best_case_pnl * 100, 1)
            if best_case_pnl
            else 0,
        }
    except Exception:
        log.warning("Execution quality metrics failed", exc_info=True)
        return {}


@app.get("/api/summary")
async def summary(mode: str = "dry"):
    """KPIs: P&L, win rate, profit factor, Sharpe, max drawdown, Brier."""
    conn = _get_db()
    try:
        # Closed positions (scoped to mode)
        closed = conn.execute(
            """SELECT COUNT(*) as n,
                      SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                      SUM(CASE WHEN pnl <= 0 THEN 1 ELSE 0 END) as losses,
                      COALESCE(SUM(pnl), 0) as total_pnl,
                      COALESCE(SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END), 0) as gross_profit,
                      COALESCE(SUM(CASE WHEN pnl < 0 THEN ABS(pnl) ELSE 0 END), 0) as gross_loss,
                      COALESCE(SUM(cost_basis), 0) as total_cost,
                      MAX(pnl) as max_win,
                      MIN(pnl) as max_loss
            FROM v2_positions WHERE status = 'closed' AND mode = ?
            AND market_date >= ?""",
            [mode, _epoch(mode)],
        ).fetchone()

        n = closed["n"] or 0
        wins = closed["wins"] or 0
        total_pnl = closed["total_pnl"] or 0
        gp = closed["gross_profit"] or 0
        gl = closed["gross_loss"] or 0
        total_cost = closed["total_cost"] or 0

        win_rate = (wins / n * 100) if n > 0 else 0
        pf = (gp / gl) if gl > 0 else 0
        roi = (total_pnl / total_cost * 100) if total_cost > 0 else 0
        expectancy = (total_pnl / n) if n > 0 else 0

        # Daily P&L for Sharpe + max drawdown
        daily = conn.execute(
            """SELECT DATE(exit_ts) as d, SUM(pnl) as daily_pnl
            FROM v2_positions WHERE status = 'closed' AND mode = ? AND exit_ts IS NOT NULL
            AND market_date >= ?
            GROUP BY DATE(exit_ts) ORDER BY d""",
            [mode, _epoch(mode)],
        ).fetchall()

        daily_returns = [r["daily_pnl"] for r in daily]
        sharpe = 0
        if len(daily_returns) > 1:
            mu = sum(daily_returns) / len(daily_returns)
            var = sum((r - mu) ** 2 for r in daily_returns) / (len(daily_returns) - 1)
            sd = var**0.5
            sharpe = round((mu / sd) * (252**0.5), 2) if sd > 0 else 0

        # Max drawdown
        cumul = 0
        peak = 0
        mdd = 0
        for r in daily_returns:
            cumul += r
            if cumul > peak:
                peak = cumul
            dd = peak - cumul
            if dd > mdd:
                mdd = dd

        # Open positions count (scoped to mode)
        open_count = conn.execute(
            "SELECT COUNT(*) FROM v2_positions WHERE status = 'open' AND mode = ? AND market_date >= ?",
            [mode, _epoch(mode)],
        ).fetchone()[0]

        # Mark-to-market for open positions (unrealized P&L from Redis prices)
        # Compute 3 variants: realistic (actual entry), best-case (signal price), worst-case (raw ask)
        unrealized_pnl = 0.0
        unrealized_best = 0.0
        unrealized_worst = 0.0
        try:
            r = _get_redis()
            from models.signals import _short_label

            open_rows = conn.execute(
                """SELECT p.city, p.market_date, p.bucket, p.side, p.entry_price,
                          p.shares, p.pnl, p.cost_basis, p.clob_token_id,
                          o.price as signal_price, o.simulated_fill_price as raw_ask
                FROM v2_positions p
                LEFT JOIN v2_orders o ON o.id = p.order_id
                WHERE p.status = 'open' AND p.mode = ?
                AND p.market_date >= ?""",
                [mode, _epoch(mode)],
            ).fetchall()
            for orow in open_rows:
                cp = None

                # Primary: use WebSocket/poller BBO (best_bid = what we can sell at)
                tok_id = orow["clob_token_id"]
                if tok_id:
                    bbo = r.hgetall(f"pm:prices:{tok_id}")
                    if bbo:
                        bid = float(bbo.get("best_bid", bbo.get(b"best_bid", 0)) or 0)
                        cp = bid  # Mark at bid (realizable value, 0 if no buyers)

                # Fallback: market snapshot YES probability (only if no BBO at all)
                if cp is None:
                    market_key = v2cfg.KEY_MARKET.format(
                        city=orow["city"], date=orow["market_date"]
                    )
                    market_data = r.hgetall(market_key)
                    for label, price_str in market_data.items():
                        short = _short_label(label)
                        bucket = orow["bucket"]
                        if short == bucket or short == f"≤{bucket}" or short == f"≥{bucket}":
                            yp = float(price_str)
                            cp = yp if orow["side"] == "YES" else (1.0 - yp)
                            break

                if cp is not None:
                    unrealized_pnl += (cp - orow["entry_price"]) * orow["shares"]
                    sig = orow["signal_price"] or orow["entry_price"]
                    best_shares = (orow["cost_basis"] or 0) / sig if sig > 0 else orow["shares"]
                    unrealized_best += (cp - sig) * best_shares
                    raw = orow["raw_ask"] or orow["entry_price"]
                    worst_shares = (orow["cost_basis"] or 0) / raw if raw > 0 else orow["shares"]
                    unrealized_worst += (cp - raw) * worst_shares
                # Shadow TP pnl (TP sells disabled, tracked for analysis only)
                partial = orow["pnl"] or 0
                unrealized_pnl += partial
                unrealized_best += partial
                unrealized_worst += partial
            r.close()
        except Exception:
            log.warning("Failed to compute unrealized P&L from Redis", exc_info=True)

        # Bankroll (scoped to mode)
        from v2.bankroll import effective_bankroll

        bankroll = effective_bankroll(mode=mode)

        # Orders today
        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        orders_today = conn.execute(
            "SELECT COUNT(*) FROM v2_orders WHERE DATE(ts) = ? AND status = 'filled' AND mode = ?",
            [today, mode],
        ).fetchone()[0]
        rejected_today = conn.execute(
            "SELECT COUNT(*) FROM v2_orders WHERE DATE(ts) = ? AND status = 'rejected' AND mode = ?",
            [today, mode],
        ).fetchone()[0]

        return {
            "total_pnl": round(total_pnl, 2),
            "win_rate": round(win_rate, 1),
            "wins": wins,
            "losses": (closed["losses"] or 0),
            "trades": n,
            "profit_factor": round(pf, 2),
            "sharpe": sharpe,
            "max_drawdown": round(mdd, 2),
            "roi": round(roi, 1),
            "expectancy": round(expectancy, 2),
            "max_win": round(closed["max_win"] or 0, 2),
            "max_loss": round(closed["max_loss"] or 0, 2),
            "gross_profit": round(gp, 2),
            "gross_loss": round(gl, 2),
            "open_positions": open_count,
            "unrealized_pnl": round(unrealized_pnl, 2),
            "unrealized_best": round(unrealized_best, 2),
            "unrealized_worst": round(unrealized_worst, 2),
            "total_pnl_incl_unrealized": round(total_pnl + unrealized_pnl, 2),
            "bankroll": round(bankroll, 2),
            "base_bankroll": config.LIVE_BANKROLL_START if mode == "live" else config.BANKROLL,
            "wallet_usdc": round(_get_wallet_usdc() or 0, 2) if mode == "live" else None,
            "portfolio_value": round(bankroll + unrealized_pnl, 2),
            "deployed": round(
                conn.execute(
                    """SELECT COALESCE(SUM(p.cost_basis), 0)
                    FROM v2_positions p
                    WHERE p.status = 'open' AND p.mode = ?""",
                    [mode],
                ).fetchone()[0],
                2,
            ),
            "committed": round(
                conn.execute(
                    """SELECT COALESCE(SUM(o.size_usd), 0)
                    FROM v2_orders o
                    WHERE o.status IN ('new', 'sent', 'acked', 'partial') AND o.mode = ?""",
                    [mode],
                ).fetchone()[0],
                2,
            ),
            "orders_today": orders_today,
            "rejected_today": rejected_today,
            "compounding": v2cfg.V2_COMPOUNDING,
            "avg_latency_ms": round(
                conn.execute(
                    "SELECT AVG(latency_ms) FROM v2_orders WHERE latency_ms IS NOT NULL AND DATE(ts) = ? AND mode = ?",
                    [today, mode],
                ).fetchone()[0]
                or 0,
                1,
            ),
            "p95_latency_ms": round(
                conn.execute(
                    """SELECT latency_ms FROM v2_orders
                    WHERE latency_ms IS NOT NULL AND DATE(ts) = ? AND mode = ?
                    ORDER BY latency_ms DESC LIMIT 1 OFFSET (
                        SELECT CAST(COUNT(*) * 0.05 AS INTEGER) FROM v2_orders
                        WHERE latency_ms IS NOT NULL AND DATE(ts) = ? AND mode = ?
                    )""",
                    [today, mode, today, mode],
                ).fetchone()[0]
                if conn.execute(
                    "SELECT COUNT(*) FROM v2_orders WHERE latency_ms IS NOT NULL AND DATE(ts) = ? AND mode = ?",
                    [today, mode],
                ).fetchone()[0]
                > 0
                else 0,
                1,
            ),
            "avg_slippage": round(
                conn.execute(
                    """SELECT AVG(o.simulated_fill_price - o.price)
                    FROM v2_orders o
                    WHERE o.simulated_fill_price IS NOT NULL AND o.status = 'filled' AND o.mode = ?
                    AND o.market_date >= ?""",
                    [mode, _epoch(mode)],
                ).fetchone()[0]
                or 0,
                4,
            ),
            "slippage_orders": conn.execute(
                """SELECT COUNT(*) FROM v2_orders o
                WHERE o.simulated_fill_price IS NOT NULL AND o.status = 'filled' AND o.mode = ?
                AND o.market_date >= ?""",
                [mode, _epoch(mode)],
            ).fetchone()[0],
            # ── Execution quality (#75-77) ──────────────────────────
            **_execution_quality(conn, mode),
        }
    finally:
        conn.close()


@app.get("/api/positions")
async def positions(mode: str = "dry"):
    """Open positions with live mark-to-market from Redis."""
    conn = _get_db()
    r = _get_redis()
    try:
        order_columns = _v2_order_columns(conn)
        event_columns = _table_columns(conn, "v2_tp_events")
        lead_select = _lead_select_expr(order_columns, "o")
        execution_algo_select = _execution_algo_select_expr(order_columns, "o")
        d0_xgb_strategy_select = _d0_xgb_strategy_select_expr(order_columns, "o")
        tp_counts_sql = _tp_order_rollup_sql(order_columns)
        tp_events_sql = _tp_event_rollup_sql(event_columns)
        rows = conn.execute(
            f"""SELECT p.id, p.order_id, p.city, p.market_date, p.bucket, p.side,
                      p.entry_price, p.shares, p.cost_basis, p.exit_strategy,
                      p.tp_activation, p.tp_pullback, p.tp_take_pct,
                      p.tp_activated, p.trail_peak, p.pnl,
                      {lead_select}, o.signal_source, {execution_algo_select},
                      {d0_xgb_strategy_select},
                      COALESCE(tp.tp_sell_order_count, 0) AS tp_sell_order_count,
                      COALESCE(tp.tp_filled_sell_count, 0) AS tp_filled_sell_count,
                      COALESCE(tp.tp_live_sell_attempt_count, 0) AS tp_live_sell_attempt_count,
                      COALESCE(tp.tp_live_clob_sell_count, 0) AS tp_live_clob_sell_count,
                      COALESCE(tp.tp_live_posted_sell_count, 0) AS tp_live_posted_sell_count,
                      COALESCE(tp.tp_live_filled_sell_count, 0) AS tp_live_filled_sell_count,
                      COALESCE(tp.tp_live_cancelled_sell_count, 0) AS tp_live_cancelled_sell_count,
                      COALESCE(tp.tp_live_rejected_sell_count, 0) AS tp_live_rejected_sell_count,
                      COALESCE(tpe.tp_live_trigger_count, 0) AS tp_live_trigger_count
            FROM v2_positions p
            LEFT JOIN v2_orders o ON o.id = p.order_id
            {tp_counts_sql}
            {tp_events_sql}
            WHERE p.status = 'open' AND p.mode = ?
            AND p.market_date >= ?
            ORDER BY p.market_date, p.city""",
            [mode, _epoch(mode)],
        ).fetchall()

        open_positions = []
        total_unrealized = 0
        for pos in rows:
            # Get current price from Redis
            market_key = v2cfg.KEY_MARKET.format(city=pos["city"], date=pos["market_date"])
            market_data = r.hgetall(market_key)

            # Find matching bucket price
            current_price = None
            for label, price_str in market_data.items():
                from models.signals import _short_label

                if _short_label(label) == pos["bucket"]:
                    yes_price = float(price_str)
                    current_price = yes_price if pos["side"] == "YES" else (1.0 - yes_price)
                    break

            entry = pos["entry_price"]
            shares = pos["shares"]
            unrealized = 0
            pct_change = 0
            if current_price is not None:
                unrealized = round((current_price - entry) * shares, 2)
                pct_change = round(((current_price - entry) / entry * 100) if entry > 0 else 0, 1)
                total_unrealized += unrealized

            current_value = (
                round(current_price * shares, 2) if current_price else round(pos["cost_basis"], 2)
            )
            lead = _lead_label(pos["lead_hours"])
            entry_strategy = _entry_strategy(pos["signal_source"], pos["execution_algo"])
            d0_xgb_strategy_label = pos["d0_xgb_strategy_label"]
            d0_xgb_strategy_display = _d0_xgb_strategy_display(d0_xgb_strategy_label)
            tp_sell_order_count = int(pos["tp_sell_order_count"] or 0)
            tp_filled_sell_count = int(pos["tp_filled_sell_count"] or 0)
            tp_live_sell_attempt_count = int(pos["tp_live_sell_attempt_count"] or 0)
            tp_live_clob_sell_count = int(pos["tp_live_clob_sell_count"] or 0)
            tp_live_posted_sell_count = int(pos["tp_live_posted_sell_count"] or 0)
            tp_live_filled_sell_count = int(pos["tp_live_filled_sell_count"] or 0)
            tp_live_cancelled_sell_count = int(pos["tp_live_cancelled_sell_count"] or 0)
            tp_live_rejected_sell_count = int(pos["tp_live_rejected_sell_count"] or 0)
            tp_live_trigger_count = int(pos["tp_live_trigger_count"] or 0)
            tp_status = _tp_dashboard_status(
                mode=mode,
                tp_activation=pos["tp_activation"],
                tp_activated=pos["tp_activated"],
                tp_sell_order_count=tp_sell_order_count,
                tp_live_clob_sell_count=tp_live_clob_sell_count,
                tp_live_trigger_count=tp_live_trigger_count,
                tp_live_posted_sell_count=tp_live_posted_sell_count,
                tp_live_filled_sell_count=tp_live_filled_sell_count,
                tp_live_cancelled_sell_count=tp_live_cancelled_sell_count,
                tp_live_rejected_sell_count=tp_live_rejected_sell_count,
            )
            open_positions.append(
                {
                    "id": pos["id"],
                    "city": pos["city"],
                    "market_date": pos["market_date"],
                    "bucket": pos["bucket"],
                    "side": pos["side"],
                    "entry_price": round(entry, 3),
                    "current_price": round(current_price, 3) if current_price else None,
                    "shares": round(shares, 0),
                    "cost_basis": round(pos["cost_basis"], 2),
                    "current_value": current_value,
                    "unrealized_pnl": unrealized,
                    "pct_change": pct_change,
                    "exit_strategy": pos["exit_strategy"],
                    "tp_activation": float(pos["tp_activation"])
                    if pos["tp_activation"] is not None
                    else None,
                    "tp_pullback": float(pos["tp_pullback"])
                    if pos["tp_pullback"] is not None
                    else None,
                    "tp_take_pct": float(pos["tp_take_pct"])
                    if pos["tp_take_pct"] is not None
                    else None,
                    "tp_activation_price": round(entry * float(pos["tp_activation"]), 3)
                    if pos["tp_activation"] is not None
                    else None,
                    "tp_activated": bool(pos["tp_activated"]),
                    "trail_peak": round(pos["trail_peak"], 3) if pos["trail_peak"] else None,
                    "tp_trigger": round(pos["trail_peak"] * (1 - float(pos["tp_pullback"])), 3)
                    if pos["tp_activated"] and pos["trail_peak"] and pos["tp_pullback"]
                    else None,
                    "tp_status": tp_status,
                    "tp_sell_order_count": tp_sell_order_count,
                    "tp_filled_sell_count": tp_filled_sell_count,
                    "tp_live_sell_attempt_count": tp_live_sell_attempt_count,
                    "tp_live_clob_sell_count": tp_live_clob_sell_count,
                    "tp_live_posted_sell_count": tp_live_posted_sell_count,
                    "tp_live_filled_sell_count": tp_live_filled_sell_count,
                    "tp_live_cancelled_sell_count": tp_live_cancelled_sell_count,
                    "tp_live_rejected_sell_count": tp_live_rejected_sell_count,
                    "tp_live_trigger_count": tp_live_trigger_count,
                    "partial_pnl": round(pos["pnl"] or 0, 2),
                    "lead": lead,
                    "entry_strategy": entry_strategy,
                    "signal_source": pos["signal_source"] or "ols",
                    "d0_xgb_strategy_label": d0_xgb_strategy_label,
                    "d0_xgb_strategy_display": d0_xgb_strategy_display,
                }
            )

        for row in _load_d0_shadow_overlay_candidates(conn, mode=mode):
            position = _d0_shadow_position_row(row)
            if position is not None:
                open_positions.append(position)

        total_partial_tp = sum(p["partial_pnl"] for p in open_positions)
        return {
            "positions": open_positions,
            "total_unrealized": round(total_unrealized, 2),
            "total_partial_tp": round(total_partial_tp, 2),
            "total_unrealized_incl_tp": round(total_unrealized + total_partial_tp, 2),
            "count": len(open_positions),
        }
    finally:
        conn.close()
        r.close()


@app.get("/api/equity")
async def equity(mode: str = "dry"):
    """Equity curve from closed positions."""
    conn = _get_db()
    try:
        from v2.bankroll import effective_bankroll

        bankroll_start = config.LIVE_BANKROLL_START if mode == "live" else config.BANKROLL

        daily = conn.execute(
            """SELECT DATE(exit_ts) as d,
                      SUM(pnl) as daily_pnl,
                      COUNT(*) as trades
            FROM v2_positions WHERE status = 'closed' AND mode = ? AND exit_ts IS NOT NULL
            AND market_date >= ?
            GROUP BY DATE(exit_ts) ORDER BY d""",
            [mode, _epoch(mode)],
        ).fetchall()

        curve = [{"date": "start", "equity": bankroll_start, "pnl": 0, "trades": 0}]
        cumul = bankroll_start
        for row in daily:
            cumul += row["daily_pnl"]
            curve.append(
                {
                    "date": row["d"],
                    "equity": round(cumul, 2),
                    "pnl": round(row["daily_pnl"], 2),
                    "trades": row["trades"],
                }
            )

        return {"curve": curve, "current_equity": round(effective_bankroll(mode=mode), 2)}
    finally:
        conn.close()


@app.get("/api/orders")
async def orders(mode: str = "dry"):
    """Recent orders with algo selection."""
    conn = _get_db()
    try:
        order_columns = _v2_order_columns(conn)
        lead_select = _lead_select_expr(order_columns, "o")
        lead_expr = _lead_bucket_sql(order_columns, "o")
        reject_reason_expr = _reject_reason_expr(order_columns, "o")
        execution_algo_select = _execution_algo_select_expr(order_columns, "o")
        d0_xgb_strategy_select = _d0_xgb_strategy_select_expr(order_columns, "o")
        action_select = (
            "COALESCE(o.order_action, 'BUY') AS order_action"
            if "order_action" in order_columns
            else "'BUY' AS order_action"
        )
        exit_reason_select = (
            "o.exit_reason AS exit_reason"
            if "exit_reason" in order_columns
            else "NULL AS exit_reason"
        )
        source_position_select = (
            "o.source_position_id AS source_position_id"
            if "source_position_id" in order_columns
            else "NULL AS source_position_id"
        )
        rows = conn.execute(
            f"""SELECT o.ts, o.city, o.market_date, o.bucket, o.side, o.price, o.size_usd,
                      o.shares, o.edge, o.signal_source, o.status, o.mode, {lead_select},
                      o.simulated_fill_price, {reject_reason_expr} AS reject_reason,
                      {execution_algo_select}, {action_select}, {exit_reason_select},
                      {source_position_select}, {d0_xgb_strategy_select}
            FROM v2_orders o
            WHERE o.status IN (
                'filled', 'rejected', 'cancelled', 'canceled',
                'new', 'acked', 'sent', 'open', 'working', 'partial'
            )
            AND o.mode = ?
            AND o.market_date >= ?
            ORDER BY o.ts DESC LIMIT 100""",
            [mode, _epoch(mode)],
        ).fetchall()

        orders = []
        for row in rows:
            item = dict(row)
            item["lead_label"] = _lead_label(item.get("lead_hours"))
            item["is_exit_order"] = str(item.get("order_action") or "BUY").upper() == "SELL"
            item["entry_strategy"] = _entry_strategy(
                item.get("signal_source"),
                item.get("execution_algo"),
            )
            item["d0_xgb_strategy_display"] = _d0_xgb_strategy_display(
                item.get("d0_xgb_strategy_label")
            )
            orders.append(item)
        d0_shadow_order_rows = [
            _d0_shadow_order_row(row) for row in _load_d0_shadow_overlay_candidates(conn, mode=mode)
        ]
        d0_shadow_order_counts = {
            "filled": sum(1 for row in d0_shadow_order_rows if row["status"] == "filled"),
            "rejected": sum(1 for row in d0_shadow_order_rows if row["status"] == "rejected"),
            "total": len(d0_shadow_order_rows),
        }
        if d0_shadow_order_rows:
            visible_d0_shadow_rows = sorted(
                d0_shadow_order_rows,
                key=lambda row: row.get("ts") or "",
                reverse=True,
            )[:25]
            visible_oms_rows = orders[: 100 - len(visible_d0_shadow_rows)]
            orders = visible_oms_rows + visible_d0_shadow_rows
        orders.sort(key=lambda row: row.get("ts") or "", reverse=True)
        orders = orders[:100]

        # Algo distribution
        algo_dist = conn.execute(
            """SELECT
                CASE
                    WHEN ABS(edge) > 0.08 THEN 'aggressive'
                    WHEN ABS(edge) > 0.05 THEN 'limit_esc'
                    WHEN size_usd > 200 THEN 'iceberg'
                    ELSE 'passive'
                END as algo,
                COUNT(*) as n
            FROM v2_orders WHERE status = 'filled' AND mode = ? AND market_date >= ?
            GROUP BY algo""",
            [mode, _epoch(mode)],
        ).fetchall()

        # Lead day distribution
        lead_dist = conn.execute(
            f"""SELECT
                {lead_expr} as lead,
                COUNT(*) as n,
                ROUND(SUM(size_usd), 0) as wagered
            FROM v2_orders o WHERE o.status = 'filled' AND o.mode = ? AND o.market_date >= ?
            GROUP BY lead""",
            [mode, _epoch(mode)],
        ).fetchall()

        # Tier distribution (from actual city allocation in config)
        tier_rows = conn.execute(
            "SELECT o.city, o.signal_source, COUNT(*) as n, ROUND(SUM(o.size_usd), 0) as wagered FROM v2_orders o WHERE o.status = 'filled' AND o.mode = ? AND o.market_date >= ? GROUP BY o.city, o.signal_source",
            [mode, _epoch(mode)],
        ).fetchall()
        tier_map = {}
        for r in tier_rows:
            alloc = config.CITY_ALLOCATIONS.get(r["city"], 0.02)
            if alloc >= 0.08:
                tier = "T1"
            elif alloc >= 0.05:
                tier = "T2"
            elif alloc >= 0.03:
                tier = "T3"
            else:
                tier = "T4"
            key = (tier, r["signal_source"])
            if key not in tier_map:
                tier_map[key] = {
                    "tier": tier,
                    "signal_source": r["signal_source"],
                    "n": 0,
                    "wagered": 0,
                }
            tier_map[key]["n"] += r["n"]
            tier_map[key]["wagered"] += r["wagered"] or 0
        tier_dist = sorted(tier_map.values(), key=lambda x: x["tier"])

        return {
            "orders": orders,
            "algo_distribution": [dict(r) for r in algo_dist],
            "lead_distribution": [dict(r) for r in lead_dist],
            "tier_distribution": [dict(r) for r in tier_dist],
            "d0_shadow_order_counts": d0_shadow_order_counts,
        }
    finally:
        conn.close()


_US_CITIES = frozenset(
    c for c, cfg in config.CITIES.items() if cfg.get("temperature_unit") != "celsius"
)


def _region_budget_data(conn, mode: str, bankroll: float) -> dict:
    """Compute per-region budget and deployed capital."""
    max_exp = 0.80
    order_columns = _v2_order_columns(conn)
    buy_filter = _buy_order_filter(order_columns, "o")
    us_alloc = sum(config.CITY_ALLOCATIONS.get(c, 0) for c in _US_CITIES)
    intl_alloc = sum(
        config.CITY_ALLOCATIONS.get(c, 0) for c in config.CITIES if c not in _US_CITIES
    )
    us_total = bankroll * max_exp * us_alloc
    intl_total = bankroll * max_exp * intl_alloc

    # Deployed by region
    city_placeholders = ",".join("?" for _ in _US_CITIES)
    us_deployed = conn.execute(
        f"""SELECT COALESCE(SUM(p.cost_basis), 0) FROM v2_orders o
        JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
        WHERE o.status = 'filled' AND o.mode = ? AND o.city IN ({city_placeholders})
        AND {buy_filter}
        AND p.status = 'open'""",
        [mode, *_US_CITIES],
    ).fetchone()[0]

    intl_deployed = conn.execute(
        f"""SELECT COALESCE(SUM(p.cost_basis), 0) FROM v2_orders o
        JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
        WHERE o.status = 'filled' AND o.mode = ? AND o.city NOT IN ({city_placeholders})
        AND {buy_filter}
        AND p.status = 'open'""",
        [mode, *_US_CITIES],
    ).fetchone()[0]

    def _dep_region_lead(is_us: bool, lead_where: str) -> tuple[int, float]:
        op = "IN" if is_us else "NOT IN"
        row = conn.execute(
            f"""SELECT COUNT(*), COALESCE(SUM(p.cost_basis), 0) FROM v2_orders o
            JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
            WHERE o.status = 'filled' AND o.mode = ?
            AND {buy_filter}
            AND {lead_where}
            AND o.city {op} ({city_placeholders})
            AND p.status = 'open'""",
            [mode, *_US_CITIES],
        ).fetchone()
        return row[0], round(row[1], 2)

    us_d0_pos, us_d0_dep = _dep_region_lead(True, _lead_filter(order_columns, "o.lead_hours < 12"))
    us_d1_pos, us_d1_dep = _dep_region_lead(
        True, _lead_filter(order_columns, "o.lead_hours >= 12 AND o.lead_hours <= 24")
    )
    us_d2_pos, us_d2_dep = _dep_region_lead(
        True, _lead_filter(order_columns, "o.lead_hours > 24 AND o.lead_hours <= 48")
    )
    intl_d0_pos, intl_d0_dep = _dep_region_lead(
        False, _lead_filter(order_columns, "o.lead_hours < 12")
    )
    intl_d1_pos, intl_d1_dep = _dep_region_lead(
        False, _lead_filter(order_columns, "o.lead_hours >= 12 AND o.lead_hours <= 24")
    )
    intl_d2_pos, intl_d2_dep = _dep_region_lead(
        False, _lead_filter(order_columns, "o.lead_hours > 24 AND o.lead_hours <= 48")
    )

    return {
        "total_budget": round((us_total + intl_total), 2),
        "us_budget": round(us_total, 2),
        "us_d0_budget": round(us_total * 0.10, 2),
        "us_d1_budget": round(us_total * 0.90, 2),
        "us_deployed": round(us_deployed, 2),
        "us_d0_deployed": us_d0_dep,
        "us_d1_deployed": us_d1_dep,
        "us_d2_budget": 0.0,
        "us_d2_deployed": us_d2_dep,
        "us_d0_pos": us_d0_pos,
        "us_d1_pos": us_d1_pos,
        "us_d2_pos": us_d2_pos,
        "us_d0_pct": 10,
        "us_d1_pct": 90,
        "us_d2_pct": 0,
        "intl_budget": round(intl_total, 2),
        "intl_d0_budget": round(intl_total * 0.20, 2),
        "intl_d1_budget": round(intl_total * 0.80, 2),
        "intl_deployed": round(intl_deployed, 2),
        "intl_d0_deployed": intl_d0_dep,
        "intl_d1_deployed": intl_d1_dep,
        "intl_d2_budget": 0.0,
        "intl_d2_deployed": intl_d2_dep,
        "intl_d0_pos": intl_d0_pos,
        "intl_d1_pos": intl_d1_pos,
        "intl_d2_pos": intl_d2_pos,
        "intl_d0_pct": 20,
        "intl_d1_pct": 80,
        "intl_d2_pct": 0,
    }


@app.get("/api/risk")
async def risk(mode: str = "dry"):
    """Risk gate status."""
    conn = _get_db()
    try:
        from v2.bankroll import effective_bankroll
        from v2.risk_gate import MAX_OPEN_POSITIONS

        bankroll = effective_bankroll(mode=mode)

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        daily_pnl = conn.execute(
            """SELECT COALESCE(SUM(pnl), 0) FROM v2_positions
            WHERE status = 'closed' AND mode = ? AND DATE(exit_ts) = ?""",
            [mode, today],
        ).fetchone()[0]

        open_count = conn.execute(
            "SELECT COUNT(*) FROM v2_positions WHERE status = 'open' AND mode = ? AND market_date >= ?",
            [mode, _epoch(mode)],
        ).fetchone()[0]

        rejected = conn.execute(
            """SELECT COUNT(*) FROM v2_orders
            WHERE status = 'rejected' AND mode = ? AND DATE(ts) = ?""",
            [mode, today],
        ).fetchone()[0]

        order_columns = _v2_order_columns(conn)
        buy_filter = _buy_order_filter(order_columns, "o")
        reject_reason_expr = _reject_reason_expr(order_columns, "o")
        reject_reasons_today = [
            {
                "reason": row["reason"] or "unknown",
                "count": int(row["count"]),
                "size_usd": round(float(row["size_usd"] or 0.0), 2),
            }
            for row in conn.execute(
                f"""SELECT {reject_reason_expr} AS reason, COUNT(*) AS count,
                          COALESCE(SUM(size_usd), 0) AS size_usd
                FROM v2_orders o
                WHERE o.status = 'rejected' AND o.mode = ? AND DATE(o.ts) = ?
                GROUP BY reason
                ORDER BY count DESC, reason ASC
                LIMIT 5""",
                [mode, today],
            ).fetchall()
        ]

        lead_expr = _lead_bucket_sql(order_columns, "o")
        rejects_by_lead_today = [
            {
                "lead": row["lead"] or "unknown",
                "reason": row["reason"] or "unknown",
                "count": int(row["count"]),
                "size_usd": round(float(row["size_usd"] or 0.0), 2),
            }
            for row in conn.execute(
                f"""SELECT {lead_expr} AS lead, {reject_reason_expr} AS reason,
                          COUNT(*) AS count, COALESCE(SUM(size_usd), 0) AS size_usd
                FROM v2_orders o
                WHERE o.status = 'rejected' AND o.mode = ? AND DATE(o.ts) = ?
                GROUP BY lead, reason
                ORDER BY lead ASC, count DESC, reason ASC
                LIMIT 8""",
                [mode, today],
            ).fetchall()
        ]

        loss_cap_state = _loss_cap_dashboard_values(daily_pnl, bankroll)

        return {
            "daily_pnl": round(daily_pnl, 2),
            "daily_loss_cap": loss_cap_state["daily_loss_cap"],
            "daily_loss_cap_enabled": loss_cap_state["daily_loss_cap_enabled"],
            "pnl_pct_of_cap": loss_cap_state["pnl_pct_of_cap"],
            "open_positions": open_count,
            "max_positions": MAX_OPEN_POSITIONS,
            "positions_pct": round(open_count / MAX_OPEN_POSITIONS * 100, 1),
            "rejections_today": rejected,
            "reject_reasons_today": reject_reasons_today,
            "rejects_by_lead_today": rejects_by_lead_today,
            "bankroll": round(bankroll, 2),
            "deployed": round(
                conn.execute(
                    f"""SELECT COALESCE(SUM(p.cost_basis), 0)
                    FROM v2_orders o
                    JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                    WHERE o.status = 'filled' AND o.mode = ?
                    AND {buy_filter}
                    AND p.status = 'open'""",
                    [mode],
                ).fetchone()[0],
                2,
            ),
            "deployed_d0": round(
                conn.execute(
                    f"""SELECT COALESCE(SUM(p.cost_basis), 0) FROM v2_orders o
                    JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                    WHERE o.status = 'filled' AND o.mode = ?
                    AND {_lead_filter(order_columns, "o.lead_hours < 12")}
                    AND {buy_filter}
                    AND p.status = 'open'""",
                    [mode],
                ).fetchone()[0],
                2,
            ),
            "deployed_d1": round(
                conn.execute(
                    f"""SELECT COALESCE(SUM(p.cost_basis), 0) FROM v2_orders o
                    JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                    WHERE o.status = 'filled' AND o.mode = ?
                    AND {_lead_filter(order_columns, "o.lead_hours >= 12 AND o.lead_hours <= 24")}
                    AND {buy_filter}
                    AND p.status = 'open'""",
                    [mode],
                ).fetchone()[0],
                2,
            ),
            "deployed_d2": round(
                conn.execute(
                    f"""SELECT COALESCE(SUM(p.cost_basis), 0) FROM v2_orders o
                    JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                    WHERE o.status = 'filled' AND o.mode = ?
                    AND {_lead_filter(order_columns, "o.lead_hours > 24 AND o.lead_hours <= 48")}
                    AND {buy_filter}
                    AND p.status = 'open'""",
                    [mode],
                ).fetchone()[0],
                2,
            ),
            # Per-region budget split (US 10/90, INTL 35/65)
            "budget_d0": round(bankroll * 0.80 * 0.25, 2),
            "budget_d1": round(bankroll * 0.80 * 0.75, 2),
            "budget_d2": 0.0,
            **_region_budget_data(conn, mode, bankroll),
            "positions_d0": conn.execute(
                f"""SELECT COUNT(*) FROM v2_orders o
                JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                WHERE o.status = 'filled' AND o.mode = ?
                AND {_lead_filter(order_columns, "o.lead_hours < 12")}
                AND {buy_filter}
                AND p.status = 'open'""",
                [mode],
            ).fetchone()[0],
            "positions_d1": conn.execute(
                f"""SELECT COUNT(*) FROM v2_orders o
                JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                WHERE o.status = 'filled' AND o.mode = ?
                AND {_lead_filter(order_columns, "o.lead_hours >= 12 AND o.lead_hours <= 24")}
                AND {buy_filter}
                AND p.status = 'open'""",
                [mode],
            ).fetchone()[0],
            "positions_d2": conn.execute(
                f"""SELECT COUNT(*) FROM v2_orders o
                JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
                WHERE o.status = 'filled' AND o.mode = ?
                AND {_lead_filter(order_columns, "o.lead_hours > 24 AND o.lead_hours <= 48")}
                AND {buy_filter}
                AND p.status = 'open'""",
                [mode],
            ).fetchone()[0],
            "max_positions_d0": 150,
            "max_positions_d1": 200,
            "max_positions_d2": 170,
            **_d0_shadow_dashboard_kpis(conn, mode=mode),
        }
    finally:
        conn.close()


@app.get("/api/trailing")
async def trailing(mode: str = "dry"):
    """Trailing TP activity."""
    conn = _get_db()
    try:
        activated = conn.execute(
            "SELECT COUNT(*) FROM v2_positions WHERE tp_activated = 1 AND mode = ? AND status IN ('open', 'closed') AND market_date >= ?",
            [mode, _epoch(mode)],
        ).fetchone()[0]

        exits = conn.execute(
            """SELECT COUNT(*) FROM v2_positions
            WHERE exit_strategy = 'hold' AND pnl IS NOT NULL AND pnl != 0
              AND tp_activation IS NULL AND mode = ? AND status IN ('open', 'closed')""",
            [mode],
        ).fetchone()[0]

        # Strategy breakdown
        strategies = conn.execute(
            """SELECT exit_strategy, COUNT(*) as n,
                      SUM(CASE WHEN tp_activated = 1 THEN 1 ELSE 0 END) as activated
            FROM v2_positions WHERE status = 'open' AND mode = ?
            GROUP BY exit_strategy""",
            [mode],
        ).fetchall()

        return {
            "activated": activated,
            "partial_exits": exits,
            "strategies": [dict(r) for r in strategies],
        }
    finally:
        conn.close()


@app.get("/api/cities")
async def cities(mode: str = "dry"):
    """P&L breakdown by city + model source."""
    conn = _get_db()
    try:
        # From orders (all filled, scoped to mode)
        rows = conn.execute(
            """SELECT o.city, o.signal_source,
                      COUNT(*) as orders,
                      ROUND(SUM(o.size_usd), 0) as wagered
            FROM v2_orders o
            WHERE o.status = 'filled' AND o.mode = ?
            AND o.market_date >= ?
            GROUP BY o.city, o.signal_source
            ORDER BY o.city""",
            [mode, _epoch(mode)],
        ).fetchall()

        # From positions (closed with P&L, scoped to mode)
        pnl_rows = conn.execute(
            """SELECT city, COUNT(*) as n,
                      SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                      COALESCE(SUM(pnl), 0) as pnl
            FROM v2_positions WHERE status = 'closed' AND mode = ?
            AND market_date >= ?
            GROUP BY city ORDER BY pnl DESC""",
            [mode, _epoch(mode)],
        ).fetchall()

        # Open positions by city + lead
        open_rows = conn.execute(
            """SELECT p.city,
                      COUNT(*) as n,
                      SUM(CASE WHEN o.lead_hours < 12 THEN 1 ELSE 0 END) as d0,
                      SUM(CASE WHEN o.lead_hours >= 12 THEN 1 ELSE 0 END) as d1
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'open' AND p.mode = ?
            AND p.market_date >= ?
            GROUP BY p.city""",
            [mode, _epoch(mode)],
        ).fetchall()

        # Closed positions by city + lead
        closed_lead = conn.execute(
            """SELECT p.city,
                      SUM(CASE WHEN o.lead_hours < 12 THEN 1 ELSE 0 END) as closed_d0,
                      SUM(CASE WHEN o.lead_hours >= 12 THEN 1 ELSE 0 END) as closed_d1
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'closed' AND p.mode = ?
            AND p.market_date >= ?
            GROUP BY p.city""",
            [mode, _epoch(mode)],
        ).fetchall()

        city_data = {}
        for r in rows:
            city = r["city"]
            if city not in city_data:
                city_data[city] = {
                    "city": city,
                    "orders": 0,
                    "wagered": 0,
                    "sources": {},
                    "pnl": 0,
                    "wins": 0,
                    "trades": 0,
                    "open": 0,
                    "open_d0": 0,
                    "open_d1": 0,
                    "closed_d0": 0,
                    "closed_d1": 0,
                }
            city_data[city]["orders"] += r["orders"]
            city_data[city]["wagered"] += r["wagered"] or 0
            city_data[city]["sources"][r["signal_source"]] = r["orders"]

        for r in pnl_rows:
            if r["city"] in city_data:
                city_data[r["city"]]["pnl"] = round(r["pnl"], 2)
                city_data[r["city"]]["wins"] = r["wins"]
                city_data[r["city"]]["trades"] = r["n"]

        for r in open_rows:
            if r["city"] in city_data:
                city_data[r["city"]]["open"] = r["n"]
                city_data[r["city"]]["open_d0"] = r["d0"]
                city_data[r["city"]]["open_d1"] = r["d1"]

        for r in closed_lead:
            if r["city"] in city_data:
                city_data[r["city"]]["closed_d0"] = r["closed_d0"]
                city_data[r["city"]]["closed_d1"] = r["closed_d1"]

        return {"cities": sorted(city_data.values(), key=lambda x: x["pnl"], reverse=True)}
    finally:
        conn.close()


@app.get("/api/trades")
async def trades(mode: str = "dry"):
    """All positions (open + closed) with avg entry, cost, P&L, lead."""
    conn = _get_db()
    r = _get_redis()
    try:
        order_columns = _v2_order_columns(conn)
        event_columns = _table_columns(conn, "v2_tp_events")
        execution_algo_select = _execution_algo_select_expr(order_columns, "o")
        d0_xgb_strategy_select = _d0_xgb_strategy_select_expr(order_columns, "o")
        tp_counts_sql = _tp_order_rollup_sql(order_columns)
        tp_events_sql = _tp_event_rollup_sql(event_columns)
        if {"order_action", "exit_reason", "source_position_id"}.issubset(order_columns):
            last_tp_exit_reason_select = "MAX(o.exit_reason) AS last_tp_exit_reason"
            last_tp_exit_reason_join = f"""
            LEFT JOIN (
                SELECT o.source_position_id AS position_id,
                       {last_tp_exit_reason_select}
                FROM v2_orders o
                WHERE UPPER(COALESCE(o.order_action, '')) = 'SELL'
                  AND o.source_position_id IS NOT NULL
                  {_tp_exit_reason_filter(order_columns, "o")}
                GROUP BY o.source_position_id
            ) tpr ON tpr.position_id = p.id
            """
        else:
            last_tp_exit_reason_join = """
            LEFT JOIN (
                SELECT NULL AS position_id,
                       NULL AS last_tp_exit_reason
                WHERE 0
            ) tpr ON tpr.position_id = p.id
            """
        rows = conn.execute(
            """SELECT p.id, p.city, p.market_date, p.bucket, p.side,
                      p.entry_price, p.shares, p.cost_basis, p.exit_strategy,
                      p.tp_activation, p.tp_activated, p.trail_peak,
                      p.status, p.exit_price, p.pnl, p.resolution_source,
                      o.lead_hours, o.signal_source, o.edge, o.ts as order_ts,
                      o.price as target_price, o.simulated_fill_price,
                      {execution_algo_select},
                      {d0_xgb_strategy_select},
                      COALESCE(tp.tp_sell_order_count, 0) AS tp_sell_order_count,
                      COALESCE(tp.tp_filled_sell_count, 0) AS tp_filled_sell_count,
                      COALESCE(tp.tp_live_sell_attempt_count, 0) AS tp_live_sell_attempt_count,
                      COALESCE(tp.tp_live_clob_sell_count, 0) AS tp_live_clob_sell_count,
                      COALESCE(tp.tp_live_posted_sell_count, 0) AS tp_live_posted_sell_count,
                      COALESCE(tp.tp_live_filled_sell_count, 0) AS tp_live_filled_sell_count,
                      COALESCE(tp.tp_live_cancelled_sell_count, 0) AS tp_live_cancelled_sell_count,
                      COALESCE(tp.tp_live_rejected_sell_count, 0) AS tp_live_rejected_sell_count,
                      COALESCE(tpe.tp_live_trigger_count, 0) AS tp_live_trigger_count,
                      tpr.last_tp_exit_reason AS last_tp_exit_reason
            FROM v2_positions p
            LEFT JOIN v2_orders o ON p.order_id = o.id
            {tp_counts_sql}
            {tp_events_sql}
            {last_tp_exit_reason_join}
            WHERE p.status IN ('open', 'closed') AND p.mode = ?
            AND p.market_date >= ?
            ORDER BY p.status ASC, p.market_date DESC, p.city""".format(
                execution_algo_select=execution_algo_select,
                d0_xgb_strategy_select=d0_xgb_strategy_select,
                tp_counts_sql=tp_counts_sql,
                tp_events_sql=tp_events_sql,
                last_tp_exit_reason_join=last_tp_exit_reason_join,
            ),
            [mode, _epoch(mode)],
        ).fetchall()

        all_trades = []
        total_cost = 0
        total_pnl_realized = 0
        total_pnl_partial_tp = 0
        total_pnl_unrealized = 0

        for pos in rows:
            entry = pos["entry_price"]
            shares = pos["shares"]
            cost = pos["cost_basis"]
            lead = _lead_label(pos["lead_hours"])
            # Only count pnl as "realized" for closed positions
            # Shadow TP pnl (TP sells disabled — hold-to-binary mode)
            partial_tp_pnl = (pos["pnl"] or 0) if pos["status"] == "open" else 0
            realized_pnl = (pos["pnl"] or 0) if pos["status"] == "closed" else 0

            # Mark-to-market for open positions
            unrealized = 0
            current_price = None
            if pos["status"] == "open":
                market_key = v2cfg.KEY_MARKET.format(city=pos["city"], date=pos["market_date"])
                market_data = r.hgetall(market_key)
                from models.signals import _short_label

                for label, price_str in market_data.items():
                    if _short_label(label) == pos["bucket"]:
                        yp = float(price_str)
                        current_price = yp if pos["side"] == "YES" else (1.0 - yp)
                        unrealized = round((current_price - entry) * shares, 2)
                        break

            total_cost += cost
            total_pnl_realized += realized_pnl
            total_pnl_partial_tp += partial_tp_pnl
            total_pnl_unrealized += unrealized

            # Spread/slippage tracking (#31b)
            target = pos["target_price"]
            sim_fill = pos["simulated_fill_price"]
            slippage = round(sim_fill - target, 4) if sim_fill and target else None
            slippage_pct = round(slippage / target * 100, 2) if slippage and target else None

            entry_strategy = _entry_strategy(pos["signal_source"], pos["execution_algo"])
            d0_xgb_strategy_label = pos["d0_xgb_strategy_label"]
            d0_xgb_strategy_display = _d0_xgb_strategy_display(d0_xgb_strategy_label)
            tp_trigger_price = None
            if pos["tp_activation"] and entry:
                tp_trigger_price = round(float(entry) * float(pos["tp_activation"]), 4)
            tp_peak_price = round(float(pos["trail_peak"]), 4) if pos["trail_peak"] else None
            tp_sell_order_count = int(pos["tp_sell_order_count"] or 0)
            tp_filled_sell_count = int(pos["tp_filled_sell_count"] or 0)
            tp_live_sell_attempt_count = int(pos["tp_live_sell_attempt_count"] or 0)
            tp_live_clob_sell_count = int(pos["tp_live_clob_sell_count"] or 0)
            tp_live_posted_sell_count = int(pos["tp_live_posted_sell_count"] or 0)
            tp_live_filled_sell_count = int(pos["tp_live_filled_sell_count"] or 0)
            tp_live_cancelled_sell_count = int(pos["tp_live_cancelled_sell_count"] or 0)
            tp_live_rejected_sell_count = int(pos["tp_live_rejected_sell_count"] or 0)
            tp_live_trigger_count = int(pos["tp_live_trigger_count"] or 0)
            tp_status = _tp_dashboard_status(
                mode=mode,
                tp_activation=pos["tp_activation"],
                tp_activated=pos["tp_activated"],
                tp_sell_order_count=tp_sell_order_count,
                tp_live_clob_sell_count=tp_live_clob_sell_count,
                tp_live_trigger_count=tp_live_trigger_count,
                tp_live_posted_sell_count=tp_live_posted_sell_count,
                tp_live_filled_sell_count=tp_live_filled_sell_count,
                tp_live_cancelled_sell_count=tp_live_cancelled_sell_count,
                tp_live_rejected_sell_count=tp_live_rejected_sell_count,
            )
            all_trades.append(
                {
                    "id": pos["id"],
                    "city": pos["city"],
                    "market_date": pos["market_date"],
                    "bucket": pos["bucket"],
                    "side": pos["side"],
                    "lead": lead,
                    "source": entry_strategy,
                    "entry_strategy": entry_strategy,
                    "signal_source": pos["signal_source"] or "ols",
                    "d0_xgb_strategy_label": d0_xgb_strategy_label,
                    "d0_xgb_strategy_display": d0_xgb_strategy_display,
                    "entry_price": round(entry, 3),
                    "target_price": round(target, 3) if target else None,
                    "simulated_fill": round(sim_fill, 4) if sim_fill else None,
                    "slippage": slippage,
                    "slippage_pct": slippage_pct,
                    "current_price": round(current_price, 3) if current_price else None,
                    "shares": round(shares, 0),
                    "cost_basis": round(cost, 2),
                    "edge": round(pos["edge"] or 0, 3),
                    "realized_pnl": round(realized_pnl, 2),
                    "partial_tp_pnl": round(partial_tp_pnl, 2),
                    "unrealized_pnl": unrealized,
                    "total_pnl": round(realized_pnl + partial_tp_pnl + unrealized, 2),
                    "exit_strategy": pos["exit_strategy"],
                    "tp_activated": bool(pos["tp_activated"]),
                    "tp_status": tp_status,
                    "tp_trigger_price": tp_trigger_price,
                    "tp_peak_price": tp_peak_price,
                    "tp_sell_order_count": tp_sell_order_count,
                    "tp_filled_sell_count": tp_filled_sell_count,
                    "tp_live_sell_attempt_count": tp_live_sell_attempt_count,
                    "tp_live_clob_sell_count": tp_live_clob_sell_count,
                    "tp_live_posted_sell_count": tp_live_posted_sell_count,
                    "tp_live_filled_sell_count": tp_live_filled_sell_count,
                    "tp_live_cancelled_sell_count": tp_live_cancelled_sell_count,
                    "tp_live_rejected_sell_count": tp_live_rejected_sell_count,
                    "tp_live_trigger_count": tp_live_trigger_count,
                    "last_tp_exit_reason": pos["last_tp_exit_reason"],
                    "status": pos["status"],
                    "exit_price": pos["exit_price"],
                    "resolution_source": pos["resolution_source"],
                    "order_time": pos["order_ts"],
                }
            )

        d0_shadow_rows = _load_d0_shadow_overlay_candidates(conn, mode=mode)
        d0_shadow_trades = [_d0_shadow_trade_row(row) for row in d0_shadow_rows]
        all_trades.extend(d0_shadow_trades)
        all_trades.sort(key=lambda item: str(item.get("order_time") or ""), reverse=True)

        shadow_fills = [row for row in d0_shadow_trades if row["paper_status"] == "paper_filled"]
        shadow_no_fills = [row for row in d0_shadow_trades if row["paper_status"] != "paper_filled"]
        total_cost += sum(row["cost_basis"] for row in shadow_fills)
        total_pnl_realized += sum(row["realized_pnl"] for row in shadow_fills)

        return {
            "trades": all_trades,
            "summary": {
                "total_positions": len(all_trades),
                "open": sum(1 for t in all_trades if t["status"] == "open"),
                "closed": sum(1 for t in all_trades if t["status"] == "closed"),
                "shadow_candidates": len(d0_shadow_trades),
                "shadow_paper_fills": len(shadow_fills),
                "shadow_no_fills": len(shadow_no_fills),
                "total_cost": round(total_cost, 2),
                "realized_pnl": round(total_pnl_realized, 2),
                "partial_tp_pnl": round(total_pnl_partial_tp, 2),
                "unrealized_pnl": round(total_pnl_unrealized, 2),
                "total_pnl": round(
                    total_pnl_realized + total_pnl_partial_tp + total_pnl_unrealized, 2
                ),
            },
        }
    finally:
        conn.close()
        r.close()


@app.get("/api/bucket_probs")
async def bucket_probs(city: str, date: str, lead: str = "all", mode: str = "dry"):
    """Bucket probability distribution: model vs market for a city+date.

    Args:
        lead: "d0" (lead_hours < 12), "d1" (lead_hours >= 12), or "all" (latest)
    """
    conn = _get_db()
    market_conn = _get_market_db()
    try:
        from models.signals import _short_label

        # Lead filter for signals
        lead_filter = ""
        if lead == "d0":
            lead_filter = "AND lead_hours < 12"
        elif lead == "d1":
            lead_filter = "AND lead_hours >= 12"

        # Latest model predictions from v2_signals (most recent per bucket, filtered by lead)
        signal_required_cols = [
            "bucket",
            "our_prob",
            "mkt_prob",
            "edge",
            "side",
            "signal_source",
            "lead_hours",
            "ts",
            "posterior_mean",
        ]
        signal_optional_cols = [
            "likelihood_mean",
            "panel_mean",
            "panel_gap",
            "xgb_confirmed",
            "xgb_disagree",
            "negative_weight_count",
        ]
        available_cols = {r[1] for r in conn.execute("PRAGMA table_info(v2_signals)").fetchall()}
        selected_cols = [c for c in signal_required_cols if c in available_cols] + [
            c for c in signal_optional_cols if c in available_cols
        ]
        signal_rows = []
        if selected_cols:
            signal_rows = conn.execute(
                f"""SELECT {", ".join(selected_cols)}
                FROM v2_signals
                WHERE city = ? AND market_date = ? AND variant IS NULL {lead_filter}
                  AND ts = (SELECT MAX(ts) FROM v2_signals
                            WHERE city = ? AND market_date = ? AND variant IS NULL {lead_filter})
                ORDER BY our_prob DESC""",
                [city, date, city, date],
            ).fetchall()

        model_probs = {}
        for s in signal_rows:
            row = dict(s)
            b = s["bucket"]
            if b not in model_probs:
                model_probs[b] = {
                    "our_prob": round(s["our_prob"], 4),
                    "edge": round(s["edge"], 4),
                    "side": s["side"],
                    "source": s["signal_source"],
                    "posterior_mean": row.get("posterior_mean"),
                    "likelihood_mean": row.get("likelihood_mean"),
                    "panel_mean": row.get("panel_mean"),
                    "panel_gap": row.get("panel_gap"),
                    "xgb_confirmed": row.get("xgb_confirmed"),
                    "xgb_disagree": row.get("xgb_disagree"),
                    "negative_weight_count": row.get("negative_weight_count"),
                }

        # Latest market prices from snapshots
        snap_rows = market_conn.execute(
            """SELECT bucket_label, yes_price
                FROM main.market_snapshots
                WHERE city = ? AND market_date = ?
                    AND fetch_ts = (SELECT MAX(fetch_ts) FROM main.market_snapshots
                                            WHERE city = ? AND market_date = ?)
            ORDER BY yes_price DESC""",
            [city, date, city, date],
        ).fetchall()

        diagnostics = {
            "panel_mean": None,
            "likelihood_mean": None,
            "posterior_mean": None,
            "panel_gap": None,
            "negative_weight_count": None,
            "xgb_confirmed_count": 0,
            "xgb_disagree_count": 0,
            "xgb_state": "unknown",
        }
        if signal_rows:
            latest = dict(signal_rows[0])
            diagnostics["panel_mean"] = latest.get("panel_mean")
            diagnostics["likelihood_mean"] = latest.get("likelihood_mean")
            diagnostics["posterior_mean"] = latest.get("posterior_mean")
            diagnostics["panel_gap"] = latest.get("panel_gap")
            if diagnostics["panel_gap"] is None:
                pm = diagnostics["panel_mean"]
                post = diagnostics["posterior_mean"]
                if pm is not None and post is not None:
                    diagnostics["panel_gap"] = pm - post
            diagnostics["negative_weight_count"] = latest.get("negative_weight_count")

            confirmed_count = 0
            disagree_count = 0
            for row in signal_rows:
                item = dict(row)
                if item.get("xgb_confirmed") == 1:
                    confirmed_count += 1
                if item.get("xgb_disagree") == 1:
                    disagree_count += 1
            diagnostics["xgb_confirmed_count"] = confirmed_count
            diagnostics["xgb_disagree_count"] = disagree_count
            if disagree_count > 0:
                diagnostics["xgb_state"] = "disagree"
            elif confirmed_count > 0:
                diagnostics["xgb_state"] = "confirmed"

        blocked_reasons = []
        blocked_reasons_24h = []
        block_cols = {r[1] for r in conn.execute("PRAGMA table_info(v2_signal_blocks)").fetchall()}
        if block_cols:
            blocked_rows = conn.execute(
                """SELECT reason, COUNT(*) AS count
                   FROM v2_signal_blocks
                   WHERE city = ? AND market_date = ?
                   GROUP BY reason
                   ORDER BY count DESC, reason ASC""",
                [city, date],
            ).fetchall()
            blocked_reasons = [dict(r) for r in blocked_rows]

            blocked_rows_24h = conn.execute(
                """SELECT reason, COUNT(*) AS count
                   FROM v2_signal_blocks
                   WHERE city = ?
                     AND ts >= datetime('now', '-24 hours')
                   GROUP BY reason
                   ORDER BY count DESC, reason ASC""",
                [city],
            ).fetchall()
            blocked_reasons_24h = [dict(r) for r in blocked_rows_24h]

        market_prices = {}
        for s in snap_rows:
            market_prices[_short_label(s["bucket_label"])] = round(s["yes_price"], 4)

        # Active positions with order-time edge and market context (filtered by lead)
        pos_lead_filter = ""
        if lead == "d0":
            pos_lead_filter = "AND o.lead_hours < 12"
        elif lead == "d1":
            pos_lead_filter = "AND o.lead_hours >= 12"

        pos_rows = conn.execute(
            f"""SELECT p.bucket, p.side, p.entry_price, p.shares, p.cost_basis, p.pnl,
                      o.edge as entry_edge, o.price as signal_price, o.lead_hours,
                      o.created_at as order_ts
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.city = ? AND p.market_date = ? AND p.mode = ? AND p.status = 'open'
              {pos_lead_filter}""",
            [city, date, mode],
        ).fetchall()
        positions = {}
        for p in pos_rows:
            lead = "D-0" if (p["lead_hours"] or 0) < 12 else "D-1"
            # Compute current unrealized P&L
            mkt = market_prices.get(p["bucket"], 0)
            cp = mkt if p["side"] == "YES" else (1.0 - mkt)
            unrealized = round((cp - p["entry_price"]) * p["shares"], 2)
            # Reconstruct market YES price at entry time
            # For YES: entry_price = mkt_yes, edge = our_prob - mkt_yes
            # For NO: entry_price = 1 - mkt_yes, edge = -(our_prob_no - mkt_no) where mkt_no = 1-mkt_yes
            #   so mkt_yes_at_entry = 1 - entry_price (NO token cost = 1 - yes price)
            if p["side"] == "YES":
                entry_mkt_yes = round(p["signal_price"] or p["entry_price"], 4)
            else:
                entry_mkt_yes = round(1.0 - (p["signal_price"] or p["entry_price"]), 4)

            positions[p["bucket"]] = {
                "side": p["side"],
                "entry": round(p["entry_price"], 3),
                "shares": round(p["shares"], 0),
                "cost": round(p["cost_basis"], 2),
                "entry_edge": round(p["entry_edge"] * 100, 1) if p["entry_edge"] else 0,
                "entry_mkt_yes": entry_mkt_yes,
                "lead": lead,
                "order_ts": p["order_ts"][:16] if p["order_ts"] else None,
                "unrealized": unrealized,
            }

        # Merge all buckets — sort by temperature value (natural distribution order)
        import re

        def _bucket_sort_key(b):
            """Extract numeric value for natural ordering (low → high temp)."""
            m = re.match(r"[≤<]=?\s*(-?\d+)", b)
            if m:
                return int(m.group(1)) - 0.5  # ≤35 sorts before 35-36
            m = re.match(r"(-?\d+)", b)
            if m:
                return int(m.group(1))
            m = re.match(r"[≥>]=?\s*(-?\d+)", b)
            if m:
                return int(m.group(1)) + 0.5  # ≥50 sorts after 49-50
            return 999

        all_buckets = sorted(
            set(list(market_prices.keys()) + list(model_probs.keys())),
            key=_bucket_sort_key,
        )

        buckets = []
        for b in all_buckets:
            mp = model_probs.get(b, {})
            mkt = market_prices.get(b, 0)
            # If model has no signal for this bucket, show None (not market price)
            model_p = mp.get("our_prob")
            buckets.append(
                {
                    "bucket": b,
                    "model_prob": model_p,
                    "market_prob": mkt,
                    "edge": mp.get("edge", 0),
                    "has_signal": b in model_probs,
                    "signal_side": mp.get("side"),
                    "position": positions.get(b),
                }
            )

        # Available city+dates for dropdown
        city_dates = market_conn.execute(
            """SELECT DISTINCT city, market_date
            FROM main.market_snapshots
            WHERE fetch_ts >= datetime('now', '-2 days')
              AND market_date >= date('now')
            ORDER BY city, market_date""",
        ).fetchall()

        # Determine model source and lead from signals
        if signal_rows:
            latest_signal = dict(signal_rows[0])
            signal_source = latest_signal.get("signal_source")
            signal_lead_hours = latest_signal.get("lead_hours")
        else:
            signal_source = None
            signal_lead_hours = None
        signal_lead = (
            ("D-0" if signal_lead_hours is not None and signal_lead_hours < 12 else "D-1")
            if signal_lead_hours is not None
            else None
        )

        # Which leads have data for this city+date?
        available_leads = conn.execute(
            """SELECT DISTINCT CASE WHEN lead_hours < 12 THEN 'd0' ELSE 'd1' END as lk
            FROM v2_signals
            WHERE city = ? AND market_date = ? AND variant IS NULL""",
            [city, date],
        ).fetchall()

        return {
            "city": city,
            "date": date,
            "buckets": buckets,
            "diagnostics": diagnostics,
            "blocked_reasons": blocked_reasons,
            "blocked_reasons_24h": blocked_reasons_24h,
            "signal_ts": signal_rows[0]["ts"] if signal_rows else None,
            "signal_source": signal_source,
            "lead": signal_lead,
            "lead_filter": lead,
            "leads_available": [r["lk"] for r in available_leads],
            "city_dates": [{"city": r["city"], "date": r["market_date"]} for r in city_dates],
        }
    finally:
        market_conn.close()
        conn.close()


@app.get("/api/buckets/{city}/{market_date}")
async def city_buckets(city: str, market_date: str, mode: str = "dry"):
    """Bucket distribution for a specific city+date with positions overlay."""
    conn = _get_db()
    r = _get_redis()
    try:
        # Get market prices from Redis
        market_key = v2cfg.KEY_MARKET.format(city=city, date=market_date)
        market_data = r.hgetall(market_key)

        from models.signals import _short_label

        buckets = []
        for label, price_str in market_data.items():
            short = _short_label(label)
            yes_price = float(price_str)
            buckets.append(
                {
                    "label": short,
                    "full_label": label,
                    "yes_price": round(yes_price, 3),
                    "no_price": round(1 - yes_price, 3),
                }
            )

        # Overlay positions (scoped to mode)
        positions = conn.execute(
            """SELECT bucket, side, entry_price, shares, cost_basis, exit_strategy
            FROM v2_positions
            WHERE city = ? AND market_date = ? AND status = 'open' AND mode = ?""",
            [city, market_date, mode],
        ).fetchall()

        pos_map = {}
        for p in positions:
            pos_map[p["bucket"]] = dict(p)

        for b in buckets:
            pos = pos_map.get(b["label"])
            if pos:
                b["has_position"] = True
                b["position"] = pos
            else:
                b["has_position"] = False

        # Sort by bucket label
        buckets.sort(key=lambda x: x["yes_price"], reverse=True)

        return {"city": city, "market_date": market_date, "buckets": buckets}
    finally:
        conn.close()
        r.close()


@app.get("/api/city_date/{city}/{market_date}")
async def city_date_detail(city: str, market_date: str, mode: str = "dry"):
    """All orders + positions for a city on a specific date, with P&L."""
    conn = _get_db()
    try:
        order_columns = _v2_order_columns(conn)
        local_hour_expr = (
            "o.local_hour" if _has_v2_order_column(order_columns, "local_hour") else "NULL"
        )
        reject_reason_expr = _reject_reason_expr(order_columns, "o")

        # All positions (open + closed) for this city+date
        positions = conn.execute(
            f"""SELECT p.id, p.bucket, p.side, p.entry_price, p.shares, p.cost_basis,
                      p.status, p.pnl, p.exit_strategy, p.tp_activated, p.exit_price,
                      p.exit_ts, o.edge, o.signal_source, o.lead_hours,
                      {local_hour_expr} AS local_hour,
                      o.price as signal_price, o.simulated_fill_price
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.city = ? AND p.market_date = ? AND p.mode = ?
            ORDER BY p.bucket, p.side""",
            [city, market_date, mode],
        ).fetchall()

        # Mark-to-market open positions via Redis
        r = _get_redis()
        try:
            from models.signals import _short_label

            market_key = v2cfg.KEY_MARKET.format(city=city, date=market_date)
            market_data = r.hgetall(market_key)
            price_map = {}
            for label, price_str in market_data.items():
                price_map[_short_label(label)] = float(price_str)
        finally:
            r.close()

        result = []
        total_realized = 0.0
        total_unrealized = 0.0
        total_deployed = 0.0
        for p in positions:
            row = dict(p)
            if p["status"] == "closed":
                row["final_pnl"] = round(p["pnl"] or 0, 2)
                total_realized += p["pnl"] or 0
            else:
                # Mark-to-market
                yp = price_map.get(p["bucket"])
                if yp is not None:
                    cp = yp if p["side"] == "YES" else (1.0 - yp)
                    unrealized = (cp - p["entry_price"]) * p["shares"]
                    row["current_price"] = round(cp, 4)
                    row["unrealized_pnl"] = round(unrealized, 2)
                    total_unrealized += unrealized
                else:
                    row["current_price"] = None
                    row["unrealized_pnl"] = None
                total_deployed += p["cost_basis"] or 0
            result.append(row)

        # Rejected orders for context
        rejected = conn.execute(
            f"""SELECT bucket, side, ROUND(edge, 4) as edge, ROUND(price, 3) as price,
                      signal_source, lead_hours, {reject_reason_expr} AS reason,
                      created_at as ts
            FROM v2_orders o
            WHERE city = ? AND market_date = ? AND mode = ? AND status = 'rejected'
            ORDER BY created_at""",
            [city, market_date, mode],
        ).fetchall()

        return {
            "city": city,
            "market_date": market_date,
            "positions": result,
            "rejected": [dict(r) for r in rejected],
            "summary": {
                "total_positions": len(result),
                "open": sum(1 for p in result if p["status"] == "open"),
                "closed": sum(1 for p in result if p["status"] == "closed"),
                "realized_pnl": round(total_realized, 2),
                "unrealized_pnl": round(total_unrealized, 2),
                "deployed": round(total_deployed, 2),
                "total_pnl": round(total_realized + total_unrealized, 2),
            },
        }
    finally:
        conn.close()


@app.get("/api/city_dates")
async def city_dates(mode: str = "dry", lookback: int = 7):
    """Available city+date combos for drill-down (last N days)."""
    conn = _get_db()
    try:
        rows = conn.execute(
            """SELECT city, market_date,
                      SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) as open_n,
                      SUM(CASE WHEN status='closed' THEN 1 ELSE 0 END) as closed_n,
                      ROUND(SUM(CASE WHEN status='closed' THEN pnl ELSE 0 END), 2) as realized
            FROM v2_positions
            WHERE mode = ? AND market_date >= date('now', ? || ' days')
            GROUP BY city, market_date
            ORDER BY market_date DESC, city""",
            [mode, f"-{lookback}"],
        ).fetchall()
        return {"dates": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/calibration")
async def calibration():
    """Sigma calibration state + Brier by side/model."""

    conn = _get_db()
    try:
        # Sigma multipliers
        sigma_rows = conn.execute(
            """SELECT city, lead_hours, signal_source, multiplier,
                      brier_at_1x, brier_optimal, n_pairs
               FROM sigma_calibration_state ORDER BY city, lead_hours"""
        ).fetchall()
        sigmas = [dict(r) for r in sigma_rows]

        # Brier by side from resolved positions (entry-time signal)
        brier_by_side = {}
        for side in ["NO", "YES"]:
            r = conn.execute(
                """WITH first_sig AS (
                    SELECT p.id as pid, s.our_prob, s.signal_source,
                           ROW_NUMBER() OVER (PARTITION BY p.id ORDER BY s.ts ASC) as rn
                    FROM v2_positions p
                    JOIN v2_signals s ON s.city = p.city AND s.market_date = p.market_date
                        AND s.bucket = p.bucket AND s.side = p.side
                    WHERE p.side = ? AND p.status = 'closed' AND p.mode = 'dry'
                )
                SELECT COUNT(*) as n,
                       ROUND(AVG((fs.our_prob - (CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END))
                             * (fs.our_prob - (CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END))), 6) as brier
                FROM v2_positions p
                JOIN first_sig fs ON fs.pid = p.id AND fs.rn = 1""",
                (side,),
            ).fetchone()
            brier_by_side[side] = {"n": r["n"], "brier": r["brier"]}

        # Multiplier distribution
        dist = {}
        for s in sigmas:
            m = s["multiplier"]
            dist[m] = dist.get(m, 0) + 1

        return {
            "sigmas": sigmas,
            "brier_by_side": brier_by_side,
            "multiplier_distribution": dist,
            "total_calibrations": len(sigmas),
        }
    except Exception as e:
        log.exception("calibration endpoint failed")
        return {"error": str(e)}
    finally:
        conn.close()


@app.get("/api/calibration/tiers")
async def calibration_tiers(mode: str = "dry"):
    """Tier PF with Wilson CI — for tier kill/scale decisions."""
    import math

    conn = _get_db()
    try:
        tiers_config = [
            ("NO <50c", "NO", 0, 0.50),
            ("NO 50-60c", "NO", 0.50, 0.60),
            ("NO 60-65c", "NO", 0.60, 0.65),
            ("NO 65-75c", "NO", 0.65, 0.75),
            ("NO 75-85c", "NO", 0.75, 0.85),
            ("NO 85c+", "NO", 0.85, 1.01),
            ("YES <5c", "YES", 0, 0.05),
            ("YES 5-10c", "YES", 0.05, 0.10),
            ("YES 10-20c", "YES", 0.10, 0.20),
            ("YES 20c+", "YES", 0.20, 1.01),
        ]

        results = []
        for label, side, lo, hi in tiers_config:
            r = conn.execute(
                """SELECT COUNT(*) as n,
                          SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                          SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END) as gross_win,
                          SUM(CASE WHEN pnl < 0 THEN ABS(pnl) ELSE 0 END) as gross_loss,
                          SUM(pnl) as net_pnl,
                          AVG(entry_price) as avg_price
                   FROM v2_positions
                   WHERE side = ? AND status = 'closed' AND mode = ?
                       AND entry_price >= ? AND entry_price < ?""",
                (side, mode, lo, hi),
            ).fetchone()

            n = r["n"]
            if n < 5:
                continue

            wins = r["wins"]
            wr = wins / n
            be = r["avg_price"]
            pf = r["gross_win"] / r["gross_loss"] if r["gross_loss"] > 0 else 999

            # Wilson CI
            z = 1.96
            denom = 1 + z**2 / n
            center = (wr + z**2 / (2 * n)) / denom
            spread = z * math.sqrt((wr * (1 - wr) + z**2 / (4 * n)) / n) / denom
            ci_lo = max(0, center - spread)
            ci_hi = min(1, center + spread)

            if ci_lo > be:
                edge_flag = "EDGE"
            elif ci_hi < be:
                edge_flag = "NO_EDGE"
            else:
                edge_flag = "UNCERTAIN"

            results.append(
                {
                    "tier": label,
                    "side": side,
                    "n": n,
                    "wins": wins,
                    "wr": round(wr, 4),
                    "pf": round(pf, 2),
                    "net_pnl": round(r["net_pnl"], 2),
                    "breakeven": round(be, 4),
                    "ci_lo": round(ci_lo, 4),
                    "ci_hi": round(ci_hi, 4),
                    "edge_flag": edge_flag,
                }
            )

        return {"tiers": results}
    except Exception as e:
        log.exception("calibration/tiers endpoint failed")
        return {"error": str(e)}
    finally:
        conn.close()


# ── Live Health Check ─────────────────────────────────────────────


@app.get("/api/live-health")
async def live_health(mode: str = "live"):
    """Comprehensive operational health check across all 6 layers.

    Returns per-check pass/warn/fail + overall GO/WARN/STOP status.
    Designed for live monitoring — checks everything a quant needs to
    confirm the system is operating correctly with real money.
    """
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    import config

    checks = []
    now_utc = datetime.now(timezone.utc)
    now_et = datetime.now(ZoneInfo("America/New_York"))

    def _add(layer: str, name: str, status: str, value, detail: str = ""):
        checks.append(
            {"layer": layer, "name": name, "status": status, "value": value, "detail": detail}
        )

    # ── Layer 1: Process Health ──────────────────────────────────

    # 1a. Heartbeat freshness
    try:
        r = _get_redis()
        hb_raw = r.get(v2cfg.KEY_HEARTBEAT)
        if hb_raw:
            hb_dt = datetime.fromisoformat(hb_raw)
            hb_age_s = (now_utc - hb_dt).total_seconds()
            if hb_age_s > 120:
                _add(
                    "process",
                    "heartbeat",
                    "FAIL",
                    f"{hb_age_s:.0f}s",
                    "Heartbeat stale >2min — V2 may be down",
                )
            elif hb_age_s > 60:
                _add(
                    "process",
                    "heartbeat",
                    "WARN",
                    f"{hb_age_s:.0f}s",
                    "Heartbeat >1min — check if training",
                )
            else:
                _add("process", "heartbeat", "PASS", f"{hb_age_s:.0f}s")
        else:
            _add("process", "heartbeat", "FAIL", "missing", "No heartbeat key in Redis")
    except Exception as e:
        _add("process", "heartbeat", "FAIL", str(e), "Redis connection failed")

    # 1b. Redis alive
    try:
        r = _get_redis()
        r.ping()
        _add("process", "redis", "PASS", "PONG")
    except Exception as e:
        _add("process", "redis", "FAIL", str(e), "Redis unreachable — all systems down")

    # ── Layer 2: Signal Pipeline ─────────────────────────────────

    conn = _get_db()
    try:
        # 2a. Signals generated today
        sig_today = conn.execute(
            "SELECT COUNT(*) FROM v2_signals WHERE DATE(ts) = DATE('now')"
        ).fetchone()[0]
        hr = now_et.hour
        if sig_today == 0 and 6 <= hr <= 22:
            _add("signals", "signals_today", "WARN", sig_today, "Zero signals during market hours")
        else:
            _add("signals", "signals_today", "PASS", sig_today)

        # 2b. Orders generated today (for target mode)
        ord_today = conn.execute(
            "SELECT COUNT(*) FROM v2_orders WHERE DATE(created_at) = DATE('now') AND mode = ?",
            [mode],
        ).fetchone()[0]
        _add("signals", "orders_today", "PASS" if ord_today > 0 or hr < 6 else "WARN", ord_today)

        # 2c. Rejection rate
        rej_today = conn.execute(
            "SELECT COUNT(*) FROM v2_orders WHERE DATE(created_at) = DATE('now') AND mode = ? AND status = 'rejected'",
            [mode],
        ).fetchone()[0]
        rej_rate = rej_today / max(ord_today + rej_today, 1)
        if rej_rate > 0.7:
            _add(
                "signals",
                "rejection_rate",
                "WARN",
                f"{rej_rate:.0%}",
                "High rejection rate — risk gate may be too tight",
            )
        else:
            _add("signals", "rejection_rate", "PASS", f"{rej_rate:.0%}")

        # 2d. Sigma calibration coverage
        sig_cal = conn.execute(
            "SELECT COUNT(DISTINCT city) FROM sigma_calibration_state"
        ).fetchone()[0]
        total_cities = len(config.CITIES)
        if sig_cal < total_cities * 0.5:
            _add(
                "signals",
                "sigma_calibration",
                "WARN",
                f"{sig_cal}/{total_cities}",
                "Less than 50% of cities calibrated",
            )
        else:
            _add("signals", "sigma_calibration", "PASS", f"{sig_cal}/{total_cities}")

        # ── Layer 3: Order Execution ─────────────────────────────────

        # 3a. Stuck ACKED orders (should transition within 5min)
        stuck = conn.execute(
            """SELECT COUNT(*) FROM v2_orders
            WHERE status = 'acked' AND mode = ?
            AND created_at < datetime('now', '-5 minutes')""",
            [mode],
        ).fetchone()[0]
        if stuck > 0:
            _add(
                "execution",
                "stuck_acked",
                "FAIL",
                stuck,
                f"{stuck} orders ACKED >5min — fill monitor may be dead",
            )
        else:
            _add("execution", "stuck_acked", "PASS", 0)

        # 3b. Recent CLOB errors (check if any orders failed placement)
        clob_fails = conn.execute(
            """SELECT COUNT(*) FROM v2_orders
            WHERE status = 'rejected' AND mode = ? AND DATE(created_at) = DATE('now')
            AND clob_order_id IS NULL""",
            [mode],
        ).fetchone()[0]
        if clob_fails > 5:
            _add(
                "execution",
                "clob_errors",
                "WARN",
                clob_fails,
                "Multiple CLOB placement failures today",
            )
        else:
            _add("execution", "clob_errors", "PASS", clob_fails)

        # 3c. Fill rate (last 7 days)
        fill_stats = conn.execute(
            """SELECT
                COUNT(CASE WHEN status = 'filled' THEN 1 END) as filled,
                COUNT(CASE WHEN status IN ('filled', 'cancelled') THEN 1 END) as total
            FROM v2_orders WHERE mode = ? AND created_at > datetime('now', '-7 days')""",
            [mode],
        ).fetchone()
        fill_rate = fill_stats[0] / max(fill_stats[1], 1)
        if fill_rate < 0.3 and fill_stats[1] > 10:
            _add(
                "execution",
                "fill_rate_7d",
                "WARN",
                f"{fill_rate:.0%}",
                "Low fill rate — passive limits may need adjustment",
            )
        else:
            _add("execution", "fill_rate_7d", "PASS", f"{fill_rate:.0%}")

        # 3d. Slippage
        slip = conn.execute(
            """SELECT AVG(ABS(simulated_fill_price - price) / NULLIF(price, 0))
            FROM v2_orders WHERE mode = ? AND simulated_fill_price IS NOT NULL
            AND DATE(created_at) > DATE('now', '-7 days')""",
            [mode],
        ).fetchone()[0]
        slip_pct = (slip or 0) * 100
        if slip_pct > 10:
            _add(
                "execution",
                "avg_slippage",
                "WARN",
                f"{slip_pct:.1f}%",
                "Slippage >10% — fills may be unprofitable",
            )
        else:
            _add("execution", "avg_slippage", "PASS", f"{slip_pct:.1f}%")

        # ── Layer 4: Position Management ─────────────────────────────

        # 4a. Unresolved past positions
        unresolved = conn.execute(
            """SELECT COUNT(*) FROM v2_positions
            WHERE status = 'open' AND mode = ?
            AND market_date < ?""",
            [mode, (now_et - timedelta(days=1)).date().isoformat()],
        ).fetchone()[0]
        if unresolved > 0:
            _add(
                "positions",
                "unresolved_past",
                "WARN",
                unresolved,
                f"{unresolved} positions from >1 day ago still open",
            )
        else:
            _add("positions", "unresolved_past", "PASS", 0)

        # 4b. Open positions vs limit
        open_pos = conn.execute(
            "SELECT COUNT(*) FROM v2_positions WHERE status = 'open' AND mode = ?",
            [mode],
        ).fetchone()[0]
        if open_pos > 300:
            _add("positions", "open_count", "WARN", open_pos, "Approaching max positions (350)")
        else:
            _add("positions", "open_count", "PASS", open_pos)

        # 4c. Daily P&L
        daily_pnl = conn.execute(
            """SELECT COALESCE(SUM(pnl), 0) FROM v2_positions
            WHERE status = 'closed' AND mode = ? AND DATE(exit_ts) = DATE('now')""",
            [mode],
        ).fetchone()[0]
        from v2.bankroll import effective_bankroll

        bankroll = effective_bankroll(mode=mode)
        pnl_status, pnl_value, pnl_detail = _daily_pnl_health_check(daily_pnl, bankroll)
        _add("positions", "daily_pnl", pnl_status, pnl_value, pnl_detail)

        # 4d. WU data freshness
        wu_latest = get_wu_latest_date()
        if wu_latest:
            from datetime import date as date_type

            wu_date = date_type.fromisoformat(wu_latest)
            wu_age = (now_et.date() - wu_date).days
            if wu_age > 2:
                _add(
                    "positions",
                    "wu_freshness",
                    "FAIL",
                    f"{wu_age}d old",
                    "WU collector broken — positions can't resolve",
                )
            elif wu_age > 1:
                _add(
                    "positions",
                    "wu_freshness",
                    "WARN",
                    f"{wu_age}d old",
                    "WU may be 1 day behind (normal if before 08:00 UTC)",
                )
            else:
                _add("positions", "wu_freshness", "PASS", wu_latest)
        else:
            _add("positions", "wu_freshness", "FAIL", "none", "No WU data at all")

        # ── Layer 5: Data Collection ─────────────────────────────────

        # 5a. Forecast freshness (check Redis TTLs)
        try:
            r = _get_redis()
            stale_cities = 0
            for city in list(config.CITIES.keys())[:10]:  # Sample 10
                today_str = now_et.date().isoformat()
                fkey = v2cfg.KEY_FORECASTS.format(city=city, date=today_str)
                ttl = r.ttl(fkey)
                if ttl <= 0:
                    stale_cities += 1
            if stale_cities > 5:
                _add(
                    "data",
                    "forecast_cache",
                    "WARN",
                    f"{stale_cities}/10 stale",
                    "Forecast Redis keys expired — collector may be down",
                )
            else:
                _add("data", "forecast_cache", "PASS", f"{10 - stale_cities}/10 fresh")
        except Exception:
            _add(
                "data",
                "forecast_cache",
                "WARN",
                "check failed",
                "Could not check Redis forecast TTLs",
            )

        # 5b. Market snapshot freshness
        market_conn = _get_market_db()
        try:
            snap_latest = market_conn.execute(
                "SELECT MAX(fetch_ts) FROM main.market_snapshots"
            ).fetchone()[0]
        finally:
            market_conn.close()
        if snap_latest:
            try:
                snap_dt = datetime.fromisoformat(snap_latest.replace("Z", "+00:00"))
                snap_age_m = (now_utc - snap_dt).total_seconds() / 60
                if snap_age_m > 20:
                    _add(
                        "data",
                        "market_snapshots",
                        "WARN",
                        f"{snap_age_m:.0f}min old",
                        "Market collector may be stalled",
                    )
                else:
                    _add("data", "market_snapshots", "PASS", f"{snap_age_m:.0f}min old")
            except (ValueError, TypeError):
                _add("data", "market_snapshots", "WARN", snap_latest, "Unparseable timestamp")
        else:
            _add("data", "market_snapshots", "FAIL", "none", "No market snapshots")

        # 5c. Station obs freshness (METAR) — separate weather DB
        try:
            w_conn = get_conn("weather")
            stale_metar = 0
            metar_check = w_conn.execute(
                """SELECT station, MAX(obs_time) as latest FROM station_obs_hourly
                WHERE source = 'metar' GROUP BY station"""
            ).fetchall()
            w_conn.close()
            for row in metar_check:
                try:
                    ts_str = str(row[1]).replace("Z", "+00:00").replace(" ", "T")
                    latest = datetime.fromisoformat(ts_str)
                    if latest.tzinfo is None:
                        latest = latest.replace(tzinfo=timezone.utc)
                    if (now_utc - latest).total_seconds() > 7200:
                        stale_metar += 1
                except (ValueError, TypeError):
                    stale_metar += 1
            if stale_metar > 10:
                _add(
                    "data",
                    "metar_obs",
                    "WARN",
                    f"{stale_metar} stale",
                    "METAR data stale for multiple cities",
                )
            else:
                _add(
                    "data",
                    "metar_obs",
                    "PASS",
                    f"{len(metar_check) - stale_metar}/{len(metar_check)} fresh",
                )
        except Exception:
            _add("data", "metar_obs", "WARN", "check failed", "Could not read weather DB")

        # ── Layer 6: Money Safety ────────────────────────────────────

        # 6a. Bankroll floor
        floor = bankroll * 0.10  # 10% floor
        if bankroll <= floor:
            _add(
                "money",
                "bankroll_floor",
                "FAIL",
                f"${bankroll:.0f}",
                "Bankroll at or below 10% floor — trading should stop",
            )
        elif bankroll < floor * 2:
            _add(
                "money", "bankroll_floor", "WARN", f"${bankroll:.0f}", "Bankroll approaching floor"
            )
        else:
            _add("money", "bankroll_floor", "PASS", f"${bankroll:.0f}")

        # 6b. Loss cap proximity
        loss_cap_state = _loss_cap_dashboard_values(daily_pnl, bankroll)
        if loss_cap_state["daily_loss_cap_enabled"]:
            loss_cap = loss_cap_state["loss_cap"]
            if daily_pnl < 0 and abs(daily_pnl) > loss_cap * 0.8:
                _add(
                    "money",
                    "loss_cap_proximity",
                    "WARN",
                    f"${daily_pnl:.0f} / -${loss_cap:.0f}",
                    "Within 20% of daily loss cap",
                )
            else:
                _add("money", "loss_cap_proximity", "PASS", f"${daily_pnl:.0f} / -${loss_cap:.0f}")

        # 6c. Cumulative P&L (mode-specific)
        cum_pnl = conn.execute(
            """SELECT COALESCE(SUM(pnl), 0) FROM v2_positions
            WHERE status = 'closed' AND mode = ? AND market_date >= ?""",
            [mode, _epoch(mode)],
        ).fetchone()[0]
        _add("money", "cumulative_pnl", "PASS" if cum_pnl >= 0 else "WARN", f"${cum_pnl:.0f}")

        # 6d. Ghost order check (orders on DB but not terminal — should match CLOB)
        ghost_candidates = conn.execute(
            """SELECT COUNT(*) FROM v2_orders
            WHERE mode = 'live' AND status IN ('acked', 'partial', 'sent')
            AND created_at < datetime('now', '-10 minutes')""",
        ).fetchone()[0]
        if ghost_candidates > 0:
            _add(
                "money",
                "ghost_orders",
                "FAIL",
                ghost_candidates,
                "Orders stuck in non-terminal state >10min — possible orphans",
            )
        else:
            _add("money", "ghost_orders", "PASS", 0)

    except Exception as e:
        log.exception("live-health endpoint failed")
        _add("system", "health_check_error", "FAIL", str(e), "Health check itself errored")
    finally:
        conn.close()

    # ── Overall Status ───────────────────────────────────────────
    fail_count = sum(1 for c in checks if c["status"] == "FAIL")
    warn_count = sum(1 for c in checks if c["status"] == "WARN")

    if fail_count > 0:
        overall = "STOP"
    elif warn_count > 2:
        overall = "WARN"
    else:
        overall = "GO"

    return {
        "overall": overall,
        "timestamp": now_utc.isoformat(),
        "mode": mode,
        "summary": {
            "pass": len(checks) - fail_count - warn_count,
            "warn": warn_count,
            "fail": fail_count,
        },
        "checks": checks,
    }


# ── OPS Observability Endpoints ───────────────────────────────────


@app.get("/api/ops-metrics")
async def ops_metrics(hours: int = 24):
    """Time series of operational metrics for sparklines."""
    hours = min(max(hours, 1), 168)  # Clamp 1h-7d
    conn = None
    try:
        conn = _get_db()
        cutoff = (
            datetime.now(timezone.utc) - __import__("datetime").timedelta(hours=hours)
        ).isoformat()
        cols = [
            "ts",
            "heartbeat_age_s",
            "redis_ok",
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
        ]
        available = {r[1] for r in conn.execute("PRAGMA table_info(ops_metrics)").fetchall()}
        selected = [c for c in cols if c in available]
        rows = conn.execute(
            f"SELECT {', '.join(selected)} FROM ops_metrics WHERE ts > ? ORDER BY ts",
            [cutoff],
        ).fetchall()
        payload = []
        missing = [c for c in cols if c not in selected]
        for row in rows:
            item = dict(zip(selected, row))
            for key in missing:
                item[key] = None
            payload.append(item)
        return payload
    except Exception:
        return []
    finally:
        if conn:
            conn.close()


@app.get("/api/ops-alerts")
async def ops_alerts():
    """Active and recent alerts."""
    conn = None
    try:
        conn = _get_db()
        rows = conn.execute(
            """SELECT id, alert_key, severity, message, detail, created_at, resolved_at, status
               FROM ops_alerts
               WHERE status = 'active'
                  OR resolved_at > datetime('now', '-24 hours')
               ORDER BY created_at DESC
               LIMIT 50""",
        ).fetchall()
        cols = [
            "id",
            "alert_key",
            "severity",
            "message",
            "detail",
            "created_at",
            "resolved_at",
            "status",
        ]
        return [dict(zip(cols, r)) for r in rows]
    except Exception:
        return []
    finally:
        if conn:
            conn.close()


@app.get("/api/ops-segment-gap")
async def ops_segment_gap(hours: int = 48):
    """Live-scope dry-vs-live sleeve conversion gaps for daily monitoring."""
    hours = min(max(hours, 1), 168)
    conn = None
    try:
        conn = _get_db()
        payload = _serialize_segment_gap_summary(collect_dry_live_segment_gap(conn, hours))
        payload["hours"] = hours
        payload["generated_at"] = datetime.now(timezone.utc).isoformat()
        return payload
    except (sqlite3.Error, TypeError, ValueError):
        log.exception("ops-segment-gap endpoint failed")
        return {
            "hours": hours,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "segments": [],
            "dry_only_keys": [],
        }
    finally:
        if conn:
            conn.close()


@app.get("/api/ops-xgb-shadow")
async def ops_xgb_shadow(hours: int = 168):
    """Recent XGB shadow coverage and disagreement-key visibility by lead."""
    hours = min(max(hours, 1), 168)
    conn = None
    try:
        conn = _get_db()
        payload = _serialize_xgb_shadow_summary(collect_xgb_shadow_coverage(conn, hours))
        payload["hours"] = hours
        payload["generated_at"] = datetime.now(timezone.utc).isoformat()
        return payload
    except (sqlite3.Error, TypeError, ValueError):
        log.exception("ops-xgb-shadow endpoint failed")
        return {
            "hours": hours,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "leads": [],
            "missing_shadow_keys": [],
        }
    finally:
        if conn:
            conn.close()


def _empty_d1_yes_lotto_payload(mode: str, hours: int) -> dict:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "hours": hours,
        "summary": {
            "mode": mode,
            "hours": hours,
            "order_count": 0,
            "filled_count": 0,
            "rejected_count": 0,
            "open_count": 0,
            "cancelled_count": 0,
            "cancel_count": 0,
            "fill_count": 0,
            "repost_count": None,
            "open_position_count": 0,
            "net_pnl": 0.0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "profit_factor": None,
            "cap_limit_usd": v2cfg.V2_D1_YES_LOTTO_LIVE_BUDGET_USD,
            "cap_used_usd": 0.0,
            "cap_usage_pct": 0.0,
            "cap_usage_source": "v2_orders.size_usd plus v2_fills for cancelled partials",
            "cross_fill_count": 0,
            "passive_fill_count": 0,
            "partial_fill_count": 0,
            "cancelled_partial_fill_count": 0,
            "cancelled_unfilled_count": 0,
            "avg_cancel_age_s": None,
        },
        "by_city": [],
        "by_source": [],
        "reject_reasons": [],
        "terminal_reasons": [],
        "execution_stages": [],
    }


@app.get("/api/d1-yes-lotto-metrics")
async def d1_yes_lotto_metrics(mode: str = "dry", hours: int = 48):
    """D1 YES lotto sleeve order, P&L, and cap visibility."""
    mode = mode if mode in {"dry", "live"} else "dry"
    hours = min(max(hours, 1), 168)
    conn = None
    try:
        conn = _get_db()
        return build_d1_yes_lotto_report(conn, mode=mode, hours=hours)
    except (sqlite3.Error, TypeError, ValueError):
        log.exception("d1-yes-lotto-metrics endpoint failed")
        return _empty_d1_yes_lotto_payload(mode, hours)
    finally:
        if conn:
            conn.close()


def _empty_d0_xgb_running_max_payload(mode: str, hours: int) -> dict:
    return {
        "summary": {
            "unavailable": True,
            "error": "metrics_unavailable",
            "mode": mode,
            "hours": hours,
            "order_count": 0,
            "filled_count": 0,
            "cancelled_count": 0,
            "rejected_count": 0,
            "working_count": 0,
            "window_working_count": 0,
            "active_working_count": 0,
            "hash_only_working_count": 0,
            "sent_without_clob_id_count": 0,
            "confirmed_working_count": 0,
            "db_clob_id_working_count": 0,
            "confirmed_working_source": "unavailable",
            "ghost_blocked_duplicate_count": 0,
            "ghost_blocked_opposing_count": 0,
            "ghost_rate": 0,
            "confirmed_working_rate": 0,
            "size_usd": 0.0,
            "realized_pnl": 0.0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "profit_factor": None,
            "side_counts": {},
            "status_counts": {},
            "tier_counts": {},
            "edge_bucket_counts": {},
            "execution_stage_counts": {},
            "city_counts": {},
            "replacement_count": 0,
            "lineage_missing_count": 0,
            "non_exact_d0_count": 0,
            "model_variant_counts": {},
            "source_counts": {},
            "source_quality_counts": {},
            "source_age_p95_min": None,
            "stale_source_count": 0,
            "terminal_reason_counts": {},
            "pnl_by_side": {},
        },
        "orders": [],
        "active_hash_only_orders": [],
    }


@app.get("/api/d0-xgb-running-max-metrics")
async def d0_xgb_running_max_metrics(mode: str = "live", hours: int = 24):
    """D0 XGB running-max order, P&L, and execution visibility."""
    mode = mode if mode in {"dry", "live"} else "live"
    hours = min(max(hours, 1), 168)
    conn = None
    try:
        conn = _get_db()
        return build_d0_xgb_report(conn, mode=mode, hours=hours)
    except (sqlite3.Error, TypeError, ValueError):
        log.exception("d0-xgb-running-max-metrics endpoint failed")
        return _empty_d0_xgb_running_max_payload(mode, hours)
    finally:
        if conn:
            conn.close()


def _empty_d0_shadow_monitor_payload(hours: int) -> dict:
    return {
        "hours": hours,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "hours": hours,
            "candidate_count": 0,
            "paper_filled_count": 0,
            "no_fill_count": 0,
            "paper_fill_rate": 0.0,
            "status_counts": {},
            "reason_counts": {},
            "no_fill_reason_counts": {},
            "city_counts": {},
            "stale_source_count": 0,
            "source_age_p95_min": None,
            "city_count": 0,
            "settled_count": 0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "net_pnl": 0.0,
            "pf": None,
        },
        "candidates": [],
    }


@app.get("/api/d0-shadow-monitor")
async def d0_shadow_monitor(hours: int = 24, limit: int = 50):
    """Dedicated D-0 shadow/paper monitor."""
    hours = min(max(hours, 1), 168)
    limit = min(max(limit, 1), 200)
    conn = None
    try:
        conn = _get_db()
        if not d0_shadow_tables_exist(conn):
            return _empty_d0_shadow_monitor_payload(hours)
        return {
            "hours": hours,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "summary": compute_d0_shadow_summary(conn, hours=hours),
            "candidates": load_recent_d0_shadow_candidates(conn, limit=limit, hours=hours),
        }
    except sqlite3.Error:
        log.exception("d0-shadow-monitor endpoint failed")
        return _empty_d0_shadow_monitor_payload(hours)
    finally:
        if conn:
            conn.close()


@app.get("/api/pnl-daily")
async def pnl_daily(mode: str = "live", days: int = 30):
    """Daily P&L snapshots for equity curve."""
    days = min(max(days, 1), 365)  # Clamp 1d-1yr
    conn = None
    try:
        conn = _get_db()
        cutoff = (
            datetime.now(timezone.utc) - __import__("datetime").timedelta(days=days)
        ).strftime("%Y-%m-%d")
        rows = conn.execute(
            """SELECT date, mode, city, side, lead_bucket,
                      orders_count, fills_count, cancels_count, rejects_count,
                      pnl_realized, win_count, loss_count
               FROM pnl_daily
               WHERE mode = ? AND date >= ?
               ORDER BY date, city""",
            [mode, cutoff],
        ).fetchall()
        cols = [
            "date",
            "mode",
            "city",
            "side",
            "lead_bucket",
            "orders_count",
            "fills_count",
            "cancels_count",
            "rejects_count",
            "pnl_realized",
            "win_count",
            "loss_count",
        ]
        return [dict(zip(cols, r)) for r in rows]
    except Exception:
        return []
    finally:
        if conn:
            conn.close()
