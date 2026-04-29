import asyncio
from unittest.mock import MagicMock


def test_exchange_place_order_blocked_by_live_placement_gate(monkeypatch):
    """The Exchange adapter is the final backstop for Apr 28 live-post freeze."""
    from v2 import config as v2cfg
    from v2.exchange import Exchange

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", False)
    exchange = Exchange()
    exchange._get_client = MagicMock(side_effect=AssertionError("client should not load"))

    response = asyncio.run(exchange.place_order("token", "BUY", 0.20, 20.0))

    assert response is None
    exchange._get_client.assert_not_called()


def test_exchange_post_signed_order_blocked_by_live_placement_gate(monkeypatch):
    """Direct post_signed_order calls are blocked before the SDK client loads."""
    from v2 import config as v2cfg
    from v2.exchange import Exchange

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", False)
    exchange = Exchange()
    exchange._get_client = MagicMock(side_effect=AssertionError("client should not load"))

    response = asyncio.run(
        exchange.post_signed_order(object(), side="SELL", token_id="token", price=0.50, size=10.0)
    )

    assert response is None
    exchange._get_client.assert_not_called()
