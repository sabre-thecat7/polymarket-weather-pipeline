"""V2 Execution Algorithms (#31).

4 pluggable algorithms selected by edge + size. Each computes a target price
and execution plan. In dry mode, the plan is logged but not sent to CLOB.
In live mode, the Exchange adapter places the orders.

Selection (post-fee update 2026-03-31):
  MAKER-FIRST: Polymarket charges 5% taker fee on weather markets.
  Makers pay 0% + earn 25% rebate. All orders default to PassiveLimit.
  AggressiveTaker DISABLED — never cross the spread (fee destroys edge).
  LimitWithEscalation still available but escalation capped at mid (not ask).

Routing priority (first match wins):
  size > $200                                     → IcebergOrder
  YES + price < $0.10 (kill inactive)             → PassiveLimit (900s, "passive_limit_yes_lotto") — spec 2026-04-27
  book_slippage > 10%                             → PassiveLimit (passive-wide)
  book_slippage 4-10%                             → PassiveLimit
  book_slippage 2-4%                              → LimitWithEscalation
  book_slippage <= 2%                             → LimitWithEscalation
    NO empty-book pilot hint                        → PassiveLimit (short TTL, tagged)
  no book data + edge > 5%                        → LimitWithEscalation
  no book data + edge <= 5%                       → PassiveLimit (default)

All prices rounded to tick size before submission.
"""

import asyncio
import logging
import os
import sys
from abc import ABC, abstractmethod

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn
from v2 import config as v2cfg
from v2.exchange import round_to_tick

log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────

ICEBERG_TRIGGER_USD = 200  # Orders above this use iceberg
ICEBERG_MAX_BOOK_PCT = 0.25  # Max chunk = 25% of visible depth
ICEBERG_MIN_CHUNK_USD = 5.0  # Minimum chunk (Polymarket 5 share minimum)
ICEBERG_CHUNK_DELAY_S = 30  # Seconds between chunks

EDGE_AGGRESSIVE = 0.08  # edge > 8% → AggressiveTaker
EDGE_LIMIT_ESCALATION = 0.05  # edge > 5% → LimitWithEscalation

# Slippage-first routing thresholds (#41)
# Slippage = (best_ask - target_price) / target_price
SLIPPAGE_AGGRESSIVE = 0.02  # ≤2% → LimitWithEscalation (maker-first)
SLIPPAGE_LIMIT = 0.04  # 2-4% → LimitWithEscalation
SLIPPAGE_PASSIVE = 0.10  # >4% → PassiveLimit; no upper cap because it posts passively

LIMIT_ESCALATION_TIMEOUT_S = 300  # Escalate from mid to bid+1tick after 5min
PASSIVE_LIMIT_TIMEOUT_S = 3600  # Cancel passive limit after 60 min (adverse-selection guard)
PASSIVE_MAX_QUEUE_USD = 500  # Skip if bid-side queue deeper than this (low fill probability)

# ── YES Lotto Passive Limits (spec 2026-04-27) ────────────────
# YES signals with entry price < $0.10 route to PassiveLimit instead of
# LimitWithEscalation. PassiveLimit handles empty L2 book correctly by
# falling back to the signal price. Fixes the empty_book reject path that
# costs ~$1,500/resolved-date in dry P&L not captured live.
YES_LOTTO_PASSIVE_TIMEOUT_S = 900  # 15 min — matches signal cycle
YES_LOTTO_PER_CITY_CAP = 3  # max open YES lotto live limits per city
YES_LOTTO_KILL_OPEN_COUNT = 30  # hard kill: total live open count
YES_LOTTO_KILL_OPEN_USD = 300  # hard kill: total live open USD
YES_LOTTO_PASSIVE_ALGO_NAME = "passive_limit_yes_lotto"
D1_YES_LOTTO_ESCALATION_ALGO_NAME = "d1_yes_lotto_limit_escalation"
NO_EMPTY_BOOK_PASSIVE_ALGO_NAME = v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME


def _is_yes_lotto(order: dict) -> bool:
    """True if order is a YES side signal at lotto entry price (< $0.10)."""
    side = order.get("side")
    price = order.get("price", 0)
    return side == "YES" and 0 < price < 0.10


def _d1_yes_lotto_model_prob(order: dict) -> float | None:
    for key in ("model_prob", "prob", "yes_prob", "p_yes", "our_prob"):
        value = order.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
    try:
        return float(order.get("price")) + float(order.get("edge"))
    except (TypeError, ValueError):
        return None


def _is_d1_yes_lotto_balanced_order(order: dict) -> bool:
    if order.get("execution_algo") == D1_YES_LOTTO_ESCALATION_ALGO_NAME:
        return True
    if order.get("execution_algo") != YES_LOTTO_PASSIVE_ALGO_NAME:
        return False
    return v2cfg.is_d1_yes_lotto_live_lead_hours(order.get("lead_hours"))


def _yes_lotto_open_count_for_city(city: str, mode: str) -> int:
    """Count open YES lotto orders (price < $0.10) in city + mode.

    Open = status in ('new', 'sent', 'acked', 'partial') — V2 OrderState
    values for orders that are in the book but not yet resolved. Used by
    per-city cap pre-check.
    """
    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE city = ? AND mode = ? AND side = 'YES' "
            "AND price > 0 AND price < 0.10 "
            "AND status IN ('new', 'sent', 'acked', 'partial')",
            (city, mode),
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        if conn:
            conn.close()


def _yes_lotto_kill_active(mode: str = "live") -> bool:
    """True if YES lotto open positions in live mode exceed kill thresholds.

    Live-only by design — dry mode always returns False so the dry baseline
    remains comparable even if live trips the kill. Reads fresh metrics on
    every call (no cached state) so kill auto-clears as TTL cancels reduce
    open count.

    Open = status in ('new', 'sent', 'acked', 'partial') — V2 OrderState
    open set, matches v2/oms.py:173 dedup index.
    """
    if mode != "live":
        return False

    conn = None
    try:
        conn = get_conn("trading")
        # mode='live' hardcoded in SQL is defense-in-depth — Python short-circuit above already returned False for non-live
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(size_usd), 0) FROM v2_orders "
            "WHERE mode = 'live' AND side = 'YES' "
            "AND price > 0 AND price < 0.10 "
            "AND status IN ('new', 'sent', 'acked', 'partial')"
        ).fetchone()
        count = int(row[0]) if row else 0
        total_usd = float(row[1]) if row else 0.0
        return count > YES_LOTTO_KILL_OPEN_COUNT or total_usd > YES_LOTTO_KILL_OPEN_USD
    finally:
        if conn:
            conn.close()


DEFAULT_TICK = 0.01


# ── Base Class ────────────────────────────────────────────────


class ExecutionAlgo(ABC):
    """Base interface for all execution algorithms."""

    name: str = "base"

    @abstractmethod
    async def execute(
        self,
        exchange,
        order: dict,
        bid: float,
        ask: float,
        book_depth: float = 0,
    ) -> dict:
        """Execute an order. Returns execution result dict.

        Args:
            exchange: Exchange adapter (None in dry mode)
            order: order dict with price, size_usd, shares, side, clob_token_id
            bid: current best bid
            ask: current best ask
            book_depth: visible liquidity at target price level (USD)

        Returns:
            dict with: algo, target_price, chunks (for iceberg), clob_response (live only)
        """
        pass


# ── Implementations ───────────────────────────────────────────


class AggressiveTaker(ExecutionAlgo):
    """Take best ask immediately. For high-edge D-0 intraday signals."""

    name = "aggressive_taker"

    async def execute(self, exchange, order, bid, ask, book_depth=0):
        target_price = round_to_tick(ask) if ask > 0 else round_to_tick(order["price"])
        size = order["size_usd"]

        if book_depth > 0 and size > book_depth:
            log.warning(
                "ALGO %s: order $%.0f exceeds visible depth $%.0f at ask for %s %s — may walk the book",
                self.name,
                size,
                book_depth,
                order.get("city"),
                order.get("bucket"),
            )

        log.info(
            "ALGO %s: %s %s @ %.3f (ask=%.3f, depth=$%.0f), $%.0f",
            self.name,
            order.get("side"),
            order.get("bucket"),
            target_price,
            ask,
            book_depth,
            size,
        )

        result = {
            "algo": self.name,
            "target_price": target_price,
            "chunks": 1,
            "clob_response": None,
        }

        if exchange is not None:
            resp = await exchange.place_order(
                token_id=order.get("clob_token_id"),
                side=order.get("side"),
                price=target_price,
                size=size,
                condition_id=order.get("condition_id"),
            )
            result["clob_response"] = resp

        return result


class LimitWithEscalation(ExecutionAlgo):
    """Place limit at mid, escalate to ask after timeout."""

    name = "limit_escalation"

    def __init__(self, timeout_s: int = LIMIT_ESCALATION_TIMEOUT_S):
        self.timeout_s = timeout_s

    async def execute(self, exchange, order, bid, ask, book_depth=0):
        # Empty book in LIVE mode — no live quotes means no counterparty,
        # CLOB will reject. Skip rather than burn latency on a guaranteed-
        # failure order. Dry mode still simulates via walk_book using the
        # signal price, so this check is live-only.
        if exchange is not None and bid <= 0 and ask <= 0:
            log.info(
                "ALGO %s: skipping %s %s — empty book (bid=%.3f ask=%.3f)",
                self.name,
                order.get("city"),
                order.get("bucket"),
                bid,
                ask,
            )
            return {
                "algo": self.name,
                "target_price": 0,
                "chunks": 0,
                "skipped": True,
                "skip_reason": "empty_book",
                "clob_response": None,
                "clob_responses": [],
            }

        if bid > 0 and ask > 0:
            mid = round_to_tick((bid + ask) / 2)
        else:
            mid = round_to_tick(order["price"])

        size = order["size_usd"]
        token_id = order.get("clob_token_id")

        log.info(
            "ALGO %s: %s %s @ mid=%.3f (bid=%.3f ask=%.3f), escalate in %ds, $%.0f",
            self.name,
            order.get("side"),
            order.get("bucket"),
            mid,
            bid,
            ask,
            self.timeout_s,
            size,
        )

        result = {
            "algo": self.name,
            "target_price": mid,
            "escalated_to": None,
            "chunks": 1,
            "clob_response": None,
            "clob_responses": [],  # H2: track ALL order IDs (initial + escalated)
        }

        # M9: If mid is zero or negative, we cannot place a meaningful order.
        # Return early to avoid division-by-zero and spurious escalation.
        if mid <= 0:
            log.warning(
                "ALGO %s: mid=%.3f <= 0, cannot place — returning early",
                self.name,
                mid,
            )
            return result

        if exchange is not None:
            # Place at mid
            resp = await exchange.place_order(
                token_id=token_id,
                side=order.get("side"),
                price=mid,
                size=size,
                condition_id=order.get("condition_id"),
            )
            result["clob_response"] = resp
            if resp:
                result["clob_responses"].append(resp)

            if resp and resp.get("orderID"):
                # Wait, then check if filled
                await asyncio.sleep(self.timeout_s)
                status = await exchange.get_order(resp["orderID"])
                filled = float(status.get("size_matched", 0)) if status else 0
                original = size / mid if mid > 0 else 0

                if filled < original * 0.5:
                    # Not filled enough — escalate to mid+1tick (stay maker, never cross ask).
                    # Post fee update: crossing to ask = 5% taker fee, destroys edge.
                    await exchange.cancel_order(resp["orderID"])
                    escalated_price = round_to_tick(min(mid + DEFAULT_TICK, ask - DEFAULT_TICK))
                    remaining = size - (filled * mid)
                    if remaining > ICEBERG_MIN_CHUNK_USD:
                        resp2 = await exchange.place_order(
                            token_id=token_id,
                            side=order.get("side"),
                            price=escalated_price,
                            size=remaining,
                            condition_id=order.get("condition_id"),
                        )
                        result["escalated_to"] = escalated_price
                        result["clob_response"] = resp2
                        if resp2:
                            result["clob_responses"].append(resp2)  # H2: track escalated ID
                        log.info(
                            "ALGO %s: escalated %s %s → %.3f ($%.0f remaining)",
                            self.name,
                            order.get("side"),
                            order.get("bucket"),
                            escalated_price,
                            remaining,
                        )

        return result


class PassiveLimit(ExecutionAlgo):
    """Place limit at bid+1 tick, cancel after timeout if not filled."""

    _DEFAULT_NAME = "passive_limit"
    # Class-level fallback so PassiveLimit.name (without instantiation) still returns
    # "passive_limit" for introspection. Instance __init__ shadows this with the
    # override-aware value.
    name = _DEFAULT_NAME

    def __init__(
        self,
        timeout_s: int = PASSIVE_LIMIT_TIMEOUT_S,
        name_override: str | None = None,
    ):
        self.timeout_s = timeout_s
        self.name = name_override or self._DEFAULT_NAME

    async def execute(self, exchange, order, bid, ask, book_depth=0):
        bid_depth = order.get("bid_depth", 0)
        is_d1_yes_lotto_cross = (
            order.get("execution_algo") == D1_YES_LOTTO_ESCALATION_ALGO_NAME
            and order.get("execution_stage") == v2cfg.V2_D1_YES_LOTTO_STAGE_CROSS
        )

        if is_d1_yes_lotto_cross:
            target_price = round_to_tick(order.get("price", 0))
            if not (target_price > 0 and target_price < v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE):
                return {
                    "algo": self.name,
                    "target_price": 0,
                    "chunks": 0,
                    "cancelled": False,
                    "skipped": True,
                    "skip_reason": "d1_yes_lotto_cross_price_out_of_bounds",
                    "clob_response": None,
                }
        else:
            # YES lotto per-city cap pre-check (spec 2026-04-27).
            # Only fires when this PassiveLimit was instantiated with the YES lotto
            # name override — default-named instances bypass the check entirely.
            if self.name == YES_LOTTO_PASSIVE_ALGO_NAME:
                city = order.get("city", "")
                mode = order.get("mode", "live")
                open_count = _yes_lotto_open_count_for_city(city, mode)
                if open_count >= YES_LOTTO_PER_CITY_CAP:
                    log.warning(
                        "ALGO %s: skipping %s — %d open YES lotto already (cap=%d)",
                        self.name,
                        city,
                        open_count,
                        YES_LOTTO_PER_CITY_CAP,
                    )
                    return {
                        "algo": self.name,
                        "target_price": 0,
                        "chunks": 0,
                        "cancelled": False,
                        "skipped": True,
                        "skip_reason": "yes_lotto_per_city_cap",
                        "clob_response": None,
                    }

            # Check bid-side queue depth — if too deep, fill probability is too low
            if bid_depth > PASSIVE_MAX_QUEUE_USD:
                log.info(
                    "ALGO %s: skipping %s %s — bid queue $%.0f > $%d max (low fill probability)",
                    self.name,
                    order.get("city"),
                    order.get("bucket"),
                    bid_depth,
                    PASSIVE_MAX_QUEUE_USD,
                )
                return {
                    "algo": self.name,
                    "target_price": 0,
                    "chunks": 0,
                    "cancelled": False,
                    "skipped": True,
                    "skip_reason": f"bid_queue_depth ${bid_depth:.0f} > ${PASSIVE_MAX_QUEUE_USD}",
                    "clob_response": None,
                }

            if bid > 0:
                target_price = round_to_tick(bid + DEFAULT_TICK)
            else:
                target_price = round_to_tick(order["price"])
            if ask > 0 and target_price >= ask:
                passive_ceiling = round_to_tick(ask - DEFAULT_TICK)
                if passive_ceiling <= 0:
                    return {
                        "algo": self.name,
                        "target_price": 0,
                        "chunks": 0,
                        "cancelled": False,
                        "skipped": True,
                        "skip_reason": "no_passive_price_below_ask",
                        "clob_response": None,
                    }
                target_price = min(target_price, passive_ceiling)
            if (
                _is_yes_lotto(order)
                or order.get("execution_algo") == D1_YES_LOTTO_ESCALATION_ALGO_NAME
            ):
                lotto_cap = round_to_tick(v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE - DEFAULT_TICK)
                if _is_d1_yes_lotto_balanced_order(order):
                    from v2.d1_yes_lotto_execution import max_executable_price

                    model_prob = _d1_yes_lotto_model_prob(order)
                    max_safe_price = (
                        max_executable_price(
                            model_prob=model_prob,
                            min_edge=v2cfg.V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE,
                            tick=DEFAULT_TICK,
                        )
                        if model_prob is not None
                        else None
                    )
                    if max_safe_price is None:
                        return {
                            "algo": self.name,
                            "target_price": 0,
                            "chunks": 0,
                            "cancelled": False,
                            "skipped": True,
                            "skip_reason": "d1_yes_lotto_edge_gone",
                            "clob_response": None,
                        }
                    lotto_cap = min(lotto_cap, round_to_tick(max_safe_price))
                target_price = min(target_price, lotto_cap)

        size = order["size_usd"]
        token_id = order.get("clob_token_id")

        log.info(
            "ALGO %s: %s %s @ bid+1tick=%.3f (bid=%.3f, queue=$%.0f), cancel in %ds, $%.0f",
            self.name,
            order.get("side"),
            order.get("bucket"),
            target_price,
            bid,
            bid_depth,
            self.timeout_s,
            size,
        )

        result = {
            "algo": self.name,
            "target_price": target_price,
            "chunks": 1,
            "cancelled": False,
            "clob_response": None,
        }

        if exchange is not None:
            resp = await exchange.place_order(
                token_id=token_id,
                side=order.get("side"),
                price=target_price,
                size=size,
                condition_id=order.get("condition_id"),
            )
            result["clob_response"] = resp

            if resp and resp.get("orderID"):
                # Wait, then cancel if not filled
                await asyncio.sleep(self.timeout_s)
                status = await exchange.get_order(resp["orderID"])
                filled = float(status.get("size_matched", 0)) if status else 0
                original = size / target_price if target_price > 0 else 0

                if filled < original * 0.9:
                    await exchange.cancel_order(resp["orderID"])
                    result["cancelled"] = True
                    log.info(
                        "ALGO %s: cancelled %s %s (%.0f%% filled after %ds)",
                        self.name,
                        order.get("side"),
                        order.get("bucket"),
                        (filled / original * 100) if original > 0 else 0,
                        self.timeout_s,
                    )

        return result


class FixedLimit(ExecutionAlgo):
    """Post exactly at the order price under a named single-order strategy."""

    name = "fixed_limit"

    def __init__(self, name_override: str | None = None):
        if name_override:
            self.name = name_override

    async def execute(self, exchange, order, bid, ask, book_depth=0):
        target_price = round_to_tick(order["price"])
        size = order["size_usd"]
        log.info(
            "ALGO %s: %s %s @ %.3f fixed limit, $%.0f",
            self.name,
            order.get("side"),
            order.get("bucket"),
            target_price,
            size,
        )
        result = {
            "algo": self.name,
            "target_price": target_price,
            "chunks": 1,
            "cancelled": False,
            "clob_response": None,
        }
        if exchange is not None:
            result["clob_response"] = await exchange.place_order(
                token_id=order.get("clob_token_id"),
                side=order.get("side"),
                price=target_price,
                size=size,
                condition_id=order.get("condition_id"),
            )
        return result


class IcebergOrder(ExecutionAlgo):
    """Split into depth-aware chunks, drip-feed with pacing."""

    name = "iceberg"

    def __init__(self, chunk_delay_s: int = ICEBERG_CHUNK_DELAY_S):
        self.chunk_delay_s = chunk_delay_s

    def compute_chunk_size(self, total_usd: float, book_depth_usd: float) -> float:
        """Compute optimal chunk size based on visible book depth.

        Each chunk <= 25% of visible depth. Minimum ICEBERG_MIN_CHUNK_USD.
        """
        if book_depth_usd <= 0:
            # No depth data — split into fixed chunks
            return max(ICEBERG_MIN_CHUNK_USD, total_usd / 4)

        max_chunk = book_depth_usd * ICEBERG_MAX_BOOK_PCT
        chunk = max(ICEBERG_MIN_CHUNK_USD, min(max_chunk, total_usd))
        return round(chunk, 2)

    async def execute(self, exchange, order, bid, ask, book_depth=0):
        # Post at signal price (passive maker), not ask (5% taker fee)
        target_price = round_to_tick(order["price"])
        total_size = order["size_usd"]
        chunk_size = self.compute_chunk_size(total_size, book_depth)
        n_chunks = max(1, int(total_size / chunk_size + 0.5))

        log.info(
            "ALGO %s: %s %s @ %.3f, $%.0f total, %d chunks × $%.0f, delay=%ds",
            self.name,
            order.get("side"),
            order.get("bucket"),
            target_price,
            total_size,
            n_chunks,
            chunk_size,
            self.chunk_delay_s,
        )

        result = {
            "algo": self.name,
            "target_price": target_price,
            "chunks": n_chunks,
            "chunk_size": chunk_size,
            "chunks_placed": 0,
            "clob_responses": [],
        }

        if exchange is not None:
            remaining = total_size
            for i in range(n_chunks):
                this_chunk = min(chunk_size, remaining)
                if this_chunk < ICEBERG_MIN_CHUNK_USD:
                    break

                resp = await exchange.place_order(
                    token_id=order.get("clob_token_id"),
                    side=order.get("side"),
                    price=target_price,
                    size=this_chunk,
                    condition_id=order.get("condition_id"),
                )
                # Audit fix: only track successful chunks
                if resp and resp.get("orderID"):
                    result["clob_responses"].append(resp)
                    result["chunks_placed"] += 1
                else:
                    log.warning("ALGO %s: chunk %d/%d failed", self.name, i + 1, n_chunks)
                remaining -= this_chunk

                if remaining > ICEBERG_MIN_CHUNK_USD and i < n_chunks - 1:
                    await asyncio.sleep(self.chunk_delay_s)

        return result


# ── Book Walk (Dry Fill Simulation) ───────────────────────────


def walk_book(ask_levels: dict[float, float], size_usd: float, side: str = "BUY") -> float | None:
    """Simulate filling an order by walking the order book.

    Walks ask levels (ascending by price) for BUY orders, summing liquidity
    until the order is filled. Returns the size-weighted average fill price,
    or None if the book has insufficient liquidity.

    Args:
        ask_levels: {price: size_in_shares} — ask side of the book.
        size_usd: total order size in USD.
        side: "BUY" walks asks, "SELL" walks bids.

    Returns:
        Size-weighted average fill price, or None if book is empty/insufficient.
    """
    if not ask_levels or size_usd <= 0:
        return None

    # Sort ascending for BUY (walk up from best ask), descending for SELL (walk down from best bid)
    sorted_levels = sorted(ask_levels.items(), reverse=(side == "SELL"))

    filled_usd = 0.0
    filled_shares = 0.0

    for price, shares_available in sorted_levels:
        if price <= 0:
            continue

        level_usd = shares_available * price
        take_usd = min(level_usd, size_usd - filled_usd)
        take_shares = take_usd / price

        filled_usd += take_usd
        filled_shares += take_shares

        if filled_usd >= size_usd * (1 - 1e-6):  # relative floating point tolerance
            break

    if filled_shares <= 0:
        return None

    avg_fill_price = filled_usd / filled_shares
    return round(avg_fill_price, 6)


# ── Algo Selection ────────────────────────────────────────────


def select_algo(order: dict, book_slippage: float | None = None) -> ExecutionAlgo:
    """Select execution algorithm: iceberg by size, YES lotto by side+price, then slippage, then edge.

    Slippage determines HOW to execute (market microstructure).
    Edge determines WHAT to trade (signal quality).

    Priority (first match wins):
      D0 XGB running-max hint                   → FixedLimit (preserve strategy tag)
      size > $200                               → IcebergOrder
      YES + price < $0.10 (kill inactive)       → PassiveLimit (900s, "passive_limit_yes_lotto")
      explicit NO empty-book pilot hint         → PassiveLimit (short TTL, "passive_no_empty_book")
      book_slippage > 10%                         → PassiveLimit (passive-wide)
      book_slippage 4-10%                         → PassiveLimit
      book_slippage 2-4%                          → LimitWithEscalation
      book_slippage <= 2%                         → LimitWithEscalation
      no book data + edge > 5%                    → LimitWithEscalation
      no book data + edge <= 5%                   → PassiveLimit (default)

    Args:
        order: dict with edge, size_usd, bid, ask
        book_slippage: (best_ask - target_price) / target_price. None = no book data.

    Returns:
        ExecutionAlgo instance.
    """
    size = order.get("size_usd", 0)
    mode = order.get("mode", "live")

    if order.get("execution_algo") == v2cfg.V2_D0_XGB_ALGO_NAME:
        log.info(
            "ALGO d0_xgb_running_max: %s %s @ %.3f edge=%.3f mode=%s",
            order.get("city"),
            order.get("bucket"),
            order.get("price"),
            order.get("edge", 0),
            mode,
        )
        return FixedLimit(name_override=v2cfg.V2_D0_XGB_ALGO_NAME)

    # Size-triggered: large orders use iceberg regardless (preserves existing behavior)
    if size > ICEBERG_TRIGGER_USD:
        return IcebergOrder()

    if order.get("execution_algo") == D1_YES_LOTTO_ESCALATION_ALGO_NAME:
        log.info(
            "ALGO d1_yes_lotto_limit_escalation: %s %s @ %.3f edge=%.3f mode=%s",
            order.get("city"),
            order.get("bucket"),
            order.get("price"),
            order.get("edge", 0),
            mode,
        )
        return PassiveLimit(
            timeout_s=v2cfg.V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S,
            name_override=D1_YES_LOTTO_ESCALATION_ALGO_NAME,
        )

    # YES lotto branch (spec 2026-04-27): YES + price < $0.10 routes to PassiveLimit
    # so the empty-book fallback (signal price) lets the order land in the book
    # instead of skipping. Hard kill auto-disables this branch in live mode if
    # open count > 30 or open USD > $300; dry mode is unaffected by the kill.
    if _is_yes_lotto(order) and not _yes_lotto_kill_active(mode=mode):
        log.info(
            "ALGO yes_lotto_passive: %s %s @ %.3f edge=%.3f mode=%s",
            order.get("city"),
            order.get("bucket"),
            order.get("price"),
            order.get("edge", 0),
            mode,
        )
        return PassiveLimit(
            timeout_s=YES_LOTTO_PASSIVE_TIMEOUT_S,
            name_override=YES_LOTTO_PASSIVE_ALGO_NAME,
        )

    if order.get("execution_algo") == NO_EMPTY_BOOK_PASSIVE_ALGO_NAME:
        log.info(
            "ALGO no_empty_book_passive: %s %s @ %.3f edge=%.3f mode=%s",
            order.get("city"),
            order.get("bucket"),
            order.get("price"),
            order.get("edge", 0),
            mode,
        )
        return PassiveLimit(
            timeout_s=v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_TTL_S,
            name_override=NO_EMPTY_BOOK_PASSIVE_ALGO_NAME,
        )

    # Slippage-first routing: check book slippage before edge
    if book_slippage is not None and book_slippage > 0:
        if book_slippage > SLIPPAGE_PASSIVE:
            # Wide spreads should still post passively. This order sits on the bid
            # and never crosses the ask, so the old hard skip was rejecting good
            # maker opportunities (H17).
            log.info(
                "ALGO passive-wide (slippage %.1f%% > %.0f%%): %s %s",
                book_slippage * 100,
                SLIPPAGE_PASSIVE * 100,
                order.get("city"),
                order.get("bucket"),
            )
            return PassiveLimit()

        if book_slippage > SLIPPAGE_LIMIT:
            # 4-10% — sit at target price, wait for fill
            log.info(
                "ALGO passive (slippage %.1f%%): %s %s",
                book_slippage * 100,
                order.get("city"),
                order.get("bucket"),
            )
            return PassiveLimit()

        if book_slippage > SLIPPAGE_AGGRESSIVE:
            # 2-4% — try mid, escalate if needed
            log.info(
                "ALGO limit_esc (slippage %.1f%%): %s %s",
                book_slippage * 100,
                order.get("city"),
                order.get("bucket"),
            )
            return LimitWithEscalation()

        # ≤2% — spread is tight, but taker fee (5% weather) still applies.
        # Post at mid instead of crossing. Maker = 0% fee + 25% rebate.
        return LimitWithEscalation()

    # No book data — default to passive (maker-first policy).
    # AggressiveTaker PERMANENTLY DISABLED: 5% taker fee on weather markets
    # destroys edge. All orders are limit-only (GTC). Never cross the spread.
    edge = abs(order.get("edge", 0))
    if edge > EDGE_LIMIT_ESCALATION:
        return LimitWithEscalation()

    return PassiveLimit()
