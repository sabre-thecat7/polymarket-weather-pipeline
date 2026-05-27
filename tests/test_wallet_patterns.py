import math
from dataclasses import FrozenInstanceError, is_dataclass
from typing import get_args

import pytest

from wallet_analytics.patterns import (
    FULL_CONFIDENCE_SOURCES,
    WalletPatternDecision,
    WalletPatternInput,
    WalletPatternLabel,
    _safe_float,
    bucket_shape,
    classify_wallet_pattern,
    edge_bucket,
    price_band,
    source_quality,
)


def test_public_contract_constants_and_frozen_dataclasses():
    assert set(get_args(WalletPatternLabel)) == {
        "wallet_pattern_strong",
        "wallet_pattern_neutral",
        "wallet_pattern_avoid",
        "wallet_pattern_unknown",
    }
    assert FULL_CONFIDENCE_SOURCES == {"wu_intraday", "iem_asos", "metar"}
    assert is_dataclass(WalletPatternInput)
    assert is_dataclass(WalletPatternDecision)

    pattern = WalletPatternInput(
        side="NO",
        price=0.64,
        edge=-0.12,
        lead_hours=0,
        local_hour=13,
        hours_to_peak=2.0,
        observed_max_source="metar",
        observed_max_age_min=8.0,
        historical_count=12,
        historical_pf=1.1,
        historical_pnl=0.0,
    )
    with pytest.raises(FrozenInstanceError):
        pattern.historical_count = 20  # type: ignore[misc]

    decision = WalletPatternDecision(
        label="wallet_pattern_neutral",
        reasons=(),
        sample_count=12,
        historical_pf=1.1,
        historical_pnl=0.0,
    )
    with pytest.raises(FrozenInstanceError):
        decision.sample_count = 20  # type: ignore[misc]


@pytest.mark.parametrize("value", [None, "not-a-number", math.inf, -math.inf, math.nan])
def test_safe_float_returns_none_for_invalid_or_non_finite_values(value):
    assert _safe_float(value) is None


def test_price_band_labels_lotto_core_and_expensive():
    assert price_band(0.045) == "lotto"
    assert price_band(0.22) == "core"
    assert price_band(0.62) == "mid"
    assert price_band(0.78) == "expensive"
    assert price_band(0.91) == "very_expensive"


def test_edge_bucket_uses_absolute_edge():
    assert edge_bucket(0.031) == "0-5%"
    assert edge_bucket(-0.071) == "5-10%"
    assert edge_bucket(0.121) == "10-15%"
    assert edge_bucket(-0.22) == "15%+"


def test_bucket_shape_identifies_tail_thresholds():
    assert bucket_shape("≥33°C") == "upper_tail_threshold"
    assert bucket_shape(">=66") == "upper_tail_threshold"
    assert bucket_shape("≤60") == "lower_tail_threshold"
    assert bucket_shape("<=69") == "lower_tail_threshold"
    assert bucket_shape("30°C") == "exact_bucket"
    assert bucket_shape("60-61") == "range_bucket"
    assert bucket_shape("64°F - 65°F") == "range_bucket"


@pytest.mark.parametrize(
    ("source", "age", "expected"),
    [
        ("metar", 0, "fresh"),
        ("iem", 5, "fresh"),
        ("asos", 5, "fresh"),
        ("iem_asos", 45, "fresh"),
        ("wu_intraday", 46, "stale"),
        ("metar", None, "stale"),
        ("metar", -1, "stale"),
        ("nws", 5, "reduced"),
        ("nws_latest", 5, "reduced"),
        ("open_meteo", 5, "reduced"),
    ],
)
def test_source_quality_labels_fresh_stale_and_reduced(source, age, expected):
    assert source_quality(source, age) == expected


def test_strong_pattern_requires_sample_and_positive_pf():
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="NO",
            price=0.72,
            edge=-0.18,
            lead_hours=0,
            local_hour=14,
            hours_to_peak=1.5,
            observed_max_source="metar",
            observed_max_age_min=9.0,
            historical_count=22,
            historical_pf=1.8,
            historical_pnl=84.0,
            avoid_count=0,
        )
    )

    assert label.label == "wallet_pattern_strong"
    assert "historical_pf>=1.50" in label.reasons
    assert "source_quality=fresh" in label.reasons


def test_avoid_pattern_wins_over_strong_inputs():
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="YES",
            price=0.07,
            edge=0.18,
            lead_hours=0,
            local_hour=12,
            hours_to_peak=2.0,
            observed_max_source="iem_asos",
            observed_max_age_min=5.0,
            historical_count=30,
            historical_pf=2.1,
            historical_pnl=120.0,
            avoid_count=4,
        )
    )

    assert label.label == "wallet_pattern_avoid"
    assert "avoid_count>=3" in label.reasons


@pytest.mark.parametrize(
    ("count", "pf", "expected"),
    [
        (0, None, "wallet_pattern_unknown"),
        (5, 3.0, "wallet_pattern_unknown"),
        (12, 1.1, "wallet_pattern_neutral"),
    ],
)
def test_unknown_and_neutral_patterns(count, pf, expected):
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="NO",
            price=0.64,
            edge=-0.12,
            lead_hours=0,
            local_hour=13,
            hours_to_peak=2.0,
            observed_max_source="metar",
            observed_max_age_min=8.0,
            historical_count=count,
            historical_pf=pf,
            historical_pnl=0.0,
            avoid_count=0,
        )
    )

    assert label.label == expected


def test_strong_pattern_accepts_pf_boundary():
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="NO",
            price=0.64,
            edge=-0.12,
            lead_hours=0,
            local_hour=13,
            hours_to_peak=2.0,
            observed_max_source="metar",
            observed_max_age_min=8.0,
            historical_count=10,
            historical_pf=1.50,
            historical_pnl=1.0,
            avoid_count=0,
        )
    )

    assert label.label == "wallet_pattern_strong"


@pytest.mark.parametrize("pnl", [0.0, -1.0])
def test_positive_pf_without_positive_pnl_is_neutral(pnl):
    label = classify_wallet_pattern(
        WalletPatternInput(
            side="NO",
            price=0.64,
            edge=-0.12,
            lead_hours=0,
            local_hour=13,
            hours_to_peak=2.0,
            observed_max_source="metar",
            observed_max_age_min=8.0,
            historical_count=10,
            historical_pf=1.50,
            historical_pnl=pnl,
            avoid_count=0,
        )
    )

    assert label.label == "wallet_pattern_neutral"
