"""V2 Execution Algorithms (#31).

4 pluggable algorithms selected by edge + size. Each computes a target price
and execution plan. In dry mode, the plan is logged but not sent to CLOB.
In live mode, the Exchange adapter places the orders.

Selection:
  size > $200            → IcebergOrder (depth-aware chunking)
  edge > 8%              → AggressiveTaker (take best ask immediately)
  edge > 5%              → LimitWithEscalation (mid price, escalate after 60s)
  else                   → PassiveLimit (bid+1 tick, cancel after 5 min)

All prices rounded to tick size before submission.
"""

import asyncio
import logging
import os
import sys
from abc import ABC, abstractmethod

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.exchange import round_to_tick

log = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────

ICEBERG_TRIGGER_USD = 200  # Orders above this use iceberg
ICEBERG_MAX_BOOK_PCT = 0.25  # Max chunk = 25% of visible depth
ICEBERG_MIN_CHUNK_USD = 5.0  # Minimum chunk (Polymarket 5 share minimum)
ICEBERG_CHUNK_DELAY_S = 30  # Seconds between chunks

EDGE_AGGRESSIVE = 0.08  # edge > 8% → AggressiveTaker
EDGE_LIMIT_ESCALATION = 0.05  # edge > 5% → LimitWithEscalation

LIMIT_ESCALATION_TIMEOUT_S = 60  # Escalate from mid to ask after 60s
PASSIVE_LIMIT_TIMEOUT_S = 300  # Cancel passive limit after 5 min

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

        log.info(
            "ALGO %s: %s %s @ %.3f (ask=%.3f), $%.0f",
            self.name,
            order.get("side"),
            order.get("bucket"),
            target_price,
            ask,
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
            )
            result["clob_response"] = resp

        return result


class LimitWithEscalation(ExecutionAlgo):
    """Place limit at mid, escalate to ask after timeout."""

    name = "limit_escalation"

    def __init__(self, timeout_s: int = LIMIT_ESCALATION_TIMEOUT_S):
        self.timeout_s = timeout_s

    async def execute(self, exchange, order, bid, ask, book_depth=0):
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
        }

        if exchange is not None:
            # Place at mid
            resp = await exchange.place_order(
                token_id=token_id,
                side=order.get("side"),
                price=mid,
                size=size,
            )
            result["clob_response"] = resp

            if resp and resp.get("orderID"):
                # Wait, then check if filled
                await asyncio.sleep(self.timeout_s)
                status = await exchange.get_order(resp["orderID"])
                filled = float(status.get("size_matched", 0)) if status else 0
                original = size / mid if mid > 0 else 0

                if filled < original * 0.5:
                    # Not filled enough — escalate to ask
                    await exchange.cancel_order(resp["orderID"])
                    escalated_price = round_to_tick(ask) if ask > 0 else mid
                    remaining = size - (filled * mid)
                    if remaining > ICEBERG_MIN_CHUNK_USD:
                        resp2 = await exchange.place_order(
                            token_id=token_id,
                            side=order.get("side"),
                            price=escalated_price,
                            size=remaining,
                        )
                        result["escalated_to"] = escalated_price
                        result["clob_response"] = resp2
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

    name = "passive_limit"

    def __init__(self, timeout_s: int = PASSIVE_LIMIT_TIMEOUT_S):
        self.timeout_s = timeout_s

    async def execute(self, exchange, order, bid, ask, book_depth=0):
        if bid > 0:
            target_price = round_to_tick(bid + DEFAULT_TICK)
        else:
            target_price = round_to_tick(order["price"])

        size = order["size_usd"]
        token_id = order.get("clob_token_id")

        log.info(
            "ALGO %s: %s %s @ bid+1tick=%.3f (bid=%.3f), cancel in %ds, $%.0f",
            self.name,
            order.get("side"),
            order.get("bucket"),
            target_price,
            bid,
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
        target_price = round_to_tick(ask) if ask > 0 else round_to_tick(order["price"])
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
                )
                result["clob_responses"].append(resp)
                result["chunks_placed"] += 1
                remaining -= this_chunk

                if remaining > ICEBERG_MIN_CHUNK_USD and i < n_chunks - 1:
                    await asyncio.sleep(self.chunk_delay_s)

        return result


# ── Algo Selection ────────────────────────────────────────────


def select_algo(order: dict) -> ExecutionAlgo:
    """Select execution algorithm based on order properties.

    Args:
        order: dict with edge, size_usd

    Returns:
        ExecutionAlgo instance
    """
    size = order.get("size_usd", 0)
    edge = abs(order.get("edge", 0))

    # Size-triggered: large orders use iceberg regardless of edge
    if size > ICEBERG_TRIGGER_USD:
        return IcebergOrder()

    # Edge-based selection
    if edge > EDGE_AGGRESSIVE:
        return AggressiveTaker()

    if edge > EDGE_LIMIT_ESCALATION:
        return LimitWithEscalation()

    return PassiveLimit()
