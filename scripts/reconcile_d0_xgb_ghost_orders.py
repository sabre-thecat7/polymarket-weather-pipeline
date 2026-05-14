from __future__ import annotations

import argparse
import asyncio
import json
import math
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
        SELECT id, order_hash, clob_order_id, status, city, market_date, bucket, side,
               clob_token_id, posted_price, posted_shares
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


def _safe_float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _normalize_side(value: Any) -> str | None:
    if value is None:
        return None
    side = str(value).strip().upper()
    return side or None


def _sides_compatible(order_side: Any, open_order_side: Any) -> bool:
    side = _normalize_side(open_order_side)
    if not side:
        return True
    if side in {"BUY", "BID"}:
        return True
    return side == _normalize_side(order_side)


def _normalize_open_orders(open_orders: Any) -> list[dict[str, Any]]:
    if not isinstance(open_orders, list):
        raise TypeError("CLOB open-orders payload must be a list")
    normalized = []
    for order in open_orders:
        if not isinstance(order, dict):
            continue
        order_id = order.get("id") or order.get("orderID") or order.get("order_id")
        normalized.append(
            {
                "id": str(order_id) if order_id else None,
                "token_id": (
                    str(
                        order.get("asset_id")
                        or order.get("assetId")
                        or order.get("token_id")
                        or order.get("tokenID")
                        or order.get("tokenId")
                        or order.get("clob_token_id")
                    )
                    if (
                        order.get("asset_id")
                        or order.get("assetId")
                        or order.get("token_id")
                        or order.get("tokenID")
                        or order.get("tokenId")
                        or order.get("clob_token_id")
                    )
                    else None
                ),
                "side": _normalize_side(order.get("side") or order.get("side_type")),
                "price": _safe_float(
                    order.get("price") or order.get("limit_price") or order.get("limitPrice")
                ),
                "shares": _safe_float(
                    order.get("original_size")
                    or order.get("originalSize")
                    or order.get("size")
                    or order.get("quantity")
                ),
            }
        )
    return normalized


def _open_order_keys(open_orders: list[dict[str, Any]]) -> set[str]:
    return {str(order["id"]) for order in open_orders if order.get("id")}


def _fingerprint_matches(order: dict[str, Any], open_orders: list[dict[str, Any]]) -> list[dict]:
    token_id = str(order.get("clob_token_id") or "")
    posted_price = _safe_float(order.get("posted_price"))
    posted_shares = _safe_float(order.get("posted_shares"))
    if not token_id or posted_price is None or posted_shares is None:
        return []
    matches = []
    for open_order in open_orders:
        if open_order.get("token_id") != token_id:
            continue
        if not _sides_compatible(order.get("side"), open_order.get("side")):
            continue
        if open_order.get("price") is None or open_order.get("shares") is None:
            continue
        if not math.isclose(open_order["price"], posted_price, abs_tol=1e-6):
            continue
        if not math.isclose(open_order["shares"], posted_shares, abs_tol=1e-6):
            continue
        matches.append(open_order)
    return matches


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
        SET clob_order_id = ?,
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
        "present_in_open_orders": 0,
        "fingerprint_match_count": 0,
        "present_without_id": 0,
        "lookup_failed": 0,
        "skipped_race": 0,
        "mutated": 0,
        "order_ids": [],
    }
    now_iso = _utc_now_iso(now)
    normalized_open_orders: list[dict[str, Any]] | None = None
    open_order_keys: set[str] = set()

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
            normalized_open_orders = _normalize_open_orders(open_orders)
            open_order_keys = _open_order_keys(normalized_open_orders)

    for order in orders:
        order_id = int(order["id"])
        order_hash = str(order["order_hash"])
        status = await exchange.get_order(order_hash)

        if _is_not_found_response(status):
            fingerprint_matches = (
                _fingerprint_matches(order, normalized_open_orders)
                if normalized_open_orders is not None
                else []
            )
            if order_hash in open_order_keys or fingerprint_matches:
                summary["present_in_open_orders"] += 1
                summary["fingerprint_match_count"] += len(fingerprint_matches)
                continue
            summary["missing_on_clob"] += 1
            summary["order_ids"].append(order_id)
            if apply:
                if _mark_missing(conn, order_id, order_hash, now_iso=now_iso):
                    summary["mutated"] += 1
                else:
                    summary["skipped_race"] += 1
            continue

        if status is None:
            summary["lookup_failed"] += 1
            continue

        clob_order_id = _clob_order_id(status)
        if clob_order_id:
            summary["attached_clob_id"] += 1
            if apply:
                if _attach_clob_id(conn, order_id, order_hash, clob_order_id, now_iso=now_iso):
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
