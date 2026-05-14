import asyncio

from v2 import config as v2cfg
from v2.exchange import Exchange


class FakeOrderStruct:
    def hash_struct(self):
        return bytes.fromhex("ab" * 32)


class FakeSignedOrder:
    order = FakeOrderStruct()


class FakeV2Client:
    def __init__(self):
        self.order_args = None
        self.order_options = None
        self.posted_order = None
        self.cancel_payload = None
        self.open_orders = []

    def get_clob_market_info(self, condition_id):
        self.condition_id = condition_id
        return {"mts": "0.01", "nr": True, "t": [{"t": "token-no"}]}

    def get_tick_size(self, token_id):
        self.token_id = token_id
        return "0.01"

    def create_order(self, order_args, options=None):
        self.order_args = order_args
        self.order_options = options
        return FakeSignedOrder()

    def post_order(self, signed_order, order_type):
        self.posted_order = (signed_order, order_type)
        return {"id": "0xposted"}

    def cancel_order(self, payload):
        self.cancel_payload = payload
        return {"canceled": [payload.orderID]}

    def get_order(self, order_id):
        return {"id": order_id, "sizeMatched": "1.5", "originalSize": "5", "price": "0.6"}

    def get_open_orders(self):
        return self.open_orders

    def get_balance_allowance(self, params):
        return {"balance": "12345000"}


class FakePostErrorClient(FakeV2Client):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def post_order(self, signed_order, order_type):
        raise self.exc


class FakePostBodyRejectClient(FakeV2Client):
    def post_order(self, signed_order, order_type):
        self.posted_order = (signed_order, order_type)
        return {
            "success": False,
            "orderID": "",
            "errorMsg": "not enough balance / allowance",
        }


class FakeApiError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def test_exchange_v2_create_post_cancel_flow(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakeV2Client()
    exchange = Exchange(client_factory=lambda: fake)

    created = exchange.create_signed_order(
        "token-no",
        "NO",
        0.604,
        30.0,
        condition_id="0xcondition",
    )

    assert fake.condition_id == "0xcondition"
    assert fake.order_args.token_id == "token-no"
    assert fake.order_args.price == 0.6
    assert fake.order_args.size == 50.0
    assert fake.order_options.tick_size == "0.01"
    assert created["order_hash"] == "0x" + "ab" * 32
    assert created["rounded_price"] == 0.6

    posted = asyncio.run(exchange.post_signed_order(created["signed_order"]))
    assert posted["orderID"] == "0xposted"
    assert fake.posted_order[1] == "GTC"

    assert asyncio.run(exchange.cancel_order("0xposted")) is True
    assert fake.cancel_payload.orderID == "0xposted"


def test_exchange_v2_read_normalization_and_balance(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakeV2Client()
    fake.open_orders = [{"id": "0xopen", "sizeMatched": "0.25", "originalSize": "7"}]
    exchange = Exchange(client_factory=lambda: fake)

    status = asyncio.run(exchange.get_order("0xposted"))
    assert status["orderID"] == "0xposted"
    assert status["size_matched"] == "1.5"
    assert status["original_size"] == "5"

    open_orders = asyncio.run(exchange.get_open_orders())
    assert open_orders == [
        {
            "id": "0xopen",
            "sizeMatched": "0.25",
            "originalSize": "7",
            "orderID": "0xopen",
            "size_matched": "0.25",
            "original_size": "7",
        }
    ]

    assert asyncio.run(exchange.get_collateral_balance_usdc()) == 12.345


def test_post_signed_order_returns_terminal_reject_for_region_restriction(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostErrorClient(FakeApiError("Trading restricted in your region", 403))
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(
            FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10
        )
    )

    assert result == {
        "rejected": True,
        "reject_reason": "clob_region_restricted",
        "status_code": 403,
    }


def test_post_signed_order_returns_terminal_reject_for_local_auth_failure(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostErrorClient(FakeApiError("Could not create api key"))
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(
            FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10
        )
    )

    assert result == {
        "rejected": True,
        "reject_reason": "clob_auth_rejected",
        "status_code": None,
    }


def test_post_signed_order_returns_terminal_reject_for_response_body(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostBodyRejectClient()
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(
            FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10
        )
    )

    assert result == {
        "rejected": True,
        "reject_reason": "clob_deterministic_reject",
        "status_code": None,
    }
    assert fake.posted_order[1] == "GTC"


def test_place_order_returns_none_for_terminal_rejected_post_response(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostBodyRejectClient()
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(exchange.place_order("token-no", "NO", 0.5, 10.0))

    assert result is None
    assert fake.posted_order[1] == "GTC"


def test_post_signed_order_returns_terminal_reject_for_deterministic_400(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostErrorClient(FakeApiError("insufficient balance", 400))
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(
            FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10
        )
    )

    assert result == {
        "rejected": True,
        "reject_reason": "clob_deterministic_reject",
        "status_code": 400,
    }


def test_post_signed_order_keeps_network_timeout_ambiguous(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostErrorClient(TimeoutError("socket timed out"))
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(
            FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10
        )
    )

    assert result is None
