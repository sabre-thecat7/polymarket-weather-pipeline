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


@dataclass(frozen=True)
class CandidateScore:
    city: str
    market_date: str
    bucket: str
    side: str
    candidate_class: str
    strategy_variant: str
    replay_ts: str
    observed_running_max: float
    observed_max_source: str
    observed_max_age_min: float
    remaining_cross_prob: float
    entry_price: float
    market_yield: float
    price_band: str
    source_confidence: str
    wallet_participation: str
    tail_loss_flag: bool
    decision_label: str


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


def _source_confidence(source: str, age_min: float) -> str:
    normalized_source = source.strip().lower()
    source_aliases = {
        "iem": "iem_asos",
        "nws": "nws_latest",
    }
    normalized_source = source_aliases.get(normalized_source, normalized_source)
    weather_first_sources = {"wu_intraday", "metar", "iem_asos", "nws_latest"}
    if normalized_source == "open_meteo_proxy":
        return "downgraded"
    if normalized_source not in weather_first_sources:
        return "downgraded"
    if age_min > 75:
        return "downgraded"
    if age_min > 30:
        return "watch"
    return "ready"


def _decision_label(
    candidate_class: str,
    price_band: str,
    confidence: str,
    tail_loss_flag: bool,
) -> str:
    if candidate_class == "out_of_scope":
        return "skip"
    if confidence == "downgraded":
        return "skip"
    if tail_loss_flag:
        return "skip"
    if price_band in {"95-98c", "98-99c", "99c+"}:
        return "late/chase"
    return "pre-lock candidate"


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


def score_candidate(
    *,
    city: str,
    market_date: str,
    bucket: str,
    side: str,
    bounds: BucketBounds,
    observed_running_max: float,
    observed_max_source: str,
    observed_max_age_min: float,
    remaining_cross_prob: float,
    entry_price: float,
    replay_ts: str,
    wallet_participation: str = "absent",
) -> CandidateScore:
    side_upper = side.upper()
    candidate_class = classify_candidate(
        side_upper,
        bounds,
        observed_running_max=observed_running_max,
        remaining_cross_prob=remaining_cross_prob,
    )
    rounded_entry_price = round(entry_price, 4)
    price_band = d0_price_band(rounded_entry_price)
    source_confidence = _source_confidence(observed_max_source, observed_max_age_min)
    tail_loss_flag = candidate_class == "d0_nowcast_tail" and price_band in {
        "98-99c",
        "99c+",
    }
    decision_label = _decision_label(
        candidate_class,
        price_band,
        source_confidence,
        tail_loss_flag,
    )
    strategy_variant = (
        "running_max_only" if wallet_participation == "absent" else "wallet_plus_running_max"
    )

    return CandidateScore(
        city=city,
        market_date=market_date,
        bucket=bucket,
        side=side_upper,
        candidate_class=candidate_class,
        strategy_variant=strategy_variant,
        replay_ts=replay_ts,
        observed_running_max=observed_running_max,
        observed_max_source=observed_max_source,
        observed_max_age_min=observed_max_age_min,
        remaining_cross_prob=remaining_cross_prob,
        entry_price=rounded_entry_price,
        market_yield=round(1 - entry_price, 4),
        price_band=price_band,
        source_confidence=source_confidence,
        wallet_participation=wallet_participation,
        tail_loss_flag=tail_loss_flag,
        decision_label=decision_label,
    )


__all__ = [
    "BucketBounds",
    "CandidateScore",
    "SettlementResult",
    "_clean_bucket",
    "_decision_label",
    "_source_confidence",
    "bucket_hit",
    "classify_candidate",
    "contract_wins",
    "d0_price_band",
    "parse_bucket_bounds",
    "score_candidate",
    "settlement_result",
]
