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

    def create_signed_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size: float,
        tick_size: float = _DEFAULT_TICK_SIZE,
    ) -> dict | None:
        """Create and sign a CLOB order WITHOUT posting it.

        Synchronous — safe to call from a thread. Returns the signed order
        and its pre-computable hash so the caller can persist the identity
        before posting.

        Returns:
            {"signed_order": SignedOrder, "order_hash": str, "rounded_price": float,
             "shares": float} or None if order is invalid.
        """
        from py_clob_client.clob_types import OrderArgs, PartialCreateOrderOptions
        from py_clob_client.order_builder.constants import BUY, SELL

        rounded_price = round_to_tick(price, tick_size)
        shares = size / rounded_price if rounded_price > 0 else 0

        if shares < 5:  # Polymarket minimum
            log.warning("Order too small: %.1f shares (min 5)", shares)
            return None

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
        signed_order = client.create_order(order_args, options=options)

        # Compute deterministic order hash from the signed EIP-712 struct.
        # This should equal the orderID returned by the CLOB after posting.
        try:
            order_hash = "0x" + signed_order.order.hash_struct().hex()
        except Exception:
            log.exception("Failed to compute order hash — leaving null")
            order_hash = None

        return {
            "signed_order": signed_order,
            "order_hash": order_hash,
            "rounded_price": rounded_price,
            "shares": shares,
        }

    async def post_signed_order(
        self, signed_order, side: str = "", token_id: str = "", price: float = 0, size: float = 0
    ) -> dict | None:
        """Post a previously created+signed order to the CLOB.

        Single attempt — no internal retry. Callers that need retry should
        re-create the signed order (fresh salt/nonce) and re-post.
        place_order() does this automatically; the live OMS path (Story 9)
        manages its own retry policy.

        Args:
            signed_order: SignedOrder from create_signed_order().
            side, token_id, price, size: for logging only.

        Returns:
            CLOB response dict with orderID, or None on failure.
        """

        def _post():
            from py_clob_client.clob_types import OrderType

            client = self._get_client()
            # HARD GUARD: ALL orders are GTC limit. Never use FOK/IOC/market.
            # Weather markets have 5% taker fee — only limit orders are safe.
            return client.post_order(signed_order, OrderType.GTC)

        try:
            resp = await asyncio.to_thread(_post)
            order_id = resp.get("orderID", resp.get("id"))
            log.info(
                "Order posted: %s %s @ %.3f, $%.0f → %s",
                side,
                token_id[:8] if token_id else "?",
                price,
                size,
                order_id,
            )
            return resp
        except Exception:
            log.exception(
                "CLOB post_signed_order failed: %s %s @ %.3f",
                side,
                token_id[:8] if token_id else "?",
                price,
            )
            return None

    async def place_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size: float,
        tick_size: float = _DEFAULT_TICK_SIZE,
    ) -> dict | None:
        """Compatibility wrapper: create + post in one call.

        Existing callers (MM, execution algos, multi-step live algos) use
        this unchanged. The live OMS single-order path (Story 9) calls
        create_signed_order + post_signed_order directly to persist the
        order hash between the two steps.

        Preserves old retry + degrade-to-None behavior: if create or post
        fails on the first attempt, retry once with a fresh create + post.
        """
        rounded_price = round_to_tick(price, tick_size)
        shares = size / rounded_price if rounded_price > 0 else 0

        if shares < 5:
            log.warning("Order too small: %.1f shares (min 5)", shares)
            return None

        for attempt in range(2):
            try:
                created = await asyncio.to_thread(
                    self.create_signed_order, token_id, side, price, size, tick_size
                )
                if created is None:
                    return None  # validation failure (too small), not transient

                resp = await self.post_signed_order(
                    created["signed_order"],
                    side=side,
                    token_id=token_id,
                    price=created["rounded_price"],
                    size=size,
                )
                if resp is not None:
                    return resp
                # Post failed — fall through to retry with fresh create+post.
                # Fresh create generates new salt/nonce which may resolve the failure.
                raise RuntimeError("post_signed_order returned None")
            except Exception:
                if attempt == 0:
                    log.warning(
                        "CLOB place_order failed (attempt 1/2), retrying in 2s: %s %s @ %.3f",
                        side,
                        token_id[:8] if token_id else "?",
                        rounded_price,
                    )
                    await asyncio.sleep(2)
                else:
                    log.exception(
                        "CLOB place_order failed (attempt 2/2): %s %s @ %.3f",
                        side,
                        token_id[:8] if token_id else "?",
                        rounded_price,
                    )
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

        for attempt in range(2):
            try:
                await asyncio.to_thread(_cancel)
                log.info("Order cancelled: %s", order_id)
                return True
            except Exception:
                if attempt == 0:
                    log.warning("CLOB cancel failed (attempt 1/2), retrying: %s", order_id)
                    await asyncio.sleep(1)
                else:
                    log.exception("CLOB cancel failed (attempt 2/2): %s", order_id)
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

    async def cancel_all(self, order_ids: list[str]) -> int:
        """Cancel multiple orders concurrently (H7 — bulk shutdown).

        Returns:
            Number of successfully cancelled orders.
        """
        if not order_ids:
            return 0

        log.info("Bulk cancel: %d orders", len(order_ids))
        results = await asyncio.gather(
            *(self.cancel_order(oid) for oid in order_ids),
            return_exceptions=True,
        )
        cancelled = sum(1 for r in results if r is True)
        failed = len(order_ids) - cancelled
        if failed:
            log.warning("Bulk cancel: %d/%d failed", failed, len(order_ids))
        return cancelled

    async def get_open_orders(self) -> list[dict] | None:
        """Get all open orders from CLOB (for startup cleanup / shutdown)."""

        def _get_open():
            client = self._get_client()
            return client.get_orders()

        try:
            resp = await asyncio.to_thread(_get_open)
            # SDK returns list or dict with 'orders' key
            if isinstance(resp, list):
                return resp
            return resp.get("orders", resp.get("data", []))
        except Exception:
            log.exception("Failed to get open orders from CLOB")
            return None
