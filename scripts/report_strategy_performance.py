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

TERMINAL_STATUSES = frozenset({"closed", "resolved", "settled"})
FIXED_TP_STRATEGIES = frozenset({"d0_xgb_yes_lotto_fixed_tp", "d0_xgb_no_fixed_tp"})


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


def _safe_float(value: Any) -> float:
    try:
        result = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _lead_family(signal_source: str, lead_hours: int | None, exit_strategy: str) -> str | None:
    source = (signal_source or "").lower()
    if source == "xgb" and lead_hours == 0 and exit_strategy in FIXED_TP_STRATEGIES:
        return "XGB D0 fixed TP"
    if source == "ols" and lead_hours is not None and 12 <= lead_hours <= 24:
        return "OLS D1"
    if source == "ols" and lead_hours is not None and 24 < lead_hours <= 48:
        return "OLS D2"
    return None


def _price_tier(price: Any) -> str:
    value = _safe_float(price)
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


def _pf(values: list[float]) -> float | str | None:
    gross_profit = sum(value for value in values if value > 0)
    gross_loss = -sum(value for value in values if value < 0)
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 3)
    if gross_profit > 0:
        return "inf"
    return None


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [
        row
        for row in rows
        if str(row.get("status") or "").lower() in TERMINAL_STATUSES and row.get("pnl") is not None
    ]
    open_rows = [row for row in rows if str(row.get("status") or "").lower() == "open"]
    pnl_values = [_safe_float(row.get("pnl")) for row in closed]
    gross_profit = round(sum(value for value in pnl_values if value > 0), 2)
    gross_loss = round(-sum(value for value in pnl_values if value < 0), 2)
    cost_basis = round(sum(_safe_float(row.get("cost_basis")) for row in closed), 2)
    pnl = round(sum(pnl_values), 2)
    wins = sum(1 for value in pnl_values if value > 0)
    return {
        "orders": len(rows),
        "closed": len(closed),
        "open": len(open_rows),
        "pnl": pnl,
        "pf": _pf(pnl_values),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "win_rate": round(wins / len(closed), 3) if closed else None,
        "cost_basis": cost_basis,
        "roi": round(pnl / cost_basis, 3) if cost_basis else None,
    }


def _group(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field) or "unknown")].append(row)
    output = []
    for value, items in sorted(grouped.items()):
        summary = _summarize(items)
        summary["value"] = value
        output.append(summary)
    return sorted(output, key=lambda item: (item["pnl"], item["closed"]), reverse=True)


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    cutoff = (_parse_now(now) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    created_expr = _sqlite_utc_expr("COALESCE(p.created_at, o.created_at)")
    rows = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT
                p.id AS position_id,
                p.status,
                p.mode,
                p.city,
                p.market_date,
                p.bucket,
                p.side,
                p.entry_price,
                p.cost_basis,
                p.pnl,
                p.exit_strategy,
                p.created_at,
                o.signal_source,
                COALESCE(o.model_variant, 'unknown') AS model_variant,
                o.lead_hours,
                o.price AS order_price,
                o.edge
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.mode = ?
              AND {created_expr} >= datetime(?)
              AND COALESCE(o.order_action, 'BUY') = 'BUY'
            """,
            [mode, cutoff],
        ).fetchall()
    ]

    scoped = []
    for row in rows:
        lead_hours = _safe_int(row.get("lead_hours"))
        family = _lead_family(
            str(row.get("signal_source") or ""),
            lead_hours,
            str(row.get("exit_strategy") or ""),
        )
        if family is None:
            continue
        row["family"] = family
        row["lead_bucket"] = (
            "D0" if lead_hours == 0 else "D1" if lead_hours and lead_hours <= 24 else "D2"
        )
        row["family_side"] = f"{family} {str(row.get('side') or '').upper()}"
        row["price_tier"] = _price_tier(row.get("order_price") or row.get("entry_price"))
        row["edge_bucket"] = _edge_bucket(row.get("edge"))
        scoped.append(row)

    by_family = []
    for family in ("XGB D0 fixed TP", "OLS D1", "OLS D2"):
        items = [row for row in scoped if row["family"] == family]
        summary = _summarize(items)
        summary["family"] = family
        by_family.append(summary)

    return {
        "generated_at": _parse_now(now).isoformat(),
        "mode": mode,
        "hours": hours,
        "summary": _summarize(scoped),
        "by_family": by_family,
        "by_side": _group(scoped, "side"),
        "by_family_side": _group(scoped, "family_side"),
        "by_price_tier": _group(scoped, "price_tier"),
        "by_edge_bucket": _group(scoped, "edge_bucket"),
        "by_city": _group(scoped, "city")[:25],
    }


def build_report(*, mode: str, hours: int, now: datetime | str | None = None) -> dict[str, Any]:
    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=mode, hours=hours, now=now)
        return report
    finally:
        conn.close()


def _fmt_money(value: Any) -> str:
    return f"${_safe_float(value):+,.2f}"


def _fmt_pf(value: Any) -> str:
    if value is None:
        return "n/a"
    return str(value) if value == "inf" else f"{float(value):.3f}"


def _fmt_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100:.1f}%"


def _table(title: str, rows: list[dict[str, Any]], label_key: str) -> list[str]:
    out = [f"## {title}", "", "| Segment | Orders | Closed | Open | PnL | PF | Win Rate | ROI |"]
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        out.append(
            "| {label} | {orders} | {closed} | {open_} | {pnl} | {pf} | {wr} | {roi} |".format(
                label=row.get(label_key),
                orders=row.get("orders", 0),
                closed=row.get("closed", 0),
                open_=row.get("open", 0),
                pnl=_fmt_money(row.get("pnl")),
                pf=_fmt_pf(row.get("pf")),
                wr=_fmt_pct(row.get("win_rate")),
                roi=_fmt_pct(row.get("roi")),
            )
        )
    out.append("")
    return out


def format_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Strategy Performance",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| generated_at | {report['generated_at']} |",
        f"| mode | {report['mode']} |",
        f"| hours | {report['hours']} |",
        f"| total_pnl | {_fmt_money(report['summary']['pnl'])} |",
        f"| total_pf | {_fmt_pf(report['summary']['pf'])} |",
        "",
    ]
    lines.extend(_table("By Strategy", report["by_family"], "family"))
    lines.extend(_table("By Side", report["by_side"], "value"))
    lines.extend(_table("By Price Tier", report["by_price_tier"], "value"))
    lines.extend(_table("By Edge Bucket", report["by_edge_bucket"], "value"))
    lines.extend(_table("Top Cities By PnL", report["by_city"], "value"))
    return "\n".join(lines).rstrip() + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Report XGB D0 TP and OLS D1/D2 strategy performance."
    )
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=["md", "json"], default="md")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = build_report(mode=args.mode, hours=args.hours)
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(format_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
