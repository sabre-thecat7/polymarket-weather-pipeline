"""Tests for BucketCalibrator — per-bucket isotonic probability calibration."""

import math
import sqlite3
from unittest.mock import patch

import numpy as np
from scipy.stats import norm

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
        test_db = str(tmp_path / "test.db")
        db_paths = {"trading": test_db, "weather": test_db, "market": test_db}

        with patch("db_router.DB_PATHS", db_paths):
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

    def test_save_to_db_migrates_legacy_primary_key(self, tmp_path):
        test_db = str(tmp_path / "legacy_bucket_calibration.db")
        db_paths = {"trading": test_db, "weather": test_db, "market": test_db}

        conn = sqlite3.connect(test_db)
        conn.execute(
            """CREATE TABLE bucket_calibration_state (
            city TEXT NOT NULL,
            lead_hours INTEGER NOT NULL,
            signal_source TEXT NOT NULL DEFAULT 'ols',
            side TEXT NOT NULL DEFAULT 'all',
            n_pairs INTEGER,
            prob_min REAL,
            prob_max REAL,
            brier_raw REAL,
            brier_calibrated REAL,
            calibrated_at TEXT,
            isotonic_json TEXT,
            PRIMARY KEY (city, lead_hours, signal_source)
        )"""
        )
        conn.execute(
            """INSERT INTO bucket_calibration_state (
            city, lead_hours, signal_source, side, n_pairs, prob_min, prob_max,
            brier_raw, brier_calibrated, calibrated_at, isotonic_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "NYC",
                24,
                "ols",
                "YES",
                55,
                0.1,
                0.9,
                0.2,
                0.18,
                "2026-04-21T00:00:00+00:00",
                "{}",
            ),
        )
        conn.commit()
        conn.close()

        with patch("db_router.DB_PATHS", db_paths):
            cal = BucketCalibrator()
            probs, hits = TestCalibrate()._make_data(200)
            cal.calibrate("NYC", 24, probs, hits)
            assert cal.save_to_db(signal_source="ols", side=None) == 1

            conn = sqlite3.connect(test_db)
            cols = conn.execute("PRAGMA table_info(bucket_calibration_state)").fetchall()
            pk_cols = [row[1] for row in sorted(cols, key=lambda row: row[5]) if row[5] > 0]
            side_counts = conn.execute(
                "SELECT side, COUNT(*) FROM bucket_calibration_state GROUP BY side ORDER BY side"
            ).fetchall()
            conn.close()

        assert pk_cols == ["city", "lead_hours", "signal_source", "side"]
        assert side_counts == [("YES", 1), ("all", 1)]

    def test_load_from_db_defaults_to_pooled_side_only(self, tmp_path):
        test_db = str(tmp_path / "bucket_calibration_side_filter.db")
        db_paths = {"trading": test_db, "weather": test_db, "market": test_db}

        with patch("db_router.DB_PATHS", db_paths):
            cal = BucketCalibrator()
            probs, hits = TestCalibrate()._make_data(200)
            cal.calibrate("NYC", 24, probs, hits)
            assert cal.save_to_db(signal_source="ols", side="YES") == 1

            pooled = BucketCalibrator()
            assert pooled.load_from_db(signal_source="ols") == 0

            yes_only = BucketCalibrator()
            assert yes_only.load_from_db(signal_source="ols", side="YES") == 1

    def test_calibrate_from_db_filters_to_post_epoch(self, tmp_path):
        test_db = str(tmp_path / "bucket_calibration_epoch.db")
        db_paths = {"trading": test_db, "weather": test_db, "market": test_db}

        conn = sqlite3.connect(test_db)
        conn.execute(
            """CREATE TABLE v2_signals (
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            our_prob REAL,
            signal_source TEXT,
            variant TEXT,
            posterior_mean REAL,
            posterior_std REAL,
            side TEXT
        )"""
        )

        signal_rows = []
        actuals = {}
        for idx in range(30):
            market_date = f"2026-04-{(idx % 6) + 1:02d}"
            signal_rows.append(
                ("NYC", market_date, 24, "60-61", 0.55, "ols", None, 61.0, 2.0, "NO")
            )
            actuals[("NYC", market_date)] = {"temp": 61.0, "units": "fahrenheit"}
        for idx in range(60):
            market_date = f"2026-04-{(idx % 12) + 8:02d}"
            signal_rows.append(
                ("NYC", market_date, 24, "60-61", 0.60, "ols", None, 61.0, 2.0, "NO")
            )
            actuals[("NYC", market_date)] = {"temp": 61.0, "units": "fahrenheit"}

        conn.executemany(
            """INSERT INTO v2_signals (
            city, market_date, lead_hours, bucket, our_prob, signal_source,
            variant, posterior_mean, posterior_std, side
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            signal_rows,
        )
        conn.commit()
        conn.close()

        with patch("db_router.DB_PATHS", db_paths):
            with patch("v2.bucket_calibrator.load_wu_city_actuals", return_value=actuals):
                cal = BucketCalibrator()
                summary = cal.calibrate_from_db(signal_source="ols")

        assert summary["NYC"] == 60

    def test_calibrate_from_db_reconstructs_raw_bucket_probs(self, tmp_path):
        test_db = str(tmp_path / "bucket_calibration_raw_prob.db")
        db_paths = {"trading": test_db, "weather": test_db, "market": test_db}

        conn = sqlite3.connect(test_db)
        conn.execute(
            """CREATE TABLE v2_signals (
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            our_prob REAL,
            signal_source TEXT,
            variant TEXT,
            posterior_mean REAL,
            posterior_std REAL,
            side TEXT
        )"""
        )

        signal_rows = []
        actuals = {}
        for idx in range(60):
            market_date = f"2026-04-{(idx % 12) + 8:02d}"
            signal_rows.append(
                ("NYC", market_date, 24, "60-61", 0.95, "ols", None, 61.0, 2.0, "NO")
            )
            actuals[("NYC", market_date)] = {"temp": 61.0, "units": "fahrenheit"}

        conn.executemany(
            """INSERT INTO v2_signals (
            city, market_date, lead_hours, bucket, our_prob, signal_source,
            variant, posterior_mean, posterior_std, side
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            signal_rows,
        )
        conn.commit()
        conn.close()

        with patch("db_router.DB_PATHS", db_paths):
            with patch("v2.bucket_calibrator.load_wu_city_actuals", return_value=actuals):
                cal = BucketCalibrator()
                cal.calibrate_from_db(signal_source="ols")

        cal_state = cal._calibrations[("NYC", 24)]
        expected_raw = float(norm.cdf(62.0, 61.0, 2.0) - norm.cdf(60.0, 61.0, 2.0))
        assert abs(cal_state.prob_min - expected_raw) < 1e-3
        assert abs(cal_state.prob_max - expected_raw) < 1e-3
        assert cal_state.prob_max < 0.5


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
