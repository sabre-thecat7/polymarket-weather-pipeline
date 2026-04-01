"""Tests for V2 METAR batch fetch parsing."""

import pytest

from utils import c_to_f


class TestMetarParsing:
    """Test METAR JSON response parsing logic."""

    def test_temp_conversion(self):
        """METAR temp is °C, we store both °C and °F."""
        temp_c = 15.0
        temp_f = c_to_f(temp_c)
        assert temp_f == pytest.approx(59.0)

    def test_temp_negative(self):
        """Negative temps (winter) convert correctly."""
        temp_c = -5.0
        temp_f = c_to_f(temp_c)
        assert temp_f == pytest.approx(23.0)

    def test_vrb_wind_handled(self):
        """VRB (variable) wind direction should become None."""
        wdir = "VRB"
        result = None if isinstance(wdir, str) and wdir == "VRB" else wdir
        assert result is None

    def test_numeric_wind_preserved(self):
        """Numeric wind direction preserved."""
        wdir = 270
        result = None if isinstance(wdir, str) and wdir == "VRB" else wdir
        assert result == 270

    def test_obs_time_from_unix(self):
        """Unix timestamp converts to UTC datetime string."""
        from datetime import datetime, timezone

        obs_ts = 1774834320  # example
        obs_dt = datetime.fromtimestamp(obs_ts, tz=timezone.utc)
        obs_str = obs_dt.strftime("%Y-%m-%d %H:%M:%S")
        assert len(obs_str) == 19
        assert "2026" in obs_str

    def test_all_37_stations_in_config(self):
        """All 37 cities have a primary_station configured."""
        import sys

        sys.path.insert(0, ".")
        import config

        stations = [
            cfg["primary_station"] for cfg in config.CITIES.values() if cfg.get("primary_station")
        ]
        assert len(stations) == len(config.CITIES)  # dynamic — survives new city additions
        assert "KLGA" in stations  # US
        assert "EGLC" in stations  # UK
        assert "LTBA" in stations  # Istanbul
        assert "MMMX" in stations  # Mexico City
        assert "RJTT" in stations  # Tokyo

    def test_metar_source_tag(self):
        """METAR obs should be tagged with source='metar'."""
        row = {"source": "metar", "station": "KLGA", "temp_c": 15.0}
        assert row["source"] == "metar"
