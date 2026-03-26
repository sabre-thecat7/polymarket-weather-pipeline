"""Tests for adaptive rolling bias window (Story 3)."""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.bayesian_temp import BayesianTempModel


def _make_model():
    """Create a model instance without fitting."""
    return BayesianTempModel(city="NYC")


def _call_bias(m, dates_leads, residuals, as_of_date):
    """Call _compute_rolling_bias with correct arg order."""
    leads = np.array([lh for _, lh in dates_leads])
    m._compute_rolling_bias(np.array(residuals), dates_leads, leads, as_of_date=as_of_date)


class TestAdaptiveWindow:
    """Test adaptive bias window selection."""

    def test_stable_bias_uses_long_window(self):
        """When bias is stable (7d ~ 21d), use 21-day window."""
        m = _make_model()
        dates_leads = [(f"2026-03-{d:02d}", 0) for d in range(1, 25)]
        residuals = [0.2] * 24

        _call_bias(m, dates_leads, residuals, "2026-03-25")
        assert m._last_window_days[0] == 21
        assert abs(m.rolling_bias[0] - 0.2) < 0.01

    def test_drifting_bias_uses_short_window(self):
        """When recent bias diverges from older, use 7-day window."""
        m = _make_model()
        dates_leads = [(f"2026-03-{d:02d}", 0) for d in range(1, 22)]
        residuals = [0.0] * 14 + [2.0] * 7

        _call_bias(m, dates_leads, residuals, "2026-03-22")
        assert m._last_window_days[0] == 7
        assert m.rolling_bias[0] > 1.5

    def test_drift_threshold_fahrenheit(self):
        """F threshold 0.5F — 14d at 0, 7d at +1.0 → drift=0.67 > 0.5."""
        m = _make_model()
        m.is_celsius = False
        dates_leads = [(f"2026-03-{d:02d}", 0) for d in range(1, 22)]
        residuals = [0.0] * 14 + [1.0] * 7

        _call_bias(m, dates_leads, residuals, "2026-03-22")
        assert m._last_window_days[0] == 7

    def test_drift_threshold_celsius(self):
        """C threshold 0.28C — 14d at 0, 7d at +0.6 → drift=0.4 > 0.28."""
        m = _make_model()
        m.is_celsius = True
        dates_leads = [(f"2026-03-{d:02d}", 0) for d in range(1, 22)]
        residuals = [0.0] * 14 + [0.6] * 7

        _call_bias(m, dates_leads, residuals, "2026-03-22")
        assert m._last_window_days[0] == 7

    def test_below_threshold_uses_long(self):
        """Small drift below threshold uses long window."""
        m = _make_model()
        m.is_celsius = False
        dates_leads = [(f"2026-03-{d:02d}", 0) for d in range(1, 22)]
        residuals = [0.0] * 14 + [0.3] * 7

        _call_bias(m, dates_leads, residuals, "2026-03-22")
        assert m._last_window_days[0] == 21

    def test_insufficient_data_fallback(self):
        """With few samples, falls back gracefully."""
        m = _make_model()
        dates_leads = [(f"2026-03-{d:02d}", 0) for d in range(10, 15)]
        residuals = [1.0] * 5

        _call_bias(m, dates_leads, residuals, "2026-03-22")
        assert m._last_window_days[0] == 21
        assert abs(m.rolling_bias[0] - 1.0) < 0.01

    def test_per_lead_independent(self):
        """Each lead gets its own window decision."""
        m = _make_model()
        dates_leads = []
        residuals = []
        for d in range(1, 22):
            date = f"2026-03-{d:02d}"
            dates_leads.append((date, 0))
            residuals.append(0.2)  # D-0: stable
            dates_leads.append((date, 24))
            residuals.append(0.0 if d <= 14 else 2.0)  # D-1: drifting

        _call_bias(m, dates_leads, residuals, "2026-03-22")
        assert abs(m.rolling_bias[0] - 0.2) < 0.1  # D-0 stable
        assert m.rolling_bias[24] > 1.0  # D-1 recent drift captured
