from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import DB_PATHS  # noqa: E402
from v2 import config as v2cfg  # noqa: E402

D1_YES_LOTTO_ALGOS = frozenset({"passive_limit_yes_lotto", "d1_yes_lotto_limit_escalation"})
D1_YES_LOTTO_CAP_USD = v2cfg.V2_D1_YES_LOTTO_LIVE_BUDGET_USD
OPEN_ORDER_STATUSES = frozenset({"new", "sent", "acked", "partial", "open"})


def _connect(path: Path) -> sqlite3.Connection:
    db_path = path.expanduser()
    if not db_path.exists():
        raise FileNotFoundError(f"D1 YES lotto metrics DB not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        [table],
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _select_column(columns: set[str], column: str, alias: str | None = None) -> str:
    output = alias or column
    if column in columns:
        return f"{column} AS {output}"
    return f"NULL AS {output}"


def _safe_float(value: Any, default: float | None = 0.0) -> float | None:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_label(value: Any, fallback: str = "unknown") -> str:
    label = str(value).strip() if value is not None else ""
    return label or fallback


def _status(value: Any) -> str:
    return _safe_label(value).lower()


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_recent(row: dict[str, Any], cutoff: datetime) -> bool:
    ts = _parse_ts(row.get("created_at")) or _parse_ts(row.get("ts"))
    if ts is None:
        return True
    return ts >= cutoff


def _is_d1_yes_lotto_order(row: dict[str, Any]) -> bool:
    city = _safe_label(row.get("city"), "")
    source = _safe_label(row.get("signal_source"), "").lower()
    side = _safe_label(row.get("side"), "").upper()
    price = _safe_float(row.get("price"), None)
    lead_hours = _safe_float(row.get("lead_hours"), None)
    if city not in v2cfg.V2_D1_YES_LOTTO_LIVE_CITIES:
        return False
    if source not in {"ols", "xgb"}:
        return False
    if side != "YES":
        return False
    if lead_hours is None or not 12 <= lead_hours <= 24:
        return False

    algo = _safe_label(row.get("execution_algo"), "").lower()
    status = _status(row.get("status"))
    reject_reason = _safe_label(row.get("reject_reason"), "").lower()
    has_lotto_price = (
        price is not None and price > 0.0 and price < v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE
    )
    if status == "rejected":
        return (
            has_lotto_price
            or algo in D1_YES_LOTTO_ALGOS
            or "yes_lotto" in reject_reason
            or "d1_yes_lotto" in reject_reason
        )
    return has_lotto_price


def _fetch_orders(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    if not _table_exists(conn, "v2_orders"):
        return [], set()

    columns = _columns(conn, "v2_orders")
    select_cols = [
        "rowid AS _rowid",
        _select_column(columns, "id"),
        _select_column(columns, "ts"),
        _select_column(columns, "created_at"),
        _select_column(columns, "city"),
        _select_column(columns, "market_date"),
        _select_column(columns, "bucket"),
        _select_column(columns, "side"),
        _select_column(columns, "price"),
        _select_column(columns, "size_usd"),
        _select_column(columns, "shares"),
        _select_column(columns, "edge"),
        _select_column(columns, "signal_source"),
        _select_column(columns, "status"),
        _select_column(columns, "mode"),
        _select_column(columns, "reject_reason"),
        _select_column(columns, "execution_algo"),
        _select_column(columns, "lead_hours"),
        _select_column(columns, "repost_count"),
        _select_column(columns, "updated_at"),
        _select_column(columns, "attempt_started_at"),
        _select_column(columns, "execution_stage"),
        _select_column(columns, "terminal_reason"),
    ]
    where = []
    params: list[Any] = []
    if "mode" in columns:
        where.append("mode = ?")
        params.append(mode)
    sql = f"SELECT {', '.join(select_cols)} FROM v2_orders"
    if where:
        sql += " WHERE " + " AND ".join(where)

    cutoff_base = now or datetime.now(timezone.utc)
    if cutoff_base.tzinfo is None:
        cutoff_base = cutoff_base.replace(tzinfo=timezone.utc)
    cutoff = cutoff_base.astimezone(timezone.utc) - timedelta(hours=hours)

    orders = []
    for row in conn.execute(sql, params).fetchall():
        item = dict(row)
        item["order_key"] = item.get("id") if item.get("id") is not None else item["_rowid"]
        if _is_recent(item, cutoff) and _is_d1_yes_lotto_order(item):
            orders.append(item)
    return orders, columns


def _chunks(values: list[Any], size: int = 500) -> list[list[Any]]:
    return [values[i : i + size] for i in range(0, len(values), size)]


def _fetch_position_rows(
    conn: sqlite3.Connection,
    order_ids: list[Any],
    *,
    mode: str,
) -> list[dict[str, Any]]:
    if not order_ids or not _table_exists(conn, "v2_positions"):
        return []
    columns = _columns(conn, "v2_positions")
    if "order_id" not in columns:
        return []

    select_cols = [
        "order_id",
        _select_column(columns, "pnl"),
        _select_column(columns, "status"),
        _select_column(columns, "mode"),
    ]
    rows: list[dict[str, Any]] = []
    for chunk in _chunks(order_ids):
        placeholders = ", ".join("?" for _ in chunk)
        params: list[Any] = list(chunk)
        where = [f"order_id IN ({placeholders})"]
        if "mode" in columns:
            where.append("mode = ?")
            params.append(mode)
        sql = f"SELECT {', '.join(select_cols)} FROM v2_positions WHERE {' AND '.join(where)}"
        rows.extend(dict(row) for row in conn.execute(sql, params).fetchall())
    return rows


def _position_stats(position_rows: list[dict[str, Any]]) -> tuple[dict[Any, float], int]:
    pnl_by_order: dict[Any, float] = defaultdict(float)
    open_positions = 0
    for row in position_rows:
        status = _status(row.get("status"))
        if status == "open":
            open_positions += 1
        pnl = _safe_float(row.get("pnl"), None)
        if pnl is None:
            continue
        if status and status not in {"closed", "resolved", "settled"}:
            continue
        pnl_by_order[row["order_id"]] += pnl
    return dict(pnl_by_order), open_positions


def _fill_count(
    conn: sqlite3.Connection,
    order_ids: list[Any],
    *,
    fallback: int,
) -> int:
    if not order_ids or not _table_exists(conn, "v2_fills"):
        return fallback
    columns = _columns(conn, "v2_fills")
    if "order_id" not in columns:
        return fallback
    total = 0
    for chunk in _chunks(order_ids):
        placeholders = ", ".join("?" for _ in chunk)
        row = conn.execute(
            f"SELECT COUNT(*) FROM v2_fills WHERE order_id IN ({placeholders})",
            chunk,
        ).fetchone()
        total += int(row[0] or 0)
    return total


def _filled_order_ids_from_fills(conn: sqlite3.Connection, order_ids: list[Any]) -> set[Any]:
    if not order_ids or not _table_exists(conn, "v2_fills"):
        return set()
    columns = _columns(conn, "v2_fills")
    if "order_id" not in columns:
        return set()
    filled_order_ids: set[Any] = set()
    for chunk in _chunks(order_ids):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT DISTINCT order_id FROM v2_fills WHERE order_id IN ({placeholders})",
            chunk,
        ).fetchall()
        filled_order_ids.update(row["order_id"] for row in rows)
    return filled_order_ids


def _fill_cost_by_order(conn: sqlite3.Connection, order_ids: list[Any]) -> dict[Any, float]:
    if not order_ids or not _table_exists(conn, "v2_fills"):
        return {}
    columns = _columns(conn, "v2_fills")
    required = {"order_id", "shares_filled", "fill_price"}
    if not required.issubset(columns):
        return {}
    costs: dict[Any, float] = defaultdict(float)
    for chunk in _chunks(order_ids):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT order_id, shares_filled, fill_price
                FROM v2_fills
                WHERE order_id IN ({placeholders})""",
            chunk,
        ).fetchall()
        for row in rows:
            costs[row["order_id"]] += (_safe_float(row["shares_filled"], 0.0) or 0.0) * (
                _safe_float(row["fill_price"], 0.0) or 0.0
            )
    return {order_id: round(cost, 2) for order_id, cost in costs.items()}


def _fill_shares_by_order(conn: sqlite3.Connection, order_ids: list[Any]) -> dict[Any, float]:
    if not order_ids or not _table_exists(conn, "v2_fills"):
        return {}
    columns = _columns(conn, "v2_fills")
    required = {"order_id", "shares_filled"}
    if not required.issubset(columns):
        return {}
    shares_by_order: dict[Any, float] = defaultdict(float)
    for chunk in _chunks(order_ids):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT order_id, shares_filled
                FROM v2_fills
                WHERE order_id IN ({placeholders})""",
            chunk,
        ).fetchall()
        for row in rows:
            shares_by_order[row["order_id"]] += _safe_float(row["shares_filled"], 0.0) or 0.0
    return {order_id: round(shares, 8) for order_id, shares in shares_by_order.items()}


def _profit_factor(gross_profit: float, gross_loss: float) -> float | None:
    if gross_loss <= 0:
        return None
    return round(gross_profit / gross_loss, 2)


def _empty_group(label_key: str, label: str) -> dict[str, Any]:
    return {
        label_key: label,
        "order_count": 0,
        "filled_count": 0,
        "rejected_count": 0,
        "open_count": 0,
        "cancel_count": 0,
        "size_usd": 0.0,
        "cap_used_usd": 0.0,
        "net_pnl": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "profit_factor": None,
    }


def _add_order_metrics(
    group: dict[str, Any],
    order: dict[str, Any],
    *,
    pnl: float,
    has_size: bool,
    is_filled: bool,
    cap_used_usd: float,
) -> None:
    status = _status(order.get("status"))
    size_usd = _safe_float(order.get("size_usd"), 0.0) if has_size else 0.0
    group["order_count"] += 1
    group["size_usd"] = round(group["size_usd"] + (size_usd or 0.0), 2)
    if is_filled:
        group["filled_count"] += 1
    if status == "rejected":
        group["rejected_count"] += 1
    if status in OPEN_ORDER_STATUSES:
        group["open_count"] += 1
    if status in {"cancelled", "canceled"}:
        group["cancel_count"] += 1
    group["cap_used_usd"] = round(group["cap_used_usd"] + cap_used_usd, 2)
    group["net_pnl"] = round(group["net_pnl"] + pnl, 2)
    if pnl > 0:
        group["gross_profit"] = round(group["gross_profit"] + pnl, 2)
    elif pnl < 0:
        group["gross_loss"] = round(group["gross_loss"] + abs(pnl), 2)


def _finalize_group(group: dict[str, Any]) -> dict[str, Any]:
    group["profit_factor"] = _profit_factor(group["gross_profit"], group["gross_loss"])
    return group


def _group_orders(
    orders: list[dict[str, Any]],
    pnl_by_order: dict[Any, float],
    *,
    label_key: str,
    row_key: str,
    has_size: bool,
    filled_order_ids: set[Any],
    cap_used_by_order: dict[Any, float],
) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for order in orders:
        label = _safe_label(order.get(row_key))
        group = groups.setdefault(label, _empty_group(label_key, label))
        _add_order_metrics(
            group,
            order,
            pnl=pnl_by_order.get(order["order_key"], 0.0),
            has_size=has_size,
            is_filled=order["order_key"] in filled_order_ids,
            cap_used_usd=cap_used_by_order.get(order["order_key"], 0.0),
        )
    return sorted(
        (_finalize_group(group) for group in groups.values()),
        key=lambda row: (-row["order_count"], row[label_key]),
    )


def _reject_reasons(orders: list[dict[str, Any]], *, has_size: bool) -> list[dict[str, Any]]:
    reasons: dict[str, dict[str, Any]] = {}
    for order in orders:
        if _status(order.get("status")) != "rejected":
            continue
        reason = _safe_label(order.get("reject_reason"))
        item = reasons.setdefault(reason, {"reason": reason, "count": 0, "size_usd": 0.0})
        item["count"] += 1
        if has_size:
            item["size_usd"] = round(
                item["size_usd"] + (_safe_float(order.get("size_usd"), 0.0) or 0.0),
                2,
            )
    return sorted(reasons.values(), key=lambda row: (-row["count"], row["reason"]))


def _age_seconds(start: Any, end: Any) -> float | None:
    parsed_start = _parse_ts(start)
    parsed_end = _parse_ts(end)
    if parsed_start is None or parsed_end is None:
        return None
    return round((parsed_end - parsed_start).total_seconds(), 1)


def _group_label_counts(
    orders: list[dict[str, Any]],
    *,
    label_key: str,
    output_key: str,
    has_size: bool,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for order in orders:
        label = _safe_label(order.get(label_key), "unknown")
        row = grouped.setdefault(label, {output_key: label, "count": 0, "size_usd": 0.0})
        row["count"] += 1
        if has_size:
            row["size_usd"] += _safe_float(order.get("size_usd"), 0.0) or 0.0
    return sorted(
        (
            {
                output_key: row[output_key],
                "count": row["count"],
                "size_usd": round(row["size_usd"], 2),
            }
            for row in grouped.values()
        ),
        key=lambda row: (-row["count"], row[output_key]),
    )


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str = "dry",
    hours: int = 48,
) -> dict[str, Any]:
    hours = max(int(hours), 1)
    orders, order_columns = _fetch_orders(conn, mode=mode, hours=hours)
    order_ids = [order["order_key"] for order in orders]
    position_rows = _fetch_position_rows(conn, order_ids, mode=mode)
    pnl_by_order, open_position_count = _position_stats(position_rows)

    has_size = "size_usd" in order_columns
    status_filled_order_ids = {
        order["order_key"] for order in orders if _status(order.get("status")) == "filled"
    }
    fills_table_available = _table_exists(conn, "v2_fills") and "order_id" in _columns(
        conn, "v2_fills"
    )
    fill_order_ids = (
        _filled_order_ids_from_fills(conn, order_ids) if fills_table_available else set()
    )
    filled_order_ids = status_filled_order_ids | fill_order_ids
    fill_cost_by_order = _fill_cost_by_order(conn, order_ids)
    fill_shares_by_order = _fill_shares_by_order(conn, order_ids)
    filled_count = len(filled_order_ids)
    rejected_count = sum(1 for order in orders if _status(order.get("status")) == "rejected")
    open_count = sum(1 for order in orders if _status(order.get("status")) in OPEN_ORDER_STATUSES)
    cancel_count = sum(
        1 for order in orders if _status(order.get("status")) in {"cancelled", "canceled"}
    )
    fill_count = _fill_count(conn, order_ids, fallback=filled_count)
    repost_count = (
        sum(_safe_int(order.get("repost_count")) for order in orders)
        if "repost_count" in order_columns
        else None
    )
    crossed_order_ids = {
        order["order_key"]
        for order in orders
        if _safe_label(order.get("execution_stage"), "").lower() == "cross"
    }
    passive_order_ids = {
        order["order_key"]
        for order in orders
        if (
            _safe_label(order.get("execution_stage"), "").lower() == "passive"
            or _safe_label(order.get("execution_stage"), "").lower().startswith("improve")
        )
    }
    cancel_ages = [
        _age_seconds(
            order.get("attempt_started_at") or order.get("created_at"),
            order.get("updated_at"),
        )
        for order in orders
        if _status(order.get("status")) in {"cancelled", "canceled"}
    ]
    cancel_ages = [age for age in cancel_ages if age is not None]
    cancelled_unfilled_count = sum(
        1
        for order in orders
        if _status(order.get("status")) in {"cancelled", "canceled"}
        and order["order_key"] not in filled_order_ids
    )
    partial_fill_count = sum(
        1
        for order in orders
        if order["order_key"] in fill_shares_by_order and _status(order.get("status")) != "filled"
    )
    cancelled_partial_fill_count = sum(
        1
        for order in orders
        if order["order_key"] in fill_shares_by_order
        and _status(order.get("status")) in {"cancelled", "canceled"}
    )

    pnl_values = [pnl_by_order.get(order["order_key"], 0.0) for order in orders]
    gross_profit = round(float(sum(value for value in pnl_values if value > 0)), 2)
    gross_loss = round(float(sum(abs(value) for value in pnl_values if value < 0)), 2)
    net_pnl = round(float(sum(pnl_values)), 2)

    cap_used_usd = None
    cap_usage_pct = None
    cap_used_by_order: dict[Any, float] = {}
    if has_size:
        for order in orders:
            order_key = order["order_key"]
            status = _status(order.get("status"))
            if status == "rejected":
                continue
            size_usd = _safe_float(order.get("size_usd"), 0.0) or 0.0
            if status in {"cancelled", "canceled"}:
                if order_key in filled_order_ids:
                    cap_used_by_order[order_key] = fill_cost_by_order.get(order_key, size_usd)
                continue
            cap_used_by_order[order_key] = size_usd
        cap_used_usd = round(sum(cap_used_by_order.values()), 2)
        cap_usage_pct = round(cap_used_usd / D1_YES_LOTTO_CAP_USD * 100.0, 2)

    summary = {
        "mode": mode,
        "hours": hours,
        "order_count": len(orders),
        "filled_count": filled_count,
        "rejected_count": rejected_count,
        "open_count": open_count,
        "cancelled_count": cancel_count,
        "cancel_count": cancel_count,
        "fill_count": fill_count,
        "repost_count": repost_count,
        "cross_fill_count": len(filled_order_ids & crossed_order_ids),
        "passive_fill_count": len(filled_order_ids & passive_order_ids),
        "partial_fill_count": partial_fill_count,
        "cancelled_partial_fill_count": cancelled_partial_fill_count,
        "cancelled_unfilled_count": cancelled_unfilled_count,
        "avg_cancel_age_s": (
            round(sum(cancel_ages) / len(cancel_ages), 1) if cancel_ages else None
        ),
        "open_position_count": open_position_count,
        "net_pnl": net_pnl,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "profit_factor": _profit_factor(gross_profit, gross_loss),
        "cap_limit_usd": D1_YES_LOTTO_CAP_USD,
        "cap_used_usd": cap_used_usd,
        "cap_usage_pct": cap_usage_pct,
        "cap_usage_source": (
            "v2_orders.size_usd plus v2_fills for cancelled partials" if has_size else None
        ),
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "hours": hours,
        "summary": summary,
        "by_city": _group_orders(
            orders,
            pnl_by_order,
            label_key="city",
            row_key="city",
            has_size=has_size,
            filled_order_ids=filled_order_ids,
            cap_used_by_order=cap_used_by_order,
        ),
        "by_source": _group_orders(
            orders,
            pnl_by_order,
            label_key="source",
            row_key="signal_source",
            has_size=has_size,
            filled_order_ids=filled_order_ids,
            cap_used_by_order=cap_used_by_order,
        ),
        "reject_reasons": _reject_reasons(orders, has_size=has_size),
        "terminal_reasons": _group_label_counts(
            orders,
            label_key="terminal_reason",
            output_key="reason",
            has_size=has_size,
        ),
        "execution_stages": _group_label_counts(
            orders,
            label_key="execution_stage",
            output_key="stage",
            has_size=has_size,
        ),
    }


def build_report(db_path: str | Path, *, mode: str = "dry", hours: int = 48) -> dict[str, Any]:
    with closing(_connect(Path(db_path))) as conn:
        return build_report_from_conn(conn, mode=mode, hours=hours)


def _markdown_cell(value: Any) -> str:
    if value is None:
        return "n/a"
    return str(value).replace("|", r"\|").replace("\n", " ")


def _format_cap(summary: dict[str, Any]) -> str:
    cap_used = summary.get("cap_used_usd")
    cap_limit = summary.get("cap_limit_usd")
    cap_pct = summary.get("cap_usage_pct")
    if cap_used is None or cap_limit is None or cap_pct is None:
        return "n/a"
    return f"${cap_used:.0f} / ${cap_limit:.0f} ({cap_pct:.1f}%)"


def _table(title: str, headers: list[str], rows: list[list[Any]]) -> str:
    lines = [f"## {title}", "", "| " + " | ".join(headers) + " |"]
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join(_markdown_cell(value) for value in row) + " |")
    return "\n".join(lines)


def render_markdown(payload: dict[str, Any]) -> str:
    summary = payload["summary"]
    generated_at = datetime.now(timezone.utc).isoformat()
    sections = [
        "# D1 YES Lotto Metrics",
        "",
        f"Generated at: `{generated_at}`",
        f"Mode: `{payload['mode']}`",
        f"Lookback: `{payload['hours']}h`",
        "",
        _table(
            "Summary",
            ["Metric", "Value"],
            [
                ["Orders", summary["order_count"]],
                ["Filled", summary["filled_count"]],
                ["Rejected", summary["rejected_count"]],
                ["Open", summary["open_count"]],
                ["Cancelled", summary["cancel_count"]],
                ["Fill count", summary["fill_count"]],
                ["Repost count", summary["repost_count"]],
                ["Cross fills", summary["cross_fill_count"]],
                ["Passive fills", summary["passive_fill_count"]],
                ["Partial fills", summary["partial_fill_count"]],
                ["Cancelled partial fills", summary["cancelled_partial_fill_count"]],
                ["Cancelled unfilled", summary["cancelled_unfilled_count"]],
                ["Avg cancel age seconds", summary["avg_cancel_age_s"]],
                ["Net PnL", summary["net_pnl"]],
                ["Gross profit", summary["gross_profit"]],
                ["Gross loss", summary["gross_loss"]],
                ["Profit factor", summary["profit_factor"]],
                ["Cap usage", _format_cap(summary)],
            ],
        ),
        "",
        _table(
            "By City",
            ["City", "Orders", "Open", "Filled", "Rejected", "PnL"],
            [
                [
                    row["city"],
                    row["order_count"],
                    row["open_count"],
                    row["filled_count"],
                    row["rejected_count"],
                    row["net_pnl"],
                ]
                for row in payload["by_city"]
            ],
        ),
        "",
        _table(
            "By Source",
            ["Source", "Orders", "Open", "Filled", "Rejected", "PnL"],
            [
                [
                    row["source"],
                    row["order_count"],
                    row["open_count"],
                    row["filled_count"],
                    row["rejected_count"],
                    row["net_pnl"],
                ]
                for row in payload["by_source"]
            ],
        ),
        "",
        _table(
            "Reject Reasons",
            ["Reason", "Count", "Size USD"],
            [[row["reason"], row["count"], row["size_usd"]] for row in payload["reject_reasons"]],
        ),
        "",
        _table(
            "Terminal Reasons",
            ["Reason", "Count", "Size USD"],
            [[row["reason"], row["count"], row["size_usd"]] for row in payload["terminal_reasons"]],
        ),
        "",
        _table(
            "Execution Stages",
            ["Stage", "Count", "Size USD"],
            [[row["stage"], row["count"], row["size_usd"]] for row in payload["execution_stages"]],
        ),
        "",
    ]
    return "\n".join(str(section) for section in sections)


build_markdown = render_markdown


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D1 YES lotto sleeve metrics.")
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--mode", choices=["dry", "live"], default="dry")
    parser.add_argument("--hours", type=int, default=48)
    parser.add_argument("--output", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    payload = build_report(args.trading_db_path, mode=args.mode, hours=args.hours)
    text = (
        json.dumps(payload, indent=2, sort_keys=True) if args.as_json else render_markdown(payload)
    )

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
