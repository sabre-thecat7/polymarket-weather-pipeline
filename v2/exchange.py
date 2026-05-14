"""Exchange adapter — async wrapper for Polymarket CLOB V2 API."""

import asyncio
import logging
import os
import sys
from typing import Any, Callable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

log = logging.getLogger(__name__)

# Default tick size (Polymarket standard)
_DEFAULT_TICK_SIZE = 0.01
_AUTH_REJECT_MARKERS = ("auth", "api key")
_DETERMINISTIC_REJECT_MARKERS = (
    "invalid",
    "insufficient",
    "allowance",
    "balance",
    "minimum",
    "tick",
    "signature",
)


def _live_order_placement_enabled() -> bool:
    from v2 import config as v2cfg

    return bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED)


def round_to_tick(price: float, tick: float = _DEFAULT_TICK_SIZE) -> float:
    """Round price to nearest valid tick size."""
    return round(round(price / tick) * tick, 10)


def _exception_status_code(exc: Exception) -> int | None:
    for attr in ("status_code", "status"):
        value = getattr(exc, attr, None)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    return None


def _terminal_post_reject(reason: str, status_code: int | None) -> dict[str, object]:
    return {
        "rejected": True,
        "reject_reason": reason,
        "status_code": status_code,
    }


def _classify_reject_text(
    text: str,
    status_code: int | None,
    *,
    allow_no_status_region: bool = False,
    allow_no_status_deterministic: bool = False,
) -> dict[str, object] | None:
    normalized = text.lower()
    if (status_code == 403 or (allow_no_status_region and status_code is None)) and (
        "trading restricted" in normalized or "region restricted" in normalized
    ):
        return _terminal_post_reject("clob_region_restricted", status_code)
    if (status_code in {None, 401, 403}) and any(
        marker in normalized for marker in _AUTH_REJECT_MARKERS
    ):
        return _terminal_post_reject("clob_auth_rejected", status_code)
    deterministic_status = status_code in {400, 422} or (
        allow_no_status_deterministic and status_code is None
    )
    if deterministic_status and any(
        marker in normalized for marker in _DETERMINISTIC_REJECT_MARKERS
    ):
        return _terminal_post_reject("clob_deterministic_reject", status_code)
    return None


def _classify_post_reject(exc: Exception) -> dict[str, object] | None:
    return _classify_reject_text(str(exc), _exception_status_code(exc))


def _classify_post_response_reject(response: dict[str, Any]) -> dict[str, object] | None:
    if response.get("orderID") or response.get("id"):
        return None

    error_values = [
        response.get("errorMsg"),
        response.get("error"),
        response.get("message"),
    ]
    text = " ".join(str(value) for value in error_values if value not in (None, ""))
    success = response.get("success")
    success_false = success is False or str(success).lower() == "false"
    if not text or not success_false:
        return None
    return _classify_reject_text(
        text,
        None,
        allow_no_status_region=True,
        allow_no_status_deterministic=True,
    )


class Exchange:
    """Async wrapper for Polymarket CLOB API."""

    def __init__(self, client_factory: Callable[[], Any] | None = None):
        self._client = None
        self._client_factory = client_factory
        self._market_info_cache: dict[str, dict[str, Any]] = {}

    def _get_client(self):
        """Lazy-load the CLOB V2 SDK client."""
        if self._client is None:
            from v2.clob_client import create_clob_client, get_sdk_version

            self._client = self._client_factory() if self._client_factory else create_clob_client()
            log.info("CLOB V2 client initialized (sdk=%s)", get_sdk_version())
        return self._client

    def get_market_info(self, condition_id: str) -> dict[str, Any] | None:
        """Fetch and cache normalized CLOB V2 market metadata."""
        if not condition_id:
            return None
        if condition_id in self._market_info_cache:
            return self._market_info_cache[condition_id]

        from v2.clob_client import normalize_market_info

        try:
            client = self._get_client()
            raw = client.get_clob_market_info(condition_id)
            info = normalize_market_info(condition_id, raw)
            self._market_info_cache[condition_id] = info
            return info
        except Exception:
            log.warning("Failed to fetch CLOB market metadata: %s", condition_id, exc_info=True)
            return None

    def get_tick_size(
        self,
        token_id: str | None = None,
        condition_id: str | None = None,
        fallback: float = _DEFAULT_TICK_SIZE,
    ) -> float:
        """Resolve tick size from V2 market metadata, falling back to 0.01."""
        if condition_id:
            info = self.get_market_info(condition_id)
            if info and info.get("tick_size"):
                return float(info["tick_size"])

        if token_id:
            try:
                tick = self._get_client().get_tick_size(token_id)
                return float(tick) if float(tick) > 0 else fallback
            except Exception:
                log.warning("Failed to fetch CLOB token tick size: %s", token_id, exc_info=True)

        return fallback

    def create_signed_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size: float,
        tick_size: float | None = None,
        condition_id: str | None = None,
    ) -> dict | None:
        """Create and sign a CLOB order WITHOUT posting it.

        Synchronous — safe to call from a thread. Returns the signed order
        and its pre-computable hash so the caller can persist the identity
        before posting.

        Returns:
            {"signed_order": SignedOrder, "order_hash": str, "rounded_price": float,
             "shares": float} or None if order is invalid.
        """
        from py_clob_client_v2.clob_types import OrderArgs, PartialCreateOrderOptions
        from py_clob_client_v2.order_builder.constants import BUY, SELL

        from v2.clob_client import format_tick_size

        if condition_id:
            tick_size = self.get_tick_size(
                condition_id=condition_id,
                fallback=tick_size or _DEFAULT_TICK_SIZE,
            )
        else:
            tick_size = tick_size or _DEFAULT_TICK_SIZE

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
            tick_size=format_tick_size(tick_size),
            neg_risk=True,
        )
        signed_order = client.create_order(order_args, options=options)

        # Compute deterministic order hash from the signed EIP-712 struct.
        # This should equal the orderID returned by the CLOB after posting.
        try:
            from v2.clob_client import compute_signed_order_hash

            order_hash = compute_signed_order_hash(signed_order, client=client, neg_risk=True)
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
        if not _live_order_placement_enabled():
            log.warning(
                "CLOB post_signed_order blocked by V2 live placement gate: %s %s @ %.3f",
                side,
                token_id[:8] if token_id else "?",
                price,
            )
            return None

        def _post():
            from py_clob_client_v2.clob_types import OrderType

            from v2.clob_client import normalize_post_order_response

            client = self._get_client()
            # HARD GUARD: ALL orders are GTC limit. Never use FOK/IOC/market.
            # Weather markets have 5% taker fee — only limit orders are safe.
            return normalize_post_order_response(client.post_order(signed_order, OrderType.GTC))

        try:
            resp = await asyncio.to_thread(_post)
            terminal_reject = _classify_post_response_reject(resp)
            if terminal_reject is not None:
                log.warning(
                    "CLOB post_signed_order terminal response reject: %s %s @ %.3f "
                    "reason=%s status=%s",
                    side,
                    token_id[:8] if token_id else "?",
                    price,
                    terminal_reject["reject_reason"],
                    terminal_reject["status_code"],
                )
                return terminal_reject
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
        except Exception as exc:
            terminal_reject = _classify_post_reject(exc)
            if terminal_reject is not None:
                log.warning(
                    "CLOB post_signed_order terminal reject: %s %s @ %.3f reason=%s status=%s",
                    side,
                    token_id[:8] if token_id else "?",
                    price,
                    terminal_reject["reject_reason"],
                    terminal_reject["status_code"],
                )
                return terminal_reject
            log.exception(
                "CLOB post_signed_order ambiguous failure: %s %s @ %.3f",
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
        condition_id: str | None = None,
    ) -> dict | None:
        """Compatibility wrapper: create + post in one call.

        Existing callers (MM, execution algos, multi-step live algos) use
        this unchanged. The live OMS single-order path (Story 9) calls
        create_signed_order + post_signed_order directly to persist the
        order hash between the two steps.

        Preserves old retry + degrade-to-None behavior: if create or post
        fails on the first attempt, retry once with a fresh create + post.
        """
        if not _live_order_placement_enabled():
            log.warning(
                "CLOB place_order blocked by V2 live placement gate: %s %s @ %.3f",
                side,
                token_id[:8] if token_id else "?",
                price,
            )
            return None

        rounded_price = round_to_tick(price, tick_size)
        shares = size / rounded_price if rounded_price > 0 else 0

        if shares < 5:
            log.warning("Order too small: %.1f shares (min 5)", shares)
            return None

        for attempt in range(2):
            try:
                created = await asyncio.to_thread(
                    self.create_signed_order, token_id, side, price, size, tick_size, condition_id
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
                    if resp.get("rejected"):
                        return None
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
            from v2.clob_client import cancel_order_by_id

            client = self._get_client()
            return cancel_order_by_id(client, order_id)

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
            from v2.clob_client import normalize_order_record

            client = self._get_client()
            return normalize_order_record(client.get_order(order_id))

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
            from v2.clob_client import get_open_orders

            client = self._get_client()
            return get_open_orders(client)

        try:
            return await asyncio.to_thread(_get_open)
        except Exception:
            log.exception("Failed to get open orders from CLOB")
            return None

    async def get_collateral_balance_usdc(self) -> float | None:
        """Fetch pUSD collateral balance from the CLOB V2 client."""

        def _get_balance():
            from v2.clob_client import get_collateral_balance_usdc

            return get_collateral_balance_usdc(self._get_client())

        try:
            return await asyncio.to_thread(_get_balance)
        except Exception:
            log.exception("Failed to fetch pUSD collateral balance")
            return None
