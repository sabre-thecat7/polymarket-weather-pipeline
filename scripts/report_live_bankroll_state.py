from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from db_router import get_conn
from v2 import config as v2cfg
from v2.bankroll import drawdown_multiplier, effective_bankroll

ACTIVE_ORDER_STATUSES = ("new", "sent", "acked", "partial", "working")
REQUIRED_ORDER_COLUMNS = {
    "status",
    "mode",
    "created_at",
    "clob_order_id",
    "order_hash",
    "reject_reason",
}
REQUIRED_POSITION_COLUMNS = {
    "status",
    "mode",
    "market_date",
    "exit_ts",
    "updated_at",
    "created_at",
    "pnl",
}


def _cutoff(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scalar(conn: sqlite3.Connection, sql: str, params: list[object]) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0] or 0) if row else 0


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    columns = set()
    for row in rows:
        columns.add(str(row["name"] if isinstance(row, sqlite3.Row) else row[1]))
    return columns


def _d0_algo_where(columns: set[str]) -> tuple[str, list[Any]]:
    if "execution_algo" in columns:
        return "execution_algo = ?", [v2cfg.V2_D0_XGB_ALGO_NAME]
    if "algo" in columns:
        return "algo LIKE ?", ["%d0_xgb_running_max%"]
    return "1 = 0", []


def _active_status_sql() -> str:
    return ",".join("?" for _ in ACTIVE_ORDER_STATUSES)


def _position_ts_expr() -> str:
    return (
        "COALESCE("
        "datetime(replace(exit_ts, 'Z', '+00:00')), "
        "datetime(replace(updated_at, 'Z', '+00:00')), "
        "datetime(replace(created_at, 'Z', '+00:00')), "
        "datetime(market_date || 'T00:00:00+00:00'))"
    )


def _check_live_bankroll_query(conn: sqlite3.Connection) -> None:
    epoch_ts = v2cfg.V2_LIVE_BANKROLL_EPOCH_TS
    conn.execute(
        f"""SELECT COALESCE(SUM(pnl), 0)
            FROM v2_positions
            WHERE status = 'closed'
              AND mode = 'live'
              AND market_date >= ?
              AND {_position_ts_expr()} >= datetime(replace(?, 'Z', '+00:00'))""",
        [epoch_ts[:10], epoch_ts],
    ).fetchone()


def _missing_columns(columns: set[str], required: set[str], table: str) -> list[str]:
    return [f"{table}.{column}" for column in sorted(required - columns)]


def build_report(hours: int = 24) -> dict[str, Any]:
    cutoff = _cutoff(hours)
    conn = get_conn("trading")
    try:
        order_columns = _columns(conn, "v2_orders")
        position_columns = _columns(conn, "v2_positions")
        schema_missing = _missing_columns(order_columns, REQUIRED_ORDER_COLUMNS, "v2_orders")
        schema_missing += _missing_columns(
            position_columns, REQUIRED_POSITION_COLUMNS, "v2_positions"
        )
        d0_algo_sql, d0_algo_params = _d0_algo_where(order_columns)
        active_status_sql = _active_status_sql()
        active_status_params = list(ACTIVE_ORDER_STATUSES)

        bankroll_live: float | None = None
        drawdown_live: float | None = None
        bankroll_read_ok = False
        bankroll_error = None
        if not schema_missing:
            try:
                _check_live_bankroll_query(conn)
                bankroll_live = round(float(effective_bankroll(mode="live")), 2)
                drawdown_live = float(drawdown_multiplier(mode="live"))
                bankroll_read_ok = True
            except Exception as exc:
                bankroll_error = exc.__class__.__name__

        payload = {
            "hours": hours,
            "cutoff_ts": cutoff,
            "live_bankroll_epoch_ts": v2cfg.V2_LIVE_BANKROLL_EPOCH_TS,
            "schema_ok": not schema_missing,
            "schema_missing": schema_missing,
            "bankroll_read_ok": bankroll_read_ok,
            "bankroll_error": bankroll_error,
            "bankroll_live": bankroll_live,
            "drawdown_multiplier_live": drawdown_live,
        }
        if schema_missing:
            payload.update(
                {
                    "live_order_count": 0,
                    "working_live_with_clob_count": 0,
                    "d0_xgb_hash_only_live_count": 0,
                    "d0_xgb_sent_without_clob_count": 0,
                    "below_min_shares_reject_count": 0,
                    "green": False,
                }
            )
            return payload

        payload.update(
            {
                "live_order_count": _scalar(
                    conn,
                    "SELECT COUNT(*) FROM v2_orders WHERE mode = 'live' AND created_at >= ?",
                    [cutoff],
                ),
                "working_live_with_clob_count": _scalar(
                    conn,
                    f"""SELECT COUNT(*) FROM v2_orders
                    WHERE mode = 'live'
                      AND status IN ({active_status_sql})
                      AND COALESCE(clob_order_id, '') != ''""",
                    active_status_params,
                ),
                "d0_xgb_hash_only_live_count": _scalar(
                    conn,
                    f"""SELECT COUNT(*) FROM v2_orders
                    WHERE mode = 'live'
                      AND {d0_algo_sql}
                      AND status IN ({active_status_sql})
                      AND COALESCE(clob_order_id, '') = ''
                      AND COALESCE(order_hash, '') != ''""",
                    d0_algo_params + active_status_params,
                ),
                "d0_xgb_sent_without_clob_count": _scalar(
                    conn,
                    f"""SELECT COUNT(*) FROM v2_orders
                    WHERE mode = 'live'
                      AND {d0_algo_sql}
                      AND status = 'sent'
                      AND COALESCE(clob_order_id, '') = ''""",
                    d0_algo_params,
                ),
                "below_min_shares_reject_count": _scalar(
                    conn,
                    """SELECT COUNT(*) FROM v2_orders
                   WHERE mode = 'live'
                     AND status = 'rejected'
                     AND reject_reason = 'below_min_shares'
                     AND created_at >= ?""",
                    [cutoff],
                ),
            }
        )
        payload["green"] = (
            payload["schema_ok"]
            and payload["bankroll_read_ok"]
            and payload["bankroll_live"] >= 2500.0
            and payload["drawdown_multiplier_live"] == 1.0
            and payload["d0_xgb_hash_only_live_count"] == 0
            and payload["d0_xgb_sent_without_clob_count"] == 0
            and payload["below_min_shares_reject_count"] == 0
        )
        return payload
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report live bankroll and order-state health.")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    payload = build_report(hours=args.hours)
    if args.json:
        print(json.dumps(payload, sort_keys=True))
        return 0

    print("| What | Value |")
    print("|---|---:|")
    for key, value in payload.items():
        print(f"| `{key}` | `{value}` |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
