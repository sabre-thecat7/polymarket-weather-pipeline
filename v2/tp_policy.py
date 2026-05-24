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
    return D0_XGB_NO_FIXED_TP


def tp_exit_style_for_segment(segment: str | None) -> str:
    if segment in _FIXED_TP_SEGMENTS:
        return TP_EXIT_STYLE_FIXED
    if segment in _HOLD_SEGMENTS:
        return TP_EXIT_STYLE_HOLD
    return TP_EXIT_STYLE_TRAILING
