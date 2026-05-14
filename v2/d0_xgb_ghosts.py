from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from v2 import config as v2cfg

GHOST_STATUSES = ("sent", "acked", "partial")
TERMINAL_REASON = "reconciled_no_clob_order_found"


@dataclass(frozen=True)
class GhostProof:
    outcome: str
    clob_order_id: str | None = None
    fingerprint_matches: int = 0


def utc_now_iso(now: datetime | None = None) -> str:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def safe_float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _select_column(columns: set[str], column: str, default: str = "NULL") -> str:
    if column in columns:
        return column
    return f"{default} AS {column}"


def _attempt_started_expr(columns: set[str]) -> str:
    candidates = [
        column for column in ("attempt_started_at", "created_at", "updated_at") if column in columns
    ]
    if not candidates:
        return "NULL AS attempt_started_at"
    if len(candidates) == 1:
        return f"{candidates[0]} AS attempt_started_at"
    return f"COALESCE({', '.join(candidates)}) AS attempt_started_at"


def fetch_hash_only_orders(
    conn: sqlite3.Connection,
    *,
    limit: int | None = None,
    min_age_s: int | None = None,
    max_age_s: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    columns = _table_columns(conn, "v2_orders")
    created_at_expr = _select_column(columns, "created_at")
    updated_at_expr = _select_column(columns, "updated_at")
    attempt_started_expr = _attempt_started_expr(columns)
    ghost_proof_expr = (
        "COALESCE(ghost_proof_count, 0) AS ghost_proof_count"
        if "ghost_proof_count" in columns
        else "0 AS ghost_proof_count"
    )
    ghost_last_expr = _select_column(columns, "ghost_last_proof_at")
    sql = f"""
        SELECT id, order_hash, clob_order_id, status, city, market_date, bucket, side,
               clob_token_id, posted_price, posted_shares, {created_at_expr},
               {updated_at_expr}, {attempt_started_expr}, {ghost_proof_expr},
               {ghost_last_expr}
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
    rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
    if min_age_s is None and max_age_s is None:
        return rows

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_dt = now_dt.astimezone(timezone.utc)

    filtered = []
    for row in rows:
        started = parse_dt(
            row.get("attempt_started_at") or row.get("created_at") or row.get("updated_at")
        )
        if started is None:
            continue
        age_s = (now_dt - started).total_seconds()
        if min_age_s is not None and age_s < min_age_s:
            continue
        if max_age_s is not None and age_s > max_age_s:
            continue
        filtered.append(row)
    return filtered


def is_not_found_response(status: Any) -> bool:
    if not isinstance(status, dict):
        return False
    text = " ".join(str(status.get(key, "")).lower() for key in ("status", "error", "message"))
    return "not found" in text or text.strip() in {"missing", "unknown", "404"}


def is_empty_response(status: Any) -> bool:
    return status == {}


def clob_order_id_from_status(status: Any) -> str | None:
    if not isinstance(status, dict):
        return None
    for key in ("orderID", "order_id", "id"):
        value = status.get(key)
        if value:
            return str(value)
    return None


def normalize_side(value: Any) -> str | None:
    if value is None:
        return None
    side = str(value).strip().upper()
    return side or None


def sides_compatible(order_side: Any, open_order_side: Any) -> bool:
    side = normalize_side(open_order_side)
    if not side:
        return True
    if side in {"BUY", "BID"}:
        return True
    return side == normalize_side(order_side)


def normalize_open_orders(open_orders: Any) -> list[dict[str, Any]]:
    if not isinstance(open_orders, list):
        raise TypeError("CLOB open-orders payload must be a list")
    normalized = []
    for order in open_orders:
        if not isinstance(order, dict):
            continue
        order_id = order.get("id") or order.get("orderID") or order.get("order_id")
        token_id = (
            order.get("asset_id")
            or order.get("assetId")
            or order.get("token_id")
            or order.get("tokenID")
            or order.get("tokenId")
            or order.get("clob_token_id")
        )
        normalized.append(
            {
                "id": str(order_id) if order_id else None,
                "token_id": str(token_id) if token_id else None,
                "side": normalize_side(order.get("side") or order.get("side_type")),
                "price": safe_float(
                    order.get("price") or order.get("limit_price") or order.get("limitPrice")
                ),
                "shares": safe_float(
                    order.get("original_size")
                    or order.get("originalSize")
                    or order.get("size")
                    or order.get("quantity")
                ),
            }
        )
    return normalized


def open_order_keys(open_orders: list[dict[str, Any]]) -> set[str]:
    return {str(order["id"]) for order in open_orders if order.get("id")}


def matching_open_order_id(order: dict[str, Any], open_orders: list[dict[str, Any]]) -> str | None:
    order_hash = str(order.get("order_hash") or "")
    for open_order in open_orders:
        open_id = open_order.get("id")
        if open_id and str(open_id) == order_hash:
            return str(open_id)
    matches = fingerprint_matches(order, open_orders)
    if len(matches) == 1 and matches[0].get("id"):
        return str(matches[0]["id"])
    return None


def fingerprint_matches(
    order: dict[str, Any], open_orders: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    token_id = str(order.get("clob_token_id") or "")
    posted_price = safe_float(order.get("posted_price"))
    posted_shares = safe_float(order.get("posted_shares"))
    if not token_id or posted_price is None or posted_shares is None:
        return []
    matches = []
    for open_order in open_orders:
        if open_order.get("token_id") != token_id:
            continue
        if not sides_compatible(order.get("side"), open_order.get("side")):
            continue
        if open_order.get("price") is None or open_order.get("shares") is None:
            continue
        if not math.isclose(open_order["price"], posted_price, abs_tol=1e-6):
            continue
        if not math.isclose(open_order["shares"], posted_shares, abs_tol=1e-6):
            continue
        matches.append(open_order)
    return matches


def prove_hash_only_order_absence(
    order: dict[str, Any],
    *,
    get_order_status: Any,
    normalized_open_orders: list[dict[str, Any]],
) -> GhostProof:
    order_hash = str(order.get("order_hash") or "")
    matches = fingerprint_matches(order, normalized_open_orders)
    matched_open_order_id = matching_open_order_id(order, normalized_open_orders)
    if matched_open_order_id:
        return GhostProof(
            "attach_clob_id",
            clob_order_id=matched_open_order_id,
            fingerprint_matches=len(matches),
        )
    if is_empty_response(get_order_status):
        return GhostProof("lookup_failed")
    if is_not_found_response(get_order_status):
        if order_hash in open_order_keys(normalized_open_orders) or matches:
            return GhostProof("present_without_id", fingerprint_matches=len(matches))
        return GhostProof("missing")
    if get_order_status is None:
        return GhostProof("lookup_failed")
    clob_order_id = clob_order_id_from_status(get_order_status)
    if clob_order_id:
        return GhostProof("attach_clob_id", clob_order_id=clob_order_id)
    return GhostProof("present_without_id")
