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
from wallet_analytics.patterns import edge_bucket, price_band  # noqa: E402
from wallet_analytics.strategy_layer import (  # noqa: E402
    CandidateKey,
    WalletStrategyStore,
    wallet_pattern_store_status,
)

TERMINAL_STATUSES = frozenset({"closed", "resolved", "settled"})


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


def _sqlite_utc_expr(column: str) -> str:
    return (
        "datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE("
        f"{column}, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', ''))"
    )


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _safe_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        result = int(float(value))
    except (TypeError, ValueError):
        return None
    return result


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


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [row for row in rows if str(row.get("status") or "").lower() in TERMINAL_STATUSES]
    realized_closed = [row for row in closed if _safe_float(row.get("pnl")) is not None]
    pnl_values = [_safe_float(row.get("pnl")) or 0.0 for row in realized_closed]
    pnl = round(sum(pnl_values), 2) if pnl_values else 0.0
    cost_basis = round(
        sum(_safe_float(row.get("cost_basis")) or 0.0 for row in realized_closed),
        2,
    )
    return {
        "orders": len(rows),
        "closed": len(closed),
        "open": sum(1 for row in rows if str(row.get("status") or "").lower() == "open"),
        "missing_pnl": len(closed) - len(realized_closed),
        "pnl": pnl,
        "pf": _pf(pnl_values),
        "cost_basis": cost_basis,
        "roi": round(pnl / cost_basis, 3) if cost_basis and pnl_values else None,
    }


def _group(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field) or "unknown")].append(row)

    output = []
    for value, items in sorted(grouped.items()):
        summary = _summary(items)
        summary["value"] = value
        output.append(summary)
    return sorted(output, key=lambda item: (item["pnl"], item["closed"]), reverse=True)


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
        "summary": _summary([]),
        "by_wallet_pattern": [],
        "by_wallet_pattern_source": [],
        "by_current_wallet_pattern": [],
        "by_side": [],
        "by_city": [],
        "by_city_worst": [],
        "by_source": [],
        "by_price_band": [],
        "by_edge_bucket": [],
        "wallet_pattern_store_status": "unknown",
    }


def _load_rows(
    conn: sqlite3.Connection,
    *,
    mode: str,
    cutoff: datetime,
) -> tuple[list[dict[str, Any]], list[str]]:
    position_columns = _columns(conn, "v2_positions")
    order_columns = _columns(conn, "v2_orders")
    required_position_columns = {
        "id",
        "order_id",
        "mode",
        "status",
        "pnl",
        "cost_basis",
        "created_at",
    }
    required_order_columns = {
        "id",
        "mode",
        "signal_source",
        "lead_hours",
        "execution_algo",
    }
    missing_position = sorted(required_position_columns - position_columns)
    missing_order = sorted(required_order_columns - order_columns)
    warnings = []
    if missing_position:
        warnings.append("missing v2_positions columns: " + ", ".join(missing_position))
    if missing_order:
        warnings.append("missing v2_orders columns: " + ", ".join(missing_order))
    if warnings:
        return [], warnings

    where = [
        "p.mode = ?",
        "o.mode = ?",
        f"{_sqlite_utc_expr('p.created_at')} >= datetime(?)",
        "LOWER(COALESCE(o.signal_source, '')) = 'xgb'",
        "o.lead_hours = 0",
        "o.execution_algo = ?",
    ]
    params: list[Any] = [
        mode,
        mode,
        cutoff.strftime("%Y-%m-%d %H:%M:%S"),
        v2cfg.V2_D0_XGB_ALGO_NAME,
    ]
    if "order_action" in order_columns:
        where.append("UPPER(COALESCE(o.order_action, 'BUY')) = 'BUY'")

    rows = conn.execute(
        f"""
        SELECT
            p.id AS position_id,
            p.order_id,
            {_select_expr(position_columns, "p", "status")},
            {_select_expr(position_columns, "p", "pnl")},
            {_select_expr(position_columns, "p", "cost_basis", default="0")},
            {_select_expr(position_columns, "p", "exit_strategy")},
            p.created_at,
            {_coalesce_expr("city", ((order_columns, "o", "city"), (position_columns, "p", "city")))},
            {_coalesce_expr("market_date", ((order_columns, "o", "market_date"), (position_columns, "p", "market_date")))},
            {_coalesce_expr("bucket", ((order_columns, "o", "bucket"), (position_columns, "p", "bucket")))},
            {_coalesce_expr("side", ((order_columns, "o", "side"), (position_columns, "p", "side")))},
            {_select_expr(position_columns, "p", "entry_price")},
            {_select_expr(order_columns, "o", "price", "order_price")},
            {_select_expr(order_columns, "o", "edge")},
            o.signal_source,
            o.lead_hours,
            {_select_expr(order_columns, "o", "model_variant", default="'unknown'")},
            {_select_expr(order_columns, "o", "observed_max_source")},
            {_select_expr(order_columns, "o", "observed_max_age_min")},
            {_select_expr(order_columns, "o", "local_hour")},
            {_select_expr(order_columns, "o", "hours_to_peak")},
            {_select_expr(order_columns, "o", "wallet_pattern_label")},
            {_select_expr(order_columns, "o", "wallet_pattern_sample_count")},
            {_select_expr(order_columns, "o", "wallet_pattern_pf")}
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        WHERE {" AND ".join(where)}
        ORDER BY p.created_at ASC, p.id ASC
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows], []


def _classify_rows(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    store = WalletStrategyStore(conn)
    for row in rows:
        side = str(row.get("side") or "unknown").upper()
        row["side"] = side
        source = str(row.get("observed_max_source") or "unknown").strip() or "unknown"
        row["observed_max_source"] = source
        entry_price = _safe_float(row.get("order_price")) or _safe_float(row.get("entry_price"))
        row["price_band"] = price_band(entry_price)
        row["edge_bucket"] = edge_bucket(_safe_float(row.get("edge")))
        signal_time_label = row.get("wallet_pattern_label")
        if signal_time_label:
            row["wallet_pattern_source"] = "signal_time"
            row["wallet_pattern_sample_count"] = (
                _safe_int(row.get("wallet_pattern_sample_count")) or 0
            )
            row["wallet_pattern_pf"] = _safe_float(row.get("wallet_pattern_pf"))
        else:
            row["wallet_pattern_label"] = "wallet_pattern_unknown"
            row["wallet_pattern_sample_count"] = 0
            row["wallet_pattern_pf"] = None
            row["wallet_pattern_source"] = "missing_signal_time"

        try:
            decision = store.classify(
                CandidateKey(
                    city=str(row.get("city") or "unknown"),
                    side=side,
                    bucket=str(row.get("bucket") or "unknown"),
                    price=entry_price,
                    edge=_safe_float(row.get("edge")),
                    lead_hours=_safe_int(row.get("lead_hours")),
                    local_hour=_safe_int(row.get("local_hour")),
                    hours_to_peak=_safe_float(row.get("hours_to_peak")),
                    observed_max_source=source,
                    observed_max_age_min=_safe_float(row.get("observed_max_age_min")),
                )
            )
        except sqlite3.Error:
            row["current_wallet_pattern_label"] = "wallet_pattern_unknown"
            row["current_wallet_pattern_source"] = "store_unavailable"
            continue

        row["current_wallet_pattern_label"] = decision.label
        row["current_wallet_pattern_sample_count"] = decision.sample_count
        row["current_wallet_pattern_pf"] = decision.historical_pf
        row["current_wallet_pattern_source"] = "current_aggregate"


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    current_time = _now(now)
    previous_row_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        cutoff = current_time - timedelta(hours=hours)
        rows, schema_warnings = _load_rows(conn, mode=mode, cutoff=cutoff)
        store_status = wallet_pattern_store_status(conn)
        if store_status != "ready":
            schema_warnings = [
                *schema_warnings,
                f"wallet_pattern_results store is {store_status}; rows without signal-time labels are current-aggregate/unknown only",
            ]
        if not rows:
            empty = _empty_report(
                current_time=current_time,
                mode=mode,
                hours=hours,
                schema_warnings=schema_warnings,
            )
            empty["wallet_pattern_store_status"] = store_status
            return empty

        _classify_rows(conn, rows)
        by_city = _group(rows, "city")
        return {
            "generated_at": current_time.isoformat(),
            "mode": mode,
            "hours": hours,
            "schema_warnings": schema_warnings,
            "wallet_pattern_store_status": store_status,
            "summary": _summary(rows),
            "by_wallet_pattern": _group(rows, "wallet_pattern_label"),
            "by_wallet_pattern_source": _group(rows, "wallet_pattern_source"),
            "by_current_wallet_pattern": _group(rows, "current_wallet_pattern_label"),
            "by_side": _group(rows, "side"),
            "by_city": by_city[:25],
            "by_city_worst": sorted(
                by_city,
                key=lambda item: (item["pnl"], -item["closed"]),
            )[:25],
            "by_source": _group(rows, "observed_max_source"),
            "by_price_band": _group(rows, "price_band"),
            "by_edge_bucket": _group(rows, "edge_bucket"),
        }
    finally:
        conn.row_factory = previous_row_factory


def _fmt_money(value: Any) -> str:
    number = _safe_float(value) or 0.0
    return f"${number:+,.2f}"


def _fmt_pf(value: Any) -> str:
    if value is None:
        return "n/a"
    if value == "inf":
        return "inf"
    return f"{float(value):.3f}"


def _fmt_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100:.1f}%"


def _table(title: str, rows: list[dict[str, Any]]) -> list[str]:
    output = [f"## {title}", "", "| Segment | Orders | Closed | Open | PnL | PF | ROI |"]
    output.append("|---|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        output.append(
            "| {value} | {orders} | {closed} | {open_} | {pnl} | {pf} | {roi} |".format(
                value=row.get("value"),
                orders=row.get("orders", 0),
                closed=row.get("closed", 0),
                open_=row.get("open", 0),
                pnl=_fmt_money(row.get("pnl")),
                pf=_fmt_pf(row.get("pf")),
                roi=_fmt_pct(row.get("roi")),
            )
        )
    output.append("")
    return output


def format_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# D0 XGB Wallet Strategy Layer",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| generated_at | {report['generated_at']} |",
        f"| mode | {report['mode']} |",
        f"| hours | {report['hours']} |",
        f"| wallet_pattern_store_status | {report.get('wallet_pattern_store_status', 'unknown')} |",
        f"| orders | {summary['orders']} |",
        f"| closed | {summary['closed']} |",
        f"| open | {summary['open']} |",
        f"| pnl | {_fmt_money(summary['pnl'])} |",
        f"| pf | {_fmt_pf(summary['pf'])} |",
        f"| cost_basis | {_fmt_money(summary['cost_basis'])} |",
        f"| roi | {_fmt_pct(summary['roi'])} |",
        f"| missing_pnl | {summary['missing_pnl']} |",
        "",
    ]
    if report.get("schema_warnings"):
        lines.extend(["## Schema Warnings", ""])
        lines.extend(f"- {warning}" for warning in report["schema_warnings"])
        lines.append("")
    lines.extend(_table("By Wallet Pattern", report["by_wallet_pattern"]))
    lines.extend(_table("By Wallet Pattern Source", report.get("by_wallet_pattern_source", [])))
    lines.extend(
        _table(
            "Research Only: By Current Wallet Pattern Aggregate",
            report.get("by_current_wallet_pattern", []),
        )
    )
    lines.extend(_table("By Side", report["by_side"]))
    lines.extend(_table("By Source", report["by_source"]))
    lines.extend(_table("By Price Band", report.get("by_price_band", [])))
    lines.extend(_table("By Edge Bucket", report.get("by_edge_bucket", [])))
    lines.extend(_table("Top Cities By PnL", report["by_city"]))
    lines.extend(_table("Worst Cities By PnL", report["by_city_worst"]))
    return "\n".join(lines).rstrip() + "\n"


def render_markdown(report: dict[str, Any]) -> str:
    return format_markdown(report)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D0 XGB performance by wallet pattern.")
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=["json", "md"], default="md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()

    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_markdown(report), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
