"""Pure take-profit policy helpers for D0 XGB positions."""

from __future__ import annotations

import math
from typing import Any

from v2 import config as v2cfg

D0_XGB_YES_LOTTO_FIXED_TP = "d0_xgb_yes_lotto_fixed_tp"
D0_XGB_NO_FIXED_TP = "d0_xgb_no_fixed_tp"

TP_EXIT_STYLE_FIXED = "fixed_harvest"
TP_EXIT_STYLE_TRAILING = "trailing"
TP_EXIT_STYLE_HOLD = "hold"

_D0_XGB_NO_TP_SOURCES = {"iem_asos", "metar"}
_FIXED_TP_SEGMENTS = {D0_XGB_YES_LOTTO_FIXED_TP, D0_XGB_NO_FIXED_TP}
_HOLD_SEGMENTS = {"no_core", "no_mid", "no_expensive"}
TP_BLOCKED_MIN_SHARES = "blocked:min_shares"
TP_BLOCKED_MISSING_PRICE = "blocked:missing_price"
TP_BLOCKED_PRICE_ABOVE_MAX = "blocked:price_above_max"
TP_BLOCKED_D0_XGB_NO_FIXED_TP_LIVE_DISABLED = "blocked:d0_xgb_no_fixed_tp_live_disabled"
_YES_ACTIVATION_HARVEST_SEGMENTS = {"yes_lotto", "yes_lotto_tail", "yes_edge_5_plus"}
_ACTIVATION_HARVEST_SEGMENTS = _FIXED_TP_SEGMENTS | _YES_ACTIVATION_HARVEST_SEGMENTS
_TP_TICK = 0.01


def _float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_activation_harvest_segment(segment: str | None) -> bool:
    return segment in _ACTIVATION_HARVEST_SEGMENTS


def is_d0_xgb_no_fixed_tp_live_disabled(position_or_order: dict[str, Any]) -> bool:
    return (
        str(position_or_order.get("mode") or "").lower() == "live"
        and str(position_or_order.get("side") or "").upper() == "NO"
        and not v2cfg.V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED
    )


def compute_tp_exit_shares(
    position_shares: Any,
    take_pct: Any,
    min_order_shares: Any = 5.0,
) -> tuple[float | None, str | None]:
    shares = _float(position_shares)
    take = _float(take_pct)
    minimum = _float(min_order_shares)
    if (
        shares is None
        or take is None
        or minimum is None
        or shares <= 0
        or take <= 0
        or minimum <= 0
    ):
        return None, TP_BLOCKED_MIN_SHARES
    if shares < minimum:
        return None, TP_BLOCKED_MIN_SHARES

    desired = shares * take
    return min(shares, max(desired, minimum)), None


def maker_first_tp_price(
    entry_price: Any,
    tp_activation: Any,
    snapshot_price: Any = None,
) -> tuple[float | None, str | None]:
    entry = _float(entry_price)
    activation = _float(tp_activation)
    if entry is None or activation is None or entry <= 0 or activation <= 0:
        return None, TP_BLOCKED_MISSING_PRICE

    trigger = entry * activation
    if not math.isfinite(trigger) or trigger <= 0:
        return None, TP_BLOCKED_MISSING_PRICE

    live_bid = _float(snapshot_price)
    raw_price = max(trigger, _TP_TICK)
    if live_bid is not None and live_bid > 0:
        # Limit SELLs at or below the current bid can take liquidity. Post one
        # cent above the observed bid when the trigger is already through.
        raw_price = max(raw_price, live_bid + _TP_TICK)

    if raw_price > 0.99:
        return None, TP_BLOCKED_PRICE_ABOVE_MAX

    return round(math.floor((raw_price / _TP_TICK) + 0.5) * _TP_TICK, 10), None


def _is_d0_xgb_order(order: dict[str, Any]) -> bool:
    variant = order.get("variant") or order.get("model_variant") or "xgb_base"
    return (
        str(order.get("signal_source") or "").lower() == "xgb"
        and str(variant) == "xgb_base"
        and _int(order.get("lead_hours")) == 0
    )


def select_tp_segment_for_order(order: dict[str, Any]) -> str | None:
    """Return a fixed TP segment for clean D0 XGB orders, else None."""
    if not _is_d0_xgb_order(order):
        return None

    side = str(order.get("side") or "").upper()
    price = _float(order.get("price"))
    edge = _float(order.get("edge"))
    if price is None or edge is None:
        return None

    if side == "YES" and price < 0.10 and edge > 0:
        return D0_XGB_YES_LOTTO_FIXED_TP

    if side != "NO":
        return None

    source = v2cfg.normalize_observation_source(order.get("observed_max_source"))
    source_age = _float(order.get("observed_max_age_min"))
    if source not in _D0_XGB_NO_TP_SOURCES:
        return None
    if source_age is None or source_age < 0:
        return None
    if v2cfg.d0_xgb_source_quality(source, source_age) != "full":
        return None
    if price < 0.10:
        return None
    if edge > -0.10:
        return None
    if is_d0_xgb_no_fixed_tp_live_disabled(order):
        return None
    return D0_XGB_NO_FIXED_TP


def tp_exit_style_for_segment(segment: str | None) -> str:
    if segment in _FIXED_TP_SEGMENTS:
        return TP_EXIT_STYLE_FIXED
    if segment in _HOLD_SEGMENTS:
        return TP_EXIT_STYLE_HOLD
    return TP_EXIT_STYLE_TRAILING
