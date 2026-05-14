from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

EDGE_EPSILON = 1e-12


@dataclass(frozen=True)
class D0XGBDecision:
    action: str
    price: float | None
    terminal_reason: str | None
    stage: str | None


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
