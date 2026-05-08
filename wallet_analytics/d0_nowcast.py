from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class BucketBounds:
    raw: str
    city: str
    shape: str
    lo: float
    hi: float


@dataclass(frozen=True)
class SettlementResult:
    win: bool
    gross_profit: float
    gross_loss: float
    net_pnl: float


def _clean_bucket(raw: str) -> str:
    bucket = unicodedata.normalize("NFKC", raw).strip().upper()
    bucket = bucket.replace("\u2265", ">=").replace("\u2264", "<=")
    bucket = bucket.replace("\u2013", "-").replace("\u2014", "-")
    bucket = bucket.replace("\u2212", "-").replace("\u00b0", "")
    bucket = re.sub(r"\s+", "", bucket)
    bucket = re.sub(r"(?<=\d)[CF](?=$|-)", "", bucket)
    return bucket


def parse_bucket_bounds(raw: str, city: str) -> BucketBounds:
    bucket = _clean_bucket(raw)

    upper_match = re.fullmatch(r">=(-?\d+(?:\.\d+)?)", bucket)
    if upper_match:
        return BucketBounds(
            raw=raw,
            city=city,
            shape="upper_tail_threshold",
            lo=float(upper_match.group(1)),
            hi=math.inf,
        )

    lower_match = re.fullmatch(r"<=(-?\d+(?:\.\d+)?)", bucket)
    if lower_match:
        return BucketBounds(
            raw=raw,
            city=city,
            shape="lower_tail_threshold",
            lo=-math.inf,
            hi=float(lower_match.group(1)),
        )

    range_match = re.fullmatch(r"(-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)", bucket)
    if range_match:
        lo = float(range_match.group(1))
        hi = float(range_match.group(2))
        if lo > hi:
            raise ValueError(f"Invalid bucket range: {raw}")
        return BucketBounds(raw=raw, city=city, shape="range_bucket", lo=lo, hi=hi)

    exact_match = re.fullmatch(r"-?\d+(?:\.\d+)?", bucket)
    if exact_match:
        value = float(exact_match.group(0))
        return BucketBounds(raw=raw, city=city, shape="exact_bucket", lo=value, hi=value)

    raise ValueError(f"Unsupported bucket: {raw}")


def bucket_hit(final_max: float, bounds: BucketBounds) -> bool:
    return bounds.lo <= final_max <= bounds.hi


def contract_wins(final_max: float, side: str, bounds: BucketBounds) -> bool:
    side_upper = side.upper()
    hit = bucket_hit(final_max, bounds)
    if side_upper == "YES":
        return hit
    if side_upper == "NO":
        return not hit
    raise ValueError(f"Unsupported side: {side}")


def settlement_result(
    *,
    entry_price: float,
    shares: float,
    side: str,
    bounds: BucketBounds,
    final_max: float,
) -> SettlementResult:
    win = contract_wins(final_max, side, bounds)
    cost = entry_price * shares
    gross_profit = (1.0 - entry_price) * shares if win else 0.0
    gross_loss = 0.0 if win else cost
    net_pnl = gross_profit - gross_loss

    return SettlementResult(
        win=win,
        gross_profit=round(gross_profit, 10),
        gross_loss=round(gross_loss, 10),
        net_pnl=round(net_pnl, 10),
    )


def d0_price_band(price: float) -> str:
    if price < 0.85:
        return "<85c"
    if price < 0.95:
        return "85-95c"
    if price < 0.98:
        return "95-98c"
    if price < 0.99:
        return "98-99c"
    return "99c+"


def classify_candidate(
    side: str,
    bounds: BucketBounds,
    *,
    observed_running_max: float,
    remaining_cross_prob: float,
) -> str:
    side_upper = side.upper()

    if (
        side_upper == "NO"
        and bounds.shape in {"exact_bucket", "range_bucket"}
        and observed_running_max > bounds.hi
    ):
        return "d0_dead_bucket_no"

    if (
        side_upper == "YES"
        and bounds.shape == "upper_tail_threshold"
        and observed_running_max >= bounds.lo
    ):
        return "d0_tail_threshold_lock"

    if (
        side_upper == "YES"
        and bounds.shape == "upper_tail_threshold"
        and remaining_cross_prob >= 0.65
    ):
        return "d0_nowcast_tail"

    if (
        side_upper == "NO"
        and bounds.shape == "lower_tail_threshold"
        and observed_running_max > bounds.hi
    ):
        return "d0_tail_threshold_lock"

    return "out_of_scope"


__all__ = [
    "BucketBounds",
    "SettlementResult",
    "_clean_bucket",
    "bucket_hit",
    "classify_candidate",
    "contract_wins",
    "d0_price_band",
    "parse_bucket_bounds",
    "settlement_result",
]
