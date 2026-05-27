from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

WalletPatternLabel = Literal[
    "wallet_pattern_strong",
    "wallet_pattern_neutral",
    "wallet_pattern_avoid",
    "wallet_pattern_unknown",
]

FULL_CONFIDENCE_SOURCES = {"wu_intraday", "iem_asos", "metar"}
SOURCE_ALIASES = {
    "wu_intraday": "wu_intraday",
    "metar": "metar",
    "iem": "iem_asos",
    "asos": "iem_asos",
    "iem_asos": "iem_asos",
    "nws": "nws_latest",
    "nws_latest": "nws_latest",
    "current": "open_meteo_proxy",
    "open_meteo": "open_meteo_proxy",
    "open_meteo_proxy": "open_meteo_proxy",
}


@dataclass(frozen=True)
class WalletPatternInput:
    side: str
    price: float | None
    edge: float | None
    lead_hours: int | float | None
    local_hour: int | None
    hours_to_peak: float | None
    observed_max_source: str | None
    observed_max_age_min: float | None
    historical_count: int
    historical_pf: float | None
    historical_pnl: float
    avoid_count: int = 0


@dataclass(frozen=True)
class WalletPatternDecision:
    label: WalletPatternLabel
    reasons: tuple[str, ...]
    sample_count: int
    historical_pf: float | None
    historical_pnl: float


def format_pattern_reasons(reasons: object) -> str | None:
    """Return a SQLite-safe text representation of wallet-pattern reasons."""
    if reasons is None:
        return None
    if isinstance(reasons, str):
        return reasons
    if isinstance(reasons, (list, tuple, set)):
        return ";".join(str(reason) for reason in reasons)
    return str(reasons)


def _safe_float(value: object) -> float | None:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def price_band(price: float | None) -> str:
    value = _safe_float(price)
    if value is None:
        return "unknown"
    if value < 0.10:
        return "lotto"
    if value < 0.50:
        return "core"
    if value < 0.70:
        return "mid"
    if value < 0.85:
        return "expensive"
    return "very_expensive"


def edge_bucket(edge: float | None) -> str:
    value = _safe_float(edge)
    if value is None:
        return "unknown"
    value = abs(value)
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def bucket_shape(bucket: str | None) -> str:
    text = str(bucket or "").strip()
    if text.startswith(("≥", ">=")):
        return "upper_tail_threshold"
    if text.startswith(("≤", "<=")):
        return "lower_tail_threshold"
    normalized = (
        text.lower()
        .replace("°f", "")
        .replace("°c", "")
        .replace("°", "")
        .replace("ºf", "")
        .replace("ºc", "")
        .replace("º", "")
    )
    if re.search(r"-?\d+\s*-\s*-?\d+", normalized):
        return "range_bucket"
    if re.search(r"-?\d+", normalized):
        return "exact_bucket"
    return "unknown"


def source_quality(source: str | None, age: float | None) -> str:
    normalized_source = SOURCE_ALIASES.get(str(source or "").strip().lower())
    if normalized_source not in FULL_CONFIDENCE_SOURCES:
        return "reduced"

    observed_age = _safe_float(age)
    if observed_age is not None and 0 <= observed_age <= 45:
        return "fresh"
    return "stale"


def classify_wallet_pattern(pattern: WalletPatternInput) -> WalletPatternDecision:
    historical_pf = _safe_float(pattern.historical_pf)
    historical_pnl = _safe_float(pattern.historical_pnl) or 0.0
    context_reasons = (
        f"price_band={price_band(pattern.price)}",
        f"edge_bucket={edge_bucket(pattern.edge)}",
        f"source_quality={source_quality(pattern.observed_max_source, pattern.observed_max_age_min)}",
    )

    if pattern.avoid_count >= 3:
        return WalletPatternDecision(
            label="wallet_pattern_avoid",
            reasons=("avoid_count>=3", *context_reasons),
            sample_count=pattern.historical_count,
            historical_pf=historical_pf,
            historical_pnl=historical_pnl,
        )

    if pattern.historical_count < 10:
        return WalletPatternDecision(
            label="wallet_pattern_unknown",
            reasons=("historical_count<10", *context_reasons),
            sample_count=pattern.historical_count,
            historical_pf=historical_pf,
            historical_pnl=historical_pnl,
        )

    if historical_pf is not None and historical_pf >= 1.50 and historical_pnl > 0:
        return WalletPatternDecision(
            label="wallet_pattern_strong",
            reasons=("historical_pf>=1.50", "historical_pnl>0", *context_reasons),
            sample_count=pattern.historical_count,
            historical_pf=historical_pf,
            historical_pnl=historical_pnl,
        )

    return WalletPatternDecision(
        label="wallet_pattern_neutral",
        reasons=context_reasons,
        sample_count=pattern.historical_count,
        historical_pf=historical_pf,
        historical_pnl=historical_pnl,
    )
