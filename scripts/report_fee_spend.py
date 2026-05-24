from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_path  # noqa: E402

TAKER_FEE_RATE = 0.05
ROLE_TAKER = "taker"
ROLE_MAKER = "maker"
ROLE_UNKNOWN = "unknown"
GROUP_FIELDS = (
    "order_action",
    "signal_source",
    "execution_algo",
    "side",
    "lead_label",
    "fee_role",
    "exit_reason",
)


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


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return set()
    columns: set[str] = set()
    for row in rows:
        columns.add(str(row["name"] if isinstance(row, sqlite3.Row) else row[1]))
    return columns


def _select_expr(
    columns: set[str],
    alias: str,
    column: str,
    output_name: str | None = None,
    default: str = "NULL",
) -> str:
    output = output_name or column
    if column in columns:
        return f"{alias}.{column} AS {output}"
    return f"{default} AS {output}"


def _iso_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def estimate_taker_fee(shares: float, price: float) -> float:
    return shares * TAKER_FEE_RATE * price * (1.0 - price)


def _lead_label(lead_hours: Any) -> str:
    try:
        lead = int(lead_hours)
    except (TypeError, ValueError):
        return "unknown"
    if lead < 12:
        return "D-0"
    if lead <= 24:
        return "D-1"
    if lead <= 48:
        return "D-2"
    return f"{lead}h"


def _assign_role(roles: dict[str, str], order_id: Any, role: str) -> None:
    if order_id in (None, ""):
        return
    key = str(order_id)
    existing = roles.get(key)
    if existing is None or existing == role:
        roles[key] = role
    else:
        roles[key] = ROLE_UNKNOWN


def classify_trade_roles(trades: list[dict[str, Any]] | None) -> dict[str, str]:
    roles: dict[str, str] = {}
    for trade in trades or []:
        if not isinstance(trade, dict):
            continue
        _assign_role(roles, trade.get("taker_order_id"), ROLE_TAKER)
        _assign_role(roles, trade.get("takerOrderId"), ROLE_TAKER)
        _assign_role(roles, trade.get("taker_orderID"), ROLE_TAKER)
        maker_orders = trade.get("maker_orders") or []
        if not isinstance(maker_orders, list):
            continue
        for maker_order in maker_orders:
            if not isinstance(maker_order, dict):
                continue
            _assign_role(roles, maker_order.get("order_id"), ROLE_MAKER)
            _assign_role(roles, maker_order.get("orderID"), ROLE_MAKER)
    return roles


def _load_fills(
    conn: sqlite3.Connection,
    *,
    mode: str,
    cutoff: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    conn.row_factory = sqlite3.Row
    order_columns = _columns(conn, "v2_orders")
    fill_columns = _columns(conn, "v2_fills")
    required_order = {"id", "mode"}
    required_fill = {"order_id", "shares_filled", "fill_price", "fill_ts"}
    missing = [f"v2_orders.{name}" for name in sorted(required_order - order_columns)]
    missing += [f"v2_fills.{name}" for name in sorted(required_fill - fill_columns)]
    if missing:
        return [], missing

    mode_filter = "AND o.mode = ?" if "mode" in order_columns else ""
    params: list[Any] = [_iso_z(cutoff)]
    if mode_filter:
        params.append(mode)

    rows = conn.execute(
        f"""
        SELECT
            f.rowid AS fill_rowid,
            f.order_id,
            f.shares_filled,
            f.fill_price,
            f.fill_ts,
            {_select_expr(order_columns, "o", "mode")},
            {_select_expr(order_columns, "o", "clob_order_id")},
            {_select_expr(order_columns, "o", "order_hash")},
            {_select_expr(order_columns, "o", "city")},
            {_select_expr(order_columns, "o", "market_date")},
            {_select_expr(order_columns, "o", "bucket")},
            {_select_expr(order_columns, "o", "side")},
            {_select_expr(order_columns, "o", "status", "order_status")},
            {_select_expr(order_columns, "o", "execution_algo")},
            {_select_expr(order_columns, "o", "signal_source")},
            {_select_expr(order_columns, "o", "lead_hours")},
            {_select_expr(order_columns, "o", "order_action", default="'BUY'")},
            {_select_expr(order_columns, "o", "exit_reason")}
        FROM v2_fills f
        JOIN v2_orders o ON o.id = f.order_id
        WHERE datetime(replace(f.fill_ts, 'Z', '+00:00')) >= datetime(replace(?, 'Z', '+00:00'))
          {mode_filter}
        ORDER BY datetime(replace(f.fill_ts, 'Z', '+00:00')) ASC, f.rowid ASC
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows], []


def _role_for_fill(row: dict[str, Any], roles: dict[str, str]) -> str:
    value = row.get("clob_order_id")
    if value not in (None, ""):
        role = roles.get(str(value))
        if role in {ROLE_TAKER, ROLE_MAKER}:
            return role
    return ROLE_UNKNOWN


def _empty_metrics() -> dict[str, Any]:
    return {
        "fill_count": 0,
        "order_ids": set(),
        "filled_shares": 0.0,
        "notional": 0.0,
        "classified_taker_fee": 0.0,
        "unknown_conservative_fee": 0.0,
        "total_conservative_fee": 0.0,
        "maker_notional": 0.0,
        "taker_notional": 0.0,
        "unknown_notional": 0.0,
    }


def _accumulate(metrics: dict[str, Any], fill: dict[str, Any]) -> None:
    metrics["fill_count"] += 1
    metrics["order_ids"].add(fill.get("order_id"))
    metrics["filled_shares"] += fill["shares"]
    metrics["notional"] += fill["notional"]
    metrics["classified_taker_fee"] += fill["classified_taker_fee"]
    metrics["unknown_conservative_fee"] += fill["unknown_conservative_fee"]
    metrics["total_conservative_fee"] += fill["conservative_fee"]
    metrics["maker_notional"] += fill["maker_notional"]
    metrics["taker_notional"] += fill["taker_notional"]
    metrics["unknown_notional"] += fill["unknown_notional"]


def _finalize_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    result = dict(metrics)
    order_ids = result.pop("order_ids", set())
    result["order_count"] = len(order_ids)
    return result


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    clob_trades: list[dict[str, Any]] | None = None,
    clob_error: str | None = None,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    now_dt = _now(now)
    cutoff = now_dt - timedelta(hours=hours)
    fills, schema_missing = _load_fills(conn, mode=mode, cutoff=cutoff)
    roles = classify_trade_roles(clob_trades) if clob_error is None else {}

    fee_role_counts: Counter[str] = Counter()
    summary_metrics = _empty_metrics()
    grouped: dict[str, dict[str, dict[str, Any]]] = {
        field: defaultdict(_empty_metrics) for field in GROUP_FIELDS
    }
    output_fills: list[dict[str, Any]] = []
    matched_order_ids: set[Any] = set()
    unmatched_order_ids: set[Any] = set()

    for row in fills:
        shares = _safe_float(row.get("shares_filled"))
        price = _safe_float(row.get("fill_price"))
        row_notional = shares * price
        estimated_fee = estimate_taker_fee(shares, price)
        role = _role_for_fill(row, roles)
        fee_role_counts[role] += 1

        order_id = row.get("order_id")
        if role in {ROLE_TAKER, ROLE_MAKER}:
            matched_order_ids.add(order_id)
        else:
            unmatched_order_ids.add(order_id)

        classified_taker_fee = 0.0
        unknown_conservative = 0.0
        conservative_fee = 0.0
        maker_notional = 0.0
        taker_notional = 0.0
        unknown_notional = 0.0
        if role == ROLE_TAKER:
            classified_taker_fee = estimated_fee
            conservative_fee = estimated_fee
            taker_notional = row_notional
        elif role == ROLE_MAKER:
            maker_notional = row_notional
        else:
            unknown_conservative = estimated_fee
            conservative_fee = estimated_fee
            unknown_notional = row_notional

        fill = {
            "fill_rowid": row.get("fill_rowid"),
            "order_id": order_id,
            "fill_ts": row.get("fill_ts"),
            "mode": row.get("mode"),
            "city": row.get("city"),
            "market_date": row.get("market_date"),
            "bucket": row.get("bucket"),
            "side": row.get("side"),
            "order_status": row.get("order_status"),
            "order_action": row.get("order_action") or "BUY",
            "exit_reason": row.get("exit_reason"),
            "execution_algo": row.get("execution_algo"),
            "signal_source": row.get("signal_source"),
            "lead_hours": row.get("lead_hours"),
            "lead_label": _lead_label(row.get("lead_hours")),
            "clob_order_id": row.get("clob_order_id"),
            "order_hash": row.get("order_hash"),
            "shares": shares,
            "price": price,
            "notional": row_notional,
            "fee_role": role,
            "estimated_fee": estimated_fee,
            "conservative_fee": conservative_fee,
            "classified_taker_fee": classified_taker_fee,
            "unknown_conservative_fee": unknown_conservative,
            "maker_notional": maker_notional,
            "taker_notional": taker_notional,
            "unknown_notional": unknown_notional,
        }
        output_fills.append(fill)
        _accumulate(summary_metrics, fill)
        for field in GROUP_FIELDS:
            value = str(fill.get(field) or "unknown")
            grouped[field][value]
            _accumulate(grouped[field][value], fill)

    group_rows: dict[str, list[dict[str, Any]]] = {}
    for field, values in grouped.items():
        group_rows[field] = [
            {"value": value, **_finalize_metrics(metrics)}
            for value, metrics in sorted(values.items())
        ]

    notes = [
        "Fee formula: shares * 0.05 * price * (1 - price).",
        "Makers are classified as zero fee for this report; unknown roles are conservative estimates, not classified actual fees.",
    ]
    if clob_error:
        notes.append("CLOB trades unavailable; all fills without injected roles are unknown.")
    if schema_missing:
        notes.append("Required schema missing; report contains no fill rows.")

    summary = _finalize_metrics(summary_metrics)
    summary["fee_role_counts"] = dict(sorted(fee_role_counts.items()))
    summary["classified_total_fee"] = summary["classified_taker_fee"]
    summary["max_fee_if_unknowns_are_takers"] = (
        summary["classified_taker_fee"] + summary["unknown_conservative_fee"]
    )
    summary["clob_trade_count"] = len(clob_trades or []) if clob_error is None else 0
    summary["matched_order_count"] = len(matched_order_ids)
    summary["unmatched_order_count"] = len(unmatched_order_ids)

    return {
        "mode": mode,
        "hours": hours,
        "as_of_ts": _iso_z(now_dt),
        "cutoff_ts": _iso_z(cutoff),
        "clob_error": clob_error,
        "schema_missing": schema_missing,
        "summary": summary,
        "groups": group_rows,
        "fills": output_fills,
        "notes": notes,
    }


def _money(value: Any) -> str:
    return f"${_safe_float(value):,.4f}"


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# Fee Spend Report",
        "",
        f"- Mode: `{report['mode']}`",
        f"- Window: `{report['hours']}` hours",
        f"- As of: `{report['as_of_ts']}`",
        f"- Cutoff: `{report['cutoff_ts']}`",
    ]
    if report.get("clob_error"):
        lines.append(f"- CLOB error: `{report['clob_error']}`")
    if report.get("schema_missing"):
        lines.append(f"- Schema missing: `{', '.join(report['schema_missing'])}`")
    lines.extend(
        [
            "",
            "## Summary",
            "",
            "| What | Value |",
            "|---|---:|",
            f"| Fills | {summary['fill_count']} |",
            f"| Orders | {summary['order_count']} |",
            f"| Shares | {summary['filled_shares']:,.4f} |",
            f"| Notional | {_money(summary['notional'])} |",
            f"| Classified Taker Fee | {_money(summary['classified_taker_fee'])} |",
            f"| Unknown Conservative Fee | {_money(summary['unknown_conservative_fee'])} |",
            f"| Max Fee If Unknowns Are Takers | {_money(summary['max_fee_if_unknowns_are_takers'])} |",
            f"| Maker Notional | {_money(summary['maker_notional'])} |",
            f"| Taker Notional | {_money(summary['taker_notional'])} |",
            f"| Unknown Notional | {_money(summary['unknown_notional'])} |",
            f"| CLOB Trades Loaded | {summary['clob_trade_count']} |",
            f"| Matched Orders | {summary['matched_order_count']} |",
            f"| Unmatched Orders | {summary['unmatched_order_count']} |",
            "",
            "## Role Counts",
            "",
            "| Role | Fills |",
            "|---|---:|",
        ]
    )
    for role, count in summary["fee_role_counts"].items():
        lines.append(f"| {role} | {count} |")
    lines.extend(
        [
            "",
            "## Groups",
            "",
        ]
    )
    for field in GROUP_FIELDS:
        lines.extend(
            [
                f"### {field}",
                "",
                "| Value | Fills | Orders | Notional | Taker Fee | Unknown Conservative Fee |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for group in report["groups"].get(field, []):
            lines.append(
                "| {value} | {fill_count} | {order_count} | {notional} | {taker} | {unknown} |".format(
                    value=group["value"],
                    fill_count=group["fill_count"],
                    order_count=group["order_count"],
                    notional=_money(group["notional"]),
                    taker=_money(group["classified_taker_fee"]),
                    unknown=_money(group["unknown_conservative_fee"]),
                )
            )
        lines.append("")
    lines.extend(["", "## Notes", ""])
    for note in report["notes"]:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def _set_readonly_api_creds(client: Any) -> None:
    creds = client.derive_api_key()
    client.set_api_creds(creds)


def _fetch_clob_trades(cutoff: datetime) -> tuple[list[dict[str, Any]] | None, str | None]:
    try:
        from py_clob_client_v2.clob_types import TradeParams

        from v2.clob_client import create_clob_client

        client = create_clob_client(set_api_creds=False)
        _set_readonly_api_creds(client)
        trades = client.get_trades(params=TradeParams(after=int(cutoff.timestamp())))
        if not isinstance(trades, list):
            return [], None
        return [trade for trade in trades if isinstance(trade, dict)], None
    except Exception as exc:
        return None, exc.__class__.__name__


def _open_trading_conn_readonly() -> sqlite3.Connection:
    path = quote(get_path("trading"), safe="/:")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Report read-only Polymarket v2 fill fee spend by CLOB maker/taker role."
    )
    parser.add_argument("--mode", choices=["live", "dry"], default="live")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=["json", "md"], default="json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    now_dt = _now(None)
    cutoff = now_dt - timedelta(hours=args.hours)
    clob_trades, clob_error = _fetch_clob_trades(cutoff) if args.mode == "live" else ([], None)
    conn = _open_trading_conn_readonly()
    try:
        report = build_report_from_conn(
            conn,
            mode=args.mode,
            hours=args.hours,
            clob_trades=clob_trades,
            clob_error=clob_error,
            now=now_dt,
        )
    finally:
        conn.close()

    if args.format == "md":
        print(render_markdown(report))
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
