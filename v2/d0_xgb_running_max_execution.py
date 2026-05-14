from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from math import isfinite

EDGE_EPSILON = 1e-12


@dataclass(frozen=True)
class D0XGBDecision:
    action: str
    price: float | None
    terminal_reason: str | None
    stage: str | None


def _ceil_to_tick(price: float, tick: float = 0.01) -> float:
    quantized = (Decimal(str(price)) / Decimal(str(tick))).to_integral_value(rounding=ROUND_CEILING)
    return float(quantized * Decimal(str(tick)))


def taker_fee(price: float) -> float:
    price = float(price)
    return 0.05 * price * (1.0 - price)


def side_model_prob(*, side: str, bucket_yes_prob: float) -> float | None:
    try:
        p_yes = float(bucket_yes_prob)
    except (TypeError, ValueError):
        return None
    if not isfinite(p_yes) or p_yes < 0.0 or p_yes > 1.0:
        return None
    normalized_side = str(side or "").upper()
    if normalized_side == "YES":
        return p_yes
    if normalized_side == "NO":
        return 1.0 - p_yes
    return None


def retained_edge(*, side: str, bucket_yes_prob: float, price: float) -> float | None:
    side_prob = side_model_prob(side=side, bucket_yes_prob=bucket_yes_prob)
    if side_prob is None:
        return None
    try:
        px = float(price)
    except (TypeError, ValueError):
        return None
    if not isfinite(px) or px <= 0.0 or px >= 1.0:
        return None
    return side_prob - px - taker_fee(px)


def max_executable_price(
    *,
    side: str,
    bucket_yes_prob: float,
    min_edge: float,
    tick: float = 0.01,
) -> float | None:
    try:
        edge_floor = float(min_edge)
        tick = float(tick)
    except (TypeError, ValueError):
        return None
    if not isfinite(edge_floor) or not isfinite(tick) or tick <= 0.0:
        return None

    best_price = None
    multiple = 1
    while True:
        candidate = round(multiple * tick, 10)
        if candidate >= 1.0:
            break
        edge = retained_edge(side=side, bucket_yes_prob=bucket_yes_prob, price=candidate)
        if edge is not None and edge > edge_floor + EDGE_EPSILON:
            best_price = candidate
        multiple += 1
    return best_price


def next_passive_price(
    *,
    side: str,
    bucket_yes_prob: float,
    current_price: float,
    bid: float,
    ask: float,
    min_edge: float,
    tick: float = 0.01,
    repost_count: int = 0,
) -> D0XGBDecision:
    max_price = max_executable_price(
        side=side,
        bucket_yes_prob=bucket_yes_prob,
        min_edge=min_edge,
        tick=tick,
    )
    if max_price is None:
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)

    try:
        current = float(current_price or 0.0)
        bid_px = float(bid or 0.0)
        ask_px = float(ask or 0.0)
        tick_px = float(tick)
    except (TypeError, ValueError):
        return D0XGBDecision("hold", None, None, None)

    if (
        not isfinite(current)
        or not isfinite(bid_px)
        or not isfinite(ask_px)
        or not isfinite(tick_px)
        or tick_px <= 0.0
        or current <= 0.0
        or current >= 1.0
        or bid_px < 0.0
        or bid_px >= 1.0
        or ask_px < 0.0
        or ask_px >= 1.0
        or (ask_px > 0.0 and bid_px >= ask_px)
    ):
        return D0XGBDecision("hold", None, None, None)

    passive_ceiling = max_price
    if ask_px > 0.0:
        passive_ceiling = min(passive_ceiling, round(ask_px - tick_px, 10))
    if passive_ceiling <= 0.0:
        return D0XGBDecision("hold", None, None, None)

    next_price = round(min(passive_ceiling, max(current, bid_px) + tick_px), 10)
    if next_price <= current:
        return D0XGBDecision("hold", None, None, None)
    return D0XGBDecision("repost", next_price, None, f"improve_{int(repost_count) + 1}")


def final_cross_decision(
    *,
    side: str,
    bucket_yes_prob: float,
    ask: float,
    min_edge: float,
) -> D0XGBDecision:
    try:
        raw_ask = float(ask)
    except (TypeError, ValueError):
        return D0XGBDecision("cancel", None, "cancel_price_invalid", None)

    if not isfinite(raw_ask) or raw_ask <= 0.0 or raw_ask >= 1.0:
        return D0XGBDecision("cancel", None, "cancel_price_invalid", None)
    ask_px = _ceil_to_tick(raw_ask)
    if ask_px >= 1.0:
        return D0XGBDecision("cancel", None, "cancel_price_invalid", None)

    try:
        edge_floor = float(min_edge)
    except (TypeError, ValueError):
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)
    if not isfinite(edge_floor):
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)

    edge = retained_edge(side=side, bucket_yes_prob=bucket_yes_prob, price=ask_px)
    if edge is None or edge <= edge_floor + EDGE_EPSILON:
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)
    return D0XGBDecision("cross", ask_px, None, "cross")
