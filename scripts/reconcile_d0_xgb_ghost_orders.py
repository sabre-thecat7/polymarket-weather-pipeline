from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402
from v2 import config as v2cfg  # noqa: E402
from v2.d0_xgb_ghosts import (  # noqa: E402
    TERMINAL_REASON,
    fetch_hash_only_orders,
    normalize_open_orders,
    prove_hash_only_order_absence,
    utc_now_iso,
)
from v2.exchange import Exchange  # noqa: E402

MAX_APPLY_LIMIT = 20


def fetch_ghost_orders(
    conn: sqlite3.Connection, *, limit: int | None = None
) -> list[dict[str, Any]]:
    return fetch_hash_only_orders(conn, limit=limit)


def _mark_missing(
    conn: sqlite3.Connection,
    order_id: int,
    order_hash: str,
    *,
    now_iso: str,
) -> bool:
    cur = conn.execute(
        """
        UPDATE v2_orders
        SET status = 'cancelled',
            terminal_reason = ?,
            updated_at = ?
        WHERE id = ?
          AND mode = 'live'
          AND execution_algo = ?
          AND order_hash = ?
          AND COALESCE(clob_order_id, '') = ''
          AND LOWER(status) IN ('sent', 'acked', 'partial')
          AND NOT EXISTS (
              SELECT 1
              FROM v2_fills f
              WHERE f.order_id = v2_orders.id
                AND COALESCE(f.shares_filled, 0) > 0
          )
        """,
        (TERMINAL_REASON, now_iso, order_id, v2cfg.V2_D0_XGB_ALGO_NAME, order_hash),
    )
    return cur.rowcount > 0


def _attach_clob_id(
    conn: sqlite3.Connection,
    order_id: int,
    order_hash: str,
    clob_order_id: str,
    *,
    now_iso: str,
) -> bool:
    cur = conn.execute(
        """
        UPDATE v2_orders
        SET status = CASE WHEN LOWER(status) = 'partial' THEN status ELSE 'acked' END,
            clob_order_id = ?,
            updated_at = ?
        WHERE id = ?
          AND mode = 'live'
          AND execution_algo = ?
          AND order_hash = ?
          AND COALESCE(clob_order_id, '') = ''
          AND LOWER(status) IN ('sent', 'acked', 'partial')
        """,
        (clob_order_id, now_iso, order_id, v2cfg.V2_D0_XGB_ALGO_NAME, order_hash),
    )
    return cur.rowcount > 0


async def _refresh_normalized_open_orders(exchange: Any) -> list[dict[str, Any]] | None:
    get_open_orders = getattr(exchange, "get_open_orders", None)
    if get_open_orders is None:
        return None
    try:
        open_orders = await get_open_orders()
        if open_orders is None:
            return None
        return normalize_open_orders(open_orders)
    except Exception:
        return None


async def reconcile_ghost_orders(
    conn: sqlite3.Connection,
    *,
    exchange: Any,
    apply: bool = False,
    limit: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if apply and (limit is None or int(limit) <= 0):
        raise ValueError("D0 XGB ghost --apply requires a positive --limit")
    if apply and int(limit) > MAX_APPLY_LIMIT:
        raise ValueError(f"D0 XGB ghost --apply limit must be <= {MAX_APPLY_LIMIT}")
    orders = fetch_ghost_orders(conn, limit=limit)
    summary: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run",
        "preflight_open_orders_ok": None,
        "scanned": len(orders),
        "missing_on_clob": 0,
        "attached_clob_id": 0,
        "present_in_open_orders": 0,
        "fingerprint_match_count": 0,
        "present_without_id": 0,
        "lookup_failed": 0,
        "skipped_race": 0,
        "mutated": 0,
        "order_ids": [],
    }
    now_iso = utc_now_iso(now)
    normalized_open_orders: list[dict[str, Any]] | None = None

    if not hasattr(exchange, "get_open_orders"):
        if apply:
            raise RuntimeError("CLOB open-orders preflight unavailable; refusing to mutate")
    else:
        open_orders = await exchange.get_open_orders()
        summary["preflight_open_orders_ok"] = open_orders is not None
        if open_orders is None:
            if apply:
                raise RuntimeError(
                    "CLOB open-orders preflight failed; refusing to mutate ghost orders"
                )
        else:
            normalized_open_orders = normalize_open_orders(open_orders)

    for order in orders:
        order_id = int(order["id"])
        order_hash = str(order["order_hash"])
        if normalized_open_orders is None:
            summary["lookup_failed"] += 1
            continue

        status = await exchange.get_order(order_hash)
        proof = prove_hash_only_order_absence(
            order,
            get_order_status=status,
            normalized_open_orders=normalized_open_orders,
        )

        if proof.outcome == "present_in_open_orders":
            summary["present_in_open_orders"] += 1
            summary["fingerprint_match_count"] += proof.fingerprint_matches
            continue

        if proof.outcome == "missing":
            if not apply:
                summary["missing_on_clob"] += 1
                summary["order_ids"].append(order_id)
                continue

            refreshed_open_orders = await _refresh_normalized_open_orders(exchange)
            if refreshed_open_orders is None:
                summary["skipped_race"] += 1
                continue
            refreshed_status = await exchange.get_order(order_hash)
            refreshed_proof = prove_hash_only_order_absence(
                order,
                get_order_status=refreshed_status,
                normalized_open_orders=refreshed_open_orders,
            )
            if refreshed_proof.outcome != "missing":
                if refreshed_proof.outcome == "present_in_open_orders":
                    summary["present_in_open_orders"] += 1
                    summary["fingerprint_match_count"] += refreshed_proof.fingerprint_matches
                elif refreshed_proof.outcome == "attach_clob_id" and refreshed_proof.clob_order_id:
                    summary["attached_clob_id"] += 1
                    summary["fingerprint_match_count"] += refreshed_proof.fingerprint_matches
                    if _attach_clob_id(
                        conn, order_id, order_hash, refreshed_proof.clob_order_id, now_iso=now_iso
                    ):
                        summary["mutated"] += 1
                    else:
                        summary["present_without_id"] += 1
                elif refreshed_proof.outcome == "lookup_failed":
                    summary["lookup_failed"] += 1
                else:
                    summary["present_without_id"] += 1
                summary["skipped_race"] += 1
                continue

            if apply:
                if _mark_missing(conn, order_id, order_hash, now_iso=now_iso):
                    summary["missing_on_clob"] += 1
                    summary["order_ids"].append(order_id)
                    summary["mutated"] += 1
                else:
                    summary["skipped_race"] += 1
            else:
                summary["missing_on_clob"] += 1
                summary["order_ids"].append(order_id)
            continue

        if proof.outcome == "lookup_failed":
            summary["lookup_failed"] += 1
            continue

        if proof.outcome == "attach_clob_id" and proof.clob_order_id:
            summary["attached_clob_id"] += 1
            summary["fingerprint_match_count"] += proof.fingerprint_matches
            if apply:
                if _attach_clob_id(
                    conn, order_id, order_hash, proof.clob_order_id, now_iso=now_iso
                ):
                    summary["mutated"] += 1
                else:
                    summary["skipped_race"] += 1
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
    if args.apply and (args.limit is None or args.limit <= 0):
        parser.error("--apply requires a positive --limit")
    if args.apply and args.limit > MAX_APPLY_LIMIT:
        parser.error(f"--apply requires --limit <= {MAX_APPLY_LIMIT}")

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
