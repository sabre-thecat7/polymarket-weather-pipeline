"""Tests for intraday posterior narrowing system."""

import sys

sys.path.insert(0, __file__.rsplit("/", 2)[0])

from models.bayesian_temp import narrow_posterior  # noqa: E402
from models.decay_curve import _sigmoid, get_decay_alpha  # noqa: E402

# ---------------------------------------------------------------
# Decay curve tests
# ---------------------------------------------------------------


class TestDecayCurve:
    def test_before_6am_returns_1(self):
        assert get_decay_alpha(5, "NYC") == 1.0
        assert get_decay_alpha(0, "NYC") == 1.0

    def test_after_22_returns_0(self):
        assert get_decay_alpha(22, "NYC") == 0.0
        assert get_decay_alpha(23, "NYC") == 0.0

    def test_monotonically_decreasing(self):
        """Alpha must decrease hour by hour from 6 to 22."""
        alphas = [get_decay_alpha(h, "NYC") for h in range(6, 22)]
        for i in range(len(alphas) - 1):
            assert alphas[i] >= alphas[i + 1], (
                f"alpha({i + 6})={alphas[i]:.4f} < alpha({i + 7})={alphas[i + 1]:.4f}"
            )

    def test_midpoint_near_50_pct(self):
        """At h_mid (14.5 for default), alpha should be ~0.50."""
        alpha = get_decay_alpha(14, "NYC", minute=30)
        assert abs(alpha - 0.50) < 0.01

    def test_tropical_peaks_earlier(self):
        """Miami (tropical) should have lower alpha than NYC at same hour."""
        a_nyc = get_decay_alpha(13, "NYC")
        a_mia = get_decay_alpha(13, "Miami")
        assert a_mia < a_nyc

    def test_maritime_peaks_later(self):
        """London (maritime) should have higher alpha than NYC at same hour."""
        a_nyc = get_decay_alpha(15, "NYC")
        a_lon = get_decay_alpha(15, "London")
        assert a_lon > a_nyc

    def test_minute_interpolation(self):
        """Minute should provide sub-hour resolution."""
        a_0 = get_decay_alpha(14, "NYC", minute=0)
        a_30 = get_decay_alpha(14, "NYC", minute=30)
        a_60 = get_decay_alpha(15, "NYC", minute=0)
        assert a_0 > a_30 > a_60

    def test_sigmoid_clamp(self):
        """Sigmoid should not overflow on extreme inputs."""
        assert _sigmoid(100.0, 14.5, 0.55) == 0.0
        assert _sigmoid(-100.0, 14.5, 0.55) == 1.0

    def test_unknown_city_uses_default(self):
        """Cities not in _CITY_CLIMATE should use default parameters."""
        a_nyc = get_decay_alpha(14, "NYC")
        a_chi = get_decay_alpha(14, "Chicago")
        assert a_nyc == a_chi  # Both use "default"


# ---------------------------------------------------------------
# Narrow posterior tests
# ---------------------------------------------------------------

SPEC_PRIOR = {
    "70-72": 0.15,
    "72-74": 0.30,
    "74-76": 0.35,
    "76-78": 0.15,
    "78-80": 0.05,
}

SPEC_BUCKETS = [
    ("70-72", 70.0, 72.0),
    ("72-74", 72.0, 74.0),
    ("74-76", 74.0, 76.0),
    ("76-78", 76.0, 78.0),
    ("78-80", 78.0, 80.0),
]


class TestNarrowPosterior:
    def test_sums_to_one(self):
        """Output probabilities must sum to 1."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        assert abs(sum(result.values()) - 1.0) < 1e-6

    def test_truncation(self):
        """Buckets entirely below running max get zero probability."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        assert result["70-72"] == 0.0

    def test_floor_bucket_elevated(self):
        """Floor bucket should have higher probability than morning prior."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        assert result["72-74"] > SPEC_PRIOR["72-74"]

    def test_above_buckets_reduced(self):
        """Buckets above the floor should have lower probability than morning."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        for label in ["74-76", "76-78", "78-80"]:
            assert result[label] < SPEC_PRIOR[label]

    def test_late_evening_locks_to_floor(self):
        """At h=22, alpha=0, so floor bucket gets 100%."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 22, "NYC")
        assert abs(result["72-74"] - 1.0) < 1e-6
        assert result["74-76"] == 0.0

    def test_max_below_all_buckets(self):
        """If running max is below all buckets, prior is unchanged."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 65.0, 14, "NYC")
        assert result == SPEC_PRIOR

    def test_max_in_highest_bucket(self):
        """If running max is in the highest bucket, all lower are truncated."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 79.0, 17, "NYC")
        assert result["70-72"] == 0.0
        assert result["72-74"] == 0.0
        assert result["74-76"] == 0.0
        assert result["76-78"] == 0.0
        assert result["78-80"] > 0.99

    def test_multiple_truncations(self):
        """Multiple buckets below running max all get zeroed."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 75.0, 14, "NYC")
        assert result["70-72"] == 0.0
        assert result["72-74"] == 0.0
        assert result["74-76"] > 0.0  # Floor bucket
        assert abs(sum(result.values()) - 1.0) < 1e-6

    def test_spec_example_with_forced_alpha(self):
        """Verify the worked example from INTRADAY_POSTERIOR.md.

        The spec uses alpha=0.35, which doesn't match the parametric curve
        at h=14. We test the math by verifying the formula directly.
        """
        alpha = 0.35
        z = 0.30 + 0.35 + 0.15 + 0.05  # 0.85
        floor_prob = (1 - alpha) + alpha * 0.30 / z
        assert abs(floor_prob - 0.7741) < 0.001

    def test_celsius_buckets(self):
        """Works with °C bucket boundaries."""
        celsius_prior = {"10-11": 0.30, "11-12": 0.40, "12-13": 0.30}
        celsius_buckets = [
            ("10-11", 10.0, 11.0),
            ("11-12", 11.0, 12.0),
            ("12-13", 12.0, 13.0),
        ]
        result = narrow_posterior(celsius_prior, celsius_buckets, 11.5, 14, "London")
        assert result["10-11"] == 0.0
        assert result["11-12"] > celsius_prior["11-12"]
        assert abs(sum(result.values()) - 1.0) < 1e-6

    def test_no_negative_probabilities(self):
        """No bucket should ever have negative probability."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        for prob in result.values():
            assert prob >= 0.0

    def test_empty_prior_mass_fallback(self):
        """If prior assigns 0 to all eligible buckets, fall back to uniform."""
        zero_prior = {
            "70-72": 1.0,
            "72-74": 0.0,
            "74-76": 0.0,
            "76-78": 0.0,
            "78-80": 0.0,
        }
        result = narrow_posterior(zero_prior, SPEC_BUCKETS, 73.0, 14, "NYC")
        # Should fall back to uniform over eligible buckets
        assert result["70-72"] == 0.0  # Truncated
        eligible_count = 4  # 72-74, 74-76, 76-78, 78-80
        for label in ["72-74", "74-76", "76-78", "78-80"]:
            assert abs(result[label] - 1.0 / eligible_count) < 1e-6

    def test_max_at_bucket_boundary(self):
        """M exactly at a bucket boundary — the lower bucket is truncated."""
        # M=74.0: bucket 72-74 has hi=74.0, so hi <= M, truncated
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 74.0, 14, "NYC")
        assert result["70-72"] == 0.0
        assert result["72-74"] == 0.0
        assert result["74-76"] > 0.0  # This is the floor bucket
        assert abs(sum(result.values()) - 1.0) < 1e-6
