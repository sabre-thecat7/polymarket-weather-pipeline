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


def _pf(gross_profit: float, gross_loss: float) -> float | None:
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 3)
    if gross_profit > 0:
        return None
    return None


def _add_pnl(stats: dict[str, Any], prefix: str, pnl: float) -> None:
    stats[f"{prefix}_pnl"] += pnl
    if pnl >= 0:
        stats[f"{prefix}_gross_profit"] += pnl
    else:
        stats[f"{prefix}_gross_loss"] += abs(pnl)


def _empty_stats() -> dict[str, Any]:
    return {
        "position_count": 0,
        "closed_count": 0,
        "open_count": 0,
        "near_zero_open_count": 0,
        "missing_price_count": 0,
        "closed_pnl": 0.0,
        "closed_gross_profit": 0.0,
        "closed_gross_loss": 0.0,
        "open_cost": 0.0,
        "open_value": 0.0,
        "open_mtm": 0.0,
        "open_gross_profit": 0.0,
        "open_gross_loss": 0.0,
        "yes_open_cost": 0.0,
        "yes_open_mtm": 0.0,
        "yes_open_count": 0,
        "no_open_cost": 0.0,
        "no_open_mtm": 0.0,
        "no_open_count": 0,
        "yes_closed_pnl": 0.0,
        "no_closed_pnl": 0.0,
    }


def _latest_yes_price(
    market_conn: sqlite3.Connection,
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
    row = market_conn.execute(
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
    cache[key] = (
        _safe_float(row["yes_price"] if isinstance(row, sqlite3.Row) else row[0]) if row else None
    )
    return cache[key]


def _open_position_value(side: str, shares: float, yes_price: float | None) -> float | None:
    if yes_price is None:
        return None
    normalized = str(side or "").upper()
    if normalized == "YES":
        return shares * yes_price
    if normalized == "NO":
        return shares * (1.0 - yes_price)
    return None


def _finalize_stats(stats: dict[str, Any]) -> dict[str, Any]:
    closed_gp = stats["closed_gross_profit"]
    closed_gl = stats["closed_gross_loss"]
    mtm_gp = stats["closed_gross_profit"] + stats["open_gross_profit"]
    mtm_gl = stats["closed_gross_loss"] + stats["open_gross_loss"]
    stats["closed_pnl"] = round(stats["closed_pnl"], 2)
    stats["open_cost"] = round(stats["open_cost"], 2)
    stats["open_value"] = round(stats["open_value"], 2)
    stats["open_mtm"] = round(stats["open_mtm"], 2)
    stats["mtm_pnl"] = round(stats["closed_pnl"] + stats["open_mtm"], 2)
    stats["total_pnl"] = stats["mtm_pnl"]
    stats["realized_pf"] = _pf(closed_gp, closed_gl)
    stats["mtm_pf"] = _pf(mtm_gp, mtm_gl)
    for key in (
        "yes_open_cost",
        "yes_open_mtm",
        "no_open_cost",
        "no_open_mtm",
        "yes_closed_pnl",
        "no_closed_pnl",
    ):
        stats[key] = round(stats[key], 2)
    return stats


def _load_positions(
    trading_conn: sqlite3.Connection,
    *,
    mode: str,
    cutoff: datetime,
) -> list[dict[str, Any]]:
    trading_conn.row_factory = sqlite3.Row
    position_columns = _columns(trading_conn, "v2_positions")
    order_columns = _columns(trading_conn, "v2_orders")
    required_position_columns = {
        "id",
        "order_id",
        "city",
        "market_date",
        "bucket",
        "side",
        "shares",
        "cost_basis",
        "status",
        "created_at",
        "mode",
    }
    required_order_columns = {
        "id",
        "mode",
        "signal_source",
        "lead_hours",
        "execution_algo",
    }
    if not required_position_columns.issubset(position_columns):
        return []
    if not required_order_columns.issubset(order_columns):
        return []

    order_action_filter = ""
    if "order_action" in order_columns:
        order_action_filter = "AND UPPER(COALESCE(o.order_action, 'BUY')) = 'BUY'"

    rows = trading_conn.execute(
        f"""
        SELECT
            p.id AS position_id,
            p.order_id,
            p.city,
            p.market_date,
            p.bucket,
            p.side,
            {_select_expr(position_columns, "p", "entry_price")},
            p.shares,
            p.cost_basis,
            p.status AS position_status,
            {_select_expr(position_columns, "p", "pnl")},
            p.created_at AS position_created_at,
            {_select_expr(position_columns, "p", "clob_token_id", "position_token_id")},
            {_select_expr(order_columns, "o", "condition_id")},
            {_select_expr(order_columns, "o", "clob_token_id", "order_token_id")},
            {_select_expr(order_columns, "o", "edge")},
            {_select_expr(order_columns, "o", "price", "order_price")},
            {_select_expr(order_columns, "o", "observed_max_source")},
            {_select_expr(order_columns, "o", "observed_max_age_min")}
        FROM v2_positions p
        JOIN v2_orders o ON o.id = p.order_id
        WHERE p.mode = ?
          AND o.mode = ?
          AND (LOWER(COALESCE(p.status, '')) = 'open' OR p.created_at >= ?)
          AND o.execution_algo = ?
          AND LOWER(COALESCE(o.signal_source, '')) = 'xgb'
          AND o.lead_hours = 0
          {order_action_filter}
        ORDER BY p.created_at ASC, p.id ASC
        """,
        (mode, mode, cutoff.isoformat(), v2cfg.V2_D0_XGB_ALGO_NAME),
    ).fetchall()
    return [dict(row) for row in rows]


def _row_current_pnl(
    row: dict[str, Any],
    market_conn: sqlite3.Connection,
    cache: dict[tuple[str, str], float | None],
) -> tuple[float | None, bool]:
    status = str(row.get("position_status") or "").lower()
    if status == "open":
        cost = _safe_float(row.get("cost_basis"))
        shares = _safe_float(row.get("shares"))
        token_id = row.get("position_token_id") or row.get("order_token_id")
        yes_price = _latest_yes_price(
            market_conn,
            condition_id=row.get("condition_id"),
            token_id=token_id,
            cache=cache,
        )
        value = _open_position_value(str(row.get("side") or ""), shares, yes_price)
        if value is None:
            return None, False
        return value - cost, cost > 0 and value <= max(0.5, cost * 0.05)
    return _safe_float(row.get("pnl")), False


def _policy_should_skip(policy: str, row: dict[str, Any], cluster: dict[str, Any]) -> bool:
    side = str(row.get("side") or "").upper()
    if policy == "baseline":
        return False
    if policy == "max_cluster_open_count_3":
        return cluster["kept_open_count"] >= 3
    if policy == "near_zero_cluster_stop_3":
        return cluster["near_zero_open_count"] >= 3
    if policy in {"drawdown_stop_40_or_60pct", "no_drawdown_stop_40_or_60pct"}:
        if policy == "no_drawdown_stop_40_or_60pct" and side != "NO":
            return False
        open_cost = cluster["open_cost"]
        open_mtm = cluster["open_mtm"]
        drawdown_ratio = open_mtm / open_cost if open_cost > 0 else 0.0
        return open_mtm <= -40.0 or drawdown_ratio <= -0.60
    raise ValueError(f"Unknown concentration policy: {policy}")


def _benchmark_policies(
    positions: list[dict[str, Any]],
    market_conn: sqlite3.Connection,
) -> dict[str, dict[str, Any]]:
    policies = [
        "baseline",
        "max_cluster_open_count_3",
        "near_zero_cluster_stop_3",
        "drawdown_stop_40_or_60pct",
        "no_drawdown_stop_40_or_60pct",
    ]
    results: dict[str, dict[str, Any]] = {}
    for policy in policies:
        price_cache: dict[tuple[str, str], float | None] = {}
        clusters: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
            lambda: {
                "kept_count": 0,
                "kept_open_count": 0,
                "open_cost": 0.0,
                "open_mtm": 0.0,
                "near_zero_open_count": 0,
            }
        )
        kept_gp = kept_gl = skipped_loss_avoided = missed_profit = 0.0
        kept_count = skipped_count = unpriced_count = skipped_unpriced_count = 0
        skipped_examples: list[dict[str, Any]] = []
        for row in positions:
            key = (
                str(row.get("city") or "unknown"),
                str(row.get("market_date") or "unknown"),
                str(row.get("side") or "unknown").upper(),
            )
            current_pnl, near_zero = _row_current_pnl(row, market_conn, price_cache)
            cluster = clusters[key]
            if _policy_should_skip(policy, row, cluster):
                skipped_count += 1
                if current_pnl is None:
                    skipped_unpriced_count += 1
                elif current_pnl < 0:
                    skipped_loss_avoided += abs(current_pnl)
                else:
                    missed_profit += current_pnl
                if len(skipped_examples) < 10:
                    skipped_examples.append(
                        {
                            "city": key[0],
                            "market_date": key[1],
                            "side": key[2],
                            "bucket": row.get("bucket"),
                            "pnl": None if current_pnl is None else round(current_pnl, 2),
                        }
                    )
                continue
            kept_count += 1
            if current_pnl is None:
                unpriced_count += 1
            elif current_pnl >= 0:
                kept_gp += current_pnl
            else:
                kept_gl += abs(current_pnl)
            cluster["kept_count"] += 1
            if str(row.get("position_status") or "").lower() == "open":
                cluster["kept_open_count"] += 1
                cost = _safe_float(row.get("cost_basis"))
                cluster["open_cost"] += cost
                if current_pnl is not None:
                    cluster["open_mtm"] += current_pnl
                if near_zero:
                    cluster["near_zero_open_count"] += 1
        results[policy] = {
            "kept_count": kept_count,
            "skipped_count": skipped_count,
            "unpriced_count": unpriced_count,
            "skipped_unpriced_count": skipped_unpriced_count,
            "gross_profit": round(kept_gp, 2),
            "gross_loss": round(kept_gl, 2),
            "mtm_pf": _pf(kept_gp, kept_gl),
            "mtm_pnl": round(kept_gp - kept_gl, 2),
            "skipped_loss_avoided": round(skipped_loss_avoided, 2),
            "missed_profit": round(missed_profit, 2),
            "skipped_examples": skipped_examples,
        }
    return results


def _apply_position_to_stats(
    row: dict[str, Any],
    stats_list: list[dict[str, Any]],
    market_conn: sqlite3.Connection,
    price_cache: dict[tuple[str, str], float | None],
) -> None:
    side = str(row.get("side") or "unknown").upper()
    status = str(row.get("position_status") or "").lower()
    for stats in stats_list:
        stats["position_count"] += 1

    if status == "open":
        cost = _safe_float(row.get("cost_basis"))
        shares = _safe_float(row.get("shares"))
        token_id = row.get("position_token_id") or row.get("order_token_id")
        yes_price = _latest_yes_price(
            market_conn,
            condition_id=row.get("condition_id"),
            token_id=token_id,
            cache=price_cache,
        )
        value = _open_position_value(side, shares, yes_price)
        for stats in stats_list:
            stats["open_count"] += 1
            stats["open_cost"] += cost
            if side == "YES":
                stats["yes_open_count"] += 1
                stats["yes_open_cost"] += cost
            elif side == "NO":
                stats["no_open_count"] += 1
                stats["no_open_cost"] += cost
        if value is None:
            for stats in stats_list:
                stats["missing_price_count"] += 1
            return
        mtm = value - cost
        near_zero = cost > 0 and value <= max(0.5, cost * 0.05)
        for stats in stats_list:
            stats["open_value"] += value
            stats["open_mtm"] += mtm
            if mtm >= 0:
                stats["open_gross_profit"] += mtm
            else:
                stats["open_gross_loss"] += abs(mtm)
            if near_zero:
                stats["near_zero_open_count"] += 1
            if side == "YES":
                stats["yes_open_mtm"] += mtm
            elif side == "NO":
                stats["no_open_mtm"] += mtm
        return

    pnl = _safe_float(row.get("pnl"))
    for stats in stats_list:
        stats["closed_count"] += 1
        _add_pnl(stats, "closed", pnl)
        if side == "YES":
            stats["yes_closed_pnl"] += pnl
        elif side == "NO":
            stats["no_closed_pnl"] += pnl


def build_report_from_conns(
    trading_conn: sqlite3.Connection,
    market_conn: sqlite3.Connection,
    *,
    mode: str = "live",
    hours: int = 24,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    market_conn.row_factory = sqlite3.Row
    current_time = _now(now)
    cutoff = current_time - timedelta(hours=hours)
    positions = _load_positions(trading_conn, mode=mode, cutoff=cutoff)
    price_cache: dict[tuple[str, str], float | None] = {}
    summary = _empty_stats()
    city_stats: dict[str, dict[str, Any]] = defaultdict(_empty_stats)
    cluster_stats: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(_empty_stats)

    for row in positions:
        city = str(row.get("city") or "unknown")
        market_date = str(row.get("market_date") or "unknown")
        side = str(row.get("side") or "unknown").upper()
        _apply_position_to_stats(
            row,
            [summary, city_stats[city], cluster_stats[(city, market_date, side)]],
            market_conn,
            price_cache,
        )

    city_rows = []
    for city, stats in city_stats.items():
        row = _finalize_stats(dict(stats))
        row["city"] = city
        city_rows.append(row)
    city_rows.sort(key=lambda item: item["total_pnl"])

    cluster_rows = []
    for (city, market_date, side), stats in cluster_stats.items():
        row = _finalize_stats(dict(stats))
        row["city"] = city
        row["market_date"] = market_date
        row["side"] = side
        cluster_rows.append(row)
    cluster_rows.sort(key=lambda item: item["total_pnl"])

    return {
        "summary": _finalize_stats(summary),
        "city_rows": city_rows,
        "cluster_rows": cluster_rows,
        "benchmarks": _benchmark_policies(positions, market_conn),
        "meta": {
            "mode": mode,
            "hours": hours,
            "now": current_time.isoformat(),
            "cutoff": cutoff.isoformat(),
            "strategy": v2cfg.V2_D0_XGB_ALGO_NAME,
        },
    }


def _money(value: Any) -> str:
    return f"${_safe_float(value):+,.2f}"


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# D0 XGB Concentration Report",
        "",
        f"- Mode: `{report['meta']['mode']}`",
        f"- Hours: `{report['meta']['hours']}`",
        f"- Cutoff: `{report['meta']['cutoff']}`",
        f"- Closed PnL: `{_money(summary['closed_pnl'])}`",
        f"- Open MTM: `{_money(summary['open_mtm'])}`",
        f"- Total MTM PnL: `{_money(summary['mtm_pnl'])}`",
        f"- Realized PF: `{summary['realized_pf']}`",
        f"- MTM PF: `{summary['mtm_pf']}`",
        f"- Missing open prices: `{summary['missing_price_count']}`",
        "",
        "## City Rows",
        "",
        "| City | Total PnL | MTM PF | Realized PF | Closed PnL | Open MTM | Open Cost | Open | Near Zero | Missing Px | NO Open Cost/MTM | YES Open Cost/MTM |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["city_rows"]:
        lines.append(
            "| {city} | {total} | {mtm_pf} | {realized_pf} | {closed} | {open_mtm} | {open_cost} | {open_count} | {near_zero} | {missing_price} | {no_cost}/{no_mtm} | {yes_cost}/{yes_mtm} |".format(
                city=row["city"],
                total=_money(row["total_pnl"]),
                mtm_pf=row["mtm_pf"],
                realized_pf=row["realized_pf"],
                closed=_money(row["closed_pnl"]),
                open_mtm=_money(row["open_mtm"]),
                open_cost=f"${row['open_cost']:,.2f}",
                open_count=row["open_count"],
                near_zero=row["near_zero_open_count"],
                missing_price=row["missing_price_count"],
                no_cost=f"${row['no_open_cost']:,.2f}",
                no_mtm=_money(row["no_open_mtm"]),
                yes_cost=f"${row['yes_open_cost']:,.2f}",
                yes_mtm=_money(row["yes_open_mtm"]),
            )
        )
    lines.extend(
        [
            "",
            "## City/Side/Date Clusters",
            "",
            "| City | Date | Side | Total PnL | MTM PF | Realized PF | Closed PnL | Open MTM | Open Cost | Open | Near Zero | Missing Px |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in report["cluster_rows"]:
        lines.append(
            "| {city} | {market_date} | {side} | {total} | {mtm_pf} | {realized_pf} | {closed} | {open_mtm} | {open_cost} | {open_count} | {near_zero} | {missing_price} |".format(
                city=row["city"],
                market_date=row["market_date"],
                side=row["side"],
                total=_money(row["total_pnl"]),
                mtm_pf=row["mtm_pf"],
                realized_pf=row["realized_pf"],
                closed=_money(row["closed_pnl"]),
                open_mtm=_money(row["open_mtm"]),
                open_cost=f"${row['open_cost']:,.2f}",
                open_count=row["open_count"],
                near_zero=row["near_zero_open_count"],
                missing_price=row["missing_price_count"],
            )
        )
    lines.extend(
        [
            "",
            "## Benchmarks",
            "",
            "| Policy | Kept | Skipped | Unpriced Kept | Unpriced Skipped | MTM PnL | MTM PF | Loss Avoided | Missed Profit |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for name, row in report["benchmarks"].items():
        lines.append(
            f"| {name} | {row['kept_count']} | {row['skipped_count']} | {row['unpriced_count']} | {row['skipped_unpriced_count']} | {_money(row['mtm_pnl'])} | {row['mtm_pf']} | {_money(row['skipped_loss_avoided'])} | {_money(row['missed_profit'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Report live D0 XGB concentration and analysis-only guard benchmarks."
    )
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=["json", "md"], default="json")
    parser.add_argument("--output")
    parser.add_argument("--now")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    trading_conn = get_conn("trading")
    market_conn = get_conn("market")
    try:
        report = build_report_from_conns(
            trading_conn,
            market_conn,
            mode=args.mode,
            hours=args.hours,
            now=args.now,
        )
    finally:
        trading_conn.close()
        market_conn.close()

    if args.format == "md":
        text = render_markdown(report)
    else:
        text = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
