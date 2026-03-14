"""
Unit tests for signal generation logic: kelly_fraction, tier_cap,
parse_bucket_boundaries, _short_label.

All tests are self-contained — no production DB or network calls.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.signals import _short_label, kelly_fraction, parse_bucket_boundaries, tier_cap

# ------------------------------------------------------------------
# kelly_fraction
# ------------------------------------------------------------------


class TestKellyFraction:
    """Kelly criterion for binary bets."""

    def test_market_prob_zero_returns_zero(self):
        assert kelly_fraction(0.5, 0.0) == 0.0

    def test_market_prob_one_returns_zero(self):
        assert kelly_fraction(0.5, 1.0) == 0.0

    def test_our_prob_zero_returns_zero(self):
        assert kelly_fraction(0.0, 0.5) == 0.0

    def test_our_prob_one_returns_zero(self):
        assert kelly_fraction(1.0, 0.5) == 0.0

    def test_positive_edge(self):
        f = kelly_fraction(0.7, 0.5)
        assert f > 0, "Positive edge should produce positive kelly"

    def test_negative_edge(self):
        f = kelly_fraction(0.3, 0.5)
        assert f < 0, "Negative edge should produce negative kelly (bet NO)"

    def test_no_edge(self):
        f = kelly_fraction(0.5, 0.5)
        assert f == pytest.approx(0.0, abs=1e-9)

    def test_cap_positive(self):
        # Very high edge: our_prob near 1, market_prob low
        f = kelly_fraction(0.99, 0.05)
        assert f == pytest.approx(0.50), "Should cap at +0.50"

    def test_cap_negative(self):
        # Very negative edge: our_prob near 0, market_prob high
        f = kelly_fraction(0.01, 0.95)
        assert f == pytest.approx(-0.50), "Should cap at -0.50"

    def test_no_bet_uses_correct_denominator(self):
        # Regression: old code used |f_yes| = edge / (1-mkt) for NO sizing.
        # Correct NO Kelly = edge / mkt. These differ when mkt != 0.5.
        # mkt=0.90 (cheap NO at $0.10), our=0.80 → edge=0.10
        # WRONG: |f_yes| = 0.10/0.10 = 1.0 (capped 0.50) — 9x oversize
        # RIGHT: f_no   = 0.10/0.90 = 0.111
        f = kelly_fraction(0.80, 0.90)
        expected_f_no = (0.90 - 0.80) / 0.90  # 0.111
        assert f == pytest.approx(-expected_f_no, abs=1e-6)

    def test_no_bet_cheap_no_token(self):
        # mkt=0.05 (expensive NO at $0.95), our=0.02
        # f_no = (0.05 - 0.02) / 0.05 = 0.60 → capped at 0.50
        f = kelly_fraction(0.02, 0.05)
        assert f == pytest.approx(-0.50)

    @pytest.mark.parametrize(
        "our,mkt",
        [
            (0.1, 0.5),
            (0.9, 0.5),
            (0.5, 0.1),
            (0.5, 0.9),
            (0.01, 0.99),
            (0.99, 0.01),
            (0.3, 0.7),
            (0.7, 0.3),
        ],
    )
    def test_always_within_bounds(self, our, mkt):
        f = kelly_fraction(our, mkt)
        assert -0.50 <= f <= 0.50, f"kelly={f} out of [-0.50, 0.50]"


# ------------------------------------------------------------------
# tier_cap
# ------------------------------------------------------------------


class TestTierCap:
    """Tier-based position sizing caps."""

    BANKROLL = 100.0

    def test_lotto_cap(self):
        cap = tier_cap("YES", entry_cost=0.05, kelly_size=99.0, bankroll=self.BANKROLL)
        assert cap == pytest.approx(self.BANKROLL * 0.03)

    def test_core_cap(self):
        cap = tier_cap("YES", entry_cost=0.30, kelly_size=99.0, bankroll=self.BANKROLL)
        assert cap == pytest.approx(self.BANKROLL * 0.08)

    def test_expensive_cap(self):
        cap = tier_cap("NO", entry_cost=0.70, kelly_size=99.0, bankroll=self.BANKROLL)
        assert cap == pytest.approx(self.BANKROLL * 0.06)

    def test_boundary_010_is_core(self):
        cap = tier_cap("YES", entry_cost=0.10, kelly_size=99.0, bankroll=self.BANKROLL)
        assert cap == pytest.approx(self.BANKROLL * 0.08)

    def test_boundary_009_is_lotto(self):
        cap = tier_cap("YES", entry_cost=0.09, kelly_size=99.0, bankroll=self.BANKROLL)
        assert cap == pytest.approx(self.BANKROLL * 0.03)

    def test_kelly_below_cap_unchanged(self):
        small_size = 1.0
        result = tier_cap("YES", entry_cost=0.30, kelly_size=small_size, bankroll=self.BANKROLL)
        assert result == pytest.approx(small_size)

    def test_kelly_above_cap_is_capped(self):
        large_size = 50.0
        result = tier_cap("YES", entry_cost=0.30, kelly_size=large_size, bankroll=self.BANKROLL)
        assert result == pytest.approx(self.BANKROLL * 0.08)
        assert result < large_size


# ------------------------------------------------------------------
# parse_bucket_boundaries
# ------------------------------------------------------------------


class TestParseBucketBoundaries:
    """Parse Polymarket bucket labels into (lo, hi) in Fahrenheit."""

    def test_between_f(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature in NYC be between 56-57°F on March 10?",
            mid_f=56.5,
        )
        assert lo == 56.0
        assert hi == 58.0  # "56-57" means [56, 58)

    def test_or_higher_f(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature be 60°F or higher?",
            mid_f=62.0,
        )
        assert lo == 60.0
        assert hi == np.inf

    def test_or_below_f(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature be 45°F or below?",
            mid_f=44.0,
        )
        assert lo == -np.inf
        assert hi == 46.0  # val + 1

    def test_or_below_celsius(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature be 9°C or below?",
            mid_f=48.0,
        )
        assert lo == -np.inf
        assert hi == 10.0  # 9 + 1, in native °C

    def test_or_higher_celsius(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature be 21°C or higher?",
            mid_f=70.0,
        )
        assert lo == 21.0
        assert hi == np.inf

    def test_between_celsius(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature in London be between 10-11°C?",
            mid_f=51.0,
        )
        # Native °C: [10, 12)
        assert lo == 10.0
        assert hi == 12.0

    def test_be_single_celsius(self):
        lo, hi = parse_bucket_boundaries(
            "Will the highest temperature in Paris be 15°C?",
            mid_f=59.0,
        )
        # Native °C: [14.5, 15.5)
        assert lo == 14.5
        assert hi == 15.5


# ------------------------------------------------------------------
# _short_label
# ------------------------------------------------------------------


class TestShortLabel:
    """Shorten bucket labels for display."""

    def test_us_between(self):
        label = "Will the highest temperature in New York City be between 56-57°F on March 10?"
        assert _short_label(label) == "56-57"

    def test_celsius_between(self):
        label = "Will the highest temperature in London be between 10-11°C on March 10?"
        assert _short_label(label) == "10-11°C"

    def test_or_higher_f(self):
        label = "Will the highest temperature be 60°F or higher?"
        assert _short_label(label) == "≥60"

    def test_or_below_f(self):
        label = "Will the highest temperature be 45°F or below?"
        assert _short_label(label) == "≤45"

    def test_or_higher_celsius(self):
        label = "Will the highest temperature in Tokyo be 21°C or higher?"
        assert _short_label(label) == "≥21°C"

    def test_or_below_celsius(self):
        label = "Will the highest temperature in Seoul be 9°C or below?"
        assert _short_label(label) == "≤9°C"

    def test_be_single_celsius(self):
        label = "Will the highest temperature in Paris be 15°C?"
        assert _short_label(label) == "15°C"
