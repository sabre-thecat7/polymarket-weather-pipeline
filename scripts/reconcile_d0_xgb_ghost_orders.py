from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.exchange import Exchange  # noqa: E402

GHOST_STATUSES = ("sent", "acked", "partial")
TERMINAL_REASON = "reconciled_no_clob_order_found"


def _utc_now_iso(now: datetime | None = None) -> str:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def fetch_ghost_orders(
    conn: sqlite3.Connection, *, limit: int | None = None
) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    sql = """
        SELECT id, order_hash, clob_order_id, status, city, market_date, bucket, side
        FROM v2_orders
        WHERE mode = 'live'
          AND execution_algo = ?
          AND LOWER(status) IN ('sent', 'acked', 'partial')
          AND COALESCE(order_hash, '') != ''
          AND COALESCE(clob_order_id, '') = ''
        ORDER BY id
    """
    params: list[Any] = [v2cfg.V2_D0_XGB_ALGO_NAME]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _is_not_found_response(status: Any) -> bool:
    if status == {}:
        return True
    if not isinstance(status, dict):
        return False
    text = " ".join(str(status.get(key, "")).lower() for key in ("status", "error", "message"))
    return "not found" in text or text.strip() in {"missing", "unknown", "404"}


def _clob_order_id(status: Any) -> str | None:
    if not isinstance(status, dict):
        return None
    for key in ("orderID", "order_id", "id"):
        value = status.get(key)
        if value:
            return str(value)
    return None


def _mark_missing(conn: sqlite3.Connection, order_id: int, *, now_iso: str) -> None:
    conn.execute(
        """
        UPDATE v2_orders
        SET status = 'cancelled',
            terminal_reason = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (TERMINAL_REASON, now_iso, order_id),
    )


def _attach_clob_id(
    conn: sqlite3.Connection,
    order_id: int,
    clob_order_id: str,
    *,
    now_iso: str,
) -> None:
    conn.execute(
        """
        UPDATE v2_orders
        SET clob_order_id = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (clob_order_id, now_iso, order_id),
    )


async def reconcile_ghost_orders(
    conn: sqlite3.Connection,
    *,
    exchange: Any,
    apply: bool = False,
    limit: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    orders = fetch_ghost_orders(conn, limit=limit)
    summary: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "preflight_open_orders_ok": None,
        "scanned": len(orders),
        "missing_on_clob": 0,
        "attached_clob_id": 0,
        "present_without_id": 0,
        "lookup_failed": 0,
        "mutated": 0,
        "order_ids": [],
    }
    now_iso = _utc_now_iso(now)

    if apply and hasattr(exchange, "get_open_orders"):
        open_orders = await exchange.get_open_orders()
        summary["preflight_open_orders_ok"] = open_orders is not None
        if open_orders is None:
            raise RuntimeError("CLOB open-orders preflight failed; refusing to mutate ghost orders")

    for order in orders:
        order_id = int(order["id"])
        order_hash = str(order["order_hash"])
        status = await exchange.get_order(order_hash)

        if _is_not_found_response(status):
            summary["missing_on_clob"] += 1
            summary["order_ids"].append(order_id)
            if apply:
                _mark_missing(conn, order_id, now_iso=now_iso)
                summary["mutated"] += 1
            continue

        if status is None:
            summary["lookup_failed"] += 1
            continue

        clob_order_id = _clob_order_id(status)
        if clob_order_id:
            summary["attached_clob_id"] += 1
            if apply:
                _attach_clob_id(conn, order_id, clob_order_id, now_iso=now_iso)
                summary["mutated"] += 1
        else:
            summary["present_without_id"] += 1

    if apply and summary["mutated"]:
        conn.commit()
    return summary


async def _async_main() -> None:
    parser = argparse.ArgumentParser(description="Reconcile D0 XGB hash-only ghost orders.")
    parser.add_argument("--apply", action="store_true", help="Mutate rows. Default is dry-run.")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    conn = get_conn("trading")
    try:
        summary = await reconcile_ghost_orders(
            conn,
            exchange=Exchange(),
            apply=args.apply,
            limit=args.limit,
        )
    finally:
        conn.close()
    print(json.dumps(summary, indent=2, sort_keys=True))


def main() -> None:
    asyncio.run(_async_main())


if __name__ == "__main__":
    main()
