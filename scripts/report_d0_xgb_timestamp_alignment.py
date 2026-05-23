from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from utils import parse_short_bucket  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.observation_sources import normalize_observation_source  # noqa: E402

COMPARISON_SETS = ("latest_key_shadow", "linked_signal_time", "live_fill")
TERMINAL_POSITION_STATUSES = frozenset({"closed", "resolved", "settled"})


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


def _as_utc(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return (
            value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        )
    parsed = _parse_ts(value)
    if parsed is None:
        raise ValueError(f"Invalid timestamp: {value}")
    return parsed


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    try:
        return (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (table,),
            ).fetchone()
            is not None
        )
    except sqlite3.Error:
        return False


def _select_expr(
    columns: set[str],
    table_alias: str,
    column: str,
    *,
    alias: str | None = None,
    default: str = "NULL",
) -> str:
    output = alias or column
    if column in columns:
        return f"{table_alias}.{column} AS {output}"
    return f"{default} AS {output}"


def _normalize_source(value: Any) -> str:
    return normalize_observation_source(value) or "unknown"


def _entry_price(side: Any, mkt_prob: Any = None, price: Any = None) -> float:
    if price is not None:
        return max(0.0, min(1.0, _safe_float(price)))
    yes_price = max(0.0, min(1.0, _safe_float(mkt_prob)))
    return yes_price if str(side or "").upper() == "YES" else 1.0 - yes_price


def _outcome(side: Any, bucket: str, actual_max: Any) -> int | None:
    lo, hi = parse_short_bucket(bucket)
    if lo == 0.0 and hi == 0.0:
        return None
    actual = _safe_float(actual_max, default=float("nan"))
    if not math.isfinite(actual):
        return None
    in_bucket = lo <= actual < hi
    normalized_side = str(side or "").upper()
    if normalized_side == "YES":
        return 1 if in_bucket else 0
    if normalized_side == "NO":
        return 0 if in_bucket else 1
    return None


def _score_pnl(
    side: Any, bucket: str, actual_max: Any, entry_price: float, size_usd: Any
) -> float | None:
    result = _outcome(side, bucket, actual_max)
    if result is None:
        return None
    cost = max(0.0, _safe_float(size_usd))
    price = max(0.0001, min(0.9999, entry_price))
    if cost <= 0:
        cost = price
    shares = cost / price
    pnl = shares * (result - price)
    return round(pnl, 4)


def _side_normalized_edge(side: Any, edge: Any) -> float | None:
    try:
        value = float(edge)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    if str(side or "").upper() == "NO":
        return -value
    return value


def _edge_bucket(side: Any, value: Any) -> str:
    normalized = _side_normalized_edge(side, value)
    if normalized is None:
        return "unknown"
    if normalized < 0.0:
        return "<0"
    try:
        edge = abs(float(normalized))
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(edge):
        return "unknown"
    if edge < 0.0:
        return "<0"
    if edge < 0.05:
        return "0-5%"
    if edge < 0.10:
        return "5-10%"
    if edge < 0.15:
        return "10-15%"
    return "15%+"


def _price_tier(price: Any) -> str:
    return v2cfg.d0_xgb_price_tier(price) or "unknown"


def _age_bucket(value: Any) -> str:
    if value is None:
        return "unknown"
    age = _safe_float(value, default=float("nan"))
    if not math.isfinite(age):
        return "unknown"
    if age < 15:
        return "fresh_0_15m"
    if age < 45:
        return "ok_15_45m"
    if age < 90:
        return "stale_45_90m"
    return "very_stale_90m_plus"


def _local_hour_bucket(value: Any) -> str:
    try:
        hour = int(value)
    except (TypeError, ValueError):
        return "unknown"
    if 5 <= hour < 11:
        return "morning"
    if 11 <= hour < 14:
        return "midday"
    if 14 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 22:
        return "evening"
    return "overnight"


def _hours_to_peak_bucket(value: Any) -> str:
    if value is None:
        return "unknown"
    hours = _safe_float(value, default=float("nan"))
    if not math.isfinite(hours):
        return "unknown"
    if hours < 0:
        return "past_peak"
    if hours < 1:
        return "0_1h"
    if hours < 3:
        return "1_3h"
    if hours < 6:
        return "3_6h"
    return "6h_plus"


def _market_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("city") or ""),
        str(row.get("market_date") or ""),
        str(row.get("bucket") or ""),
        str(row.get("side") or "").upper(),
    )


def _load_actuals(
    weather_conn: sqlite3.Connection,
    cutoff_date: str,
    *,
    as_of: datetime,
) -> dict[tuple[str, str], dict[str, Any]]:
    weather_conn.row_factory = sqlite3.Row
    if "wu_daily" not in {
        row["name"]
        for row in weather_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }:
        return {}
    rows = weather_conn.execute(
        """
        SELECT station, city, date, max_temp, fetched_at
        FROM wu_daily
        WHERE date >= ?
          AND max_temp IS NOT NULL
        ORDER BY city, date, COALESCE(fetched_at, ''), COALESCE(station, '')
        """,
        (cutoff_date,),
    ).fetchall()
    actuals: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        fetched_at = _parse_ts(row["fetched_at"])
        if fetched_at is not None and fetched_at > as_of:
            continue
        key = (row["city"], row["date"])
        current = actuals.get(key)
        current_fetched_at = _parse_ts(current.get("fetched_at")) if current else None
        current_station = str(current.get("station") or "") if current else ""
        row_station = str(row["station"] or "")
        should_replace = current is None
        if current is not None:
            if fetched_at is not None and (
                current_fetched_at is None or fetched_at > current_fetched_at
            ):
                should_replace = True
            elif fetched_at == current_fetched_at and row_station > current_station:
                should_replace = True
        if not should_replace:
            continue
        actuals[key] = {
            "station": row["station"],
            "max_temp": _safe_float(row["max_temp"]),
            "fetched_at": row["fetched_at"],
        }
    return actuals


def _signal_select_sql(signal_columns: set[str]) -> str:
    variant_filter = (
        "AND COALESCE(s.variant, 'xgb_base') = 'xgb_base'" if "variant" in signal_columns else ""
    )
    return f"""
        SELECT
            s.id AS signal_id,
            s.ts,
            s.city,
            s.market_date,
            s.lead_hours,
            s.bucket,
            s.side,
            {_select_expr(signal_columns, "s", "our_prob")},
            {_select_expr(signal_columns, "s", "mkt_prob")},
            {_select_expr(signal_columns, "s", "edge")},
            {_select_expr(signal_columns, "s", "size_usd")},
            {_select_expr(signal_columns, "s", "local_hour")},
            {_select_expr(signal_columns, "s", "hours_to_peak")},
            s.signal_source,
            {_select_expr(signal_columns, "s", "variant")},
            {_select_expr(signal_columns, "s", "observed_max_source")},
            {_select_expr(signal_columns, "s", "observed_max_age_min")},
            {_select_expr(signal_columns, "s", "observed_running_max")},
            {_select_expr(signal_columns, "s", "observed_market_local_date")}
        FROM v2_signals s
        WHERE LOWER(COALESCE(s.signal_source, '')) = 'xgb'
          {variant_filter}
          AND s.lead_hours = 0
          AND s.market_date >= ?
    """


def _latest_key_shadow_rows(
    trading_conn: sqlite3.Connection,
    *,
    actuals: dict[tuple[str, str], dict[str, Any]],
    cutoff_date: str,
    as_of: datetime,
) -> list[dict[str, Any]]:
    signal_columns = _columns(trading_conn, "v2_signals")
    if not {
        "id",
        "ts",
        "city",
        "market_date",
        "lead_hours",
        "bucket",
        "side",
        "signal_source",
    }.issubset(signal_columns):
        return []
    rows = [
        dict(row)
        for row in trading_conn.execute(_signal_select_sql(signal_columns), (cutoff_date,))
    ]
    latest: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in rows:
        actual = actuals.get((row["city"], row["market_date"]))
        if actual is None:
            continue
        row_ts = _parse_ts(row.get("ts")) or datetime.min.replace(tzinfo=timezone.utc)
        settlement_ts = _parse_ts(actual.get("fetched_at"))
        if row_ts > as_of:
            continue
        if settlement_ts is not None and row_ts > settlement_ts:
            continue
        key = _market_key(row)
        current = latest.get(key)
        cur_ts = _parse_ts(current.get("ts")) if current else None
        if current is None or row_ts > (cur_ts or datetime.min.replace(tzinfo=timezone.utc)):
            latest[key] = row
    out = []
    for row in latest.values():
        entry = _entry_price(row.get("side"), mkt_prob=row.get("mkt_prob"))
        pnl = _score_pnl(
            row.get("side"),
            str(row.get("bucket") or ""),
            actuals[(row["city"], row["market_date"])]["max_temp"],
            entry,
            row.get("size_usd"),
        )
        if pnl is None:
            continue
        out.append(_normalize_scored_row(row, "latest_key_shadow", entry, pnl, live_price=None))
    return out


def _live_position_rows(
    trading_conn: sqlite3.Connection,
    *,
    cutoff_date: str,
    actuals: dict[tuple[str, str], dict[str, Any]],
    as_of: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    order_columns = _columns(trading_conn, "v2_orders")
    position_columns = _columns(trading_conn, "v2_positions")
    signal_table_exists = _table_exists(trading_conn, "v2_signals")
    signal_columns = _columns(trading_conn, "v2_signals") if signal_table_exists else set()
    if not {
        "id",
        "city",
        "market_date",
        "bucket",
        "side",
        "price",
        "mode",
        "execution_algo",
    }.issubset(order_columns):
        return [], []
    if not {
        "order_id",
        "city",
        "market_date",
        "bucket",
        "side",
        "entry_price",
        "cost_basis",
        "status",
        "mode",
    }.issubset(position_columns):
        return [], []
    signal_table_available = "id" in signal_columns

    signal_source_expr = (
        "LOWER(COALESCE(o.signal_source, s.signal_source, '')) AS effective_signal_source"
        if signal_table_available
        and "signal_source" in signal_columns
        and "signal_source" in order_columns
        else "LOWER(COALESCE(s.signal_source, '')) AS effective_signal_source"
        if signal_table_available and "signal_source" in signal_columns
        else "LOWER(COALESCE(o.signal_source, '')) AS effective_signal_source"
        if "signal_source" in order_columns
        else "'' AS effective_signal_source"
    )
    order_variant_expr = "o.model_variant" if "model_variant" in order_columns else "'xgb_base'"
    signal_variant_expr = (
        f"COALESCE(s.variant, {order_variant_expr}, 'xgb_base') AS effective_variant"
        if signal_table_available and "variant" in signal_columns
        else f"COALESCE({order_variant_expr}, 'xgb_base') AS effective_variant"
    )
    linked_signal_id_expr = (
        "s.id AS linked_signal_id" if signal_table_available else "NULL AS linked_signal_id"
    )
    linked_signal_source_expr = (
        "LOWER(COALESCE(s.signal_source, '')) AS linked_signal_source"
        if signal_table_available and "signal_source" in signal_columns
        else "'' AS linked_signal_source"
    )
    linked_variant_expr = (
        "COALESCE(s.variant, 'xgb_base') AS linked_variant"
        if signal_table_available and "variant" in signal_columns
        else "'xgb_base' AS linked_variant"
        if signal_table_available
        else "NULL AS linked_variant"
    )
    order_source_expr = _select_expr(
        order_columns,
        "o",
        "observed_max_source",
        alias="order_observed_max_source",
    )
    order_age_expr = _select_expr(
        order_columns,
        "o",
        "observed_max_age_min",
        alias="order_observed_max_age_min",
    )
    signal_source_meta_expr = _select_expr(
        signal_columns,
        "s",
        "observed_max_source",
        alias="signal_observed_max_source",
    )
    signal_age_expr = _select_expr(
        signal_columns,
        "s",
        "observed_max_age_min",
        alias="signal_observed_max_age_min",
    )

    rows = trading_conn.execute(
        f"""
        SELECT
            p.id AS position_id,
            p.order_id,
            p.status AS position_status,
            {_select_expr(position_columns, "p", "pnl")},
            {_select_expr(position_columns, "p", "shares")},
            {_select_expr(position_columns, "p", "cost_basis")},
            {_select_expr(position_columns, "p", "entry_price", alias="live_entry_price")},
            p.created_at AS position_created_at,
            {_select_expr(position_columns, "p", "updated_at", alias="position_updated_at")},
            {_select_expr(position_columns, "p", "exit_ts", alias="position_exit_ts")},
            o.id AS order_id,
            o.city,
            o.market_date,
            o.lead_hours,
            o.bucket,
            o.side,
            {_select_expr(order_columns, "o", "price", alias="order_price")},
            {_select_expr(order_columns, "o", "size_usd", alias="order_size_usd")},
            {_select_expr(order_columns, "o", "edge")},
            {_select_expr(order_columns, "o", "local_hour")},
            {_select_expr(order_columns, "o", "hours_to_peak")},
            o.created_at AS order_created_at,
            {_select_expr(order_columns, "o", "order_action", default="'BUY'")},
            {_select_expr(order_columns, "o", "root_signal_id")},
            {_select_expr(order_columns, "o", "signal_id")},
            {linked_signal_id_expr},
            {_select_expr(signal_columns, "s", "ts", alias="signal_ts")},
            {_select_expr(signal_columns, "s", "mkt_prob", alias="signal_mkt_prob")},
            {_select_expr(signal_columns, "s", "size_usd", alias="signal_size_usd")},
            {_select_expr(signal_columns, "s", "edge", alias="signal_edge")},
            {_select_expr(signal_columns, "s", "local_hour", alias="signal_local_hour")},
            {_select_expr(signal_columns, "s", "hours_to_peak", alias="signal_hours_to_peak")},
            {order_source_expr},
            {order_age_expr},
            {signal_source_meta_expr},
            {signal_age_expr},
            {signal_source_expr},
            {linked_signal_source_expr},
            {linked_variant_expr},
            {signal_variant_expr}
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        {"LEFT JOIN v2_signals s ON s.id = COALESCE(o.root_signal_id, o.signal_id)" if signal_table_available else ""}
        WHERE p.mode = 'live'
          AND o.mode = 'live'
          AND o.execution_algo = ?
          AND o.lead_hours = 0
          AND UPPER(COALESCE({_select_expr(order_columns, "o", "order_action", default="'BUY'").split(" AS ")[0]}, 'BUY')) = 'BUY'
          AND o.market_date >= ?
        """,
        (v2cfg.V2_D0_XGB_ALGO_NAME, cutoff_date),
    ).fetchall()

    linked_rows: list[dict[str, Any]] = []
    live_rows: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        order_ts = _parse_ts(row.get("order_created_at"))
        position_ts = _parse_ts(row.get("position_created_at"))
        if order_ts is not None and order_ts > as_of:
            continue
        if position_ts is not None and position_ts > as_of:
            continue
        actual = actuals.get((row["city"], row["market_date"]))
        if actual is None:
            continue
        settlement_ts = _parse_ts(actual.get("fetched_at"))
        if settlement_ts is not None:
            if order_ts is not None and order_ts > settlement_ts:
                continue
            if position_ts is not None and position_ts > settlement_ts:
                continue
        signal_ts = _parse_ts(row.get("signal_ts"))
        signal_is_available = (
            row.get("linked_signal_id") is not None and signal_ts is not None and signal_ts <= as_of
        )
        if settlement_ts is not None and signal_ts is not None and signal_ts > settlement_ts:
            signal_is_available = False
        if (
            row.get("effective_signal_source") != "xgb"
            or row.get("effective_variant") != "xgb_base"
        ):
            continue
        signal_entry = _entry_price(row.get("side"), price=row.get("order_price"))
        linked_signal_source = str(row.get("linked_signal_source") or "").lower()
        linked_variant = str(row.get("linked_variant") or "")
        has_signal_price = row.get("signal_mkt_prob") is not None
        if (
            signal_is_available
            and linked_signal_source == "xgb"
            and linked_variant == "xgb_base"
            and has_signal_price
        ):
            signal_entry = _entry_price(
                row.get("side"), mkt_prob=row.get("signal_mkt_prob"), price=None
            )
            linked_row = dict(row)
            linked_row["observed_max_source"] = row.get("signal_observed_max_source")
            linked_row["signal_edge"] = row.get("signal_edge")
            linked_row["observed_max_age_min"] = row.get("signal_observed_max_age_min")
            linked_pnl = _score_pnl(
                row.get("side"),
                str(row.get("bucket") or ""),
                actual["max_temp"],
                signal_entry,
                row.get("cost_basis")
                if row.get("cost_basis") is not None
                else row.get("order_size_usd"),
            )
            if linked_pnl is not None:
                linked_rows.append(
                    _normalize_scored_row(
                        linked_row,
                        "linked_signal_time",
                        signal_entry,
                        linked_pnl,
                        live_price=row.get("live_entry_price"),
                        tier_price=signal_entry,
                        edge=linked_row.get("signal_edge"),
                    )
                )

        live_entry = _entry_price(row.get("side"), price=row.get("live_entry_price"))
        live_row = dict(row)
        live_row["observed_max_source"] = row.get("order_observed_max_source") or row.get(
            "signal_observed_max_source"
        )
        live_row["observed_max_age_min"] = (
            row.get("order_observed_max_age_min")
            if row.get("order_observed_max_age_min") is not None
            else row.get("signal_observed_max_age_min")
        )
        stored_live_pnl = _safe_float(row.get("pnl"), default=float("nan"))
        position_status = str(row.get("position_status") or "").lower()
        terminal_ts = _parse_ts(row.get("position_exit_ts")) or _parse_ts(
            row.get("position_updated_at")
        )
        terminal_available = terminal_ts is not None and terminal_ts <= as_of
        if (
            position_status in TERMINAL_POSITION_STATUSES
            and math.isfinite(stored_live_pnl)
            and terminal_available
        ):
            live_pnl = stored_live_pnl
        else:
            live_row["position_status"] = "open"
            live_pnl = _score_pnl(
                row.get("side"),
                str(row.get("bucket") or ""),
                actual["max_temp"],
                live_entry,
                row.get("cost_basis"),
            )
        if live_pnl is None or not math.isfinite(live_pnl):
            continue
        live_rows.append(
            _normalize_scored_row(
                live_row,
                "live_fill",
                signal_entry,
                round(live_pnl, 4),
                live_price=live_entry,
                tier_price=live_entry,
                edge=row.get("edge"),
            )
        )
    return linked_rows, live_rows


def _normalize_scored_row(
    row: dict[str, Any],
    comparison_set: str,
    signal_entry_price: float,
    pnl: float,
    *,
    live_price: Any,
    tier_price: Any | None = None,
    edge: Any | None = None,
) -> dict[str, Any]:
    side = str(row.get("side") or "").upper()
    source = _normalize_source(row.get("observed_max_source"))
    live_entry = _safe_float(live_price, default=float("nan")) if live_price is not None else None
    effective_edge = (
        edge
        if edge is not None
        else (row.get("signal_edge") if row.get("signal_edge") is not None else row.get("edge"))
    )
    effective_tier_price = (
        _safe_float(tier_price)
        if tier_price is not None
        else live_entry
        if live_entry is not None
        else signal_entry_price
    )
    slippage = None
    if live_entry is not None and math.isfinite(live_entry):
        slippage = round(live_entry - signal_entry_price, 4)
    cost_basis = _safe_float(
        row.get("cost_basis"),
        default=_safe_float(
            row.get("signal_size_usd"),
            default=_safe_float(
                row.get("size_usd"),
                default=_safe_float(row.get("order_size_usd")),
            ),
        ),
    )
    return {
        "comparison_set": comparison_set,
        "city": row.get("city"),
        "market_date": row.get("market_date"),
        "bucket": row.get("bucket"),
        "side": side,
        "edge": effective_edge,
        "edge_bucket": _edge_bucket(
            side,
            effective_edge,
        ),
        "tier": _price_tier(effective_tier_price),
        "observed_max_source": source,
        "observed_max_age_bucket": _age_bucket(row.get("observed_max_age_min")),
        "local_hour_bucket": _local_hour_bucket(
            row.get("signal_local_hour")
            if row.get("signal_local_hour") is not None
            else row.get("local_hour")
        ),
        "hours_to_peak_bucket": _hours_to_peak_bucket(
            row.get("signal_hours_to_peak")
            if row.get("signal_hours_to_peak") is not None
            else row.get("hours_to_peak")
        ),
        "signal_entry_price": round(signal_entry_price, 4),
        "live_entry_price": live_entry,
        "slippage": slippage,
        "cost_basis": cost_basis,
        "pnl": round(pnl, 4),
        "is_open": str(row.get("position_status") or "").lower() not in TERMINAL_POSITION_STATUSES
        if "position_status" in row
        else False,
    }


def _empty_stats(window_days: int, comparison_set: str, group: str, label: str) -> dict[str, Any]:
    return {
        "window_days": window_days,
        "comparison_set": comparison_set,
        "group": group,
        "label": label,
        "lead_filter": "lead_hours == 0",
        "side": "all",
        "edge_bucket": "all",
        "tier": "all",
        "city": "all",
        "observed_max_source": "all",
        "observed_max_age_bucket": "all",
        "local_hour_bucket": "all",
        "hours_to_peak_bucket": "all",
        "n": 0,
        "closed_n": 0,
        "open_n": 0,
        "realized_pnl": 0.0,
        "mtm_pnl": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "pf": None,
        "roi": None,
        "cost_basis": 0.0,
        "avg_signal_price": None,
        "avg_live_entry_price": None,
        "avg_slippage": None,
    }


def _estimate_cost(row: dict[str, Any]) -> float:
    cost = _safe_float(row.get("cost_basis"))
    if cost > 0:
        return cost
    price = max(
        0.0001, min(0.9999, _safe_float(row.get("live_entry_price"), row["signal_entry_price"]))
    )
    return price


def _aggregate(
    rows: list[dict[str, Any]],
    *,
    window_days: int,
    comparison_set: str,
    group: str,
    label: str,
) -> dict[str, Any]:
    stats = _empty_stats(window_days, comparison_set, group, label)
    signal_prices = []
    live_prices = []
    slippages = []
    cost_basis = 0.0
    for row in rows:
        pnl = _safe_float(row.get("pnl"))
        stats["n"] += 1
        if row.get("is_open"):
            stats["open_n"] += 1
            stats["mtm_pnl"] += pnl
        else:
            stats["closed_n"] += 1
            stats["realized_pnl"] += pnl
        if pnl >= 0:
            stats["gross_profit"] += pnl
        else:
            stats["gross_loss"] += abs(pnl)
        signal_prices.append(_safe_float(row.get("signal_entry_price")))
        if row.get("live_entry_price") is not None:
            live_prices.append(_safe_float(row.get("live_entry_price")))
        if row.get("slippage") is not None:
            slippages.append(_safe_float(row.get("slippage")))
        cost_basis += _estimate_cost(row)
    gross_loss = stats["gross_loss"]
    stats["pf"] = round(stats["gross_profit"] / gross_loss, 3) if gross_loss > 0 else None
    stats["realized_pnl"] = round(stats["realized_pnl"], 2)
    stats["mtm_pnl"] = round(stats["mtm_pnl"], 2)
    stats["gross_profit"] = round(stats["gross_profit"], 2)
    stats["gross_loss"] = round(stats["gross_loss"], 2)
    stats["cost_basis"] = round(cost_basis, 2)
    stats["roi"] = (
        round((stats["realized_pnl"] + stats["mtm_pnl"]) / cost_basis, 3)
        if cost_basis > 0
        else None
    )
    stats["avg_signal_price"] = (
        round(sum(signal_prices) / len(signal_prices), 4) if signal_prices else None
    )
    stats["avg_live_entry_price"] = (
        round(sum(live_prices) / len(live_prices), 4) if live_prices else None
    )
    stats["avg_slippage"] = round(sum(slippages) / len(slippages), 4) if slippages else None
    return stats


def _grouped_rows(
    rows: list[dict[str, Any]], *, window_days: int, comparison_set: str
) -> list[dict[str, Any]]:
    output = [
        _aggregate(
            rows,
            window_days=window_days,
            comparison_set=comparison_set,
            group="overall",
            label="all",
        )
    ]
    group_specs = [
        ("side", "side"),
        ("edge_bucket", "edge_bucket"),
        ("tier", "tier"),
        ("city", "city"),
        ("observed_max_source", "observed_max_source"),
        ("observed_max_age_bucket", "observed_max_age_bucket"),
        ("local_hour_bucket", "local_hour_bucket"),
        ("hours_to_peak_bucket", "hours_to_peak_bucket"),
    ]
    for group, field in group_specs:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            buckets[str(row.get(field) or "unknown")].append(row)
        for label, grouped in sorted(buckets.items()):
            stats = _aggregate(
                grouped,
                window_days=window_days,
                comparison_set=comparison_set,
                group=group,
                label=label,
            )
            stats[field] = label
            output.append(stats)
    return output


def build_timestamp_alignment_report(
    trading_conn: sqlite3.Connection,
    weather_conn: sqlite3.Connection,
    *,
    as_of: datetime,
    windows: Sequence[int] = (7, 15, 30, 60),
) -> dict[str, Any]:
    trading_conn.row_factory = sqlite3.Row
    weather_conn.row_factory = sqlite3.Row
    now = _as_utc(as_of)
    rows: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    max_window = max(windows) if windows else 60
    min_date = (now.date() - timedelta(days=max_window)).isoformat()
    actuals = _load_actuals(weather_conn, min_date, as_of=now)

    all_latest = _latest_key_shadow_rows(
        trading_conn,
        actuals=actuals,
        cutoff_date=min_date,
        as_of=now,
    )
    all_linked, all_live = _live_position_rows(
        trading_conn,
        cutoff_date=min_date,
        actuals=actuals,
        as_of=now,
    )
    by_set = {
        "latest_key_shadow": all_latest,
        "linked_signal_time": all_linked,
        "live_fill": all_live,
    }
    for window in windows:
        cutoff = now.date() - timedelta(days=window)
        for comparison_set in COMPARISON_SETS:
            filtered = [
                row
                for row in by_set[comparison_set]
                if row.get("market_date")
                and datetime.fromisoformat(str(row["market_date"])).date() >= cutoff
            ]
            rows.extend(_grouped_rows(filtered, window_days=window, comparison_set=comparison_set))
        overall = [
            row for row in rows if row["window_days"] == window and row["group"] == "overall"
        ]
        diagnostics.extend(overall)

    return {
        "generated_at": now.isoformat(),
        "windows": list(windows),
        "lead_filter": "lead_hours == 0",
        "rows": rows,
        "diagnostics": diagnostics,
    }


def _format_number(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def format_markdown(report: dict[str, Any]) -> str:
    max_window = max(report.get("windows") or [0])
    diagnosis_rows = [
        row
        for row in report["rows"]
        if row["window_days"] == max_window and row["group"] == "overall"
    ]
    source_rows = [
        row
        for row in report["rows"]
        if row["window_days"] == max_window and row["group"] == "observed_max_source"
    ]
    lines = [
        "# D0 XGB Timestamp Alignment Report",
        "",
        f"Generated: {report['generated_at']}",
        "",
        "NWS latest is not WU. WU daily is the settlement label. NWS latest is an intraday observation fallback and must be reviewed as its own source.",
        "",
        "## Diagnosis",
        "",
        "| comparison_set | n | realized_pnl | mtm_pnl | pf | roi | avg_signal_price | avg_live_entry_price | avg_slippage |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in diagnosis_rows:
        lines.append(
            "| {comparison_set} | {n} | {realized} | {mtm} | {pf} | {roi} | {avg_signal} | {avg_live} | {slip} |".format(
                comparison_set=row["comparison_set"],
                n=row["n"],
                realized=_format_number(row["realized_pnl"]),
                mtm=_format_number(row["mtm_pnl"]),
                pf=_format_number(row["pf"]),
                roi=_format_number(row["roi"]),
                avg_signal=_format_number(row["avg_signal_price"]),
                avg_live=_format_number(row["avg_live_entry_price"]),
                slip=_format_number(row["avg_slippage"]),
            )
        )
    lines.extend(
        [
            "",
            "## Source PF",
            "",
            "| comparison_set | observed_max_source | n | realized_pnl | mtm_pnl | pf | avg_signal_price | avg_live_entry_price | avg_slippage |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in source_rows:
        lines.append(
            "| {comparison_set} | {source} | {n} | {realized} | {mtm} | {pf} | {avg_signal} | {avg_live} | {slip} |".format(
                comparison_set=row["comparison_set"],
                source=row["observed_max_source"],
                n=row["n"],
                realized=_format_number(row["realized_pnl"]),
                mtm=_format_number(row["mtm_pnl"]),
                pf=_format_number(row["pf"]),
                avg_signal=_format_number(row["avg_signal_price"]),
                avg_live=_format_number(row["avg_live_entry_price"]),
                slip=_format_number(row["avg_slippage"]),
            )
        )
    lines.extend(
        [
            "",
            "## All Slices",
            "",
            "| window_days | comparison_set | group | label | side | edge_bucket | tier | city | observed_max_source | observed_max_age_bucket | local_hour_bucket | hours_to_peak_bucket | n | closed_n | open_n | realized_pnl | mtm_pnl | pf | roi | avg_signal_price | avg_live_entry_price | avg_slippage |",
            "|---:|---|---|---|---|---|---|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in report["rows"]:
        lines.append(
            "| {window_days} | {comparison_set} | {group} | {label} | {side} | {edge} | {tier} | {city} | {source} | {age} | {hour} | {htp} | {n} | {closed_n} | {open_n} | {realized} | {mtm} | {pf} | {roi} | {avg_signal} | {avg_live} | {slip} |".format(
                window_days=row["window_days"],
                comparison_set=row["comparison_set"],
                group=row["group"],
                label=row["label"],
                side=row["side"],
                edge=row["edge_bucket"],
                tier=row["tier"],
                city=row["city"],
                source=row["observed_max_source"],
                age=row["observed_max_age_bucket"],
                hour=row["local_hour_bucket"],
                htp=row["hours_to_peak_bucket"],
                n=row["n"],
                closed_n=row["closed_n"],
                open_n=row["open_n"],
                realized=_format_number(row["realized_pnl"]),
                mtm=_format_number(row["mtm_pnl"]),
                pf=_format_number(row["pf"]),
                roi=_format_number(row["roi"]),
                avg_signal=_format_number(row["avg_signal_price"]),
                avg_live=_format_number(row["avg_live_entry_price"]),
                slip=_format_number(row["avg_slippage"]),
            )
        )
    lines.append("")
    return "\n".join(lines)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Report timestamp-aligned D0 XGB source performance"
    )
    parser.add_argument("--days", type=int, default=60, help="Largest window in days")
    parser.add_argument("--format", choices=("json", "md"), default="md")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--as-of", help="UTC ISO timestamp for deterministic runs")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    windows = tuple(window for window in (7, 15, 30, 60) if window <= args.days)
    if args.days not in windows:
        windows = tuple(sorted(set(windows + (args.days,))))
    trading = get_conn("trading")
    weather = get_conn("weather")
    try:
        report = build_timestamp_alignment_report(
            trading,
            weather,
            as_of=_as_utc(args.as_of),
            windows=windows,
        )
    finally:
        trading.close()
        weather.close()
    content = (
        json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.format == "json"
        else format_markdown(report)
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content, encoding="utf-8")
    else:
        print(content, end="" if content.endswith("\n") else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
