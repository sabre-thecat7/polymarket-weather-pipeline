from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

LOTTO_PRICE_CEILING = 0.10
LOTTO_PRICE_FLOOR = 0.08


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
    if not isfinite(float(model_prob)):
        return None
    best_price = None
    min_cent = int(round(LOTTO_PRICE_FLOOR * 100))
    max_cent = int(round((LOTTO_PRICE_CEILING - tick) * 100))
    for cent in range(min_cent, max_cent + 1):
        candidate = round(cent / 100.0, 2)
        if all_in_edge(model_prob=model_prob, price=candidate) >= float(min_edge):
            best_price = candidate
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
    if ask <= 0:
        return D1YesLottoDecision("cancel", None, "cancel_price_not_lotto", None)
    if ask >= LOTTO_PRICE_CEILING:
        return D1YesLottoDecision("cancel", None, "cancel_price_not_lotto", None)
    if all_in_edge(model_prob=float(model_prob), price=ask) < float(min_edge):
        return D1YesLottoDecision("cancel", None, "cancel_edge_gone", None)
    return D1YesLottoDecision("cross", round(ask, 2), None, "cross")
