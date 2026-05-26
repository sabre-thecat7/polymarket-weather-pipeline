from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402

GROUPS = ("side", "observed_max_source", "exit_strategy", "edge_bucket", "price_tier", "city")
TERMINAL_POSITION_STATUSES = frozenset({"closed", "resolved", "settled"})
FILLED_EXIT_ORDER_STATUSES = frozenset({"filled", "partial", "closed", "resolved", "settled"})
LIVE_FIXED_TP_STRATEGIES = ("d0_xgb_yes_lotto_fixed_tp", "d0_xgb_no_fixed_tp")
LIVE_FIXED_TP_EVENT_TYPES = ("activation", "exit_attempt", "exit_order")
LIVE_FIXED_TP_EXIT_REASONS = ("tp_fixed_harvest", "tp_trailing", "tp_live_verification")
LIVE_FIXED_TP_CLOB_PROOF_STATUSES = (
    "acked",
    "partial",
    "filled",
    "closed",
)
LIVE_FIXED_TP_POSTED_STATUSES = ("acked", "partial")
LIVE_FIXED_TP_FILLED_STATUSES = ("filled", "closed", "resolved", "settled")
LIVE_FIXED_TP_BLOCKED_MIN_SHARES = "blocked:min_shares"
LIVE_FIXED_TP_BLOCKED_MISSING_PRICE = "blocked:missing_price"
LIVE_FIXED_TP_BLOCKED_SUBMIT_FAILED = "blocked:submit_returned_none"
LIVE_FIXED_TP_BLOCKED_MISSING_TOKEN = "blocked:missing_token_id"
LIVE_FIXED_TP_BLOCKED_PRICE_ABOVE_MAX = "blocked:price_above_max"
LIVE_FIXED_TP_BLOCKED_EXECUTION_GATE = "blocked:execution_gate"
LIVE_FIXED_TP_BLOCKED_MISSING_BID = "blocked:missing_bid"
LIVE_FIXED_TP_BLOCKED_CLOB_NOT_VISIBLE = "blocked:clob_not_visible"
LIVE_FIXED_TP_BLOCKED_CLOB_STATUS_PREFIX = "blocked:clob_status:"


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _now(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return (
            value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        )
    parsed = _parse_ts(value)
    if parsed is None:
        raise ValueError(f"Invalid now timestamp: {value}")
    return parsed


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _optional_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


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


def _variant_expr(columns: set[str]) -> str:
    parts = []
    if "variant" in columns:
        parts.append("o.variant")
    if "model_variant" in columns:
        parts.append("o.model_variant")
    if not parts:
        return "'xgb_base'"
    return f"COALESCE({', '.join(parts)}, 'xgb_base')"


def _pf(pnl_values: list[float]) -> float | None:
    gains = sum(v for v in pnl_values if v > 0)
    losses = -sum(v for v in pnl_values if v < 0)
    if losses <= 0:
        return 999.0 if gains > 0 else None
    return round(gains / losses, 3)


def _quoted(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _event_rollup_sql(event_columns: set[str]) -> str | None:
    if not {"position_id", "exit_reason"}.issubset(event_columns):
        return None
    event_type_filter = "AND event_type = 'exit_order'" if "event_type" in event_columns else ""
    current_price = (
        "MAX(CASE WHEN exit_reason = 'tp_fixed_harvest' THEN current_price END)"
        if "current_price" in event_columns
        else "NULL"
    )
    take_pct = (
        "MAX(CASE WHEN exit_reason = 'tp_fixed_harvest' THEN take_pct END)"
        if "take_pct" in event_columns
        else "NULL"
    )
    return f"""
        LEFT JOIN (
            SELECT
                position_id,
                COUNT(CASE WHEN exit_reason = 'tp_fixed_harvest' {event_type_filter} THEN 1 END)
                    AS fixed_tp_signal_events,
                {current_price} AS fixed_tp_price,
                {take_pct} AS fixed_tp_take_pct
            FROM v2_tp_events
            GROUP BY position_id
        ) e ON e.position_id = p.id
    """


def _exit_order_rollup_sql(order_columns: set[str], fill_columns: set[str]) -> str | None:
    required = {"source_position_id", "exit_reason", "order_action", "status"}
    if not required.issubset(order_columns):
        return None
    if {"order_id", "shares_filled"}.issubset(fill_columns):
        return """
            LEFT JOIN (
                SELECT
                    o.source_position_id AS position_id,
                    COUNT(
                        DISTINCT CASE
                            WHEN o.exit_reason = 'tp_fixed_harvest'
                             AND UPPER(COALESCE(o.order_action, '')) = 'SELL'
                            THEN o.id
                        END
                    ) AS fixed_tp_order_events,
                    COUNT(
                        DISTINCT CASE
                            WHEN o.exit_reason = 'tp_fixed_harvest'
                             AND UPPER(COALESCE(o.order_action, '')) = 'SELL'
                             AND COALESCE(f.shares_filled, 0) > 0
                            THEN o.id
                        END
                    ) AS fixed_tp_filled_exit_count
                FROM v2_orders o
                LEFT JOIN v2_fills f ON f.order_id = o.id
                WHERE o.source_position_id IS NOT NULL
                GROUP BY o.source_position_id
            ) xo ON xo.position_id = p.id
        """
    statuses = ", ".join(f"'{status}'" for status in sorted(FILLED_EXIT_ORDER_STATUSES))
    return f"""
        LEFT JOIN (
            SELECT
                source_position_id AS position_id,
                COUNT(
                    CASE
                        WHEN exit_reason = 'tp_fixed_harvest'
                         AND UPPER(COALESCE(order_action, '')) = 'SELL'
                        THEN 1
                    END
                ) AS fixed_tp_order_events,
                COUNT(
                    CASE
                        WHEN exit_reason = 'tp_fixed_harvest'
                         AND UPPER(COALESCE(order_action, '')) = 'SELL'
                         AND LOWER(COALESCE(status, '')) IN ({statuses})
                        THEN 1
                    END
                ) AS fixed_tp_filled_exit_count
            FROM v2_orders
            WHERE source_position_id IS NOT NULL
            GROUP BY source_position_id
        ) xo ON xo.position_id = p.id
    """


def _entry_fill_rollup_sql(fill_columns: set[str]) -> str | None:
    if not {"order_id", "shares_filled", "fill_price"}.issubset(fill_columns):
        return None
    return """
        LEFT JOIN (
            SELECT
                order_id,
                SUM(COALESCE(shares_filled, 0)) AS entry_filled_shares,
                SUM(COALESCE(shares_filled, 0) * COALESCE(fill_price, 0)) AS entry_filled_cost
            FROM v2_fills
            GROUP BY order_id
        ) ef ON ef.order_id = o.id
    """


def _missed_fixed_tp_rows(
    conn: sqlite3.Connection,
    *,
    hours: int,
    mode: str,
    now: datetime | str | None,
    limit: int | None = 50,
) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    position_columns = _columns(conn, "v2_positions")
    required_position_columns = {
        "id",
        "city",
        "market_date",
        "bucket",
        "side",
        "entry_price",
        "shares",
        "cost_basis",
        "exit_strategy",
        "status",
        "mode",
        "created_at",
        "tp_activation",
        "tp_activated",
        "trail_peak",
    }
    if not required_position_columns.issubset(position_columns):
        return []

    order_columns = _columns(conn, "v2_orders")
    event_columns = _columns(conn, "v2_tp_events")
    since = (_now(now) - timedelta(hours=hours)).isoformat()

    if {"source_position_id", "order_action", "status"}.issubset(order_columns):
        statuses = ", ".join(f"'{status}'" for status in sorted(FILLED_EXIT_ORDER_STATUSES))
        sell_counts_sql = f"""
            SELECT
                source_position_id AS position_id,
                COUNT(*) AS sell_orders,
                SUM(
                    CASE
                        WHEN LOWER(COALESCE(status, '')) IN ({statuses})
                        THEN 1 ELSE 0
                    END
                ) AS filled_sell_orders
            FROM v2_orders
            WHERE UPPER(COALESCE(order_action, '')) = 'SELL'
              AND source_position_id IS NOT NULL
            GROUP BY source_position_id
        """
    else:
        sell_counts_sql = """
            SELECT
                NULL AS position_id,
                0 AS sell_orders,
                0 AS filled_sell_orders
            WHERE 0
        """

    if "position_id" in event_columns:
        peak_parts = []
        if "peak_price" in event_columns:
            peak_parts.append("peak_price")
        if "current_price" in event_columns:
            peak_parts.append("current_price")
        if len(peak_parts) > 1:
            event_peak_expr = f"MAX(COALESCE({', '.join(peak_parts)}))"
        elif peak_parts:
            event_peak_expr = f"MAX({peak_parts[0]})"
        else:
            event_peak_expr = "NULL"
        if "event_type" in event_columns:
            activated_event_expr = "MAX(CASE WHEN event_type = 'activation' THEN 1 ELSE 0 END)"
            trigger_ts_expr = (
                "MAX(CASE WHEN event_type IN ('activation', 'peak') THEN ts ELSE NULL END)"
                if "ts" in event_columns
                else "NULL"
            )
        else:
            activated_event_expr = "0"
            trigger_ts_expr = "MAX(ts)" if "ts" in event_columns else "NULL"
        event_peaks_sql = f"""
            SELECT
                position_id,
                {event_peak_expr} AS event_peak,
                {activated_event_expr} AS activated_event,
                {trigger_ts_expr} AS trigger_ts
            FROM v2_tp_events
            GROUP BY position_id
        """
    else:
        event_peaks_sql = """
            SELECT
                NULL AS position_id,
                NULL AS event_peak,
                0 AS activated_event,
                NULL AS trigger_ts
            WHERE 0
        """

    limit_clause = "" if limit is None else "LIMIT ?"
    params: list[Any] = [mode, since, since]
    if limit is not None:
        params.append(limit)

    rows = conn.execute(
        f"""
        WITH sell_counts AS (
            {sell_counts_sql}
        ),
        event_peaks AS (
            {event_peaks_sql}
        )
        SELECT
            p.id AS position_id,
            p.city,
            p.market_date,
            p.bucket,
            p.side,
            p.entry_price,
            p.shares,
            p.cost_basis,
            p.exit_strategy,
            p.tp_activation,
            ROUND(p.entry_price * p.tp_activation, 4) AS trigger_price,
            MAX(COALESCE(p.trail_peak, 0), COALESCE(e.event_peak, 0)) AS peak_price,
            COALESCE(s.sell_orders, 0) AS sell_orders,
            COALESCE(s.filled_sell_orders, 0) AS filled_sell_orders
        FROM v2_positions p
        LEFT JOIN sell_counts s ON s.position_id = p.id
        LEFT JOIN event_peaks e ON e.position_id = p.id
        WHERE p.mode = ?
          AND LOWER(COALESCE(p.status, '')) = 'open'
          AND (
              (e.trigger_ts IS NOT NULL AND e.trigger_ts >= ?)
              OR (e.trigger_ts IS NULL AND p.created_at >= ?)
          )
          AND p.exit_strategy IN ('d0_xgb_yes_lotto_fixed_tp', 'd0_xgb_no_fixed_tp')
          AND p.tp_activation IS NOT NULL
          AND (COALESCE(p.tp_activated, 0) = 1 OR COALESCE(e.activated_event, 0) = 1)
          AND MAX(COALESCE(p.trail_peak, 0), COALESCE(e.event_peak, 0))
              >= (p.entry_price * p.tp_activation)
          AND COALESCE(s.sell_orders, 0) = 0
        ORDER BY p.created_at DESC, p.id DESC
        {limit_clause}
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def _live_fixed_tp_proof_metrics(
    conn: sqlite3.Connection,
    *,
    hours: int,
    mode: str,
    now: datetime | str | None,
) -> dict[str, int]:
    metrics = {
        "live_fixed_tp_trigger_count": 0,
        "live_fixed_tp_clob_sell_count": 0,
        "live_fixed_tp_triggered_no_clob_sell_count": 0,
        "live_fixed_tp_sell_posted_count": 0,
        "live_fixed_tp_sell_filled_count": 0,
        "live_fixed_tp_sell_cancelled_count": 0,
        "live_fixed_tp_sell_rejected_count": 0,
        "live_fixed_tp_blocked_count": 0,
        "live_fixed_tp_blocked_min_shares_count": 0,
        "live_fixed_tp_blocked_missing_price_count": 0,
        "live_fixed_tp_blocked_submit_failed_count": 0,
        "live_fixed_tp_blocked_missing_token_count": 0,
        "live_fixed_tp_blocked_price_above_max_count": 0,
        "live_fixed_tp_blocked_execution_gate_count": 0,
        "live_fixed_tp_blocked_missing_bid_count": 0,
        "live_fixed_tp_blocked_clob_not_visible_count": 0,
        "live_fixed_tp_blocked_clob_status_count": 0,
        "live_fixed_tp_blocked_unknown_count": 0,
    }
    if mode != "live":
        return metrics
    conn.row_factory = sqlite3.Row
    since = (_now(now) - timedelta(hours=hours)).isoformat()
    event_columns = _columns(conn, "v2_tp_events")
    required_event_columns = {"position_id", "mode", "exit_strategy", "event_type", "ts"}
    position_columns = _columns(conn, "v2_positions")
    if {"id", "shares"}.issubset(position_columns):
        trigger_position_join = "LEFT JOIN v2_positions p ON p.id = e.position_id"
        trigger_share_select = "p.shares AS position_shares"
    else:
        trigger_position_join = ""
        trigger_share_select = "NULL AS position_shares"

    order_columns = _columns(conn, "v2_orders")
    required_order_columns = {
        "source_position_id",
        "mode",
        "order_action",
        "exit_reason",
        "status",
        "created_at",
    }
    proof_parts = []
    if "clob_order_id" in order_columns:
        proof_parts.append("NULLIF(TRIM(COALESCE(clob_order_id, '')), '') IS NOT NULL")
    proof_sql = f"({' OR '.join(proof_parts)})" if proof_parts else "0"

    if required_order_columns.issubset(order_columns) and proof_parts:
        live_clob_sells_sql = f"""
            SELECT DISTINCT source_position_id AS position_id
            FROM v2_orders
            WHERE mode = 'live'
              AND UPPER(COALESCE(order_action, '')) = 'SELL'
              AND exit_reason IN ({_quoted(LIVE_FIXED_TP_EXIT_REASONS)})
              AND LOWER(COALESCE(status, '')) IN ({_quoted(LIVE_FIXED_TP_CLOB_PROOF_STATUSES)})
              AND ({" OR ".join(proof_parts)})
              AND created_at >= ?
        """
    else:
        live_clob_sells_sql = """
            SELECT NULL AS position_id
            WHERE 0 AND ? IS NOT NULL
        """

    if required_event_columns.issubset(event_columns):
        row = conn.execute(
            f"""
            WITH live_triggered AS (
                SELECT DISTINCT e.position_id, {trigger_share_select}
                FROM v2_tp_events e
                {trigger_position_join}
                WHERE e.mode = 'live'
                  AND e.exit_strategy IN ({_quoted(LIVE_FIXED_TP_STRATEGIES)})
                  AND e.event_type IN ({_quoted(LIVE_FIXED_TP_EVENT_TYPES)})
                  AND e.ts >= ?
            ),
            live_clob_sells AS (
                {live_clob_sells_sql}
            )
            SELECT
                COUNT(*) AS live_fixed_tp_trigger_count,
                COALESCE(
                    SUM(CASE WHEN s.position_id IS NOT NULL THEN 1 ELSE 0 END),
                    0
                ) AS live_fixed_tp_clob_sell_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN COALESCE(t.position_shares, 5.0) >= 5.0
                             AND s.position_id IS NULL
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_triggered_no_clob_sell_count
            FROM live_triggered t
            LEFT JOIN live_clob_sells s ON s.position_id = t.position_id
            """,
            (since, since),
        ).fetchone()
        if row is not None:
            for key in (
                "live_fixed_tp_trigger_count",
                "live_fixed_tp_clob_sell_count",
                "live_fixed_tp_triggered_no_clob_sell_count",
            ):
                metrics[key] = int(row[key] or 0)

    if required_order_columns.issubset(order_columns):
        order_row = conn.execute(
            f"""
            SELECT
                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(COALESCE(status, '')) IN (
                                {_quoted(LIVE_FIXED_TP_POSTED_STATUSES)}
                            )
                             AND {proof_sql}
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_sell_posted_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(COALESCE(status, '')) IN (
                                {_quoted(LIVE_FIXED_TP_FILLED_STATUSES)}
                            )
                             AND {proof_sql}
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_sell_filled_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(COALESCE(status, '')) = 'cancelled'
                             AND {proof_sql}
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_sell_cancelled_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN LOWER(COALESCE(status, '')) = 'rejected'
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_sell_rejected_count
            FROM v2_orders
            WHERE mode = 'live'
              AND UPPER(COALESCE(order_action, '')) = 'SELL'
              AND exit_reason IN ({_quoted(LIVE_FIXED_TP_EXIT_REASONS)})
              AND created_at >= ?
            """,
            (since,),
        ).fetchone()
        if order_row is not None:
            for key in (
                "live_fixed_tp_sell_posted_count",
                "live_fixed_tp_sell_filled_count",
                "live_fixed_tp_sell_cancelled_count",
                "live_fixed_tp_sell_rejected_count",
            ):
                metrics[key] = int(order_row[key] or 0)

    required_block_event_columns = {
        "mode",
        "exit_strategy",
        "event_type",
        "order_status",
        "ts",
    }
    if required_block_event_columns.issubset(event_columns):
        block_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS live_fixed_tp_blocked_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_min_shares_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_missing_price_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_submit_failed_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_missing_token_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_price_above_max_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_execution_gate_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_missing_bid_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status = ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_clob_not_visible_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN order_status LIKE ? THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_clob_status_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN (
                                order_status NOT IN (?, ?, ?, ?, ?, ?, ?, ?)
                                AND order_status NOT LIKE ?
                            )
                            OR order_status IS NULL
                            THEN 1 ELSE 0
                        END
                    ),
                    0
                ) AS live_fixed_tp_blocked_unknown_count
            FROM v2_tp_events
            WHERE mode = 'live'
              AND exit_strategy IN ({_quoted(LIVE_FIXED_TP_STRATEGIES)})
              AND event_type = 'exit_blocked'
              AND ts >= ?
            """,
            (
                LIVE_FIXED_TP_BLOCKED_MIN_SHARES,
                LIVE_FIXED_TP_BLOCKED_MISSING_PRICE,
                LIVE_FIXED_TP_BLOCKED_SUBMIT_FAILED,
                LIVE_FIXED_TP_BLOCKED_MISSING_TOKEN,
                LIVE_FIXED_TP_BLOCKED_PRICE_ABOVE_MAX,
                LIVE_FIXED_TP_BLOCKED_EXECUTION_GATE,
                LIVE_FIXED_TP_BLOCKED_MISSING_BID,
                LIVE_FIXED_TP_BLOCKED_CLOB_NOT_VISIBLE,
                f"{LIVE_FIXED_TP_BLOCKED_CLOB_STATUS_PREFIX}%",
                LIVE_FIXED_TP_BLOCKED_MIN_SHARES,
                LIVE_FIXED_TP_BLOCKED_MISSING_PRICE,
                LIVE_FIXED_TP_BLOCKED_SUBMIT_FAILED,
                LIVE_FIXED_TP_BLOCKED_MISSING_TOKEN,
                LIVE_FIXED_TP_BLOCKED_PRICE_ABOVE_MAX,
                LIVE_FIXED_TP_BLOCKED_EXECUTION_GATE,
                LIVE_FIXED_TP_BLOCKED_MISSING_BID,
                LIVE_FIXED_TP_BLOCKED_CLOB_NOT_VISIBLE,
                f"{LIVE_FIXED_TP_BLOCKED_CLOB_STATUS_PREFIX}%",
                since,
            ),
        ).fetchone()
        if block_row is not None:
            for key in (
                "live_fixed_tp_blocked_count",
                "live_fixed_tp_blocked_min_shares_count",
                "live_fixed_tp_blocked_missing_price_count",
                "live_fixed_tp_blocked_submit_failed_count",
                "live_fixed_tp_blocked_missing_token_count",
                "live_fixed_tp_blocked_price_above_max_count",
                "live_fixed_tp_blocked_execution_gate_count",
                "live_fixed_tp_blocked_missing_bid_count",
                "live_fixed_tp_blocked_clob_not_visible_count",
                "live_fixed_tp_blocked_clob_status_count",
                "live_fixed_tp_blocked_unknown_count",
            ):
                metrics[key] = int(block_row[key] or 0)

    return metrics


def _rows(
    conn: sqlite3.Connection,
    *,
    hours: int,
    mode: str,
    now: datetime | str | None = None,
) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    since = (_now(now) - timedelta(hours=hours)).isoformat()
    order_columns = _columns(conn, "v2_orders")
    position_columns = _columns(conn, "v2_positions")
    event_columns = _columns(conn, "v2_tp_events")
    fill_columns = _columns(conn, "v2_fills")
    required_order_columns = {
        "id",
        "city",
        "market_date",
        "bucket",
        "side",
        "price",
        "signal_source",
        "lead_hours",
        "mode",
        "created_at",
    }
    if not required_order_columns.issubset(order_columns):
        return []

    variant_expr = _variant_expr(order_columns)
    order_action_filter = ""
    if "order_action" in order_columns:
        order_action_filter = "AND UPPER(COALESCE(o.order_action, 'BUY')) = 'BUY'"
    position_join = ""
    entry_fill_join = _entry_fill_rollup_sql(fill_columns)
    if entry_fill_join:
        entry_fill_select = [
            "COALESCE(ef.entry_filled_shares, 0) AS entry_filled_shares",
            "COALESCE(ef.entry_filled_cost, 0) AS entry_filled_cost",
        ]
    else:
        entry_fill_join = ""
        entry_fill_select = [
            "0 AS entry_filled_shares",
            "0 AS entry_filled_cost",
        ]
    position_select = [
        "NULL AS position_id",
        "NULL AS position_shares",
        "NULL AS position_cost_basis",
        "NULL AS exit_strategy",
        "NULL AS position_status",
        "NULL AS position_exit_price",
        "0.0 AS realized_pnl",
        "0 AS fixed_tp_signal_events",
        "0 AS fixed_tp_order_events",
        "0 AS fixed_tp_filled_exit_count",
        "NULL AS fixed_tp_price",
        "NULL AS fixed_tp_take_pct",
    ]
    if {"id", "order_id"}.issubset(position_columns):
        position_join = "LEFT JOIN v2_positions p ON p.order_id = o.id"
        if "mode" in position_columns:
            position_join += " AND p.mode = o.mode"
        event_join = _event_rollup_sql(event_columns)
        if event_join:
            position_join += f"\n{event_join}"
            event_select = [
                "COALESCE(e.fixed_tp_signal_events, 0) AS fixed_tp_signal_events",
                "e.fixed_tp_price",
                "e.fixed_tp_take_pct",
            ]
        else:
            event_select = [
                "0 AS fixed_tp_signal_events",
                "NULL AS fixed_tp_price",
                "NULL AS fixed_tp_take_pct",
            ]
        exit_order_join = _exit_order_rollup_sql(order_columns, fill_columns)
        if exit_order_join:
            position_join += f"\n{exit_order_join}"
            exit_order_select = [
                "COALESCE(xo.fixed_tp_order_events, 0) AS fixed_tp_order_events",
                "COALESCE(xo.fixed_tp_filled_exit_count, 0) AS fixed_tp_filled_exit_count",
            ]
        else:
            exit_order_select = [
                "0 AS fixed_tp_order_events",
                "0 AS fixed_tp_filled_exit_count",
            ]
        pnl_expr = "p.pnl" if "pnl" in position_columns else "NULL"
        position_select = [
            "p.id AS position_id",
            _select_expr(position_columns, "p", "shares", "position_shares"),
            _select_expr(position_columns, "p", "cost_basis", "position_cost_basis"),
            _select_expr(position_columns, "p", "exit_strategy"),
            _select_expr(position_columns, "p", "status", "position_status"),
            _select_expr(position_columns, "p", "exit_price", "position_exit_price"),
            f"COALESCE({pnl_expr}, 0.0) AS realized_pnl",
            *event_select,
            *exit_order_select,
        ]

    status_filter = ""
    if "status" in order_columns:
        status_filter = (
            """
          AND (
            LOWER(COALESCE(o.status, '')) IN ('filled', 'partial', 'closed', 'resolved', 'settled')
            OR (LOWER(COALESCE(o.status, '')) = 'cancelled' AND p.id IS NOT NULL)
          )
        """
            if position_join
            else "AND LOWER(COALESCE(o.status, '')) IN ('filled', 'partial', 'closed', 'resolved', 'settled')"
        )

    rows = conn.execute(
        f"""
        SELECT
            o.id AS order_id,
            o.city,
            o.market_date,
            o.bucket,
            o.side,
            o.price,
            {_select_expr(order_columns, "o", "shares", default="NULL")},
            {_select_expr(order_columns, "o", "size_usd", default="NULL")},
            {_select_expr(order_columns, "o", "edge", default="NULL")},
            o.signal_source,
            {variant_expr} AS variant,
            o.lead_hours,
            {_select_expr(order_columns, "o", "observed_max_source", default="NULL")},
            {_select_expr(order_columns, "o", "observed_max_age_min", default="NULL")},
            o.created_at,
            {", ".join(entry_fill_select)},
            {", ".join(position_select)}
        FROM v2_orders o
        {entry_fill_join}
        {position_join}
        WHERE o.mode = ?
          AND {variant_expr} = 'xgb_base'
          AND LOWER(COALESCE(o.signal_source, '')) = 'xgb'
          AND o.lead_hours = 0
          AND o.created_at >= ?
          {order_action_filter}
          {status_filter}
        ORDER BY o.created_at DESC, o.id DESC
        """,
        [mode, since],
    ).fetchall()
    return rows


def _original_cost(row: sqlite3.Row) -> float:
    entry_filled_cost = _optional_float(row["entry_filled_cost"])
    if entry_filled_cost is not None and entry_filled_cost > 0:
        return entry_filled_cost
    size_usd = _optional_float(row["size_usd"])
    if size_usd is not None:
        return size_usd
    position_cost = _optional_float(row["position_cost_basis"])
    if position_cost is not None and position_cost > 0:
        return position_cost
    return _safe_float(row["price"]) * _safe_float(row["shares"])


def _original_shares(row: sqlite3.Row) -> float:
    entry_filled_shares = _optional_float(row["entry_filled_shares"])
    if entry_filled_shares is not None and entry_filled_shares > 0:
        return entry_filled_shares
    shares = _optional_float(row["shares"])
    if shares is not None:
        return shares
    position_shares = _optional_float(row["position_shares"])
    if position_shares is not None and position_shares > 0:
        return position_shares
    price = _safe_float(row["price"])
    return _original_cost(row) / price if price > 0 else 0.0


def _hold_baseline_pnl(row: sqlite3.Row) -> float | None:
    status = str(row["position_status"] or "").lower()
    exit_price = _optional_float(row["position_exit_price"])
    if status not in TERMINAL_POSITION_STATUSES or exit_price is None:
        return None
    return round((_original_shares(row) * exit_price) - _original_cost(row), 2)


def _fixed_tp_sim_pnl(row: sqlite3.Row) -> float | None:
    if int(row["fixed_tp_signal_events"] or 0) <= 0:
        return None
    fixed_price = _optional_float(row["fixed_tp_price"])
    if fixed_price is None:
        return None
    take_pct = _optional_float(row["fixed_tp_take_pct"])
    if take_pct is None:
        take_pct = 0.75
    take_pct = min(max(take_pct, 0.0), 1.0)
    original_shares = _original_shares(row)
    original_cost = _original_cost(row)
    sold_shares = original_shares * take_pct
    sold_cost = original_cost * take_pct
    pnl = (sold_shares * fixed_price) - sold_cost
    hold_pnl = _hold_baseline_pnl(row)
    if hold_pnl is not None:
        runner_pct = 1.0 - take_pct
        pnl += hold_pnl * runner_pct
    return round(pnl, 2)


def _group_key(row: sqlite3.Row, group: str) -> str:
    if group == "side":
        return str(row["side"] or "unknown").upper()
    if group == "observed_max_source":
        return v2cfg.normalize_observation_source(row["observed_max_source"]) or "unknown"
    if group == "exit_strategy":
        return str(row["exit_strategy"] or "none")
    if group == "edge_bucket":
        return v2cfg.d0_xgb_edge_bucket(row["edge"])
    if group == "price_tier":
        return v2cfg.d0_xgb_price_tier(row["price"]) or "unknown"
    if group == "city":
        return str(row["city"] or "unknown")
    return "unknown"


def _stats(rows: list[sqlite3.Row]) -> dict[str, Any]:
    actual_pnl = [round(_safe_float(row["realized_pnl"]), 2) for row in rows]
    hold_pnl = [pnl for row in rows if (pnl := _hold_baseline_pnl(row)) is not None]
    fixed_tp_sim_pnl = [pnl for row in rows if (pnl := _fixed_tp_sim_pnl(row)) is not None]
    return {
        "orders": len(rows),
        "fixed_tp_signal_events": sum(int(row["fixed_tp_signal_events"] or 0) for row in rows),
        "fixed_tp_order_events": sum(int(row["fixed_tp_order_events"] or 0) for row in rows),
        "fixed_tp_filled_exit_count": sum(
            int(row["fixed_tp_filled_exit_count"] or 0) for row in rows
        ),
        "actual_pnl": round(sum(actual_pnl), 2),
        "actual_pf": _pf(actual_pnl),
        "fixed_tp_sim_count": len(fixed_tp_sim_pnl),
        "fixed_tp_sim_pnl": round(sum(fixed_tp_sim_pnl), 2),
        "fixed_tp_sim_pf": _pf(fixed_tp_sim_pnl),
        "hold_baseline_closed_count": len(hold_pnl),
        "hold_baseline_pnl": round(sum(hold_pnl), 2),
        "hold_baseline_pf": _pf(hold_pnl),
    }


def build_report(
    *,
    hours: int,
    mode: str,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    conn = get_conn("trading")
    try:
        rows = _rows(conn, hours=hours, mode=mode, now=now)
        missed_fixed_tp = _missed_fixed_tp_rows(conn, hours=hours, mode=mode, now=now)
        missed_fixed_tp_all = _missed_fixed_tp_rows(
            conn,
            hours=hours,
            mode=mode,
            now=now,
            limit=None,
        )
        live_fixed_tp_proof_metrics = _live_fixed_tp_proof_metrics(
            conn,
            hours=hours,
            mode=mode,
            now=now,
        )
    finally:
        conn.close()

    summary_stats = _stats(rows)
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "hours": hours,
        "xgb_d0_buy_count": summary_stats.pop("orders"),
        "fixed_tp_exit_count": summary_stats.get("fixed_tp_filled_exit_count", 0),
        **summary_stats,
        "note": (
            "actual_pnl uses v2_positions.pnl and actual filled position exposure. "
            "fixed_tp_signal_events are submitted TP triggers; fixed_tp_exit_count "
            "counts filled/partial/terminal SELL exits. fixed_tp_sim_pnl is event-based "
            "simulation. hold_baseline_* only includes closed rows with an exit_price, "
            "so open rows are excluded from no-TP PF."
        ),
    }
    summary["missed_fixed_tp_trigger_count"] = len(missed_fixed_tp_all)
    summary["missed_fixed_tp_trigger_cost"] = round(
        sum(_safe_float(row.get("cost_basis")) for row in missed_fixed_tp_all),
        2,
    )
    summary.update(live_fixed_tp_proof_metrics)

    groups = []
    for group in GROUPS:
        buckets: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            buckets.setdefault(_group_key(row, group), []).append(row)
        for value, bucket_rows in sorted(buckets.items()):
            groups.append({"group": group, "value": value, **_stats(bucket_rows)})

    return {"summary": summary, "groups": groups, "missed_fixed_tp_triggers": missed_fixed_tp}


def render_markdown(report: dict[str, Any]) -> str:
    lines = ["# D0 XGB TP vs Hold", ""]
    summary = report["summary"]
    lines.append("| Metric | Value |")
    lines.append("|---|---:|")
    for key, value in summary.items():
        lines.append(f"| {key} | {value} |")
    lines.extend(
        [
            "",
            (
                "| Group | Value | Orders | TP Signals | Filled TP Exits | Actual PnL | Actual PF | "
                "Fixed TP Sim PnL | Fixed TP Sim PF | Hold Closed | Hold PnL | Hold PF |"
            ),
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in report["groups"]:
        lines.append(
            f"| {row['group']} | {row['value']} | {row['orders']} | "
            f"{row['fixed_tp_signal_events']} | {row['fixed_tp_filled_exit_count']} | "
            f"{row['actual_pnl']:.2f} | {row['actual_pf']} | "
            f"{row['fixed_tp_sim_pnl']:.2f} | {row['fixed_tp_sim_pf']} | "
            f"{row['hold_baseline_closed_count']} | {row['hold_baseline_pnl']:.2f} | "
            f"{row['hold_baseline_pf']} |"
        )
    lines.append("")
    lines.append("## Missed Fixed TP Triggers")
    missed = report.get("missed_fixed_tp_triggers", [])
    if not missed:
        lines.append("")
        lines.append("No missed fixed TP triggers.")
    else:
        lines.append("")
        lines.append(
            "| Position | City | Date | Bucket | Side | Entry | Trigger | Peak | Shares | Cost |"
        )
        lines.append("|---:|---|---|---|---|---:|---:|---:|---:|---:|")
        for row in missed[:20]:
            lines.append(
                f"| {row['position_id']} | {row['city']} | {row['market_date']} | "
                f"{row['bucket']} | {row['side']} | {row['entry_price']:.3f} | "
                f"{row['trigger_price']:.3f} | {row['peak_price']:.3f} | "
                f"{row['shares']:.2f} | ${row['cost_basis']:.2f} |"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--format", default="json", choices=["json", "md"])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--now", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    report = build_report(hours=args.hours, mode=args.mode, now=args.now)
    if args.format == "json":
        content = json.dumps(report, indent=2, sort_keys=True) + "\n"
    else:
        content = render_markdown(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content, encoding="utf-8")
    else:
        print(content, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
