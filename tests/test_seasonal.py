"""Tests for seasonal bias correction features."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.seasonal import days_since_equinox


class TestDaysSinceEquinox:
    """Test hemisphere-aware equinox feature."""

    # ── NH cities ──

    def test_nh_on_equinox(self):
        """March 20 = day 79 → 0 for NH."""
        assert days_since_equinox("NYC", "2026-03-20") == 0.0

    def test_nh_summer_solstice(self):
        """June 21 = day 172 → +93 for NH."""
        assert days_since_equinox("NYC", "2026-06-21") == 93.0

    def test_nh_winter_negative(self):
        """Jan 1 = day 1 → -78 for NH."""
        assert days_since_equinox("Chicago", "2026-01-01") == -78.0

    def test_nh_december(self):
        """Dec 31 = day 365 → +286 for NH."""
        assert days_since_equinox("Dallas", "2026-12-31") == 286.0

    # ── SH cities ──

    def test_sh_on_equinox(self):
        """Sep 20 = day 263 → 0 for SH."""
        assert days_since_equinox("Buenos Aires", "2026-09-20") == 0.0

    def test_sh_spring(self):
        """Oct 20 = day 293 → +30 for SH."""
        assert days_since_equinox("Wellington", "2026-10-20") == 30.0

    def test_sh_winter(self):
        """Jun 21 = day 172 → -91 for SH (winter in SH)."""
        assert days_since_equinox("Sao Paulo", "2026-06-21") == -91.0

    def test_sh_march(self):
        """Mar 20 = day 79 → -184 for SH (fall ending)."""
        assert days_since_equinox("Buenos Aires", "2026-03-20") == -184.0

    # ── Equatorial ──

    def test_equatorial_always_zero(self):
        """Singapore always returns 0."""
        assert days_since_equinox("Singapore", "2026-03-20") == 0.0
        assert days_since_equinox("Singapore", "2026-06-21") == 0.0
        assert days_since_equinox("Singapore", "2026-12-31") == 0.0

    # ── Edge cases ──

    def test_unknown_city_defaults_nh(self):
        """Unknown city defaults to NH."""
        result = days_since_equinox("UnknownCity", "2026-03-20")
        assert result == 0.0  # NH equinox day

    def test_accepts_datetime(self):
        """Accepts datetime object, not just string."""
        from datetime import datetime

        dt = datetime(2026, 3, 20)
        assert days_since_equinox("NYC", dt) == 0.0

    def test_returns_float(self):
        """Always returns float."""
        result = days_since_equinox("NYC", "2026-01-15")
        assert isinstance(result, float)

    def test_nh_vs_sh_opposite_sign_in_march(self):
        """In March, NH is warming (+) and SH is cooling (-)."""
        nh = days_since_equinox("London", "2026-03-25")
        sh = days_since_equinox("Wellington", "2026-03-25")
        assert nh > 0, "NH should be positive (warming) in late March"
        assert sh < 0, "SH should be negative (cooling) in late March"
