import pytest

from wallet_analytics.patterns import (
    WalletPatternInput,
    bucket_shape,
    classify_wallet_pattern,
    edge_bucket,
    price_band,
    source_quality,
)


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
    assert bucket_shape("≤60") == "lower_tail_threshold"
    assert bucket_shape("30°C") == "exact_bucket"
    assert bucket_shape("60-61") == "range_bucket"


@pytest.mark.parametrize(
    ("source", "age", "expected"),
    [
        ("metar", 0, "fresh"),
        ("iem_asos", 45, "fresh"),
        ("wu_intraday", 46, "stale"),
        ("metar", None, "stale"),
        ("metar", -1, "stale"),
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
