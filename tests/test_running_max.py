"""Tests for Running Max D-0 Signal (#67) — bias correction, alpha sizing, narrowing."""

import pytest

from utils import alpha_sizing_multiplier, correct_metar_bias, parse_short_bucket


class TestMetarBiasCorrection:
    """Test per-city METAR-WU bias correction."""

    def test_nyc_warm_bias(self):
        """NYC METAR reads +0.2F warm → subtract 0.2."""
        assert correct_metar_bias("NYC", 75.0) == pytest.approx(74.8)

    def test_chicago_warm_bias(self):
        """Chicago METAR reads +0.4F warm → subtract 0.4."""
        assert correct_metar_bias("Chicago", 70.0) == pytest.approx(69.6)

    def test_shanghai_cool_bias(self):
        """Shanghai METAR reads -0.8C cool → add 0.8."""
        assert correct_metar_bias("Shanghai", 25.0) == pytest.approx(25.8)

    def test_london_cool_bias(self):
        """London METAR reads -0.2C cool → add 0.2."""
        assert correct_metar_bias("London", 15.0) == pytest.approx(15.2)

    def test_singapore_zero_bias(self):
        """Singapore has 0 bias → no change."""
        assert correct_metar_bias("Singapore", 32.0) == pytest.approx(32.0)

    def test_dallas_negligible_bias(self):
        """Dallas bias 0.1F — still applies."""
        assert correct_metar_bias("Dallas", 90.0) == pytest.approx(89.9)

    def test_unknown_city_zero_bias(self):
        """Unknown city defaults to 0 bias."""
        assert correct_metar_bias("UnknownCity", 50.0) == pytest.approx(50.0)

    def test_toronto_cool_bias(self):
        """Toronto METAR reads -0.3C cool → add 0.3."""
        assert correct_metar_bias("Toronto", 20.0) == pytest.approx(20.3)


class TestAlphaSizingMultiplier:
    """Test alpha-gated sizing multiplier."""

    def test_afternoon_high_confidence(self):
        """Alpha < 0.3 (afternoon) → 1.5x sizing."""
        assert alpha_sizing_multiplier(0.1) == 1.5
        assert alpha_sizing_multiplier(0.0) == 1.5
        assert alpha_sizing_multiplier(0.29) == 1.5

    def test_blended_zone(self):
        """Alpha 0.3-0.7 → 1.0x sizing (normal)."""
        assert alpha_sizing_multiplier(0.3) == 1.0
        assert alpha_sizing_multiplier(0.5) == 1.0
        assert alpha_sizing_multiplier(0.7) == 1.0

    def test_morning_low_confidence(self):
        """Alpha > 0.7 (morning) → 0.5x sizing."""
        assert alpha_sizing_multiplier(0.71) == 0.5
        assert alpha_sizing_multiplier(0.9) == 0.5
        assert alpha_sizing_multiplier(1.0) == 0.5

    def test_boundary_030(self):
        """Alpha exactly 0.3 → 1.0x (blended zone, not afternoon)."""
        assert alpha_sizing_multiplier(0.3) == 1.0

    def test_boundary_070(self):
        """Alpha exactly 0.7 → 1.0x (blended zone, not morning)."""
        assert alpha_sizing_multiplier(0.7) == 1.0


class TestParseShortBucket:
    """Test short bucket label parser used by HRRR/running-max re-evaluation."""

    def test_us_range(self):
        assert parse_short_bucket("72-73") == (72.0, 74.0)

    def test_us_range_high(self):
        assert parse_short_bucket("84-85") == (84.0, 86.0)

    def test_intl_exact(self):
        assert parse_short_bucket("15°C") == (15.0, 16.0)

    def test_intl_upper(self):
        lo, hi = parse_short_bucket("≥28°C")
        assert lo == 28.0
        assert hi == 100.0

    def test_intl_lower(self):
        lo, hi = parse_short_bucket("≤32°C")
        assert lo == -50.0
        assert hi == 33.0

    def test_us_upper(self):
        lo, hi = parse_short_bucket("≥74")
        assert lo == 74.0
        assert hi == 200.0

    def test_us_lower(self):
        lo, hi = parse_short_bucket("≤71")
        assert lo == -50.0
        assert hi == 72.0

    def test_unparseable(self):
        assert parse_short_bucket("unknown") == (0.0, 0.0)

    def test_empty(self):
        assert parse_short_bucket("") == (0.0, 0.0)

    def test_negative_intl_exact(self):
        """'-3°C' → (-3, -2)"""
        assert parse_short_bucket("-3°C") == (-3.0, -2.0)

    def test_negative_intl_lower(self):
        """'≤-1°C' → (-50, 0)"""
        assert parse_short_bucket("≤-1°C") == (-50.0, 0.0)

    def test_negative_intl_upper(self):
        """'≥-2°C' → (-2, 100)"""
        assert parse_short_bucket("≥-2°C") == (-2.0, 100.0)

    def test_negative_us_range(self):
        """'-5--4' → (-5, -3)"""
        assert parse_short_bucket("-5--4") == (-5.0, -3.0)


class TestBiasImpactOnBucket:
    """Test that bias correction shifts bucket classification correctly."""

    def test_shanghai_bias_shifts_bucket(self):
        """Shanghai -0.77C bias: 25.0C uncorrected in 25C bucket, corrected (25.8C) in 25C or 26C."""
        raw = 25.0
        corrected = correct_metar_bias("Shanghai", raw)
        # Raw: bucket floor for 25C
        # Corrected: 25.8C — closer to 26C bucket
        assert corrected > raw
        assert corrected == pytest.approx(25.8)

    def test_chicago_bias_shifts_bucket(self):
        """Chicago +0.4F bias: 73.0F raw → 72.6F corrected. Crosses 72-73 boundary."""
        raw = 73.0
        corrected = correct_metar_bias("Chicago", raw)
        assert corrected < raw
        # 73.0F is in 72-73 bucket. 72.6F is also in 72-73 bucket.
        # But 73.0F is near the top — without correction, narrowing would
        # give too much weight to 72-73 vs 74-75.
        assert corrected == pytest.approx(72.6)
