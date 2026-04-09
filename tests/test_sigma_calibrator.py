"""Tests for SigmaCalibrator — Brier-optimal sigma multiplier search."""

import math

import numpy as np
import pytest
from scipy.stats import norm


class TestBrierScan:
    """Test that the Brier scan correctly finds optimal multipliers."""

    def _make_synthetic_data(self, true_mult: float, n: int = 200):
        """Generate synthetic bucket outcomes where `true_mult` is Brier-optimal.

        Creates (mean, std, lo, hi, hit) tuples where:
        - mean is a random temperature prediction
        - std is the base posterior_std
        - (lo, hi) are bucket boundaries around mean
        - hit = 1 if actual temp (sampled from N(mean, std * true_mult)) lands in [lo, hi)
        """
        rng = np.random.RandomState(42)
        means = rng.uniform(50, 90, n)
        stds = rng.uniform(1.0, 3.0, n)

        data = []
        for m, s in zip(means, stds):
            # Bucket centered on predicted temp (2°F width, like US markets)
            lo = math.floor(m / 2) * 2
            hi = lo + 2
            # Actual temp drawn from N(mean, std * true_mult)
            actual = rng.normal(m, s * true_mult)
            hit = 1.0 if lo <= actual < hi else 0.0
            data.append((m, s, lo, hi, hit))
        return data

    def test_finds_correct_multiplier_narrow(self):
        """When true sigma is narrow (0.7x), scanner should find ~0.7."""
        data = self._make_synthetic_data(0.7, n=500)
        means = np.array([d[0] for d in data])
        stds = np.array([d[1] for d in data])
        los = np.array([d[2] for d in data])
        his = np.array([d[3] for d in data])
        hits = np.array([d[4] for d in data])

        from v2.bucket_calibrator import SIGMA_MULTIPLIERS

        best_mult = 1.0
        best_brier = float("inf")
        for mult in SIGMA_MULTIPLIERS:
            scaled = np.maximum(stds * mult, 0.1)
            probs = norm.cdf(his, means, scaled) - norm.cdf(los, means, scaled)
            probs = np.clip(probs, 0.001, 0.999)
            brier = float(np.mean((probs - hits) ** 2))
            if brier < best_brier:
                best_brier = brier
                best_mult = mult

        # Should find 0.7 (or close neighbor like 0.8)
        assert best_mult <= 0.9, f"Expected narrow mult, got {best_mult}"

    def test_finds_correct_multiplier_wide(self):
        """When true sigma is wide (2.0x), scanner should find ~2.0."""
        data = self._make_synthetic_data(2.0, n=500)
        means = np.array([d[0] for d in data])
        stds = np.array([d[1] for d in data])
        los = np.array([d[2] for d in data])
        his = np.array([d[3] for d in data])
        hits = np.array([d[4] for d in data])

        from v2.bucket_calibrator import SIGMA_MULTIPLIERS

        best_mult = 1.0
        best_brier = float("inf")
        for mult in SIGMA_MULTIPLIERS:
            scaled = np.maximum(stds * mult, 0.1)
            probs = norm.cdf(his, means, scaled) - norm.cdf(los, means, scaled)
            probs = np.clip(probs, 0.001, 0.999)
            brier = float(np.mean((probs - hits) ** 2))
            if brier < best_brier:
                best_brier = brier
                best_mult = mult

        assert best_mult >= 1.5, f"Expected wide mult, got {best_mult}"


class TestMultiplierClamping:
    """Test that get_multiplier clamps to safe range."""

    def test_clamp_too_low(self):
        from v2.bucket_calibrator import SigmaCal, SigmaCalibrator

        sc = SigmaCalibrator()
        sc._calibrations[("NYC", 24, "ols")] = SigmaCal(
            city="NYC", lead_hours=24, signal_source="ols", multiplier=0.1
        )
        assert sc.get_multiplier("NYC", 24, "ols") == 0.5

    def test_clamp_too_high(self):
        from v2.bucket_calibrator import SigmaCal, SigmaCalibrator

        sc = SigmaCalibrator()
        sc._calibrations[("NYC", 24, "ols")] = SigmaCal(
            city="NYC", lead_hours=24, signal_source="ols", multiplier=10.0
        )
        assert sc.get_multiplier("NYC", 24, "ols") == 3.0

    def test_fallback_unknown_city(self):
        from v2.bucket_calibrator import SigmaCalibrator

        sc = SigmaCalibrator()
        assert sc.get_multiplier("UnknownCity", 0, "ols") == 1.0

    def test_normal_range_passes_through(self):
        from v2.bucket_calibrator import SigmaCal, SigmaCalibrator

        sc = SigmaCalibrator()
        sc._calibrations[("Tokyo", 0, "xgb")] = SigmaCal(
            city="Tokyo", lead_hours=0, signal_source="xgb", multiplier=1.3
        )
        assert sc.get_multiplier("Tokyo", 0, "xgb") == 1.3


class TestPredictIntegration:
    """Test that sigma_multiplier param flows through predict correctly."""

    def test_ols_predict_with_multiplier(self):
        """sigma_multiplier=2.0 should produce wider posterior_std."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city="NYC")
        if not model.load_state():
            pytest.skip("NYC OLS model not available")

        from db_router import get_conn

        conn = get_conn("weather")
        row = conn.execute("""
            SELECT model, AVG(high_f) as avg_high
            FROM nwp_forecasts
            WHERE city='NYC' AND valid_date=date('now') AND lead_hours=24
            GROUP BY model
        """).fetchall()
        conn.close()
        forecasts = {r[0]: r[1] for r in row if r[1] is not None}
        if not forecasts:
            pytest.skip("No NYC forecasts available")

        result_base = model.predict(forecasts, "2026-04-08", 24, sigma_multiplier=1.0)
        result_wide = model.predict(forecasts, "2026-04-08", 24, sigma_multiplier=2.0)

        # Wider sigma → wider posterior_std
        assert result_wide["posterior_std"] > result_base["posterior_std"]
        # Same point estimate
        assert result_wide["posterior_mean"] == result_base["posterior_mean"]
        # raw_posterior_std should be the same (pre-multiplier)
        assert result_wide["raw_posterior_std"] == result_base["raw_posterior_std"]
        # sigma_multiplier recorded
        assert result_base["sigma_multiplier"] == 1.0
        assert result_wide["sigma_multiplier"] == 2.0
        # Wider sigma → peak bucket prob should be lower (more spread)
        peak_base = max(result_base["bucket_probs"].values())
        peak_wide = max(result_wide["bucket_probs"].values())
        assert peak_wide < peak_base
