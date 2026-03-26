"""Exchange adapter — async wrapper for Polymarket CLOB API.

Wraps V1's ClobClient (py-clob-client SDK) for use in the async V2 OMS.
Single interface: place_order(), cancel_order(). The OMS never touches
py_clob_client directly — this adapter is the only integration point.

When V1 is retired, move the ClobClient setup (~10 lines) here.
"""

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

log = logging.getLogger(__name__)

# Default tick size (Polymarket standard)
_DEFAULT_TICK_SIZE = 0.01


def round_to_tick(price: float, tick: float = _DEFAULT_TICK_SIZE) -> float:
    """Round price to nearest valid tick size."""
    return round(round(price / tick) * tick, 10)


class Exchange:
    """Async wrapper for Polymarket CLOB API."""

    def __init__(self):
        self._client = None

    def _get_client(self):
        """Lazy-load ClobClient from V1 executor (same credentials, same setup)."""
        if self._client is None:
            from trading.executor import _get_clob_client

            self._client = _get_clob_client()
            log.info("CLOB client initialized")
        return self._client

    async def place_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size: float,
        tick_size: float = _DEFAULT_TICK_SIZE,
    ) -> dict | None:
        """Place a GTC limit order on the CLOB.

        Args:
            token_id: CLOB token ID (YES or NO token)
            side: "YES" or "NO"
            price: limit price (will be rounded to tick)
            size: order size in USD
            tick_size: minimum price increment

        Returns:
            CLOB response dict with orderID, or None on failure.
        """
        rounded_price = round_to_tick(price, tick_size)
        shares = size / rounded_price if rounded_price > 0 else 0

        if shares < 5:  # Polymarket minimum
            log.warning("Order too small: %.1f shares (min 5)", shares)
            return None

        def _place():
            from py_clob_client.clob_types import (
                OrderArgs,
                OrderType,
                PartialCreateOrderOptions,
            )
            from py_clob_client.order_builder.constants import BUY, SELL

            client = self._get_client()

            clob_side = SELL if side == "SELL" else BUY

            order_args = OrderArgs(
                token_id=token_id,
                price=rounded_price,
                size=shares,
                side=clob_side,
            )
            options = PartialCreateOrderOptions(
                tick_size=str(tick_size),
                neg_risk=True,
            )
            order = client.create_order(order_args, options=options)
            resp = client.post_order(order, OrderType.GTC)
            return resp

        try:
            resp = await asyncio.to_thread(_place)
            order_id = resp.get("orderID", resp.get("id"))
            log.info(
                "Order placed: %s %s @ %.3f, $%.0f (%.0f shares) → %s",
                side,
                token_id[:8],
                rounded_price,
                size,
                shares,
                order_id,
            )
            return resp
        except Exception:
            log.exception("Failed to place order: %s %s @ %.3f", side, token_id[:8], rounded_price)
            return None

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel an order on the CLOB.

        Args:
            order_id: CLOB order ID to cancel.

        Returns:
            True if cancelled, False on failure.
        """

        def _cancel():
            client = self._get_client()
            return client.cancel(order_id)

        try:
            await asyncio.to_thread(_cancel)
            log.info("Order cancelled: %s", order_id)
            return True
        except Exception:
            log.exception("Failed to cancel order: %s", order_id)
            return False

    async def get_order(self, order_id: str) -> dict | None:
        """Get order status from CLOB (for fill checking).

        Returns:
            Order dict with size_matched, status, etc. or None.
        """

        def _get():
            client = self._get_client()
            return client.get_order(order_id)

        try:
            return await asyncio.to_thread(_get)
        except Exception:
            log.exception("Failed to get order: %s", order_id)
            return None
