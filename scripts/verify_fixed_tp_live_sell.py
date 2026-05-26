from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from typing import Any

from db_router import get_conn
from v2.exchange import Exchange
from v2.oms import OMS
from v2.redis_client import get_async_redis
from v2.tp_policy import maker_first_tp_price

CONFIRM_TOKEN = "LIVE_FIXED_TP_SELL"
MAX_VERIFY_SHARES = 5.0
FIXED_TP_STRATEGIES = ("d0_xgb_yes_lotto_fixed_tp", "d0_xgb_no_fixed_tp")


def _row_to_dict(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    return {description[0]: value for description, value in zip(cursor.description, row)}


def load_one_open_live_fixed_tp_position(position_id: int | None = None) -> dict[str, Any] | None:
    conn = get_conn("trading")
    try:
        position_filter = ""
        params: tuple[Any, ...] = ()
        if position_id is not None:
            position_filter = "AND p.id = ?"
            params = (position_id,)

        cur = conn.execute(
            f"""
            SELECT
                p.id,
                p.order_id,
                o.signal_id,
                p.city,
                p.market_date,
                p.bucket,
                p.side,
                p.entry_price,
                p.shares,
                p.cost_basis,
                p.exit_strategy,
                p.tp_activation,
                p.tp_take_pct,
                p.trail_peak,
                p.tp_activated,
                p.status,
                p.mode,
                o.condition_id,
                p.clob_token_id,
                o.lead_hours,
                o.local_hour,
                o.hours_to_peak,
                p.created_at,
                p.updated_at
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.status = 'open'
              AND p.mode = 'live'
              AND COALESCE(p.shares, 0) > 0
              AND p.exit_strategy IN ({",".join("?" for _ in FIXED_TP_STRATEGIES)})
              {position_filter}
            ORDER BY p.id
            LIMIT 1
            """,
            (*FIXED_TP_STRATEGIES, *params),
        )
        row = cur.fetchone()
        return _row_to_dict(cur, row) if row else None
    finally:
        conn.close()


def _quote_price(quote: Any) -> float | None:
    if quote is None:
        return None
    if isinstance(quote, dict):
        price = quote.get("price")
    else:
        price = quote
    if price is None:
        return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None


def _payload_matches_clob_id(payload: dict[str, Any], clob_order_id: str) -> bool:
    if not isinstance(payload, dict):
        return False
    for key in ("id", "orderID", "order_id", "hash", "clob_order_id"):
        value = payload.get(key)
        if value is not None and str(value) == str(clob_order_id):
            return True
    return False


async def _clob_order_visible(oms: OMS, clob_order_id: str) -> tuple[bool, dict[str, Any] | None]:
    exchange = getattr(oms, "exchange", None)
    if exchange is None or not hasattr(exchange, "get_order"):
        return False, None
    try:
        payload = await exchange.get_order(clob_order_id)
    except Exception:
        return False, None
    if not payload or not isinstance(payload, dict):
        return False, payload
    error_text = " ".join(
        str(payload.get(key, ""))
        for key in ("error", "message", "detail")
        if payload.get(key) is not None
    ).lower()
    if any(token in error_text for token in ("not found", "not_found", "missing", "unknown")):
        return False, payload
    status = str(payload.get("status") or "").strip().lower()
    if status in {"not found", "not_found", "missing", "unknown"}:
        return False, payload
    if not _payload_matches_clob_id(payload, clob_order_id):
        return False, payload
    return True, payload if isinstance(payload, dict) else {"raw": payload}


async def verify_fixed_tp_live_sell(
    *,
    execute: bool = False,
    confirm: str | None = None,
    position_id: int | None = None,
    max_shares: float = MAX_VERIFY_SHARES,
    oms: OMS | None = None,
) -> dict[str, Any]:
    if execute and confirm != CONFIRM_TOKEN:
        raise ValueError(f"--execute requires --confirm {CONFIRM_TOKEN}")
    if max_shares <= 0 or max_shares > MAX_VERIFY_SHARES:
        raise ValueError(f"--max-shares must be > 0 and <= {MAX_VERIFY_SHARES:g}")
    if execute and max_shares < MAX_VERIFY_SHARES:
        raise ValueError(f"--execute requires --max-shares {MAX_VERIFY_SHARES:g}")

    position = load_one_open_live_fixed_tp_position(position_id=position_id)
    if position is None:
        return {
            "ok": False,
            "execute": execute,
            "reason": "no_open_live_fixed_tp_position",
            "position_id": position_id,
        }

    shares = float(position.get("shares") or 0.0)
    capped_shares = min(shares, max_shares)
    take_pct = capped_shares / shares if shares > 0 else 0.0

    created_redis = None
    if oms is None:
        created_redis = get_async_redis()
        oms = OMS(mode="live", redis=created_redis, exchange=Exchange())

    try:
        quote = await oms.get_executable_exit_price(position)
        bid_price = _quote_price(quote)
        exit_price, price_reason = maker_first_tp_price(
            position.get("entry_price"),
            position.get("tp_activation"),
            bid_price,
        )
        result: dict[str, Any] = {
            "ok": exit_price is not None,
            "execute": execute,
            "position_id": position["id"],
            "city": position["city"],
            "market_date": position["market_date"],
            "bucket": position["bucket"],
            "side": position["side"],
            "position_shares": shares,
            "max_sell_shares": max_shares,
            "sell_shares": capped_shares,
            "take_pct": take_pct,
            "quote": quote,
            "bid_price": bid_price,
            "exit_price": exit_price,
        }

        if not str(position.get("clob_token_id") or "").strip():
            result["ok"] = False
            result["reason"] = "missing_position_clob_token_id"
            return result

        if exit_price is None:
            result["reason"] = price_reason or "no_executable_exit_price"
            return result
        if execute and (bid_price is None or bid_price <= 0):
            result["ok"] = False
            result["reason"] = "no_executable_exit_bid"
            return result

        if not execute:
            result["dry_run"] = True
            result["reason"] = "dry_run_no_order_submitted"
            return result

        order = await oms.submit_position_exit(
            position,
            exit_price=exit_price,
            take_pct=take_pct,
            exit_reason="tp_live_verification",
            wait_for_post=True,
        )
        result["dry_run"] = False
        result["order"] = order
        if order is None:
            result["ok"] = False
            result["status"] = "sell_not_proven"
            result["reason"] = "submit_position_exit_returned_none"
            return result

        has_clob_identity = bool(order.get("clob_order_id"))
        is_live_sell = order.get("mode") == "live" and order.get("order_action") == "SELL"
        posted_statuses = {"acked", "partial", "filled", "closed"}
        order_status = str(order.get("status") or "").lower()
        is_posted_status = order_status in posted_statuses
        if execute and is_live_sell and has_clob_identity and is_posted_status:
            visible, visibility_payload = await _clob_order_visible(
                oms, str(order["clob_order_id"])
            )
            result["clob_visibility"] = visibility_payload
            if visible:
                result["ok"] = True
                result["status"] = "sell_posted"
                result["reason"] = "sell_posted"
            else:
                result["ok"] = False
                result["status"] = "sell_not_proven"
                result["reason"] = "clob_order_not_visible"
        else:
            result["ok"] = False
            result["status"] = "sell_not_proven"
            result["reason"] = "sell_not_proven"
        return result
    finally:
        if created_redis is not None:
            await created_redis.aclose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safely verify one live fixed-TP SELL path with a 5-share cap."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Submit the capped live SELL. Omit for dry-run quote only.",
    )
    parser.add_argument(
        "--confirm",
        help=f"Required with --execute. Must equal {CONFIRM_TOKEN}.",
    )
    parser.add_argument(
        "--position-id",
        type=int,
        help="Optional v2_positions.id to verify. Defaults to the oldest open live fixed-TP position.",
    )
    parser.add_argument(
        "--max-shares",
        type=float,
        default=MAX_VERIFY_SHARES,
        help=f"Maximum live shares to sell. Must be <= {MAX_VERIFY_SHARES:g}.",
    )
    return parser


async def _async_main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = await verify_fixed_tp_live_sell(
            execute=args.execute,
            confirm=args.confirm,
            position_id=args.position_id,
            max_shares=args.max_shares,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, default=str))
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
