from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402

POSITION_TERMINAL_STATUSES = frozenset({"closed", "resolved", "settled"})
SELL_FILLED_STATUSES = frozenset({"filled", "closed", "resolved", "settled"})
TP_EXIT_REASONS = ("tp_fixed_harvest", "tp_trailing", "tp_live_verification")
ACTIVE_SELL_STATUSES = ("new", "sent", "acked", "partial", "open", "working")


def _parse_now(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return (
            value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        )
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _sqlite_utc_expr(column: str) -> str:
    return (
        "datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE("
        f"{column}, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', ''))"
    )


def _created_utc_expr(sources: list[str]) -> str:
    if not sources:
        return "datetime('1970-01-01 00:00:00')"
    if len(sources) == 1:
        return _sqlite_utc_expr(sources[0])
    return _sqlite_utc_expr(f"COALESCE({', '.join(sources)})")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _select_expr(
    columns: set[str],
    table_alias: str,
    column: str,
    output_name: str | None = None,
    default: str = "NULL",
) -> str:
    alias = output_name or column
    if column in columns:
        return f"{table_alias}.{column} AS {alias}"
    return f"{default} AS {alias}"


def _tp_clob_identity_expr(columns: set[str], alias: str = "o") -> str:
    if "clob_order_id" in columns:
        return f"NULLIF(TRIM(COALESCE({alias}.clob_order_id, '')), '') IS NOT NULL"
    return "0"


def _coalesce_expr(
    output_name: str,
    sources: tuple[tuple[set[str], str, str], ...],
    default: str = "NULL",
) -> str:
    parts = [
        f"{table_alias}.{column}" for columns, table_alias, column in sources if column in columns
    ]
    if not parts:
        return f"{default} AS {output_name}"
    if len(parts) == 1:
        return f"{parts[0]} AS {output_name}"
    return f"COALESCE({', '.join(parts)}) AS {output_name}"


def _safe_float(value: Any) -> float:
    try:
        parsed = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return parsed if math.isfinite(parsed) else 0.0


def _safe_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _finite_float_or_none(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _strict_probability(value: Any) -> float | None:
    try:
        if value is None:
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0.0 or parsed > 1.0:
        return None
    return parsed


def _pf(values: list[float]) -> float | str | None:
    if not values:
        return None
    gross_profit = sum(value for value in values if value > 0)
    gross_loss = -sum(value for value in values if value < 0)
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 3)
    if gross_profit > 0:
        return "inf"
    return None


def _price_tier(price: Any) -> str:
    try:
        if price is None:
            return "unknown"
        value = float(price)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(value):
        return "unknown"
    if value < 0.10:
        return "lotto"
    if value < 0.50:
        return "core"
    if value < 0.70:
        return "mid"
    if value < 0.85:
        return "expensive"
    return "very_expensive"


def _edge_bucket(edge: Any) -> str:
    if edge is None:
        return "unknown"
    value = abs(_safe_float(edge))
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def _hours_to_peak_bucket(value: Any) -> str:
    if value is None:
        return "unknown"
    parsed = _safe_float(value)
    if parsed <= 4:
        return "<=4h"
    if parsed <= 8:
        return "<=8h"
    if parsed <= 12:
        return "<=12h"
    return ">12h"


def _latest_yes_price(
    conn: sqlite3.Connection,
    *,
    condition_id: str | None,
    token_id: str | None,
    cache: dict[tuple[str, str], float | None],
) -> float | None:
    if not condition_id or not token_id:
        return None
    key = (condition_id, token_id)
    if key in cache:
        return cache[key]
    try:
        row = conn.execute(
            """
            SELECT yes_price
            FROM market_snapshots
            WHERE condition_id = ?
              AND (clob_token_yes = ? OR clob_token_no = ?)
            ORDER BY fetch_ts DESC
            LIMIT 1
            """,
            (condition_id, token_id, token_id),
        ).fetchone()
    except sqlite3.Error:
        row = None
    cache[key] = (
        _strict_probability(row["yes_price"] if isinstance(row, sqlite3.Row) else row[0])
        if row
        else None
    )
    return cache[key]


def _open_value(side: str, shares: float, yes_price: float | None) -> float | None:
    if yes_price is None:
        return None
    normalized = str(side or "").upper()
    if normalized == "YES":
        return shares * yes_price
    if normalized == "NO":
        return shares * (1.0 - yes_price)
    return None


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [
        row for row in rows if str(row.get("status") or "").lower() in POSITION_TERMINAL_STATUSES
    ]
    open_rows = [row for row in rows if str(row.get("status") or "").lower() == "open"]
    closed_values = [_safe_float(row.get("pnl")) for row in closed if row.get("pnl") is not None]
    priced_open_rows = [row for row in open_rows if not row.get("open_price_missing")]
    open_mtm_values = [_safe_float(row.get("open_mtm")) for row in priced_open_rows]
    open_realized_values = [
        _safe_float(row.get("pnl")) for row in open_rows if row.get("pnl") is not None
    ]
    open_total_values = [
        _safe_float(row.get("row_pnl")) for row in open_rows if row.get("row_pnl") is not None
    ]
    mtm_values = closed_values + open_total_values
    realized_profit = round(sum(value for value in closed_values if value > 0), 2)
    realized_loss = round(-sum(value for value in closed_values if value < 0), 2)
    mtm_profit = round(sum(value for value in mtm_values if value > 0), 2)
    mtm_loss = round(-sum(value for value in mtm_values if value < 0), 2)
    return {
        "orders": len(rows),
        "closed_count": len(closed),
        "open_count": len(open_rows),
        "missing_open_price_count": sum(1 for row in open_rows if row.get("open_price_missing")),
        "closed_missing_pnl": len(closed) - len(closed_values),
        "closed_pnl": round(sum(closed_values), 2),
        "open_mtm": round(sum(open_mtm_values), 2),
        "open_realized_pnl": round(sum(open_realized_values), 2),
        "total_pnl": round(sum(mtm_values), 2),
        "realized_pf": _pf(closed_values),
        "mtm_pf": _pf(mtm_values),
        "realized_gross_profit": realized_profit,
        "realized_gross_loss": realized_loss,
        "mtm_gross_profit": mtm_profit,
        "mtm_gross_loss": mtm_loss,
        "cost_basis": round(sum(_safe_float(row.get("cost_basis")) for row in rows), 2),
    }


def _group(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field) or "unknown")].append(row)

    output = []
    for value, group_rows in sorted(grouped.items()):
        item = _summarize(group_rows)
        item["value"] = value
        output.append(item)
    return sorted(output, key=lambda item: (item["total_pnl"], item["orders"]), reverse=True)


def _top_rows(rows: list[dict[str, Any]], *, reverse: bool) -> list[dict[str, Any]]:
    scored = [row for row in rows if row.get("row_pnl") is not None]
    scored.sort(key=lambda row: float(row["row_pnl"]), reverse=reverse)
    output = []
    for row in scored[:10]:
        output.append(
            {
                "city": row.get("city"),
                "market_date": row.get("market_date"),
                "side": row.get("side"),
                "bucket": row.get("bucket"),
                "strategy_label": row.get("d0_xgb_strategy_label"),
                "tp_state": row.get("tp_state"),
                "status": row.get("status"),
                "pnl": round(float(row["row_pnl"]), 2),
            }
        )
    return output


def _label_coverage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    label_counts: dict[str, int] = defaultdict(int)
    missing = 0
    for row in rows:
        label = str(row.get("d0_xgb_strategy_label") or "missing_router_label")
        label_counts[label] += 1
        if label == "missing_router_label":
            missing += 1
    return {
        "orders": len(rows),
        "labeled_count": len(rows) - missing,
        "missing_count": missing,
        "label_counts": dict(sorted(label_counts.items())),
    }


def _router_size_impact(rows: list[dict[str, Any]]) -> dict[str, Any]:
    reduced = []
    actual_pnl = 0.0
    simulated_pnl = 0.0
    estimated_without_router_pnl = 0.0
    actual_cost = 0.0
    simulated_cost = 0.0
    estimated_without_router_cost = 0.0
    persisted_size_rows = 0
    stale_size_rows = 0
    for row in rows:
        row_pnl = row.get("row_pnl")
        if row_pnl is None:
            continue
        multiplier = _safe_float(row.get("d0_xgb_size_multiplier"))
        if multiplier <= 0:
            multiplier = 1.0
        order_size = _finite_float_or_none(row.get("order_size_usd"))
        post_router_size = _finite_float_or_none(row.get("d0_xgb_post_router_size_usd"))
        cost = (
            order_size
            if order_size is not None and order_size > 0
            else post_router_size
            if post_router_size is not None and post_router_size > 0
            else _safe_float(row.get("cost_basis"))
        )
        pnl = _safe_float(row_pnl)
        pre_router_size = _finite_float_or_none(row.get("d0_xgb_pre_router_size_usd"))
        actual_cost += cost
        actual_pnl += pnl
        if (
            pre_router_size is not None
            and post_router_size is not None
            and post_router_size > 0
            and (
                order_size is None
                or abs(order_size - post_router_size) <= max(0.01, abs(post_router_size) * 0.02)
            )
        ):
            persisted_size_rows += 1
            scale = pre_router_size / post_router_size
            estimated_without_router_cost += cost * scale
            estimated_without_router_pnl += pnl * scale
            simulated_cost += cost
            simulated_pnl += pnl
        else:
            if pre_router_size is not None and post_router_size is not None:
                stale_size_rows += 1
            estimated_without_router_cost += cost
            estimated_without_router_pnl += pnl
            simulated_cost += cost * multiplier
            simulated_pnl += pnl * multiplier
        if multiplier < 1.0 or (
            pre_router_size is not None
            and post_router_size is not None
            and pre_router_size > post_router_size
        ):
            reduced.append(row)
    return {
        "reduced_size_candidate_count": len(reduced),
        "persisted_size_count": persisted_size_rows,
        "stale_or_unmatched_size_count": stale_size_rows,
        "actual_cost_basis": round(actual_cost, 2),
        "estimated_without_router_cost_basis": round(estimated_without_router_cost, 2),
        "simulated_router_cost_basis": round(simulated_cost, 2),
        "actual_total_pnl": round(actual_pnl, 2),
        "estimated_without_router_total_pnl": round(estimated_without_router_pnl, 2),
        "simulated_router_total_pnl": round(simulated_pnl, 2),
        "router_saved_pnl": round(actual_pnl - estimated_without_router_pnl, 2),
        "simulated_pnl_delta": round(simulated_pnl - actual_pnl, 2),
    }


def _tp_breakdown(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get("d0_xgb_strategy_label") or "missing_router_label")].append(row)
    output = []
    for label, group_rows in sorted(grouped.items()):
        output.append(
            {
                "value": label,
                "orders": len(group_rows),
                "triggered": sum(
                    _safe_int(row.get("tp_live_trigger_count")) or 0 for row in group_rows
                ),
                "sell_submitted": sum(
                    _safe_int(row.get("tp_live_sell_attempt_count")) or 0 for row in group_rows
                ),
                "sell_posted": sum(
                    _safe_int(row.get("tp_live_posted_sell_count")) or 0 for row in group_rows
                ),
                "sell_filled": sum(
                    _safe_int(row.get("tp_live_filled_sell_count")) or 0 for row in group_rows
                ),
                "sell_rejected": sum(
                    _safe_int(row.get("tp_live_rejected_sell_count")) or 0 for row in group_rows
                ),
                "sell_cancelled": sum(
                    _safe_int(row.get("tp_live_cancelled_sell_count")) or 0 for row in group_rows
                ),
                "blocked": sum(
                    _safe_int(row.get("tp_live_blocked_count")) or 0 for row in group_rows
                ),
            }
        )
    return sorted(
        output,
        key=lambda item: (item["sell_filled"], item["sell_posted"], item["orders"]),
        reverse=True,
    )


def _empty_report(
    *,
    current_time: datetime,
    mode: str,
    hours: int,
    schema_warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "generated_at": current_time.isoformat(),
        "mode": mode,
        "hours": hours,
        "schema_warnings": schema_warnings or [],
        "summary": _summarize([]),
        "by_strategy_label": [],
        "by_side": [],
        "by_source": [],
        "by_edge_bucket": [],
        "by_price_tier": [],
        "by_local_hour": [],
        "by_hours_to_peak": [],
        "by_tp_state": [],
        "by_city": [],
        "top_gainers": [],
        "top_losers": [],
        "router_label_coverage": _label_coverage([]),
        "router_size_impact": _router_size_impact([]),
        "tp_breakdown_by_strategy_label": [],
    }


def _tp_order_rollup_sql(order_columns: set[str]) -> str:
    required = {"source_position_id", "order_action", "status"}
    if not required.issubset(order_columns):
        return """
            LEFT JOIN (
                SELECT NULL AS position_id,
                       0 AS tp_live_sell_attempt_count,
                       0 AS tp_live_posted_sell_count,
                       0 AS tp_live_filled_sell_count,
                       0 AS tp_live_cancelled_sell_count,
                       0 AS tp_live_rejected_sell_count
                WHERE 0
            ) tp ON tp.position_id = p.id
        """
    mode_filter = "AND LOWER(COALESCE(o.mode, '')) = 'live'" if "mode" in order_columns else ""
    exit_reason_filter = (
        "AND (o.exit_reason IN ({}) OR o.exit_reason IS NULL)".format(
            ", ".join(repr(reason) for reason in TP_EXIT_REASONS)
        )
        if "exit_reason" in order_columns
        else ""
    )
    status_expr = "LOWER(COALESCE(o.status, ''))"
    clob_proof_expr = _tp_clob_identity_expr(order_columns, "o")
    active_statuses = ", ".join(repr(status) for status in ACTIVE_SELL_STATUSES)
    filled_statuses = ", ".join(repr(status) for status in SELL_FILLED_STATUSES)
    return f"""
        LEFT JOIN (
            SELECT
                o.source_position_id AS position_id,
                SUM(CASE WHEN UPPER(COALESCE(o.order_action, '')) = 'SELL' {mode_filter}
                    THEN 1 ELSE 0 END) AS tp_live_sell_attempt_count,
                SUM(CASE WHEN UPPER(COALESCE(o.order_action, '')) = 'SELL' {mode_filter}
                              AND {clob_proof_expr}
                              AND {status_expr} IN ({active_statuses})
                    THEN 1 ELSE 0 END) AS tp_live_posted_sell_count,
                SUM(CASE WHEN UPPER(COALESCE(o.order_action, '')) = 'SELL' {mode_filter}
                              AND {clob_proof_expr}
                              AND {status_expr} IN ({filled_statuses})
                    THEN 1 ELSE 0 END) AS tp_live_filled_sell_count,
                SUM(CASE WHEN UPPER(COALESCE(o.order_action, '')) = 'SELL' {mode_filter}
                              AND {clob_proof_expr}
                              AND {status_expr} IN ('cancelled', 'canceled')
                    THEN 1 ELSE 0 END) AS tp_live_cancelled_sell_count,
                SUM(CASE WHEN UPPER(COALESCE(o.order_action, '')) = 'SELL' {mode_filter}
                              AND {status_expr} = 'rejected'
                    THEN 1 ELSE 0 END) AS tp_live_rejected_sell_count
            FROM v2_orders o
            WHERE UPPER(COALESCE(o.order_action, '')) = 'SELL'
              AND o.source_position_id IS NOT NULL
              {exit_reason_filter}
            GROUP BY o.source_position_id
        ) tp ON tp.position_id = p.id
    """


def _tp_event_rollup_sql(event_columns: set[str]) -> str:
    required = {"position_id", "event_type"}
    if not required.issubset(event_columns):
        return """
            LEFT JOIN (
                SELECT NULL AS position_id,
                       0 AS tp_live_trigger_count,
                       0 AS tp_live_blocked_count
                WHERE 0
            ) tpe ON tpe.position_id = p.id
        """
    mode_filter = "AND LOWER(COALESCE(e.mode, '')) = 'live'" if "mode" in event_columns else ""
    exit_reason_filter = (
        "AND (e.exit_reason IN ({}) OR e.exit_reason IS NULL)".format(
            ", ".join(repr(reason) for reason in TP_EXIT_REASONS)
        )
        if "exit_reason" in event_columns
        else ""
    )
    return f"""
        LEFT JOIN (
            SELECT
                e.position_id AS position_id,
                SUM(CASE WHEN e.event_type IN ('activation', 'exit_attempt', 'exit_order')
                              {mode_filter} {exit_reason_filter}
                    THEN 1 ELSE 0 END) AS tp_live_trigger_count,
                SUM(CASE WHEN e.event_type = 'exit_blocked'
                              {mode_filter} {exit_reason_filter}
                    THEN 1 ELSE 0 END) AS tp_live_blocked_count
            FROM v2_tp_events e
            GROUP BY e.position_id
        ) tpe ON tpe.position_id = p.id
    """


def _load_rows(
    conn: sqlite3.Connection,
    *,
    mode: str,
    cutoff: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    position_columns = _columns(conn, "v2_positions")
    order_columns = _columns(conn, "v2_orders")
    event_columns = _columns(conn, "v2_tp_events")
    required_position_columns = {"id", "order_id", "mode", "status", "created_at"}
    required_order_columns = {"id", "signal_source", "lead_hours"}
    missing_position = sorted(required_position_columns - position_columns)
    missing_order = sorted(required_order_columns - order_columns)
    schema_warnings = []
    if missing_position:
        schema_warnings.append("missing v2_positions columns: " + ", ".join(missing_position))
    if missing_order:
        schema_warnings.append("missing v2_orders columns: " + ", ".join(missing_order))
    if schema_warnings:
        return [], schema_warnings

    created_sources = []
    if "created_at" in position_columns:
        created_sources.append("p.created_at")
    if "created_at" in order_columns:
        created_sources.append("o.created_at")
    created_expr = _created_utc_expr(created_sources)
    terminal_sources = []
    if "exit_ts" in position_columns:
        terminal_sources.append("p.exit_ts")
    if "updated_at" in position_columns:
        terminal_sources.append("p.updated_at")
    if "updated_at" in order_columns:
        terminal_sources.append("o.updated_at")
    terminal_sources.extend(created_sources)
    terminal_expr = _created_utc_expr(terminal_sources)
    status_expr = "LOWER(COALESCE(p.status, ''))"
    terminal_statuses = ", ".join(repr(status) for status in sorted(POSITION_TERMINAL_STATUSES))
    order_action_expr = (
        "COALESCE(o.order_action, 'BUY')" if "order_action" in order_columns else "'BUY'"
    )
    if "execution_algo" not in order_columns:
        schema_warnings.append("missing v2_orders columns: execution_algo")
        return [], schema_warnings
    tp_order_rollup = _tp_order_rollup_sql(order_columns)
    tp_event_rollup = _tp_event_rollup_sql(event_columns)

    rows = conn.execute(
        f"""
        SELECT
            p.id AS position_id,
            p.order_id,
            {_select_expr(position_columns, "p", "status")},
            {_select_expr(position_columns, "p", "mode")},
            {_coalesce_expr("city", ((order_columns, "o", "city"), (position_columns, "p", "city")))},
            {_coalesce_expr("market_date", ((order_columns, "o", "market_date"), (position_columns, "p", "market_date")))},
            {_coalesce_expr("bucket", ((order_columns, "o", "bucket"), (position_columns, "p", "bucket")))},
            {_coalesce_expr("side", ((order_columns, "o", "side"), (position_columns, "p", "side")))},
            {_select_expr(position_columns, "p", "entry_price")},
            {_select_expr(position_columns, "p", "shares")},
            {_select_expr(position_columns, "p", "cost_basis", default="0")},
            {_select_expr(position_columns, "p", "pnl")},
            {_select_expr(position_columns, "p", "exit_strategy")},
            p.created_at,
            {_select_expr(order_columns, "o", "size_usd", "order_size_usd")},
            o.signal_source,
            {_select_expr(order_columns, "o", "model_variant", default="'unknown'")},
            o.lead_hours,
            {_select_expr(order_columns, "o", "price", "order_price")},
            {_select_expr(order_columns, "o", "edge")},
            {_select_expr(order_columns, "o", "local_hour")},
            {_select_expr(order_columns, "o", "hours_to_peak")},
            {_select_expr(order_columns, "o", "observed_max_source", default="'unknown'")},
            {_select_expr(order_columns, "o", "observed_max_age_min")},
            {_select_expr(order_columns, "o", "condition_id")},
            {_coalesce_expr("clob_token_id", ((position_columns, "p", "clob_token_id"), (order_columns, "o", "clob_token_id")))},
            {_select_expr(order_columns, "o", "d0_xgb_strategy_label", default="'missing_router_label'")},
            {_select_expr(order_columns, "o", "d0_xgb_strategy_reasons")},
            {_select_expr(order_columns, "o", "d0_xgb_size_multiplier")},
            {_select_expr(order_columns, "o", "d0_xgb_router_version")},
            {_select_expr(order_columns, "o", "d0_xgb_pre_router_size_usd")},
            {_select_expr(order_columns, "o", "d0_xgb_post_router_size_usd")},
            COALESCE(tp.tp_live_sell_attempt_count, 0) AS tp_live_sell_attempt_count,
            COALESCE(tp.tp_live_posted_sell_count, 0) AS tp_live_posted_sell_count,
            COALESCE(tp.tp_live_filled_sell_count, 0) AS tp_live_filled_sell_count,
            COALESCE(tp.tp_live_cancelled_sell_count, 0) AS tp_live_cancelled_sell_count,
            COALESCE(tp.tp_live_rejected_sell_count, 0) AS tp_live_rejected_sell_count,
            COALESCE(tpe.tp_live_trigger_count, 0) AS tp_live_trigger_count,
            COALESCE(tpe.tp_live_blocked_count, 0) AS tp_live_blocked_count
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        {tp_order_rollup}
        {tp_event_rollup}
        WHERE p.mode = ?
          AND LOWER(COALESCE(o.signal_source, '')) = 'xgb'
          AND o.lead_hours = 0
          AND o.execution_algo = ?
          AND UPPER({order_action_expr}) = 'BUY'
          AND (
              {status_expr} = 'open'
              OR ({status_expr} IN ({terminal_statuses}) AND {terminal_expr} >= datetime(?))
              OR (
                  {status_expr} NOT IN ('open', {terminal_statuses})
                  AND {created_expr} >= datetime(?)
              )
          )
        ORDER BY p.created_at ASC, p.id ASC
        """,
        [
            mode,
            v2cfg.V2_D0_XGB_ALGO_NAME,
            cutoff.strftime("%Y-%m-%d %H:%M:%S"),
            cutoff.strftime("%Y-%m-%d %H:%M:%S"),
        ],
    ).fetchall()
    return [dict(row) for row in rows], schema_warnings


def _classify_tp_state(row: dict[str, Any]) -> str:
    if (_safe_int(row.get("tp_live_filled_sell_count")) or 0) > 0:
        return "SELL_FILLED"
    if (_safe_int(row.get("tp_live_posted_sell_count")) or 0) > 0:
        return "SELL_POSTED"
    if (_safe_int(row.get("tp_live_rejected_sell_count")) or 0) > 0:
        return "SELL_REJECTED"
    if (_safe_int(row.get("tp_live_cancelled_sell_count")) or 0) > 0:
        return "SELL_CANCELLED"
    if (_safe_int(row.get("tp_live_blocked_count")) or 0) > 0:
        return "TP_BLOCKED"
    if (_safe_int(row.get("tp_live_sell_attempt_count")) or 0) > 0:
        return "SELL_SUBMITTED"
    if (_safe_int(row.get("tp_live_trigger_count")) or 0) > 0:
        return "TP_TRIGGERED"
    return str(row.get("exit_strategy") or "unknown")


def _classify_rows(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    price_cache: dict[tuple[str, str], float | None] = {}
    for row in rows:
        price = (
            row.get("order_price") if row.get("order_price") is not None else row.get("entry_price")
        )
        row["side"] = str(row.get("side") or "unknown").upper()
        row["observed_max_source"] = str(row.get("observed_max_source") or "unknown")
        row["d0_xgb_strategy_label"] = str(
            row.get("d0_xgb_strategy_label") or "missing_router_label"
        )
        row["price_tier"] = _price_tier(price)
        row["edge_bucket"] = _edge_bucket(row.get("edge"))
        row["tp_state"] = _classify_tp_state(row)
        local_hour = _safe_int(row.get("local_hour"))
        row["local_hour_bucket"] = str(local_hour) if local_hour is not None else "unknown"
        row["hours_to_peak_bucket"] = _hours_to_peak_bucket(row.get("hours_to_peak"))
        if str(row.get("status") or "").lower() != "open":
            row["open_price_missing"] = False
            row["open_mtm"] = None
            row["row_pnl"] = _safe_float(row.get("pnl")) if row.get("pnl") is not None else None
            continue
        yes_price = _latest_yes_price(
            conn,
            condition_id=row.get("condition_id"),
            token_id=row.get("clob_token_id"),
            cache=price_cache,
        )
        value = _open_value(row["side"], _safe_float(row.get("shares")), yes_price)
        if value is None:
            row["open_price_missing"] = True
            row["open_mtm"] = None
            row["row_pnl"] = _safe_float(row.get("pnl")) if row.get("pnl") is not None else None
            continue
        row["open_price_missing"] = False
        row["open_mtm"] = value - _safe_float(row.get("cost_basis"))
        row["row_pnl"] = row["open_mtm"] + _safe_float(row.get("pnl"))


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    current_time = _parse_now(now)
    previous_row_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows, schema_warnings = _load_rows(
            conn,
            mode=mode,
            cutoff=current_time - timedelta(hours=hours),
        )
        if not rows:
            return _empty_report(
                current_time=current_time,
                mode=mode,
                hours=hours,
                schema_warnings=schema_warnings,
            )
        _classify_rows(conn, rows)
        return {
            "generated_at": current_time.isoformat(),
            "mode": mode,
            "hours": hours,
            "schema_warnings": schema_warnings,
            "summary": _summarize(rows),
            "by_strategy_label": _group(rows, "d0_xgb_strategy_label"),
            "by_side": _group(rows, "side"),
            "by_source": _group(rows, "observed_max_source"),
            "by_edge_bucket": _group(rows, "edge_bucket"),
            "by_price_tier": _group(rows, "price_tier"),
            "by_local_hour": _group(rows, "local_hour_bucket"),
            "by_hours_to_peak": _group(rows, "hours_to_peak_bucket"),
            "by_tp_state": _group(rows, "tp_state"),
            "by_city": _group(rows, "city"),
            "top_gainers": _top_rows(rows, reverse=True),
            "top_losers": _top_rows(rows, reverse=False),
            "router_label_coverage": _label_coverage(rows),
            "router_size_impact": _router_size_impact(rows),
            "tp_breakdown_by_strategy_label": _tp_breakdown(rows),
        }
    finally:
        conn.row_factory = previous_row_factory


def build_report(*, mode: str, hours: int, now: datetime | str | None = None) -> dict[str, Any]:
    conn = get_conn("trading")
    try:
        return build_report_from_conn(conn, mode=mode, hours=hours, now=now)
    finally:
        conn.close()


def _fmt_money(value: Any) -> str:
    return f"${_safe_float(value):+,.2f}"


def _fmt_pf(value: Any) -> str:
    if value is None:
        return "n/a"
    if value == "inf":
        return "inf"
    return f"{float(value):.3f}"


def _table(title: str, rows: list[dict[str, Any]]) -> list[str]:
    output = [
        f"## {title}",
        "",
        "| Segment | Orders | Closed | Open | Missing Open Px | Closed PnL | Open MTM | Total PnL | Realized PF | MTM PF |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        output.append(
            "| {value} | {orders} | {closed} | {open_} | {missing} | {closed_pnl} | {open_mtm} | {total_pnl} | {realized_pf} | {mtm_pf} |".format(
                value=row.get("value"),
                orders=row.get("orders", 0),
                closed=row.get("closed_count", 0),
                open_=row.get("open_count", 0),
                missing=row.get("missing_open_price_count", 0),
                closed_pnl=_fmt_money(row.get("closed_pnl")),
                open_mtm=_fmt_money(row.get("open_mtm")),
                total_pnl=_fmt_money(row.get("total_pnl")),
                realized_pf=_fmt_pf(row.get("realized_pf")),
                mtm_pf=_fmt_pf(row.get("mtm_pf")),
            )
        )
    output.append("")
    return output


def _router_label_coverage_table(coverage: dict[str, Any]) -> list[str]:
    lines = [
        "## Router Label Coverage",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| orders | {coverage.get('orders', 0)} |",
        f"| labeled_count | {coverage.get('labeled_count', 0)} |",
        f"| missing_count | {coverage.get('missing_count', 0)} |",
        "",
        "| Label | Count |",
        "|---|---:|",
    ]
    for label, count in sorted((coverage.get("label_counts") or {}).items()):
        lines.append(f"| {label} | {count} |")
    lines.append("")
    return lines


def _router_size_impact_table(impact: dict[str, Any]) -> list[str]:
    return [
        "## Router Size Impact",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| reduced_size_candidate_count | {impact.get('reduced_size_candidate_count', 0)} |",
        f"| persisted_size_count | {impact.get('persisted_size_count', 0)} |",
        f"| stale_or_unmatched_size_count | {impact.get('stale_or_unmatched_size_count', 0)} |",
        f"| actual_cost_basis | {_fmt_money(impact.get('actual_cost_basis'))} |",
        f"| estimated_without_router_cost_basis | {_fmt_money(impact.get('estimated_without_router_cost_basis'))} |",
        f"| simulated_router_cost_basis | {_fmt_money(impact.get('simulated_router_cost_basis'))} |",
        f"| actual_total_pnl | {_fmt_money(impact.get('actual_total_pnl'))} |",
        f"| estimated_without_router_total_pnl | {_fmt_money(impact.get('estimated_without_router_total_pnl'))} |",
        f"| simulated_router_total_pnl | {_fmt_money(impact.get('simulated_router_total_pnl'))} |",
        f"| router_saved_pnl | {_fmt_money(impact.get('router_saved_pnl'))} |",
        f"| simulated_pnl_delta | {_fmt_money(impact.get('simulated_pnl_delta'))} |",
        "",
    ]


def _top_rows_table(title: str, rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        f"## {title}",
        "",
        "| City | Date | Side | Bucket | Strategy | TP State | Status | PnL |",
        "|---|---|---|---|---|---|---|---:|",
    ]
    for row in rows:
        lines.append(
            "| {city} | {date} | {side} | {bucket} | {strategy} | {tp_state} | {status} | {pnl} |".format(
                city=row.get("city"),
                date=row.get("market_date"),
                side=row.get("side"),
                bucket=row.get("bucket"),
                strategy=row.get("strategy_label"),
                tp_state=row.get("tp_state"),
                status=row.get("status"),
                pnl=_fmt_money(row.get("pnl")),
            )
        )
    lines.append("")
    return lines


def _tp_breakdown_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "## TP Breakdown By Strategy Label",
        "",
        "| Strategy | Orders | Triggered | Sell Submitted | Sell Posted | Sell Filled | Sell Rejected | Sell Cancelled | Blocked |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            "| {value} | {orders} | {triggered} | {submitted} | {posted} | {filled} | {rejected} | {cancelled} | {blocked} |".format(
                value=row.get("value"),
                orders=row.get("orders", 0),
                triggered=row.get("triggered", 0),
                submitted=row.get("sell_submitted", 0),
                posted=row.get("sell_posted", 0),
                filled=row.get("sell_filled", 0),
                rejected=row.get("sell_rejected", 0),
                cancelled=row.get("sell_cancelled", 0),
                blocked=row.get("blocked", 0),
            )
        )
    lines.append("")
    return lines


def format_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# D0 XGB Strategy Router",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| generated_at | {report['generated_at']} |",
        f"| mode | {report['mode']} |",
        f"| hours | {report['hours']} |",
        f"| orders | {summary['orders']} |",
        f"| closed | {summary['closed_count']} |",
        f"| open | {summary['open_count']} |",
        f"| closed_pnl | {_fmt_money(summary['closed_pnl'])} |",
        f"| open_mtm | {_fmt_money(summary['open_mtm'])} |",
        f"| total_pnl | {_fmt_money(summary['total_pnl'])} |",
        f"| realized_pf | {_fmt_pf(summary['realized_pf'])} |",
        f"| mtm_pf | {_fmt_pf(summary['mtm_pf'])} |",
        f"| missing_open_price_count | {summary['missing_open_price_count']} |",
        f"| closed_missing_pnl | {summary['closed_missing_pnl']} |",
        "",
    ]
    if report.get("schema_warnings"):
        lines.extend(["## Schema Warnings", ""])
        lines.extend(f"- {warning}" for warning in report["schema_warnings"])
        lines.append("")
    lines.extend(_router_label_coverage_table(report["router_label_coverage"]))
    lines.extend(_router_size_impact_table(report["router_size_impact"]))
    lines.extend(_top_rows_table("Top Gainers", report["top_gainers"]))
    lines.extend(_top_rows_table("Top Losers", report["top_losers"]))
    lines.extend(_tp_breakdown_table(report["tp_breakdown_by_strategy_label"]))
    lines.extend(_table("By Strategy Label", report["by_strategy_label"]))
    lines.extend(_table("By Side", report["by_side"]))
    lines.extend(_table("By Source", report["by_source"]))
    lines.extend(_table("By Edge Bucket", report["by_edge_bucket"]))
    lines.extend(_table("By Price Tier", report["by_price_tier"]))
    lines.extend(_table("By Local Hour", report["by_local_hour"]))
    lines.extend(_table("By Hours To Peak", report["by_hours_to_peak"]))
    lines.extend(_table("By TP State", report["by_tp_state"]))
    lines.extend(_table("By City", report["by_city"][:25]))
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report live D0 XGB strategy-router performance.")
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=("json", "md"), default="md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = build_report(mode=args.mode, hours=args.hours)
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
