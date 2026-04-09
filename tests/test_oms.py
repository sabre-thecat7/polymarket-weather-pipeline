"""OMS unit tests — state machine transitions + dry mode safety.

Two things worth testing:
1. State machine: wrong transitions are silent bugs (discovered hours later)
2. Dry mode: wrong mode = real money placed (most expensive failure possible)
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.oms import OrderState, transition

# ── State Machine Transitions ────────────────────────────────


class TestStateTransitions:
    """Valid transitions pass, invalid transitions raise."""

    def test_new_to_sent(self):
        assert transition(OrderState.NEW, OrderState.SENT) == OrderState.SENT

    def test_new_to_rejected(self):
        assert transition(OrderState.NEW, OrderState.REJECTED) == OrderState.REJECTED

    def test_sent_to_acked(self):
        assert transition(OrderState.SENT, OrderState.ACKED) == OrderState.ACKED

    def test_sent_to_cancelled(self):
        assert transition(OrderState.SENT, OrderState.CANCELLED) == OrderState.CANCELLED

    def test_acked_to_partial(self):
        assert transition(OrderState.ACKED, OrderState.PARTIAL) == OrderState.PARTIAL

    def test_acked_to_filled(self):
        assert transition(OrderState.ACKED, OrderState.FILLED) == OrderState.FILLED

    def test_partial_to_filled(self):
        assert transition(OrderState.PARTIAL, OrderState.FILLED) == OrderState.FILLED

    def test_filled_to_resolved(self):
        assert transition(OrderState.FILLED, OrderState.RESOLVED) == OrderState.RESOLVED

    # Invalid transitions — these MUST raise
    def test_filled_to_new_raises(self):
        with pytest.raises(ValueError, match="Invalid transition"):
            transition(OrderState.FILLED, OrderState.NEW)

    def test_resolved_is_terminal(self):
        with pytest.raises(ValueError):
            transition(OrderState.RESOLVED, OrderState.NEW)

    def test_rejected_is_terminal(self):
        with pytest.raises(ValueError):
            transition(OrderState.REJECTED, OrderState.SENT)

    def test_cancelled_is_terminal(self):
        with pytest.raises(ValueError):
            transition(OrderState.CANCELLED, OrderState.ACKED)

    def test_new_to_filled_skips_steps(self):
        """Can't jump from NEW directly to FILLED — must go through SENT/ACKED."""
        with pytest.raises(ValueError):
            transition(OrderState.NEW, OrderState.FILLED)

    def test_acked_to_resolved_skips_filled(self):
        """Can't jump from ACKED to RESOLVED — must go through FILLED."""
        with pytest.raises(ValueError):
            transition(OrderState.ACKED, OrderState.RESOLVED)


# ── Dry Mode Safety ──────────────────────────────────────────


class TestDryModeSafety:
    """Verify dry mode NEVER calls post_order."""

    def test_dry_mode_does_not_call_exchange(self):
        """OMS in dry mode must not call exchange.place_order()."""
        from unittest.mock import AsyncMock, MagicMock, patch

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock()

        from v2.oms import OMS

        oms = OMS(exchange=mock_exchange, mode="dry")

        import asyncio
        import uuid

        signal = {
            "signal_id": 1,
            "city": "Tokyo",
            "market_date": "2099-01-01",
            "bucket": f"test_dry_{uuid.uuid4().hex[:6]}",
            "side": "YES",
            "price": 0.25,
            "size_usd": 50.0,
            "edge": 0.08,
            "signal_source": "xgb",
            "lead_hours": 0,
            "local_hour": 10,
            "hours_to_peak": 5.0,
        }

        # Mock DB operations to avoid production DB lock
        with (
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_insert_order", return_value=999),
            patch.object(oms, "_update_order_status"),
            patch.object(oms, "_insert_fill"),
        ):
            result = asyncio.run(oms.on_signal(signal))

        mock_exchange.place_order.assert_not_called()
        assert result is not None
        assert result["status"] == "filled"
        assert result["mode"] == "dry"

    def test_live_mode_calls_exchange(self):
        """OMS in live mode MUST call exchange.place_order()."""
        from unittest.mock import AsyncMock, MagicMock, patch

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock(return_value={"orderID": "test-order-123"})
        # LimitWithEscalation awaits get_order/cancel_order after placing
        mock_exchange.get_order = AsyncMock(return_value={"size_matched": "30"})
        mock_exchange.cancel_order = AsyncMock()

        from v2.oms import OMS

        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 2,
            "city": "NYC",
            "market_date": "2099-01-02",
            "bucket": f"test_live_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 30.0,
            "edge": 0.09,
            "signal_source": "ols",
            "lead_hours": 0,
            "local_hour": 14,
            "hours_to_peak": 1.0,
            "clob_token_id": "token_abc",
        }

        async def _run():
            with (
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=999),
                patch.object(oms, "_update_order_status"),
                patch.object(oms, "_update_order_acked"),
            ):
                result = await oms.on_signal(signal)
            # C2: live orders are fire-and-forget — give event loop time to run
            await asyncio.sleep(0.1)
            return result

        result = asyncio.run(_run())

        mock_exchange.place_order.assert_called_once()
        assert result is not None
        # C2: status is 'new' immediately (fire-and-forget hasn't completed yet)
        assert result["mode"] == "live"
