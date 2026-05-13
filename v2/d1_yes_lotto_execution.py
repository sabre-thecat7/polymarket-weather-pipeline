from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

LOTTO_PRICE_CEILING = 0.10
EDGE_EPSILON = 1e-12


@dataclass(frozen=True)
class D1YesLottoDecision:
    action: str
    price: float | None
    terminal_reason: str | None
    stage: str | None


def taker_fee(price: float) -> float:
    price = float(price)
    return 0.05 * price * (1.0 - price)


def all_in_edge(*, model_prob: float, price: float) -> float:
    return float(model_prob) - float(price) - taker_fee(float(price))


def max_executable_price(*, model_prob: float, min_edge: float, tick: float = 0.01) -> float | None:
    model_prob = float(model_prob)
    min_edge = float(min_edge)
    tick = float(tick)
    if not isfinite(model_prob) or not isfinite(min_edge) or not isfinite(tick) or tick <= 0:
        return None
    best_price = None
    multiple = 1
    while True:
        candidate = round(multiple * tick, 10)
        if candidate >= LOTTO_PRICE_CEILING:
            break
        if all_in_edge(model_prob=model_prob, price=candidate) > min_edge + EDGE_EPSILON:
            best_price = candidate
        multiple += 1
    return best_price


def next_passive_price(
    *,
    current_price: float,
    bid: float,
    ask: float,
    model_prob: float,
    min_edge: float,
    tick: float = 0.01,
    repost_count: int = 0,
) -> D1YesLottoDecision:
    max_price = max_executable_price(model_prob=model_prob, min_edge=min_edge, tick=tick)
    if max_price is None:
        return D1YesLottoDecision("cancel", None, "cancel_edge_gone", None)

    current_price = float(current_price or 0.0)
    bid = float(bid or 0.0)
    ask = float(ask or 0.0)
    if not isfinite(current_price) or not isfinite(bid) or not isfinite(ask):
        return D1YesLottoDecision("hold", None, None, None)

    passive_ceiling = max_price
    if ask > 0:
        passive_ceiling = min(passive_ceiling, round(ask - tick, 2))
    if passive_ceiling <= 0:
        return D1YesLottoDecision("hold", None, None, None)

    next_price = round(min(passive_ceiling, max(current_price, bid) + tick), 2)
    if next_price <= current_price:
        return D1YesLottoDecision("hold", None, None, None)

    stage = f"improve_{int(repost_count) + 1}"
    return D1YesLottoDecision("repost", next_price, None, stage)


def final_cross_decision(
    *,
    ask: float,
    model_prob: float,
    min_edge: float,
) -> D1YesLottoDecision:
    ask = float(ask or 0.0)
    model_prob = float(model_prob)
    min_edge = float(min_edge)
    if not isfinite(ask) or ask <= 0:
        return D1YesLottoDecision("cancel", None, "cancel_price_not_lotto", None)
    if not isfinite(model_prob) or not isfinite(min_edge):
        return D1YesLottoDecision("cancel", None, "cancel_edge_gone", None)
    ask = round(ask, 2)
    if ask >= LOTTO_PRICE_CEILING:
        return D1YesLottoDecision("cancel", None, "cancel_price_not_lotto", None)
    if all_in_edge(model_prob=model_prob, price=ask) <= min_edge + EDGE_EPSILON:
        return D1YesLottoDecision("cancel", None, "cancel_edge_gone", None)
    return D1YesLottoDecision("cross", ask, None, "cross")
