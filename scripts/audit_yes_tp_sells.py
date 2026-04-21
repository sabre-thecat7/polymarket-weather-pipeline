"""Audit YES trailing-TP sells against persisted activation and peak evidence.

Historical sells from before exit-order ledger coverage existed are classified as
pre-ledger so live monitors can ignore them without masking post-ledger gaps.
"""

from __future__ import annotations

import argparse
import sqlite3

from db_router import get_conn
from v2.tp_event_log import ensure_tp_event_tables

AUDIT_TOLERANCE = 0.005
PASSING_STATUSES = {
    "sell_at_or_above_activation",
    "sell_below_activation_with_pullback_support",
}
NON_ACTIONABLE_STATUSES = {
    "missing_exit_event_pre_ledger",
}
NON_ALERTING_STATUSES = PASSING_STATUSES | NON_ACTIONABLE_STATUSES


def audit_yes_tp_sells(
    *,
    mode: str = "live",
    market_date: str | None = None,
    since_ts: str | None = None,
    include_ok: bool = False,
    conn=None,
) -> list[dict]:
    """Return YES tp_trailing sell audits ordered newest-first."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_conn("trading")
    try:
        ensure_tp_event_tables(conn)
        conn.row_factory = sqlite3.Row

        where = [
            "o.order_action = 'SELL'",
            "o.exit_reason = 'tp_trailing'",
            "o.side = 'YES'",
        ]
        params: list = [AUDIT_TOLERANCE, AUDIT_TOLERANCE, AUDIT_TOLERANCE]
        if mode and mode != "all":
            where.append("o.mode = ?")
            params.append(mode)
        if market_date:
            where.append("o.market_date = ?")
            params.append(market_date)
        if since_ts:
            where.append("o.ts >= ?")
            params.append(since_ts)

        rows = conn.execute(
            f"""
            WITH ledger_bounds AS (
                SELECT MIN(ts) AS first_event_ts,
                       MIN(CASE WHEN event_type = 'exit_order' THEN ts END) AS first_exit_event_ts
                FROM v2_tp_events
            ),
            exit_events AS (
                SELECT e.id AS exit_event_id,
                       e.order_id,
                       e.position_id,
                       e.ts AS event_ts,
                       e.current_price AS event_price,
                       e.current_yes_price,
                       e.peak_price AS exit_peak_price,
                       e.activation_multiple,
                       e.activation_price,
                       e.pullback_pct,
                       e.take_pct,
                       e.trigger_source
                FROM v2_tp_events e
                WHERE e.event_type = 'exit_order'
            ),
            prior_peaks AS (
                SELECT x.order_id,
                       MAX(e.peak_price) AS max_prior_peak
                FROM exit_events x
                JOIN v2_tp_events e
                  ON e.position_id = x.position_id
                 AND e.event_type IN ('activation', 'peak')
                 AND e.id < x.exit_event_id
                GROUP BY x.order_id
            )
            SELECT o.id AS order_id,
                   o.ts AS order_ts,
                   o.mode,
                   o.status AS order_status,
                   o.city,
                   o.market_date,
                   o.bucket,
                   o.side,
                   o.price AS sell_price,
                   o.source_position_id AS position_id,
                   x.event_ts,
                   x.event_price,
                   x.current_yes_price,
                   x.activation_multiple,
                   x.activation_price,
                   x.pullback_pct,
                   x.take_pct,
                   x.trigger_source,
                   b.first_event_ts,
                   b.first_exit_event_ts,
                   COALESCE(p.max_prior_peak, x.exit_peak_price) AS recorded_peak_price,
                   CASE
                       WHEN x.order_id IS NULL
                            AND COALESCE(b.first_exit_event_ts, b.first_event_ts) IS NOT NULL
                            AND julianday(o.ts) < julianday(COALESCE(b.first_exit_event_ts, b.first_event_ts))
                           THEN 'missing_exit_event_pre_ledger'
                       WHEN x.order_id IS NULL THEN 'missing_exit_event'
                       WHEN x.activation_price IS NULL OR x.pullback_pct IS NULL THEN 'missing_tp_config'
                       WHEN o.price + ? >= x.activation_price THEN 'sell_at_or_above_activation'
                       WHEN COALESCE(p.max_prior_peak, x.exit_peak_price) IS NULL THEN 'sell_below_activation_no_peak'
                       WHEN COALESCE(p.max_prior_peak, x.exit_peak_price) <= x.activation_price + ? THEN 'sell_below_activation_without_pullback_support'
                       WHEN o.price <= (COALESCE(p.max_prior_peak, x.exit_peak_price) * (1.0 - x.pullback_pct)) + ? THEN 'sell_below_activation_with_pullback_support'
                       ELSE 'sell_below_activation_without_pullback_support'
                   END AS audit_status
            FROM v2_orders o
                 CROSS JOIN ledger_bounds b
            LEFT JOIN exit_events x ON x.order_id = o.id
            LEFT JOIN prior_peaks p ON p.order_id = o.id
            WHERE {' AND '.join(where)}
            ORDER BY o.id DESC
            """,
            params,
        ).fetchall()

        audits = []
        for row in rows:
            audit = dict(row)
            peak_price = audit.get("recorded_peak_price")
            pullback_pct = audit.get("pullback_pct")
            if peak_price is not None and pullback_pct is not None:
                audit["allowed_pullback_price"] = float(peak_price) * (1.0 - float(pullback_pct))
            else:
                audit["allowed_pullback_price"] = None
            activation_price = audit.get("activation_price")
            if activation_price is not None:
                audit["sell_vs_activation"] = float(audit["sell_price"]) - float(activation_price)
            else:
                audit["sell_vs_activation"] = None
            audit["suspicious"] = audit["audit_status"] not in NON_ALERTING_STATUSES
            if include_ok or audit["suspicious"]:
                audits.append(audit)
        return audits
    finally:
        if owns_conn and conn:
            conn.close()


def _fmt(value, digits: int = 3) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _print_report(rows: list[dict]) -> None:
    if not rows:
        print("No suspicious YES tp_trailing sells found.")
        return

    print(
        "order_id ts mode city market_date bucket sell activation peak allowed status"
    )
    for row in rows:
        print(
            "{order_id} {order_ts} {mode} {city} {market_date} {bucket} {sell} {activation} {peak} {allowed} {status}".format(
                order_id=row["order_id"],
                order_ts=row["order_ts"],
                mode=row["mode"],
                city=row["city"],
                market_date=row["market_date"],
                bucket=row["bucket"],
                sell=_fmt(row["sell_price"]),
                activation=_fmt(row["activation_price"]),
                peak=_fmt(row["recorded_peak_price"]),
                allowed=_fmt(row["allowed_pullback_price"]),
                status=row["audit_status"],
            )
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit YES tp_trailing sells.")
    parser.add_argument(
        "--mode",
        default="live",
        help="Order mode filter (default: live, use 'all' for no mode filter).",
    )
    parser.add_argument("--market-date", help="Optional YYYY-MM-DD filter.")
    parser.add_argument("--since-ts", help="Optional lower-bound timestamp filter.")
    parser.add_argument(
        "--include-ok",
        action="store_true",
        help="Include sells that pass the audit instead of only suspicious rows.",
    )
    args = parser.parse_args()

    rows = audit_yes_tp_sells(
        mode=args.mode,
        market_date=args.market_date,
        since_ts=args.since_ts,
        include_ok=args.include_ok,
    )
    _print_report(rows)
    return 0 if not any(row["suspicious"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())