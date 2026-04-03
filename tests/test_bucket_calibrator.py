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
