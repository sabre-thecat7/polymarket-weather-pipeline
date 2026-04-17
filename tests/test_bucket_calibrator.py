"""Tests for BucketCalibrator — per-bucket isotonic probability calibration."""

import math

import numpy as np

from v2.bucket_calibrator import (
    MIN_CALIBRATION_PAIRS,
    BucketCalibrator,
    _actual_in_bucket,
    _parse_short_bucket,
)

# ── _parse_short_bucket ──────────────────────────────────────────────


class TestParseShortBucket:
    def test_us_range(self):
        assert _parse_short_bucket("60-61") == (60, 62)
        assert _parse_short_bucket("44-45") == (44, 46)

    def test_us_lower_bound(self):
        lo, hi = _parse_short_bucket("≤35")
        assert math.isinf(lo) and lo < 0
        assert hi == 36

    def test_us_upper_bound(self):
        lo, hi = _parse_short_bucket("≥68")
        assert lo == 68
        assert math.isinf(hi) and hi > 0

    def test_intl_single_degree(self):
        assert _parse_short_bucket("15°C") == (14.5, 15.5)
        assert _parse_short_bucket("-3°C") == (-3.5, -2.5)

    def test_intl_lower_bound(self):
        lo, hi = _parse_short_bucket("≤9°C")
        assert math.isinf(lo) and lo < 0
        assert hi == 10

    def test_intl_upper_bound(self):
        lo, hi = _parse_short_bucket("≥21°C")
        assert lo == 21
        assert math.isinf(hi) and hi > 0

    def test_unparseable(self):
        assert _parse_short_bucket("garbage") == (0.0, 0.0)


# ── _actual_in_bucket ────────────────────────────────────────────────


class TestActualInBucket:
    def test_us_range_hit(self):
        assert _actual_in_bucket(61.0, 60, 62) is True

    def test_us_range_boundary_exclusive(self):
        assert _actual_in_bucket(62.0, 60, 62) is False

    def test_us_range_lo_inclusive(self):
        assert _actual_in_bucket(60.0, 60, 62) is True

    def test_intl_single_hit(self):
        assert _actual_in_bucket(15.0, 14.5, 15.5) is True

    def test_intl_single_miss(self):
        assert _actual_in_bucket(16.0, 14.5, 15.5) is False

    def test_lower_bound(self):
        assert _actual_in_bucket(30.0, -np.inf, 36) is True
        assert _actual_in_bucket(36.0, -np.inf, 36) is False

    def test_upper_bound(self):
        assert _actual_in_bucket(70.0, 68, np.inf) is True
        assert _actual_in_bucket(67.0, 68, np.inf) is False


# ── BucketCalibrator.calibrate ───────────────────────────────────────


class TestCalibrate:
    def _make_data(self, n=100, seed=42):
        rng = np.random.RandomState(seed)
        probs = rng.uniform(0.05, 0.95, n)
        # Simulated underconfident model: actual hit rate slightly higher
        hits = (rng.random(n) < (probs * 1.1).clip(0, 1)).astype(float)
        return probs, hits

    def test_fit_produces_isotonic(self):
        cal = BucketCalibrator()
        probs, hits = self._make_data()
        result = cal.calibrate("NYC", 24, probs, hits)
        assert result.isotonic is not None
        assert result.n_pairs == 100

    def test_insufficient_data_returns_none(self):
        cal = BucketCalibrator()
        probs = np.array([0.5] * (MIN_CALIBRATION_PAIRS - 1))
        hits = np.ones(MIN_CALIBRATION_PAIRS - 1)
        result = cal.calibrate("NYC", 0, probs, hits)
        assert result.isotonic is None

    def test_brier_improves(self):
        cal = BucketCalibrator()
        probs, hits = self._make_data(200)
        result = cal.calibrate("NYC", 24, probs, hits)
        assert result.brier_calibrated <= result.brier_raw

    def test_monotonicity(self):
        cal = BucketCalibrator()
        probs, hits = self._make_data(200)
        cal.calibrate("NYC", 24, probs, hits)
        c = cal._calibrations[("NYC", 24)]
        values = [c.apply(p) for p in np.linspace(0.05, 0.95, 20)]
        for i in range(len(values) - 1):
            assert values[i] <= values[i + 1] + 1e-9, (
                f"Non-monotonic at {i}: {values[i]:.4f} > {values[i + 1]:.4f}"
            )


# ── BucketCalibrator.apply ───────────────────────────────────────────


class TestApply:
    def test_normalizes_to_one(self):
        cal = BucketCalibrator()
        probs, hits = TestCalibrate()._make_data(200)
        cal.calibrate("NYC", 24, probs, hits)
        raw = {"60-61": 0.30, "62-63": 0.25, "≤59": 0.20, "≥64": 0.25}
        result = cal.apply("NYC", 24, raw)
        assert abs(sum(result.values()) - 1.0) < 0.01

    def test_uncalibrated_passthrough(self):
        cal = BucketCalibrator()
        raw = {"a": 0.5, "b": 0.5}
        assert cal.apply("Tokyo", 0, raw) is raw

    def test_preserves_bucket_labels(self):
        cal = BucketCalibrator()
        probs, hits = TestCalibrate()._make_data(200)
        cal.calibrate("NYC", 24, probs, hits)
        raw = {"60-61": 0.30, "62-63": 0.70}
        result = cal.apply("NYC", 24, raw)
        assert set(result.keys()) == set(raw.keys())


# ── Save/Load roundtrip ─────────────────────────────────────────────


class TestPersistence:
    def test_save_load_roundtrip(self, tmp_path):
        import config as cfg

        original_db = cfg.DB_PATH
        test_db = str(tmp_path / "test.db")
        cfg.DB_PATH = test_db

        try:
            cal = BucketCalibrator()
            probs, hits = TestCalibrate()._make_data(200)
            cal.calibrate("NYC", 24, probs, hits)
            cal.calibrate("Dallas", 0, probs, hits)
            saved = cal.save_to_db()
            assert saved == 2

            cal2 = BucketCalibrator()
            loaded = cal2.load_from_db()
            assert loaded == 2
            assert cal2.is_calibrated("NYC", 24)
            assert cal2.is_calibrated("Dallas", 0)

            # Predictions match
            for p in [0.1, 0.3, 0.5, 0.7, 0.9]:
                orig = cal._calibrations[("NYC", 24)].apply(p)
                restored = cal2._calibrations[("NYC", 24)].apply(p)
                assert abs(orig - restored) < 0.01
        finally:
            cfg.DB_PATH = original_db


# ── Degeneracy guard ───────────────────────────────────────────────


class TestDegeneracyGuard:
    """Tests for the degeneracy guard in BucketCalibrator.apply().

    When isotonic regression produces a flat mapping (all outputs near y_min),
    the calibrator should detect the degenerate calibration and fall back to
    returning raw probabilities unchanged.

    These tests are written TDD-style (red phase) — they should FAIL until
    the degeneracy guard is implemented in BucketCalibrator.apply().
    """

    def test_degenerate_calibration_falls_back_to_raw(self):
        """Flat isotonic (all-zero hits) should trigger guard, return raw."""
        cal = BucketCalibrator()
        # All hits = 0 creates a flat isotonic that maps everything to y_min=0.001
        probs = np.linspace(0.05, 0.95, 60)
        hits = np.zeros(60)
        cal.calibrate("Seoul", 24, probs, hits)

        raw = {
            "17°C": 0.15,
            "≥18°C": 0.60,
            "16°C": 0.10,
            "15°C": 0.08,
            "14°C": 0.07,
        }
        result = cal.apply("Seoul", 24, raw)
        assert result == raw, (
            f"Degenerate calibration should return raw probs unchanged, got {result}"
        )

    def test_healthy_calibration_applies_normally(self):
        """Non-degenerate calibration should apply and renormalize."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(42)
        probs = rng.uniform(0.05, 0.95, 100)
        hits = (rng.random(100) < (probs * 1.1).clip(0, 1)).astype(float)
        cal.calibrate("NYC", 24, probs, hits)

        # Wide-spread raw probs so isotonic produces distinct calibrated values
        raw = {
            "60-61": 0.05,
            "62-63": 0.10,
            "≤59": 0.05,
            "≥64": 0.80,
        }
        result = cal.apply("NYC", 24, raw)
        # Calibration should have been applied (result differs from raw)
        assert result != raw, "Healthy calibration should modify probabilities"
        # Should still sum to ~1.0
        assert abs(sum(result.values()) - 1.0) < 0.01

    def test_brier_worsening_rejects_calibration(self):
        """When Brier worsens, calibrate() should reject (isotonic=None)."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(99)
        # Adversarial data: narrow prob range + random outcomes
        probs = rng.uniform(0.3, 0.7, 60)
        hits = rng.choice([0, 1], 60).astype(float)
        result = cal.calibrate("Tokyo", 24, probs, hits)

        # Conditional assertion: if Brier actually worsened, isotonic should
        # have been rejected.  (Random data may not always produce worsening.)
        if result.brier_calibrated is not None and result.brier_raw is not None:
            if result.brier_calibrated >= result.brier_raw:
                assert result.isotonic is None, (
                    "Calibration that worsens Brier should be rejected (isotonic=None)"
                )

    def test_degenerate_detection_threshold(self):
        """Healthy calibration on a 2-bucket wide-spread input should NOT trigger guard."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(42)
        probs = rng.uniform(0.05, 0.95, 200)
        hits = (rng.random(200) < (probs * 1.1).clip(0, 1)).astype(float)
        cal.calibrate("Dallas", 24, probs, hits)

        raw = {"a": 0.10, "b": 0.90}
        result = cal.apply("Dallas", 24, raw)
        assert result != raw, (
            "Healthy calibration with wide spread should NOT trigger degeneracy guard"
        )
