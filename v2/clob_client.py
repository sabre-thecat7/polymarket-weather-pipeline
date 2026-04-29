"""Polymarket CLOB V2 SDK boundary."""

from __future__ import annotations

import logging
import os
from dataclasses import asdict, is_dataclass
from importlib import metadata
from typing import Any, Callable

from v2 import config as v2cfg

log = logging.getLogger(__name__)

CLOB_V2_SDK_PACKAGE = "py-clob-client-v2"
CLOB_V2_SDK_MODULE = "py_clob_client_v2"
POLYGON_CHAIN_ID = 137
DEFAULT_SIGNATURE_TYPE = 2
DEFAULT_WEATHER_TICK_SIZE = 0.01
PUSD_COLLATERAL_ADDRESS = "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB"
PUSD_DECIMALS = 6
CTF_EXCHANGE_V2_ADDRESS = "0xE111180000d2663C0091e4f400237545B87B996B"
NEG_RISK_CTF_EXCHANGE_V2_ADDRESS = "0xe2222d279d744050d28e00520010520000310F59"
NEG_RISK_ADAPTER_ADDRESS = "0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296"


def get_sdk_version() -> str:
    """Return the installed V2 SDK distribution version."""
    return metadata.version(CLOB_V2_SDK_PACKAGE)


def _resolve_private_key() -> str:
    from trading.executor import _get_private_key

    return _get_private_key()


def _resolve_funder() -> str:
    from trading.executor import _get_keychain_secret, _load_env

    dotenv = _load_env()
    funder = os.environ.get("POLY_FUNDER") or dotenv.get("POLY_FUNDER")
    if not funder:
        funder = _get_keychain_secret("polymarket", "funder")
    if not funder:
        raise RuntimeError(
            "POLY_FUNDER not found. Set proxy wallet address via env, .env, or Keychain.\n"
            "  security add-generic-password -s polymarket -a funder -w 0x..."
        )
    return funder


def _resolve_signature_type() -> int:
    raw = os.environ.get("POLY_SIGNATURE_TYPE") or os.environ.get("V2_CLOB_SIGNATURE_TYPE")
    if raw in (None, ""):
        return DEFAULT_SIGNATURE_TYPE
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Invalid POLY_SIGNATURE_TYPE/V2_CLOB_SIGNATURE_TYPE: {raw!r}") from exc


def create_clob_client(
    *,
    host: str | None = None,
    private_key: str | None = None,
    funder: str | None = None,
    api_creds: Any | None = None,
    set_api_creds: bool = True,
    client_cls: Callable[..., Any] | None = None,
) -> Any:
    """Create an authenticated Polymarket CLOB V2 client."""
    if client_cls is None:
        try:
            from py_clob_client_v2.client import ClobClient
        except ImportError as exc:
            raise RuntimeError(
                "py-clob-client-v2 is required for CLOB V2. Install py-clob-client-v2."
            ) from exc
        client_cls = ClobClient

    private_key = private_key or _resolve_private_key()
    funder = funder or _resolve_funder()
    client = client_cls(
        host or v2cfg.CLOB_REST_URL,
        chain_id=POLYGON_CHAIN_ID,
        key=private_key,
        signature_type=_resolve_signature_type(),
        funder=funder,
    )

    if set_api_creds:
        creds = api_creds or client.create_or_derive_api_key()
        client.set_api_creds(creds)

    return client


def get_contract_addresses() -> dict[str, str]:
    """Return V2 contract addresses from the installed SDK, with pinned fallbacks."""
    try:
        from py_clob_client_v2.config import get_contract_config

        sdk_config = get_contract_config(POLYGON_CHAIN_ID)
        return {
            "collateral": sdk_config.collateral,
            "exchange_v2": sdk_config.exchange_v2,
            "neg_risk_exchange_v2": sdk_config.neg_risk_exchange_v2,
            "neg_risk_adapter": sdk_config.neg_risk_adapter,
        }
    except Exception:
        log.warning("Failed to read V2 contract config from SDK", exc_info=True)
        return {
            "collateral": PUSD_COLLATERAL_ADDRESS,
            "exchange_v2": CTF_EXCHANGE_V2_ADDRESS,
            "neg_risk_exchange_v2": NEG_RISK_CTF_EXCHANGE_V2_ADDRESS,
            "neg_risk_adapter": NEG_RISK_ADAPTER_ADDRESS,
        }


def _plain_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    data = {}
    for attr in ("id", "orderID", "orderId", "order_id", "hash", "status"):
        if hasattr(value, attr):
            data[attr] = getattr(value, attr)
    return data


def _first_present(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return value
    return None


def normalize_post_order_response(response: Any) -> dict[str, Any]:
    """Normalize SDK post responses to the OMS-compatible orderID shape."""
    data = _plain_mapping(response)
    order_id = _first_present(data, ("orderID", "orderId", "order_id", "id", "hash"))
    if order_id is not None:
        data["orderID"] = str(order_id)
    return data


def normalize_order_record(order: Any) -> dict[str, Any]:
    """Normalize CLOB order records across SDK/API casing variants."""
    data = _plain_mapping(order)
    order_id = _first_present(data, ("orderID", "orderId", "order_id", "id", "hash"))
    if order_id is not None:
        data["orderID"] = str(order_id)
        data.setdefault("id", str(order_id))

    matched = _first_present(data, ("size_matched", "sizeMatched", "matched_size", "matchedSize"))
    if matched is not None:
        data["size_matched"] = matched

    original_size = _first_present(
        data,
        ("original_size", "originalSize", "size", "quantity", "originalQuantity"),
    )
    if original_size is not None:
        data["original_size"] = original_size

    price = _first_present(data, ("price", "limit_price", "limitPrice"))
    if price is not None:
        data["price"] = price

    return data


def normalize_open_orders_response(response: Any) -> list[dict[str, Any]]:
    """Return a normalized open-order list from V1/V2 SDK response shapes."""
    if isinstance(response, list):
        orders = response
    else:
        data = _plain_mapping(response)
        orders = data.get("orders", data.get("data", []))
    return [normalize_order_record(order) for order in orders or []]


def get_open_orders(client: Any) -> list[dict[str, Any]]:
    """Fetch open orders using the V2 SDK method name, with a legacy fallback."""
    if hasattr(client, "get_open_orders"):
        return normalize_open_orders_response(client.get_open_orders())
    return normalize_open_orders_response(client.get_orders())


def cancel_order_by_id(client: Any, order_id: str) -> Any:
    """Cancel an order using the V2 payload API, with a legacy fallback."""
    if hasattr(client, "cancel_order"):
        from py_clob_client_v2.clob_types import OrderPayload

        return client.cancel_order(OrderPayload(orderID=order_id))
    return client.cancel(order_id)


def compute_signed_order_hash(
    signed_order: Any,
    *,
    client: Any | None = None,
    neg_risk: bool = True,
) -> str | None:
    """Compute a signed order hash for V2 SDK orders, with a legacy fallback."""
    nested_order = getattr(signed_order, "order", None)
    if nested_order is not None and hasattr(nested_order, "hash_struct"):
        raw_hash = nested_order.hash_struct()
        return "0x" + raw_hash.hex() if hasattr(raw_hash, "hex") else str(raw_hash)

    required_attrs = ("salt", "maker", "signer", "tokenId", "makerAmount", "takerAmount")
    if not all(hasattr(signed_order, attr) for attr in required_attrs):
        return None

    from py_clob_client_v2.config import get_contract_config
    from py_clob_client_v2.order_utils.exchange_order_builder_v2 import ExchangeOrderBuilderV2

    contract_config = get_contract_config(POLYGON_CHAIN_ID)
    exchange_address = (
        contract_config.neg_risk_exchange_v2 if neg_risk else contract_config.exchange_v2
    )
    signer = getattr(getattr(client, "builder", None), "signer", None)
    builder = ExchangeOrderBuilderV2(exchange_address, POLYGON_CHAIN_ID, signer)
    typed_data = builder.build_order_typed_data(signed_order)
    return builder.build_order_hash(typed_data)


def normalize_market_info(condition_id: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize V2 compact market metadata returned by get_clob_market_info."""
    data = dict(payload or {})
    raw_tokens = data.get("t") or data.get("tokens") or []
    token_ids: list[str] = []
    for token in raw_tokens:
        if not token:
            continue
        if isinstance(token, dict):
            token_id = (
                token.get("t") or token.get("token_id") or token.get("tokenId") or token.get("id")
            )
        else:
            token_id = str(token)
        if token_id:
            token_ids.append(str(token_id))

    fee_data = data.get("fd") or data.get("fee_data") or {}
    tick_size = parse_tick_size(data, fallback=DEFAULT_WEATHER_TICK_SIZE)
    return {
        "condition_id": condition_id,
        "tick_size": tick_size,
        "tick_size_raw": data.get("mts") or data.get("minimum_tick_size") or data.get("tick_size"),
        "neg_risk": bool(data.get("nr", data.get("neg_risk", False))),
        "fee_rate": fee_data.get("r", data.get("fee_rate")),
        "fee_exponent": fee_data.get("e", data.get("fee_exponent")),
        "token_ids": token_ids,
        "raw": data,
    }


def parse_tick_size(
    payload: dict[str, Any] | None, fallback: float = DEFAULT_WEATHER_TICK_SIZE
) -> float:
    """Extract a numeric tick size from CLOB market/token metadata."""
    data = payload or {}
    raw = data.get("mts") or data.get("minimum_tick_size") or data.get("tick_size")
    if raw in (None, ""):
        return fallback
    try:
        tick_size = float(raw)
    except (TypeError, ValueError):
        return fallback
    return tick_size if tick_size > 0 else fallback


def format_tick_size(tick_size: float) -> str:
    """Format tick sizes the way the SDK expects in PartialCreateOrderOptions."""
    return f"{tick_size:.6f}".rstrip("0").rstrip(".")


def get_collateral_balance_usdc(client: Any) -> float:
    """Return pUSD collateral balance in whole-dollar units."""
    from py_clob_client_v2.clob_types import AssetType, BalanceAllowanceParams

    response = client.get_balance_allowance(BalanceAllowanceParams(asset_type=AssetType.COLLATERAL))
    balance = float(_plain_mapping(response).get("balance", 0))
    return balance / (10**PUSD_DECIMALS)
