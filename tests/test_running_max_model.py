"""Tests for v2/running_max_model.py — ExceedanceModel."""

import pytest

from v2.running_max_model import ExceedanceModel, _hour_to_bucket_label


class TestHourBucketLabel:
    def test_midnight(self):
        assert _hour_to_bucket_label(0) == "00-03"

    def test_noon(self):
        assert _hour_to_bucket_label(12) == "12-15"

    def test_3pm(self):
        assert _hour_to_bucket_label(15) == "15-18"

    def test_11pm(self):
        assert _hour_to_bucket_label(23) == "21-24"

    def test_boundary(self):
        # 3 should be in 03-06, not 00-03
        assert _hour_to_bucket_label(3) == "03-06"


class TestExceedanceModelSynthetic:
    """Test p_bucket_hit with synthetic delta distributions."""

    @pytest.fixture
    def model(self):
        """Model with known delta distributions for testing."""
        # Dallas (°F): deltas at 15-18h are [-2, -1, -1, 0, 0, 0, 0, 1, 1, 2]
        # This means WU_max is typically within ±2 of running_max at 15-18h
        deltas = {
            "Dallas": {
                "15-18": sorted([-2.0, -1.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 2.0]),
                "09-12": sorted([2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 12.0]),
            },
            "Shanghai": {
                "15-18": sorted([-1.0, -0.5, 0.0, 0.0, 0.0, 0.0, 0.5, 1.0, 1.5, 2.0]),
            },
        }
        regime_deltas = {
            "F": {
                "15-18": sorted([-2.0, -1.0, 0.0, 0.0, 1.0, 2.0]),
            },
            "C": {
                "15-18": sorted([-1.0, 0.0, 0.0, 0.5, 1.0, 2.0]),
            },
        }
        return ExceedanceModel(
            deltas=deltas,
            regime_deltas=regime_deltas,
            city_date_counts={"Dallas": 30, "Shanghai": 26},
            guard_start_hours={"Dallas": 15, "Shanghai": 12},
        )

    def test_rm_in_bucket_high_p(self, model):
        """Running max IN bucket near peak → high p_bucket_hit."""
        # rm=87, bucket [86, 88]. Need delta in [-1, 1).
        # Deltas [-2,-1,-1,0,0,0,0,1,1,2]: count where -1 <= d < 1 = 6/10
        p = model.p_bucket_hit(87.0, 86.0, 88.0, "Dallas", 15)
        assert p == pytest.approx(0.6, abs=0.01)

    def test_rm_below_bucket_low_p(self, model):
        """Running max below bucket → low p (need large positive delta)."""
        # rm=82, bucket [86, 88]. Need delta in [4, 6).
        # At 15-18h: max delta is 2 → 0 hits
        p = model.p_bucket_hit(82.0, 86.0, 88.0, "Dallas", 15)
        assert p == 0.0

    def test_rm_above_bucket_low_p(self, model):
        """Running max ABOVE bucket → low p (overshoot, NO wins)."""
        # rm=92, bucket [86, 88]. Need delta in [-6, -4).
        # At 15-18h: min delta is -2 → 0 hits
        p = model.p_bucket_hit(92.0, 86.0, 88.0, "Dallas", 15)
        assert p == 0.0

    def test_morning_high_uncertainty(self, model):
        """At 9-12h, deltas are large → p spread wider."""
        # rm=80, bucket [86, 88]. Need delta in [6, 8).
        # 09-12h deltas: [2,3,4,5,6,7,8,9,10,12]: count where 6<=d<8 = 2/10
        p = model.p_bucket_hit(80.0, 86.0, 88.0, "Dallas", 10)
        assert p == pytest.approx(0.2, abs=0.01)

    def test_celsius_city(self, model):
        """Shanghai (°C) 1°C buckets work correctly."""
        # rm=25, bucket [25, 26]. Need delta in [0, 1).
        # Deltas: [-1,-0.5,0,0,0,0,0.5,1,1.5,2]: count where 0<=d<1 = 5/10
        p = model.p_bucket_hit(25.0, 25.0, 26.0, "Shanghai", 15)
        assert p == pytest.approx(0.5, abs=0.01)

    def test_open_ended_bucket_low(self, model):
        """Bucket like ≤22°C → (-inf, 23)."""
        # rm=22, bucket [-inf, 23]. Need delta < 1.
        # Deltas: [-1,-0.5,0,0,0,0,0.5,1,1.5,2]: count where d<1 = 7/10
        p = model.p_bucket_hit(22.0, float("-inf"), 23.0, "Shanghai", 15)
        assert p == pytest.approx(0.7, abs=0.01)

    def test_open_ended_bucket_high(self, model):
        """Bucket like ≥30°C → (30, inf)."""
        # rm=30, bucket [30, inf]. Need delta >= 0.
        # Deltas: [-1,-0.5,0,0,0,0,0.5,1,1.5,2]: count where d>=0 = 8/10
        p = model.p_bucket_hit(30.0, 30.0, float("inf"), "Shanghai", 15)
        assert p == pytest.approx(0.8, abs=0.01)

    def test_unknown_city_uses_regime(self, model):
        """City not in deltas → falls back to regime distribution."""
        # "Warsaw" not in synthetic model → uses °C regime
        p = model.p_bucket_hit(10.0, 10.0, 11.0, "Warsaw", 15)
        # °C regime 15-18: [-1,0,0,0.5,1,2]: need delta in [0,1) = 3/6
        assert p == pytest.approx(0.5, abs=0.01)

    def test_empty_deltas_returns_zero(self, model):
        """No data at all → return 0."""
        p = model.p_bucket_hit(10.0, 10.0, 11.0, "NoSuchCity", 3)
        assert p == 0.0


class TestGuardStartHour:
    def test_known_city(self):
        model = ExceedanceModel(
            deltas={},
            regime_deltas={},
            city_date_counts={},
            guard_start_hours={"Dallas": 15, "Shanghai": 12},
        )
        assert model.guard_start_hour("Dallas") == 15
        assert model.guard_start_hour("Shanghai") == 12

    def test_unknown_fahrenheit_city(self):
        model = ExceedanceModel(
            deltas={},
            regime_deltas={},
            city_date_counts={},
            guard_start_hours={},
        )
        # NYC is °F → fallback 15
        assert model.guard_start_hour("NYC") == 15

    def test_unknown_celsius_city(self):
        model = ExceedanceModel(
            deltas={},
            regime_deltas={},
            city_date_counts={},
            guard_start_hours={},
        )
        # Istanbul is °C → fallback 12
        assert model.guard_start_hour("Istanbul") == 12


class TestSizingMultiplier:
    """Test _sizing_multiplier from signal_engine."""

    def test_sigma_no_longer_reduces_size(self):
        from unittest.mock import MagicMock, patch

        from v2.signal_engine import _sizing_multiplier

        server = MagicMock()
        server.isotonic_sample_count.return_value = 120
        server.sigma_multiplier_for.return_value = 3.0

        with patch("v2.bankroll.drawdown_multiplier", return_value=1.0):
            mult = _sizing_multiplier("Dallas", 24, "ols", "YES", None, server)
        assert mult == 1.0

    def test_xgb_strong_agree_sizes_up(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        # XGB <5% on NO → 1.1x
        with patch("v2.bankroll.drawdown_multiplier", return_value=1.0):
            mult = _sizing_multiplier("Dallas", 24, "ols", "NO", 0.03, None)
        assert mult >= 1.0  # XGB overlay gives 1.1x

    def test_xgb_amber_zone_haircut(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        # XGB 5-10% on NO → 0.85x
        with patch("v2.bankroll.drawdown_multiplier", return_value=1.0):
            mult = _sizing_multiplier("Dallas", 24, "ols", "NO", 0.07, None)
        assert mult < 1.0

    def test_xgb_ignored_for_yes(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        # YES side: XGB overlay not applied
        with patch("v2.bankroll.drawdown_multiplier", return_value=1.0):
            mult_with = _sizing_multiplier("Dallas", 24, "ols", "YES", 0.03, None)
            mult_without = _sizing_multiplier("Dallas", 24, "ols", "YES", None, None)
        assert mult_with == mult_without

    def test_no_xgb_data_returns_baseline(self):
        from v2.signal_engine import _sizing_multiplier

        mult = _sizing_multiplier("Dallas", 24, "ols", "NO", None, None)
        assert 0.1 <= mult <= 1.1

    def test_ols_still_obeys_drawdown_throttle(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        with patch("v2.bankroll.drawdown_multiplier", return_value=0.25):
            mult = _sizing_multiplier("Dallas", 24, "ols", "NO", None, None)

        assert mult == 0.25

    def test_d0_xgb_can_ignore_drawdown_throttle(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        with patch("v2.bankroll.drawdown_multiplier", return_value=0.25):
            mult = _sizing_multiplier(
                "Dallas",
                0,
                "xgb",
                "NO",
                None,
                None,
                ignore_drawdown_throttle=True,
            )

        assert mult == 1.0


class TestFromDB:
    """Integration test — loads from actual DB."""

    def test_loads_and_has_cities(self):
        model = ExceedanceModel.from_db()
        # Should have data for most active cities
        assert model.city_date_count("Dallas") >= 10
        assert model.city_date_count("Shanghai") >= 10

    def test_p_bucket_hit_range(self):
        model = ExceedanceModel.from_db()
        # Any call should return [0, 1]
        p = model.p_bucket_hit(85.0, 86.0, 88.0, "Dallas", 15)
        assert 0.0 <= p <= 1.0

    def test_guard_start_hours_sensible(self):
        model = ExceedanceModel.from_db()
        for city in ["NYC", "Dallas", "Shanghai", "Istanbul"]:
            h = model.guard_start_hour(city)
            assert 0 <= h <= 21, f"{city} guard_start_hour={h} out of range"
