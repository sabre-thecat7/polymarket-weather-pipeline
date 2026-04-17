"""E2E test: degenerate calibration guard through full signal pipeline."""

import numpy as np

from v2.bucket_calibrator import BucketCalibrator


class TestCalibrationE2E:
    def test_degenerate_does_not_distort_edge(self):
        """A degenerate calibration should not change edge calculations.

        Simulates: model predicts Seoul mean=18.5°C, std=2.6°C.
        Market: 17°C=19%, ≥18°C=58%.
        With degenerate calibration: our_prob would become ~1/11 = 0.0909.
        With guard: our_prob stays at raw model values.
        """
        from scipy.stats import norm

        cal = BucketCalibrator()
        # Create degenerate calibration (all hits=0 → flat isotonic)
        probs = np.linspace(0.01, 0.99, 100)
        hits = np.zeros(100)
        cal.calibrate("Seoul", 24, probs, hits)

        # Model predicts: mean=18.5, std=2.6 → bucket probs via norm.cdf
        mean, std = 18.5, 2.6
        buckets = [
            ("≤8°C", -np.inf, 9),
            ("9°C", 8.5, 9.5),
            ("10°C", 9.5, 10.5),
            ("11°C", 10.5, 11.5),
            ("12°C", 11.5, 12.5),
            ("13°C", 12.5, 13.5),
            ("14°C", 13.5, 14.5),
            ("15°C", 14.5, 15.5),
            ("16°C", 15.5, 16.5),
            ("17°C", 16.5, 17.5),
            ("≥18°C", 18, np.inf),
        ]
        raw_probs = {}
        for label, lo, hi in buckets:
            raw_probs[label] = norm.cdf(hi, mean, std) - norm.cdf(lo, mean, std)
        # Normalize
        total = sum(raw_probs.values())
        raw_probs = {k: v / total for k, v in raw_probs.items()}

        # Apply calibration (should trigger degeneracy guard)
        result = cal.apply("Seoul", 24, raw_probs)

        # Guard should have returned raw probs
        assert result == raw_probs, "Degeneracy guard failed — got distorted probs"

        # Verify edge is meaningful (not uniform)
        mkt_17 = 0.19
        mkt_18 = 0.58
        edge_17 = mkt_17 - result["17°C"]  # NO edge
        edge_18 = mkt_18 - result["≥18°C"]  # NO edge

        # Raw 17°C prob ~14% → NO edge ~5% (real signal)
        # Raw ≥18°C prob ~63% → NO edge = -5% (don't trade NO)
        assert edge_17 > 0.03, f"17°C NO edge should be positive, got {edge_17:.4f}"
        assert edge_18 < 0, f"≥18°C NO edge should be negative, got {edge_18:.4f}"

    def test_healthy_calibration_still_works(self):
        """Non-degenerate calibration should still apply normally."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(42)
        probs = rng.uniform(0.05, 0.95, 200)
        hits = (rng.random(200) < (probs * 1.1).clip(0, 1)).astype(float)
        cal.calibrate("NYC", 24, probs, hits)

        # Use wide-spread raw probs so calibrator has room to differentiate
        raw = {"60-61": 0.05, "62-63": 0.10, "≤59": 0.05, "≥64": 0.80}
        result = cal.apply("NYC", 24, raw)

        # Calibration should be applied (not raw passthrough)
        assert result != raw, "Healthy calibration should modify probabilities"
        assert abs(sum(result.values()) - 1.0) < 0.01

    def test_uniform_probability_not_produced(self):
        """With degenerate calibration, bucket probs should NOT be near-uniform."""
        from scipy.stats import norm

        cal = BucketCalibrator()
        # Degenerate: all hits=0
        probs = np.linspace(0.01, 0.99, 100)
        hits = np.zeros(100)
        cal.calibrate("Tokyo", 24, probs, hits)

        mean, std = 17.5, 2.0
        raw_probs = {
            "15°C": norm.cdf(15.5, mean, std) - norm.cdf(14.5, mean, std),
            "16°C": norm.cdf(16.5, mean, std) - norm.cdf(15.5, mean, std),
            "17°C": norm.cdf(17.5, mean, std) - norm.cdf(16.5, mean, std),
            "18°C": norm.cdf(18.5, mean, std) - norm.cdf(17.5, mean, std),
            "≥19°C": 1.0 - norm.cdf(19, mean, std),
        }
        total = sum(raw_probs.values())
        raw_probs = {k: v / total for k, v in raw_probs.items()}

        result = cal.apply("Tokyo", 24, raw_probs)

        # Should NOT be near-uniform (guard should prevent this)
        values = list(result.values())
        spread = max(values) - min(values)
        assert spread > 0.05, f"Probs are near-uniform (spread={spread:.4f}), guard failed"
