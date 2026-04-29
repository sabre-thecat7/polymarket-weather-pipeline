"""
Tests for the data collection and processing pipeline.

Uses in-memory/temp DB and mocks — no real network requests or production data.
"""

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
from collectors.db import SCHEMA_SQL
from collectors.market_collector import (
    TITLE_PATTERN,
    determine_lifecycle,
    parse_bucket_mid,
    parse_event_meta,
)

# ── Helpers ──────────────────────────────────────────────────────────


def _make_in_memory_db():
    """Create an in-memory SQLite DB with the full schema applied."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA_SQL)
    return conn


US_CITIES = {
    "Atlanta",
    "Austin",
    "Chicago",
    "Dallas",
    "Denver",
    "Houston",
    "Los Angeles",
    "Miami",
    "NYC",
    "San Francisco",
    "Seattle",
}
INTL_CITIES = set(config.CITIES.keys()) - US_CITIES

REQUIRED_KEYS = {"lat", "lon", "tz", "primary_station", "nwp_models", "trade_enabled"}


# =====================================================================
# 1. Config integrity
# =====================================================================


class TestConfigIntegrity:
    """Verify CITIES config is complete and consistent."""

    def test_all_cities_present(self):
        assert len(config.CITIES) == 50

    def test_expected_city_names(self):
        expected = {
            "Amsterdam",
            "Ankara",
            "Atlanta",
            "Austin",
            "Beijing",
            "Buenos Aires",
            "Busan",
            "Cape Town",
            "Chengdu",
            "Chicago",
            "Chongqing",
            "Dallas",
            "Denver",
            "Guangzhou",
            "Helsinki",
            "Hong Kong",
            "Houston",
            "Istanbul",
            "Jakarta",
            "Jeddah",
            "Karachi",
            "Kuala Lumpur",
            "Lagos",
            "London",
            "Los Angeles",
            "Lucknow",
            "Madrid",
            "Manila",
            "Mexico City",
            "Miami",
            "Milan",
            "Moscow",
            "Munich",
            "NYC",
            "Panama City",
            "Paris",
            "San Francisco",
            "Sao Paulo",
            "Seattle",
            "Seoul",
            "Shanghai",
            "Shenzhen",
            "Singapore",
            "Taipei",
            "Tel Aviv",
            "Tokyo",
            "Toronto",
            "Warsaw",
            "Wellington",
            "Wuhan",
        }
        assert set(config.CITIES.keys()) == expected

    @pytest.mark.parametrize("city", config.CITIES.keys())
    def test_city_has_required_keys(self, city):
        cfg = config.CITIES[city]
        missing = REQUIRED_KEYS - set(cfg.keys())
        assert not missing, f"{city} missing keys: {missing}"

    @pytest.mark.parametrize("city", US_CITIES)
    def test_us_cities_have_nonempty_stations(self, city):
        stations = config.CITIES[city].get("stations", {})
        assert len(stations) > 0, f"US city {city} should have stations"

    @pytest.mark.parametrize("city", INTL_CITIES)
    def test_intl_cities_have_primary_station(self, city):
        """International cities must have a primary_station (for METAR intraday tracking)."""
        ps = config.CITIES[city].get("primary_station", "")
        assert ps, f"International city {city} should have a primary_station"

    def test_no_duplicate_primary_stations(self):
        seen = {}
        for name, cfg in config.CITIES.items():
            ps = cfg["primary_station"]
            assert ps not in seen, f"Duplicate primary_station {ps}: {seen[ps]} and {name}"
            seen[ps] = name

    @pytest.mark.parametrize("city", config.CITIES.keys())
    def test_timezone_is_valid(self, city):
        tz_str = config.CITIES[city]["tz"]
        # Should not raise
        ZoneInfo(tz_str)

    @pytest.mark.parametrize("city", config.CITIES.keys())
    def test_nwp_models_include_gfs_and_ecmwf(self, city):
        models = config.CITIES[city]["nwp_models"]
        assert "gfs_seamless" in models, f"{city} missing gfs_seamless"
        assert "ecmwf_ifs025" in models, f"{city} missing ecmwf_ifs025"

    @pytest.mark.parametrize("city", config.CITIES.keys())
    def test_lat_lon_are_numeric(self, city):
        cfg = config.CITIES[city]
        assert isinstance(cfg["lat"], (int, float))
        assert isinstance(cfg["lon"], (int, float))
        assert -90 <= cfg["lat"] <= 90
        assert -180 <= cfg["lon"] <= 180


# =====================================================================
# 2. Market title parsing
# =====================================================================


class TestMarketTitleParsing:
    """Test regex patterns and parse functions from market_collector."""

    def test_parse_fahrenheit_title_nyc(self):
        # The regex (.+?) on (.+)\? captures city and everything after "on "
        title = "Will the highest temperature in New York City on March 10?"
        match = TITLE_PATTERN.search(title)
        assert match is not None
        assert match.group(1).strip() == "New York City"
        assert match.group(2).strip() == "March 10"

    def test_parse_event_meta_nyc(self):
        event = {"title": "Will the highest temperature in New York City on March 10?"}
        with patch("collectors.market_collector.datetime") as mock_dt:
            mock_now = datetime(2026, 3, 10, 12, 0, 0, tzinfo=timezone.utc)
            mock_dt.now.return_value = mock_now
            mock_dt.strptime = datetime.strptime
            city, market_date = parse_event_meta(event)
        assert city == "New York City"
        assert market_date == "2026-03-10"

    def test_parse_celsius_title_london(self):
        title = "Will the highest temperature in London on March 12 be between 10-11°C...?"
        match = TITLE_PATTERN.search(title)
        assert match is not None
        assert match.group(1).strip() == "London"

    def test_parse_celsius_title_tokyo(self):
        title = "Will the highest temperature in Tokyo on April 1 be between 18-19°C...?"
        match = TITLE_PATTERN.search(title)
        assert match is not None
        assert match.group(1).strip() == "Tokyo"

    def test_parse_bucket_range(self):
        assert parse_bucket_mid("56-57°F") == pytest.approx(56.5)

    def test_parse_bucket_range_celsius(self):
        assert parse_bucket_mid("10-11°C") == pytest.approx(10.5)

    def test_parse_bucket_or_below(self):
        result = parse_bucket_mid("35°F or below")
        assert result == pytest.approx(35.0)

    def test_parse_bucket_or_higher(self):
        result = parse_bucket_mid("50°F or higher")
        assert result == pytest.approx(50.0)

    def test_parse_bucket_or_above(self):
        result = parse_bucket_mid("60°F or above")
        assert result == pytest.approx(60.0)

    def test_parse_bucket_no_match(self):
        result = parse_bucket_mid("something unrelated")
        assert result is None

    def test_unknown_city_graceful(self):
        event = {"title": "Will the highest temperature in Atlantis on March 10?"}
        with patch("collectors.market_collector.datetime") as mock_dt:
            mock_now = datetime(2026, 3, 10, 12, 0, 0, tzinfo=timezone.utc)
            mock_dt.now.return_value = mock_now
            mock_dt.strptime = datetime.strptime
            city, market_date = parse_event_meta(event)
        # Should still parse without error; city is whatever the title says
        assert city == "Atlantis"
        assert market_date == "2026-03-10"

    def test_no_match_returns_none(self):
        event = {"title": "Will it rain tomorrow?"}
        city, market_date = parse_event_meta(event)
        assert city is None
        assert market_date is None


# =====================================================================
# 3. Lifecycle determination
# =====================================================================


class TestLifecycleDetermination:
    def test_d0(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        assert determine_lifecycle(today) == "D-0"

    def test_d1(self):
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
        assert determine_lifecycle(tomorrow) == "D-1"

    def test_d2_plus(self):
        future = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d")
        assert determine_lifecycle(future) == "D-2+"

    def test_resolved(self):
        past = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        assert determine_lifecycle(past) == "RESOLVED"

    def test_none_date(self):
        assert determine_lifecycle(None) is None

    def test_invalid_date(self):
        assert determine_lifecycle("not-a-date") is None


# =====================================================================
# 4. DB schema
# =====================================================================


class TestDBSchema:
    """Verify schema creates all expected tables and constraints."""

    EXPECTED_TABLES = {
        "raw_responses",
        "nwp_forecasts",
        "ensemble_forecasts",
        "station_obs_hourly",
        "station_daily",
        "market_snapshots",
        "collector_log",
        "positions",
        "exits",
        "model_calibration",
    }

    def test_init_creates_all_tables(self):
        conn = _make_in_memory_db()
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        missing = self.EXPECTED_TABLES - tables
        assert not missing, f"Missing tables: {missing}"
        conn.close()

    def test_nwp_forecasts_has_city_column(self):
        conn = _make_in_memory_db()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(nwp_forecasts)").fetchall()}
        assert "city" in cols
        conn.close()

    def test_ensemble_forecasts_has_city_column(self):
        conn = _make_in_memory_db()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(ensemble_forecasts)").fetchall()}
        assert "city" in cols
        conn.close()

    def test_market_snapshots_has_city_column(self):
        conn = _make_in_memory_db()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(market_snapshots)").fetchall()}
        assert "city" in cols
        conn.close()

    def test_nwp_unique_constraint_prevents_duplicates(self):
        conn = _make_in_memory_db()
        row = (
            "2026-03-10T12:00:00Z",
            "gfs_seamless",
            "2026-03-11",
            24,
            55.0,
            35.0,
            15.0,
            270,
            0.0,
            None,
            "NYC",
        )
        conn.execute(
            "INSERT INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
            "wind_max_mph, wind_dir_dominant, precip_sum_in, raw_response_id, city) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        conn.commit()
        # Same (fetch_ts, model, valid_date, city) should be ignored
        cur = conn.execute(
            "INSERT OR IGNORE INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
            "wind_max_mph, wind_dir_dominant, precip_sum_in, raw_response_id, city) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        conn.commit()
        assert cur.rowcount == 0
        count = conn.execute("SELECT COUNT(*) FROM nwp_forecasts").fetchone()[0]
        assert count == 1
        conn.close()

    def test_market_snapshots_unique_constraint(self):
        conn = _make_in_memory_db()
        row = (
            "2026-03-10T12:00:00Z",
            "NYC",
            "2026-03-11",
            "42-43°F",
            42.5,
            0.15,
            0.85,
            1000.0,
            "cond123",
            "tok_yes",
            "tok_no",
            "D-1",
            0,
        )
        conn.execute(
            "INSERT INTO market_snapshots "
            "(fetch_ts, city, market_date, bucket_label, bucket_mid_f, yes_price, "
            "no_price, volume, condition_id, clob_token_yes, clob_token_no, "
            "lifecycle, is_favorite) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        conn.commit()
        # Duplicate should be ignored
        cur = conn.execute(
            "INSERT OR IGNORE INTO market_snapshots "
            "(fetch_ts, city, market_date, bucket_label, bucket_mid_f, yes_price, "
            "no_price, volume, condition_id, clob_token_yes, clob_token_no, "
            "lifecycle, is_favorite) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        conn.commit()
        assert cur.rowcount == 0
        count = conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0]
        assert count == 1
        conn.close()

    def test_station_obs_hourly_unique_constraint(self):
        conn = _make_in_memory_db()
        row = (
            "KLGA",
            "2026-03-10T14:00:00",
            55.0,
            40.0,
            270,
            10.0,
            None,
            1013.0,
            10.0,
            "CLR",
            None,
            "iem",
        )
        conn.execute(
            "INSERT INTO station_obs_hourly "
            "(station, obs_time, temp_f, dewpoint_f, wind_dir, wind_speed_kt, "
            "wind_gust_kt, pressure_mb, visibility_mi, sky_condition, "
            "precip_1hr_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        conn.commit()
        cur = conn.execute(
            "INSERT OR IGNORE INTO station_obs_hourly "
            "(station, obs_time, temp_f, dewpoint_f, wind_dir, wind_speed_kt, "
            "wind_gust_kt, pressure_mb, visibility_mi, sky_condition, "
            "precip_1hr_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        conn.commit()
        assert cur.rowcount == 0
        conn.close()

    def test_nwp_allows_different_cities_same_key(self):
        """Same (fetch_ts, model, valid_date) but different city should both insert."""
        conn = _make_in_memory_db()
        base = (
            "2026-03-10T12:00:00Z",
            "gfs_seamless",
            "2026-03-11",
            24,
            55.0,
            35.0,
            15.0,
            270,
            0.0,
            None,
        )
        conn.execute(
            "INSERT INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
            "wind_max_mph, wind_dir_dominant, precip_sum_in, raw_response_id, city) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'NYC')",
            base,
        )
        conn.execute(
            "INSERT INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
            "wind_max_mph, wind_dir_dominant, precip_sum_in, raw_response_id, city) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'London')",
            base,
        )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM nwp_forecasts").fetchone()[0]
        assert count == 2
        conn.close()


# =====================================================================
# 5. Scheduler job configuration
# =====================================================================


class TestSchedulerConfig:
    """Verify scheduler defines all expected jobs with reasonable intervals."""

    def _get_scheduler_source(self):
        scheduler_path = Path(__file__).resolve().parents[1] / "scheduler.py"
        return scheduler_path.read_text()

    def test_forecasts_job_exists(self):
        src = self._get_scheduler_source()
        assert 'id="forecasts"' in src

    def test_ensembles_job_exists(self):
        src = self._get_scheduler_source()
        assert 'id="ensembles"' in src

    def test_stations_job_exists(self):
        src = self._get_scheduler_source()
        assert 'id="stations"' in src

    def test_markets_job_exists(self):
        src = self._get_scheduler_source()
        assert 'id="markets"' in src

    def test_v1_autoexec_replaced_by_v2_contract(self):
        src = self._get_scheduler_source()
        assert 'id="autoexec"' not in src
        assert 'id="autoexec_unified"' in src
        assert "DISABLED (V2 handles)" in src

    def test_d0_fast_job_exists(self):
        src = self._get_scheduler_source()
        assert 'id="d0_fast"' in src

    def test_hrrr_morning_job_exists(self):
        src = self._get_scheduler_source()
        assert 'id="hrrr_morning"' in src

    def test_forecasts_interval_reasonable(self):
        """Forecasts should run every 60 minutes."""
        src = self._get_scheduler_source()
        assert "collect_forecasts" in src
        assert "minutes=60" in src

    def test_stations_interval_reasonable(self):
        """Stations should run every 15 minutes."""
        src = self._get_scheduler_source()
        assert "collect_stations" in src
        assert "minutes=15" in src

    def test_markets_interval_reasonable(self):
        """Markets should run every 3 minutes."""
        src = self._get_scheduler_source()
        assert "collect_markets" in src
        assert "minutes=3" in src

    def test_ensembles_interval_reasonable(self):
        """Ensembles should run every 6 hours."""
        src = self._get_scheduler_source()
        assert "collect_ensembles" in src
        assert "hours=6" in src

    def test_autoexec_interval_reasonable(self):
        """Autoexec should run every 30 minutes."""
        src = self._get_scheduler_source()
        assert "run_auto_execute" in src
        assert "minutes=30" in src

    def test_misfire_grace_time_set(self):
        src = self._get_scheduler_source()
        assert "misfire_grace_time" in src


# =====================================================================
# 6. Multi-city model initialization
# =====================================================================


class TestBayesianModelInit:
    """Test BayesianTempModel city-specific initialization (no fitting)."""

    def test_nyc_includes_hrrr(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="NYC")
        assert "ncep_hrrr_conus" in m.candidate_models

    def test_nyc_includes_nbm(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="NYC")
        assert "ncep_nbm_conus" in m.candidate_models

    def test_london_includes_ukmo_uk(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="London")
        assert "ukmo_uk_deterministic_2km" in m.candidate_models

    def test_london_includes_icon_eu(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="London")
        assert "icon_eu" in m.candidate_models

    def test_seoul_includes_kma_ldps(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="Seoul")
        assert "kma_ldps" in m.candidate_models

    def test_seoul_includes_jma_msm(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="Seoul")
        assert "jma_msm" in m.candidate_models

    def test_tokyo_includes_jma_msm(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="Tokyo")
        assert "jma_msm" in m.candidate_models

    def test_munich_includes_icon_d2(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="Munich")
        assert "icon_d2" in m.candidate_models

    def test_paris_includes_arome(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="Paris")
        assert "arome_seamless" in m.candidate_models

    def test_toronto_includes_gem_regional(self):
        from models.bayesian_temp import BayesianTempModel

        m = BayesianTempModel(city="Toronto")
        assert "gem_regional" in m.candidate_models

    def test_invalid_city_raises_valueerror(self):
        from models.bayesian_temp import BayesianTempModel

        with pytest.raises(ValueError, match="Unknown city"):
            BayesianTempModel(city="invalid")

    def test_all_cities_can_init(self):
        """Every configured city should initialize without error."""
        from models.bayesian_temp import BayesianTempModel

        for city in config.CITIES:
            m = BayesianTempModel(city=city)
            assert m.city == city
            assert len(m.candidate_models) >= 2

    def test_candidate_models_no_duplicates(self):
        from models.bayesian_temp import BayesianTempModel

        for city in config.CITIES:
            m = BayesianTempModel(city=city)
            assert len(m.candidate_models) == len(set(m.candidate_models)), (
                f"{city} has duplicate candidate models"
            )

    def test_station_matches_config(self):
        from models.bayesian_temp import BayesianTempModel

        for city in config.CITIES:
            m = BayesianTempModel(city=city)
            assert m.station == config.CITIES[city]["primary_station"]
