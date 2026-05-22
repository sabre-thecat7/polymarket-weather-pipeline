from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from db_router import get_conn
from v2 import config as v2cfg

OPEN_BUY_STATUSES = {"new", "sent", "acked", "partial"}
POLICY_CHECK_STATUSES = OPEN_BUY_STATUSES | {"filled"}
OPEN_EXPOSURE_STATUSES = {"new", "sent", "acked", "partial", "filled"}
REJECT_WATCH_REASONS = ("below_min_shares", "clob_no_response")


def _sqlite_utc_expr(column: str) -> str:
    return (
        "datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE("
        f"{column}, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', ''))"
    )


def _row_dict(row: Any) -> dict[str, Any]:
    return dict(row)


def _fmt_money(value: float | int | None) -> str:
    return f"${float(value or 0.0):,.2f}"


def _fmt_pct(value: float | int | None) -> str:
    return f"{float(value or 0.0) * 100:.1f}%"


def _entry_band(price: Any) -> str:
    try:
        return v2cfg.live_entry_band(float(price))
    except (TypeError, ValueError):
        return "unknown"


def _numeric_price(value: Any) -> float | None:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price):
        return None
    return price


def _policy_price(row: dict[str, Any]) -> tuple[float | None, str | None]:
    candidates = [
        ("price", _numeric_price(row.get("price"))),
        ("posted_price", _numeric_price(row.get("posted_price"))),
        ("fill_price", _numeric_price(row.get("fill_price"))),
    ]
    present = [(source, price) for source, price in candidates if price is not None]
    if not present:
        return None, None
    source, price = max(present, key=lambda item: item[1])
    return price, source


def _edge_abs(value: Any) -> float:
    try:
        return abs(float(value))
    except (TypeError, ValueError):
        return 0.0


def _summarize_orders_by_lead(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_lead: dict[str, dict[str, Any]] = {}
    for row in rows:
        lead = str(row.get("lead_hours") or "unknown")
        metrics = by_lead.setdefault(
            lead,
            {"orders": 0, "notional": 0.0, "cities": set(), "reasons": {}},
        )
        metrics["orders"] += 1
        metrics["notional"] += float(row.get("size_usd") or 0.0)
        metrics["cities"].add(str(row.get("city") or ""))
        reason = row.get("reject_reason")
        if reason:
            reasons = metrics["reasons"]
            reason_text = str(reason)
            reasons[reason_text] = reasons.get(reason_text, 0) + 1

    summary_rows = []
    for lead, metrics in sorted(by_lead.items()):
        summary_rows.append(
            {
                "lead_hours": lead,
                "orders": metrics["orders"],
                "notional": round(metrics["notional"], 2),
                "cities": sorted(metrics["cities"]),
                "reject_reasons": sorted(
                    metrics["reasons"].items(),
                    key=lambda item: (-item[1], item[0]),
                ),
            }
        )
    return summary_rows


def _is_live_buy(row: dict[str, Any]) -> bool:
    return (
        str(row.get("mode") or "") == "live"
        and str(row.get("order_action") or "BUY").upper() == "BUY"
    )


def _is_accepted_buy(row: dict[str, Any]) -> bool:
    return _is_live_buy(row) and str(row.get("status") or "") in OPEN_BUY_STATUSES


def _is_policy_check_buy(row: dict[str, Any]) -> bool:
    return _is_live_buy(row) and str(row.get("status") or "") in POLICY_CHECK_STATUSES


def _is_d0_xgb_live_yes(row: dict[str, Any]) -> bool:
    side = str(row.get("side") or "").upper()
    source = str(row.get("signal_source") or "").lower()
    variant = str(row.get("variant") or row.get("model_variant") or "xgb_base")
    city = str(row.get("city") or "")
    return (
        side == "YES"
        and source == "xgb"
        and variant == "xgb_base"
        and city in v2cfg.V2_D0_XGB_LIVE_CITIES
        and v2cfg.is_d0_xgb_live_lead_hours(row.get("lead_hours"))
    )


def _classify_violation(row: dict[str, Any]) -> str | None:
    if not _is_policy_check_buy(row):
        return None

    side = str(row.get("side") or "").upper()
    if side != "NO":
        if side == "YES":
            if _is_d0_xgb_live_yes(row):
                return None
            if not v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED:
                return "accepted_non_no_buy"
            reject_reason = v2cfg.live_yes_lotto_reject_reason(
                city=str(row.get("city") or ""),
                lead_hours=row.get("lead_hours"),
                side=side,
                price=row.get("price"),
                edge=row.get("edge"),
                signal_source=str(row.get("signal_source", "ols") or "ols"),
                xgb_confirmed=row.get("xgb_confirmed"),
                xgb_disagree=row.get("xgb_disagree"),
            )
            if reject_reason is None:
                return None
        return "accepted_non_no_buy"

    try:
        lead_hours = int(row.get("lead_hours"))
    except (TypeError, ValueError):
        return "accepted_unknown_lead"

    city = str(row.get("city") or "")
    policy_price, policy_price_source = _policy_price(row)
    row["policy_price"] = policy_price
    row["policy_price_source"] = policy_price_source
    entry_band = _entry_band(policy_price)
    if v2cfg.is_d1_no_live_lead_hours(lead_hours):
        if city not in v2cfg.V2_D1_NO_LIVE_CITIES:
            return "accepted_d1_off_roster"
        if entry_band in v2cfg.live_no_blocked_entry_bands_for_lead(lead_hours):
            return "accepted_d1_blocked_band"
        if _edge_abs(row.get("edge")) < v2cfg.V2_D1_NO_MIN_EDGE:
            return "accepted_d1_below_min_edge"
        return None

    if v2cfg.is_d2_no_live_lead_hours(lead_hours):
        if not v2cfg.V2_D2_LIVE_ENABLED:
            return "accepted_d2_when_disabled"
        if city not in v2cfg.V2_D2_NO_LIVE_CITIES:
            return "accepted_d2_off_roster"
        if entry_band in v2cfg.live_no_blocked_entry_bands_for_lead(lead_hours):
            return "accepted_d2_blocked_band"
        if _edge_abs(row.get("edge")) < v2cfg.V2_D2_NO_MIN_EDGE:
            return "accepted_d2_below_min_edge"
        return None

    return "accepted_unsupported_lead"


def _fetch_recent_orders(hours: int) -> list[dict[str, Any]]:
    conn = get_conn("trading")
    conn.row_factory = None
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}
        execution_algo_select = (
            "execution_algo" if "execution_algo" in columns else "NULL AS execution_algo"
        )
        posted_price_select = (
            "posted_price" if "posted_price" in columns else "NULL AS posted_price"
        )
        order_ts = _sqlite_utc_expr("COALESCE(created_at, ts)")
        rows = conn.execute(
            f"""
            WITH fill_max AS (
                SELECT order_id, MAX(fill_price) AS fill_price
                FROM v2_fills
                GROUP BY order_id
            )
            SELECT id, ts, signal_id, city, market_date, bucket, side, price, size_usd,
                   edge, signal_source, status, lead_hours, mode, order_action,
                   reject_reason, {execution_algo_select}, {posted_price_select}, fill_max.fill_price,
                   created_at, updated_at
            FROM v2_orders
            LEFT JOIN fill_max ON fill_max.order_id = v2_orders.id
            WHERE mode = 'live'
              AND COALESCE(order_action, 'BUY') = 'BUY'
              AND {order_ts} > datetime('now', ?)
            ORDER BY v2_orders.id DESC
            """,
            [f"-{hours} hours"],
        ).fetchall()
        selected = [
            "id",
            "ts",
            "signal_id",
            "city",
            "market_date",
            "bucket",
            "side",
            "price",
            "size_usd",
            "edge",
            "signal_source",
            "status",
            "lead_hours",
            "mode",
            "order_action",
            "reject_reason",
            "execution_algo",
            "posted_price",
            "fill_price",
            "created_at",
            "updated_at",
        ]
        return [dict(zip(selected, row, strict=True)) for row in rows]
    finally:
        conn.close()


def _fetch_no_empty_book_passive_open() -> dict[str, Any]:
    conn = get_conn("trading")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}
        if "execution_algo" not in columns:
            return {"orders": 0, "notional": 0.0}
        row = conn.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(size_usd), 0)
            FROM v2_orders
            WHERE mode = 'live'
              AND COALESCE(order_action, 'BUY') = 'BUY'
              AND execution_algo = ?
              AND status IN ('new', 'sent', 'acked', 'partial')
            """,
            [v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME],
        ).fetchone()
        return {"orders": int(row[0] or 0), "notional": round(float(row[1] or 0.0), 2)}
    finally:
        conn.close()


def _fetch_recent_signal_summary(hours: int) -> list[dict[str, Any]]:
    conn = get_conn("trading")
    try:
        conn.row_factory = None
        signal_ts = _sqlite_utc_expr("ts")
        live_cities = sorted(v2cfg.V2_LIVE_CITIES)
        if live_cities:
            placeholders = ", ".join("?" for _ in live_cities)
            city_clause = f"AND city IN ({placeholders})"
            city_params: list[Any] = live_cities
        else:
            city_clause = ""
            city_params = []
        rows = conn.execute(
            f"""
            SELECT lead_hours, side, signal_source, city, COUNT(*) AS n
            FROM v2_signals
            WHERE {signal_ts} > datetime('now', ?)
                            AND lead_hours >= 12
                            AND lead_hours <= 48
              {city_clause}
            GROUP BY lead_hours, side, signal_source, city
            ORDER BY lead_hours, side, signal_source, n DESC, city
            """,
            [f"-{hours} hours", *city_params],
        ).fetchall()
        return [
            {
                "lead_hours": row[0],
                "side": row[1],
                "signal_source": row[2],
                "city": row[3],
                "count": row[4],
            }
            for row in rows
        ]
    finally:
        conn.close()


def _fetch_open_exposure() -> list[dict[str, Any]]:
    conn = get_conn("trading")
    try:
        conn.row_factory = None
        rows = conn.execute(
            """
            SELECT o.lead_hours, o.city, COUNT(*) AS orders, COALESCE(SUM(o.size_usd), 0) AS exposure
            FROM v2_orders o
            LEFT JOIN v2_positions p ON p.order_id = o.id
            WHERE o.mode = 'live'
              AND COALESCE(o.order_action, 'BUY') = 'BUY'
              AND o.side = 'NO'
              AND o.lead_hours >= 12
              AND o.lead_hours <= 48
              AND o.status IN ('new', 'sent', 'acked', 'partial', 'filled')
              AND (o.status != 'filled' OR p.status IS NULL OR p.status = 'open')
            GROUP BY o.lead_hours, o.city
            ORDER BY exposure DESC, o.lead_hours, o.city
            """
        ).fetchall()
        return [
            {"lead_hours": row[0], "city": row[1], "orders": row[2], "exposure": row[3]}
            for row in rows
        ]
    finally:
        conn.close()


def _fetch_same_key_over_cap() -> list[dict[str, Any]]:
    conn = get_conn("trading")
    try:
        conn.row_factory = None
        rows = conn.execute(
            """
            SELECT o.city, o.market_date, o.bucket, o.side,
                   COUNT(*) AS orders,
                   COALESCE(SUM(o.size_usd), 0) AS exposure,
                   GROUP_CONCAT(o.lead_hours) AS leads,
                   GROUP_CONCAT(o.id) AS order_ids
            FROM v2_orders o
            LEFT JOIN v2_positions p ON p.order_id = o.id
            WHERE o.mode = 'live'
              AND o.side = 'NO'
              AND o.lead_hours >= 12
              AND o.lead_hours <= 48
              AND COALESCE(o.order_action, 'BUY') = 'BUY'
              AND o.status IN ('new', 'sent', 'acked', 'partial', 'filled')
              AND (o.status != 'filled' OR p.status IS NULL OR p.status = 'open')
            GROUP BY o.city, o.market_date, o.bucket, o.side
            HAVING COUNT(*) > 1
            ORDER BY exposure DESC, orders DESC
            """
        ).fetchall()
        return [
            {
                "city": row[0],
                "market_date": row[1],
                "bucket": row[2],
                "side": row[3],
                "orders": row[4],
                "exposure": row[5],
                "leads": row[6],
                "order_ids": row[7],
            }
            for row in rows
        ]
    finally:
        conn.close()


def collect_monitor(hours: int = 24) -> dict[str, Any]:
    orders = _fetch_recent_orders(hours)
    accepted = [row for row in orders if _is_accepted_buy(row)]
    policy_checked = [row for row in orders if _is_policy_check_buy(row)]
    rejected = [row for row in orders if str(row.get("status") or "") == "rejected"]
    passive_rows = [
        row
        for row in orders
        if row.get("execution_algo") == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
    ]
    rejected_same_key = [
        row
        for row in rejected
        if row.get("reject_reason") == v2cfg.V2_LIVE_SAME_KEY_EXPOSURE_REJECT_REASON
    ]

    violation_rows = []
    for row in policy_checked:
        reason = _classify_violation(row)
        if reason:
            violation_rows.append({**row, "violation": reason})

    reject_reasons: dict[str, int] = {}
    for row in rejected:
        reason = str(row.get("reject_reason") or "unknown")
        reject_reasons[reason] = reject_reasons.get(reason, 0) + 1
    reject_watch = [
        {
            "reason": reason,
            "count": reject_reasons.get(reason, 0),
            "status": "WATCH" if reject_reasons.get(reason, 0) else "OK",
        }
        for reason in REJECT_WATCH_REASONS
    ]
    passive_by_status: dict[str, int] = {}
    passive_notional_by_status: dict[str, float] = {}
    for row in passive_rows:
        status = str(row.get("status") or "unknown")
        passive_by_status[status] = passive_by_status.get(status, 0) + 1
        passive_notional_by_status[status] = passive_notional_by_status.get(status, 0.0) + float(
            row.get("size_usd") or 0.0
        )

    exposure_rows = _fetch_open_exposure()
    exposure_total = round(sum(float(row["exposure"] or 0.0) for row in exposure_rows), 2)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "lookback_hours": hours,
        "config": {
            "d2_live_enabled": bool(v2cfg.V2_D2_LIVE_ENABLED),
            "live_max_lead_hours": int(v2cfg.V2_LIVE_MAX_LEAD_HOURS),
            "d1_cities": sorted(v2cfg.V2_D1_NO_LIVE_CITIES),
            "d2_cities": sorted(v2cfg.V2_D2_NO_LIVE_CITIES),
            "global_live_cities": sorted(v2cfg.V2_LIVE_CITIES),
            "d1_blocked_bands": sorted(v2cfg.V2_D1_NO_BLOCKED_ENTRY_BANDS),
            "d2_blocked_bands": sorted(v2cfg.V2_D2_NO_BLOCKED_ENTRY_BANDS),
            "no_block_85c_plus": bool(v2cfg.V2_NO_BLOCK_85C_PLUS),
            "d1_min_edge": v2cfg.V2_D1_NO_MIN_EDGE,
            "d2_min_edge": v2cfg.V2_D2_NO_MIN_EDGE,
            "d2_require_xgb_confirm": bool(v2cfg.V2_D2_NO_REQUIRE_XGB_CONFIRM),
            "d1_d2_budget_usd": v2cfg.V2_D1_D2_NO_LIVE_BUDGET_USD,
            "d1_sleeve_budget_pct": v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT,
            "d2_sleeve_budget_pct": v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT,
            "d1_sleeve_budget_usd": v2cfg.live_no_budget_for_lead(24),
            "d2_sleeve_budget_usd": v2cfg.live_no_budget_for_lead(48),
            "no_empty_book_passive_enabled": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ENABLED,
            "no_empty_book_passive_algo": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME,
            "no_empty_book_passive_min_edge": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE,
            "no_empty_book_passive_size_multiplier": (
                v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER
            ),
            "no_empty_book_passive_max_size_usd": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD,
            "no_empty_book_passive_max_open_orders": (
                v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS
            ),
            "no_empty_book_passive_max_open_notional_usd": (
                v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD
            ),
            "no_empty_book_passive_ttl_s": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_TTL_S,
        },
        "orders": {
            "recent_live_buy_orders": len(orders),
            "accepted_live_buy_orders": len(accepted),
            "rejected_live_buy_orders": len(rejected),
            "accepted_by_lead": _summarize_orders_by_lead(accepted),
            "rejected_by_lead": _summarize_orders_by_lead(rejected),
            "reject_reasons": sorted(
                reject_reasons.items(),
                key=lambda item: (-item[1], item[0]),
            ),
            "reject_watch": reject_watch,
            "same_key_cap_pressure": {
                "orders": len(rejected_same_key),
                "notional": round(
                    sum(float(row.get("size_usd") or 0.0) for row in rejected_same_key),
                    2,
                ),
                "by_lead": _summarize_orders_by_lead(rejected_same_key),
                "sample": rejected_same_key[:50],
            },
            "no_empty_book_passive": {
                "recent_orders": len(passive_rows),
                "recent_notional": round(
                    sum(float(row.get("size_usd") or 0.0) for row in passive_rows),
                    2,
                ),
                "by_status": sorted(passive_by_status.items()),
                "notional_by_status": sorted(
                    (status, round(value, 2))
                    for status, value in passive_notional_by_status.items()
                ),
                "open": _fetch_no_empty_book_passive_open(),
            },
        },
        "signals": _fetch_recent_signal_summary(hours),
        "risk": {
            "open_exposure_total": exposure_total,
            "open_exposure_by_lead_city": exposure_rows,
            "same_key_over_cap": _fetch_same_key_over_cap(),
        },
        "violations": violation_rows,
        "violation_count": len(violation_rows),
    }


def render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# D1/D2 NO Live Monitor",
        "",
        f"- Generated: {summary['generated_at']}",
        f"- Lookback: {summary['lookback_hours']} hours",
        f"- D2 live enabled: `{summary['config']['d2_live_enabled']}`",
        f"- Live max lead: `{summary['config']['live_max_lead_hours']}`",
        f"- D1/D2 budget cap: `{_fmt_money(summary['config']['d1_d2_budget_usd'])}`",
        f"- D1/D2 sleeve caps: `{_fmt_money(summary['config']['d1_sleeve_budget_usd'])}` / `{_fmt_money(summary['config']['d2_sleeve_budget_usd'])}`",
        f"- NO empty-book passive pilot: `{summary['config']['no_empty_book_passive_enabled']}` "
        f"cap `{_fmt_money(summary['config']['no_empty_book_passive_max_open_notional_usd'])}` "
        f"TTL `{summary['config']['no_empty_book_passive_ttl_s']}s`",
        "",
        "## Quick Status",
        "",
        "| Check | Value |",
        "|---|---:|",
        f"| Recent live BUY orders | {summary['orders']['recent_live_buy_orders']} |",
        f"| Accepted live BUY orders | {summary['orders']['accepted_live_buy_orders']} |",
        f"| Rejected live BUY orders | {summary['orders']['rejected_live_buy_orders']} |",
        f"| NO empty-book passive recent orders | {summary['orders']['no_empty_book_passive']['recent_orders']} |",
        f"| NO empty-book passive open orders | {summary['orders']['no_empty_book_passive']['open']['orders']} |",
        f"| NO empty-book passive open notional | {_fmt_money(summary['orders']['no_empty_book_passive']['open']['notional'])} |",
        f"| Policy violations | {summary['violation_count']} |",
        f"| Same-key cap pressure rejects | {summary['orders']['same_key_cap_pressure']['orders']} |",
        f"| Open live exposure | {_fmt_money(summary['risk']['open_exposure_total'])} |",
        f"| Same-key over-cap groups | {len(summary['risk']['same_key_over_cap'])} |",
        "",
        "## Accepted By Lead",
        "",
        "| Lead | Orders | Notional | Cities |",
        "|---|---:|---:|---|",
    ]
    for row in summary["orders"]["accepted_by_lead"]:
        lines.append(
            f"| {row['lead_hours']} | {row['orders']} | {_fmt_money(row['notional'])} | "
            f"{', '.join(row['cities'])} |"
        )
    if not summary["orders"]["accepted_by_lead"]:
        lines.append("| none | 0 | $0.00 |  |")

    lines.extend(
        [
            "",
            "## Rejected By Lead",
            "",
            "| Lead | Orders | Notional | Cities | Top Reasons |",
            "|---|---:|---:|---|---|",
        ]
    )
    for row in summary["orders"]["rejected_by_lead"]:
        reasons = ", ".join(f"{reason}={count}" for reason, count in row["reject_reasons"][:5])
        lines.append(
            f"| {row['lead_hours']} | {row['orders']} | {_fmt_money(row['notional'])} | "
            f"{', '.join(row['cities'])} | {reasons} |"
        )
    if not summary["orders"]["rejected_by_lead"]:
        lines.append("| none | 0 | $0.00 |  |  |")

    lines.extend(
        [
            "",
            "## Reject Reasons",
            "",
            "| Reason | Count |",
            "|---|---:|",
        ]
    )
    for reason, count in summary["orders"]["reject_reasons"][:20]:
        lines.append(f"| {reason} | {count} |")
    if not summary["orders"]["reject_reasons"]:
        lines.append("| none | 0 |")

    lines.extend(
        [
            "",
            "## Reject Watch",
            "",
            "| Reason | Count | Status |",
            "|---|---:|---|",
        ]
    )
    for row in summary["orders"].get("reject_watch", []):
        lines.append(f"| {row['reason']} | {row['count']} | {row['status']} |")

    cap_pressure = summary["orders"].get("same_key_cap_pressure", {})
    if cap_pressure.get("orders", 0):
        lines.extend(
            [
                "",
                "## Same-Key Cap Pressure",
                "",
                f"Rejected same-key cap attempts: {cap_pressure['orders']} "
                f"({_fmt_money(cap_pressure.get('notional'))})",
                "",
                "| Lead | Orders | Notional | Cities | Top Reasons |",
                "|---|---:|---:|---|---|",
            ]
        )
        for row in cap_pressure.get("by_lead", []):
            reasons = ", ".join(f"{reason}={count}" for reason, count in row["reject_reasons"][:5])
            lines.append(
                f"| {row['lead_hours']} | {row['orders']} | {_fmt_money(row['notional'])} | "
                f"{', '.join(row['cities'])} | {reasons} |"
            )

    lines.extend(
        [
            "",
            "## NO Empty-Book Passive Pilot",
            "",
            "| Status | Orders | Notional |",
            "|---|---:|---:|",
        ]
    )
    passive = summary["orders"]["no_empty_book_passive"]
    passive_statuses = dict(passive["by_status"])
    passive_notional = dict(passive["notional_by_status"])
    for status in sorted(passive_statuses):
        lines.append(
            f"| {status} | {passive_statuses[status]} | {_fmt_money(passive_notional.get(status, 0.0))} |"
        )
    if not passive_statuses:
        lines.append("| none | 0 | $0.00 |")

    lines.extend(
        [
            "",
            "## Open Exposure",
            "",
            "| Lead | City | Orders | Exposure |",
            "|---:|---|---:|---:|",
        ]
    )
    for row in summary["risk"]["open_exposure_by_lead_city"][:30]:
        lines.append(
            f"| {row['lead_hours']} | {row['city']} | {row['orders']} | {_fmt_money(row['exposure'])} |"
        )
    if not summary["risk"]["open_exposure_by_lead_city"]:
        lines.append("|  | none | 0 | $0.00 |")

    if summary["violations"]:
        lines.extend(
            [
                "",
                "## Violations",
                "",
                "| Violation | Order | Lead | City | Bucket | Side | Price | Posted | Fill | Policy Price | Source | Edge |",
                "|---|---:|---:|---|---|---|---:|---:|---:|---:|---|---:|",
            ]
        )
        for row in summary["violations"][:50]:
            lines.append(
                f"| {row['violation']} | {row['id']} | {row['lead_hours']} | {row['city']} | "
                f"{row['bucket']} | {row['side']} | {float(row.get('price') or 0.0):.3f} | "
                f"{float(row.get('posted_price') or 0.0):.3f} | "
                f"{float(row.get('fill_price') or 0.0):.3f} | "
                f"{float(row.get('policy_price') or 0.0):.3f} | "
                f"{row.get('policy_price_source') or ''} | "
                f"{float(row.get('edge') or 0.0):.3f} |"
            )

    if summary["risk"]["same_key_over_cap"]:
        lines.extend(
            [
                "",
                "## Same-Key Over-Cap",
                "",
                "| City | Date | Bucket | Side | Orders | Exposure | Leads | Order IDs |",
                "|---|---|---|---|---:|---:|---|---|",
            ]
        )
        for row in summary["risk"]["same_key_over_cap"][:50]:
            lines.append(
                f"| {row['city']} | {row['market_date']} | {row['bucket']} | {row['side']} | "
                f"{row['orders']} | {_fmt_money(row['exposure'])} | {row['leads']} | {row['order_ids']} |"
            )

    return "\n".join(lines) + "\n"


def _json_default(value: Any) -> Any:
    if isinstance(value, set):
        return sorted(value)
    if isinstance(value, float) and math.isinf(value):
        return "inf"
    return str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor D1/D2 NO live rollout policy health.")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--fail-on-violation", action="store_true")
    args = parser.parse_args(argv)

    summary = collect_monitor(args.hours)
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True, default=_json_default))
    else:
        print(render_markdown(summary))

    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        md_path = args.output_dir / f"d1_d2_no_live_monitor_{stamp}.md"
        json_path = args.output_dir / f"d1_d2_no_live_monitor_{stamp}.json"
        md_path.write_text(render_markdown(summary), encoding="utf-8")
        json_path.write_text(json.dumps(summary, indent=2, default=_json_default) + "\n")
        print(f"Wrote {md_path}")
        print(f"Wrote {json_path}")

    if args.fail_on_violation and (
        summary["violation_count"] > 0 or summary["risk"]["same_key_over_cap"]
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
