"""
Unit tests for signal generation logic: kelly_fraction, tier_cap,
parse_bucket_boundaries, _short_label, tier-aware budget caps.

All tests are self-contained — no production DB or network calls.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.signals import (
    _get_city_tier,
    _is_international,
    _short_label,
    kelly_fraction,
    parse_bucket_boundaries,
    tier_cap,
)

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


# ------------------------------------------------------------------
# _get_city_tier
# ------------------------------------------------------------------


class TestGetCityTier:
    """City tier classification based on allocation."""

    def test_t1_high_allocation(self):
        # London = 9%, Paris = 9%, Shanghai = 8%
        assert _get_city_tier("London") == "T1"
        assert _get_city_tier("Paris") == "T1"
        assert _get_city_tier("Shanghai") == "T1"

    def test_t2_medium_allocation(self):
        # Dallas = 7%, Chicago = 6%, Miami = 5% (rebalanced for 25 cities)
        assert _get_city_tier("Chicago") == "T2"
        assert _get_city_tier("Dallas") == "T2"  # Was T1 at 8%, now 7% after rebalance
        assert _get_city_tier("Miami") == "T2"

    def test_t3_small_allocation(self):
        # Tokyo = 3%, Seoul = 3%
        assert _get_city_tier("Tokyo") == "T3"
        assert _get_city_tier("Seoul") == "T3"

    def test_t4_tiny_allocation(self):
        # Atlanta = 1%, Singapore = 2%, Seattle = 2%
        assert _get_city_tier("Atlanta") == "T4"
        assert _get_city_tier("Singapore") == "T4"

    def test_unknown_city_defaults_t4(self):
        assert _get_city_tier("Atlantis") == "T4"


# ------------------------------------------------------------------
# Tier-aware per-signal budget cap
# ------------------------------------------------------------------


class TestTierSignalCap:
    """
    Tier-aware per-signal budget caps: T1=25%, T2=30%, T3=35%, T4=50%.
    These prevent a single signal from eating the entire city budget.
    """

    def _make_signals(self, n, side="NO", edge=-0.10, size_usd=500.0):
        """Helper to create N actionable signals."""
        return [
            {
                "bucket": f"bucket-{i}",
                "lo": 50 + i,
                "hi": 52 + i,
                "our_prob": 0.30,
                "mkt_prob": 0.40,
                "edge": edge,
                "kelly": -0.05,
                "side": side,
                "tier": "core",
                "raw_size": size_usd,
                "size_usd": size_usd,
                "volume": 1000,
                "condition_id": f"cond_{i}",
            }
            for i in range(n)
        ]

    def test_t1_caps_at_25_percent(self):
        """T1 cities: each signal capped at 25% of budget → up to 4 signals."""

        budget = 720.0  # London's budget
        per_signal_pct = 0.25  # T1
        per_signal_max = budget * per_signal_pct  # $180

        signals = self._make_signals(6, size_usd=500.0)

        # Simulate the budget cap logic from generate_signals
        day_total = 0.0
        for s in signals:
            allowed = min(per_signal_max, max(0.0, budget - day_total))
            if s["size_usd"] > allowed:
                s["size_usd"] = round(allowed, 2)
            day_total += s["size_usd"]

        sizes = [s["size_usd"] for s in signals]
        assert sizes[0] == pytest.approx(180.0)  # capped to 25%
        assert sizes[1] == pytest.approx(180.0)
        assert sizes[2] == pytest.approx(180.0)
        assert sizes[3] == pytest.approx(180.0)  # budget exhausted here
        assert sizes[4] == 0.0  # no budget left
        assert sizes[5] == 0.0

    def test_t4_caps_at_50_percent(self):
        """T4 cities: each signal capped at 50% of budget → up to 2 signals."""
        budget = 160.0  # NYC's budget
        per_signal_pct = 0.50  # T4
        per_signal_max = budget * per_signal_pct  # $80

        signals = self._make_signals(4, size_usd=200.0)

        day_total = 0.0
        for s in signals:
            allowed = min(per_signal_max, max(0.0, budget - day_total))
            if s["size_usd"] > allowed:
                s["size_usd"] = round(allowed, 2)
            day_total += s["size_usd"]

        sizes = [s["size_usd"] for s in signals]
        assert sizes[0] == pytest.approx(80.0)  # capped to 50%
        assert sizes[1] == pytest.approx(80.0)  # budget exhausted
        assert sizes[2] == 0.0
        assert sizes[3] == 0.0

    def test_small_signals_not_capped(self):
        """If Kelly-sized signal is smaller than per-signal cap, don't inflate it."""
        budget = 720.0
        per_signal_pct = 0.25
        per_signal_max = budget * per_signal_pct  # $180

        signals = self._make_signals(6, size_usd=50.0)  # small signals

        day_total = 0.0
        for s in signals:
            allowed = min(per_signal_max, max(0.0, budget - day_total))
            if s["size_usd"] > allowed:
                s["size_usd"] = round(allowed, 2)
            day_total += s["size_usd"]

        # All 6 should keep their original $50 size (total $300 < $720 budget)
        assert all(s["size_usd"] == pytest.approx(50.0) for s in signals)

    def test_budget_exhaustion_mid_signal(self):
        """When remaining budget is less than per-signal cap, use remaining."""
        budget = 200.0
        per_signal_pct = 0.30  # T2
        per_signal_max = budget * per_signal_pct  # $60

        signals = self._make_signals(5, size_usd=100.0)

        day_total = 0.0
        for s in signals:
            allowed = min(per_signal_max, max(0.0, budget - day_total))
            if s["size_usd"] > allowed:
                s["size_usd"] = round(allowed, 2)
            day_total += s["size_usd"]

        sizes = [s["size_usd"] for s in signals]
        assert sizes[0] == pytest.approx(60.0)  # capped to 30%
        assert sizes[1] == pytest.approx(60.0)
        assert sizes[2] == pytest.approx(60.0)
        assert sizes[3] == pytest.approx(20.0)  # only $20 remains
        assert sizes[4] == 0.0


# ------------------------------------------------------------------
# _is_international
# ------------------------------------------------------------------


class TestIsInternational:
    """Distinguish US (°F) vs international (°C) cities."""

    def test_us_cities_are_not_international(self):
        for city in ["NYC", "Dallas", "Miami", "Chicago", "Atlanta", "Seattle"]:
            assert _is_international(city) is False, f"{city} should be US"

    def test_intl_cities_are_international(self):
        for city in [
            "Wellington",
            "Tokyo",
            "Seoul",
            "Shanghai",
            "London",
            "Paris",
            "Singapore",
            "Buenos Aires",
            "Sao Paulo",
            "Tel Aviv",
            "Ankara",
            "Munich",
            "Lucknow",
            "Toronto",
            "Hong Kong",
        ]:
            assert _is_international(city) is True, f"{city} should be international"

    def test_unknown_city_defaults_international(self):
        # No config entry → defaults to celsius → international
        assert _is_international("Atlantis") is True


# ------------------------------------------------------------------
# International lotto NO filter
# ------------------------------------------------------------------


class TestIntlLottoNoFilter:
    """
    International lotto NO bets (side=NO, entry_cost < 10¢) should be
    blocked. 0/7 win rate in dry-run — structurally -EV because 1°C
    consensus buckets are too accurate for cheap NO bets.
    """

    def _make_signal(self, side, entry_cost, city="Tokyo"):
        """Create a signal dict mimicking generate_signals output."""
        if entry_cost < 0.10:
            tier = "lotto"
        elif entry_cost <= 0.50:
            tier = "core"
        else:
            tier = "expensive"
        return {
            "bucket": "14°C",
            "lo": 13.5,
            "hi": 14.5,
            "our_prob": 0.30,
            "mkt_prob": 0.40,
            "edge": -0.10,
            "kelly": -0.05,
            "side": side,
            "tier": tier,
            "raw_size": 100.0,
            "size_usd": 100.0,
            "volume": 1000,
            "condition_id": "cond_test",
        }

    def test_intl_lotto_no_is_blocked(self):
        """Lotto NO on international city should be set to PASS."""
        s = self._make_signal("NO", entry_cost=0.05, city="Tokyo")
        assert s["tier"] == "lotto"
        assert s["side"] == "NO"

        # Apply the filter logic (same as in generate_signals)
        if _is_international("Tokyo"):
            if s["side"] == "NO" and s["tier"] == "lotto":
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"

        assert s["side"] == "PASS"
        assert s["size_usd"] == 0.0

    def test_intl_lotto_yes_is_allowed(self):
        """Lotto YES on international city should NOT be blocked."""
        s = self._make_signal("YES", entry_cost=0.05, city="Wellington")

        if _is_international("Wellington"):
            if s["side"] == "NO" and s["tier"] == "lotto":
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"

        assert s["side"] == "YES"
        assert s["size_usd"] == 100.0

    def test_intl_core_no_is_allowed(self):
        """Core NO on international city should NOT be blocked."""
        s = self._make_signal("NO", entry_cost=0.30, city="Seoul")

        if _is_international("Seoul"):
            if s["side"] == "NO" and s["tier"] == "lotto":
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"

        assert s["side"] == "NO"
        assert s["size_usd"] == 100.0

    def test_us_lotto_no_is_allowed(self):
        """Lotto NO on US city should NOT be blocked."""
        s = self._make_signal("NO", entry_cost=0.05, city="NYC")

        if _is_international("NYC"):
            if s["side"] == "NO" and s["tier"] == "lotto":
                s["side"] = "PASS"
                s["size_usd"] = 0.0
                s["tier"] = "-"

        assert s["side"] == "NO"
        assert s["size_usd"] == 100.0
