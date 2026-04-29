import inspect

from py_clob_client_v2.client import ClobClient
from py_clob_client_v2.clob_types import OrderArgs, OrderPayload

from v2 import clob_client


class FakeClobClient:
    init_args: tuple[str, dict] | None = None

    def __init__(self, host, **kwargs):
        self.host = host
        self.kwargs = kwargs
        self.derived = False
        self.creds = None
        FakeClobClient.init_args = (host, kwargs)

    def create_or_derive_api_key(self):
        self.derived = True
        return {"api_key": "derived"}

    def set_api_creds(self, creds):
        self.creds = creds


def test_v2_sdk_public_surface_smoke():
    assert hasattr(ClobClient, "create_or_derive_api_key")
    assert hasattr(ClobClient, "get_open_orders")
    assert hasattr(ClobClient, "cancel_order")
    assert hasattr(ClobClient, "get_clob_market_info")

    order_params = inspect.signature(OrderArgs).parameters
    assert "token_id" in order_params
    assert "fee_rate_bps" not in order_params
    assert "nonce" not in order_params
    assert list(inspect.signature(OrderPayload).parameters) == ["orderID"]


def test_create_clob_client_uses_v2_constructor_and_api_key():
    client = clob_client.create_clob_client(
        host="https://clob.polymarket.com",
        private_key="0x" + "1" * 64,
        funder="0x" + "2" * 40,
        client_cls=FakeClobClient,
    )

    assert FakeClobClient.init_args is not None
    host, kwargs = FakeClobClient.init_args
    assert host == "https://clob.polymarket.com"
    assert kwargs["chain_id"] == clob_client.POLYGON_CHAIN_ID
    assert kwargs["key"].startswith("0x1")
    assert kwargs["signature_type"] == clob_client.DEFAULT_SIGNATURE_TYPE
    assert kwargs["funder"].startswith("0x2")
    assert client.derived is True
    assert client.creds == {"api_key": "derived"}


def test_v2_contract_addresses_and_collateral_decimals():
    addresses = clob_client.get_contract_addresses()
    assert addresses["collateral"] == clob_client.PUSD_COLLATERAL_ADDRESS
    assert addresses["exchange_v2"] == clob_client.CTF_EXCHANGE_V2_ADDRESS
    assert addresses["neg_risk_exchange_v2"] == clob_client.NEG_RISK_CTF_EXCHANGE_V2_ADDRESS
    assert addresses["neg_risk_adapter"] == clob_client.NEG_RISK_ADAPTER_ADDRESS
    assert clob_client.PUSD_DECIMALS == 6


def test_market_info_normalizes_mts_with_weather_tick_fallback():
    normalized = clob_client.normalize_market_info(
        "0xcond",
        {"mts": "0.01", "nr": True, "fd": {"r": 0, "e": 2}, "t": [{"t": "token-a"}]},
    )
    assert normalized["condition_id"] == "0xcond"
    assert normalized["tick_size"] == 0.01
    assert normalized["neg_risk"] is True
    assert normalized["token_ids"] == ["token-a"]

    fallback = clob_client.normalize_market_info("0xcond", {"t": []})
    assert fallback["tick_size"] == clob_client.DEFAULT_WEATHER_TICK_SIZE


def test_compute_signed_v2_order_hash_smoke():
    from py_clob_client_v2.order_utils.model.order_data_v2 import SignedOrderV2
    from py_clob_client_v2.order_utils.model.side import Side
    from py_clob_client_v2.order_utils.model.signature_type_v2 import SignatureTypeV2

    order = SignedOrderV2(
        salt="123",
        maker="0x" + "1" * 40,
        signer="0x" + "1" * 40,
        tokenId="42",
        makerAmount="1000000",
        takerAmount="5000000",
        side=Side.BUY,
        signatureType=SignatureTypeV2.POLY_GNOSIS_SAFE,
        timestamp="1770000000000",
        metadata="0x" + "0" * 64,
        builder="0x" + "0" * 64,
        signature="0x" + "a" * 130,
    )

    order_hash = clob_client.compute_signed_order_hash(order)
    assert order_hash is not None
    assert order_hash.startswith("0x")
    assert len(order_hash) == 66
