"""Shared constants for the weather data pipeline."""

import logging
import os


def setup_logging(level=logging.INFO):
    """Configure structured logging for the pipeline."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


DB_PATH = os.path.expanduser("~/polymarket/data/weather_trading.db")

MIN_CALIBRATION_SAMPLES = 30
BANKROLL = 1_000.0

# ── Live trading pilot ─────────────────────────────────────────────
LIVE_BANKROLL_START = 4000.0
LIVE_COMPOUNDING = True
LIVE_MAX_EXPOSURE = 0.80
LIVE_DAILY_LOSS_PCT = 0.08  # 8% of current equity
LIVE_MAX_LEAD_HOURS = 24  # D-0 + D-1 only
LIVE_EXCLUDED_CITIES = {
    "Hong Kong",
    "Madrid",
    "Milan",
    "Taipei",
    "Warsaw",
}  # HK: no live market; new cities: unvalidated
LIVE_AVOID_HOURS_ET = [11, 15, 17, 23]  # Skip live signal gen at these ET hours (PF < 1.0)

# Hours-to-peak gate: block orders placed too close to peak temperature.
# Peak temp occurs ~13-16h local; we use 15:00 local as default.
# INTL D-0 loses -$3,836 when placed < 6h before peak (market already knows outcome).
# US is profitable even after peak (lotto edge), so no gate needed.
INTL_MIN_HOURS_TO_PEAK = 6  # Block INTL orders < 6h before peak temp
US_MIN_HOURS_TO_PEAK = 0  # No gate for US (profitable across all hours)
DEFAULT_PEAK_HOUR_LOCAL = 15  # 3 PM local — observed range is 13-16h

# Intraday position management
INTRADAY_NO_FLOOR_EXIT = False  # Disabled: simulation shows NO_floor exits are -EV

# ── City configurations ──────────────────────────────────────────────
# Each city has a primary station (for model verification), coordinates
# (for NWP point forecasts), timezone, IEM network, and crosscheck stations.

CITIES = {
    "NYC": {
        "lat": 40.7731,
        "lon": -73.8712,
        "tz": "America/New_York",
        "temperature_unit": "fahrenheit",
        "primary_station": "KLGA",
        "iem_network": "NY_ASOS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "warm",
        "trade_enabled": True,
        "stations": {
            "KLGA": {"iem_id": "LGA", "role": "primary"},
            "KEWR": {"iem_id": "EWR", "role": "crosscheck", "iem_network": "NJ_ASOS"},
            "KJFK": {"iem_id": "JFK", "role": "crosscheck"},
            "KNYC": {"iem_id": "NYC", "role": "urban_heat"},
            "KTEB": {"iem_id": "TEB", "role": "crosscheck", "iem_network": "NJ_ASOS"},
        },
    },
    "Chicago": {
        "lat": 41.9742,
        "lon": -87.9073,
        "tz": "America/Chicago",
        "temperature_unit": "fahrenheit",
        "primary_station": "KORD",
        "iem_network": "IL_ASOS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "warm",
        "trade_enabled": True,
        "stations": {
            "KORD": {"iem_id": "ORD", "role": "primary"},
            "KMDW": {"iem_id": "MDW", "role": "crosscheck"},
        },
    },
    "Dallas": {
        "lat": 32.8471,
        "lon": -96.8518,
        "tz": "America/Chicago",
        "temperature_unit": "fahrenheit",
        "primary_station": "KDAL",
        "iem_network": "TX_ASOS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "warm",
        "trade_enabled": True,
        "stations": {
            "KDAL": {"iem_id": "DAL", "role": "primary"},
            "KDFW": {"iem_id": "DFW", "role": "crosscheck"},
        },
    },
    "Miami": {
        "lat": 25.7959,
        "lon": -80.2870,
        "tz": "America/New_York",
        "temperature_unit": "fahrenheit",
        "primary_station": "KMIA",
        "iem_network": "FL_ASOS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "warm",
        "trade_enabled": True,
        "stations": {
            "KMIA": {"iem_id": "MIA", "role": "primary"},
            "KFLL": {"iem_id": "FLL", "role": "crosscheck"},
        },
    },
    "Atlanta": {
        "lat": 33.6407,
        "lon": -84.4277,
        "tz": "America/New_York",
        "temperature_unit": "fahrenheit",
        "primary_station": "KATL",
        "iem_network": "GA_ASOS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "warm",
        "trade_enabled": True,
        "stations": {
            "KATL": {"iem_id": "ATL", "role": "primary"},
            "KPDK": {"iem_id": "PDK", "role": "crosscheck"},
        },
    },
    "Seattle": {
        "lat": 47.4502,
        "lon": -122.3088,
        "tz": "America/Los_Angeles",
        "temperature_unit": "fahrenheit",
        "primary_station": "KSEA",
        "iem_network": "WA_ASOS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "warm",
        "trade_enabled": True,
        "stations": {
            "KSEA": {"iem_id": "SEA", "role": "primary"},
            "KBFI": {"iem_id": "BFI", "role": "crosscheck"},
        },
    },
    # ── International cities (Open-Meteo forecasts only, no IEM stations) ──
    "Toronto": {
        "lat": 43.6777,
        "lon": -79.6248,
        "tz": "America/Toronto",
        "temperature_unit": "celsius",
        "primary_station": "CYYZ",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gem_regional",
            "gem_hrdps_continental",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "London": {
        "lat": 51.5053,
        "lon": 0.0553,
        "tz": "Europe/London",
        "temperature_unit": "celsius",
        "primary_station": "EGLC",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "icon_eu",
            "ukmo_uk_deterministic_2km",
            "knmi_harmonie_arome_europe",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {
            "EGLC": {"role": "primary"},
            "EGLL": {"role": "era5"},
        },
    },
    "Paris": {
        "lat": 49.0097,
        "lon": 2.5479,
        "tz": "Europe/Paris",
        "temperature_unit": "celsius",
        "primary_station": "LFPG",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "icon_eu",
            "arome_seamless",
            "knmi_harmonie_arome_europe",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Munich": {
        "lat": 48.3537,
        "lon": 11.7750,
        "tz": "Europe/Berlin",
        "temperature_unit": "celsius",
        "primary_station": "EDDM",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "icon_eu",
            "icon_d2",
            "knmi_harmonie_arome_europe",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Seoul": {
        "lat": 37.4602,
        "lon": 126.4407,
        "tz": "Asia/Seoul",
        "temperature_unit": "celsius",
        "primary_station": "RKSI",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "kma_ldps",
            "jma_msm",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {
            "RKSI": {"role": "primary"},
            "RKSS": {"role": "era5"},
        },
    },
    "Tokyo": {
        "lat": 35.5523,
        "lon": 139.7798,
        "tz": "Asia/Tokyo",
        "temperature_unit": "celsius",
        "primary_station": "RJTT",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "jma_msm",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Tel Aviv": {
        "lat": 32.0114,
        "lon": 34.8867,
        "tz": "Asia/Jerusalem",
        "temperature_unit": "celsius",
        "primary_station": "LLBG",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Ankara": {
        "lat": 40.1281,
        "lon": 32.9951,
        "tz": "Europe/Istanbul",
        "temperature_unit": "celsius",
        "primary_station": "LTAC",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Lucknow": {
        "lat": 26.7606,
        "lon": 80.8893,
        "tz": "Asia/Kolkata",
        "temperature_unit": "celsius",
        "primary_station": "VILK",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Buenos Aires": {
        "lat": -34.8222,
        "lon": -58.5358,
        "tz": "America/Argentina/Buenos_Aires",
        "temperature_unit": "celsius",
        "primary_station": "SAEZ",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Sao Paulo": {
        "lat": -23.4356,
        "lon": -46.4731,
        "tz": "America/Sao_Paulo",
        "temperature_unit": "celsius",
        "primary_station": "SBGR",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Wellington": {
        "lat": -41.3272,
        "lon": 174.8046,
        "tz": "Pacific/Auckland",
        "temperature_unit": "celsius",
        "primary_station": "NZWN",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Singapore": {
        "lat": 1.3502,
        "lon": 103.9945,
        "tz": "Asia/Singapore",
        "temperature_unit": "celsius",
        "primary_station": "WSSS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Shanghai": {
        "lat": 31.1434,
        "lon": 121.8052,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZSPD",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "jma_msm",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Hong Kong": {
        "lat": 22.3080,
        "lon": 113.9185,
        "tz": "Asia/Hong_Kong",
        "temperature_unit": "celsius",
        "primary_station": "VHHH",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Madrid": {
        "lat": 40.4168,
        "lon": -3.7038,
        "tz": "Europe/Madrid",
        "temperature_unit": "celsius",
        "primary_station": "LEMD",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
            "icon_eu",
            "arome_seamless",
            "metno_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Milan": {
        "lat": 45.4642,
        "lon": 9.1900,
        "tz": "Europe/Rome",
        "temperature_unit": "celsius",
        "primary_station": "LIMC",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
            "icon_eu",
            "icon_d2",
            "arome_seamless",
            "knmi_harmonie_arome_europe",
            "ukmo_uk_deterministic_2km",
            "metno_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Taipei": {
        "lat": 25.0330,
        "lon": 121.5654,
        "tz": "Asia/Taipei",
        "temperature_unit": "celsius",
        "primary_station": "RCTP",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
            "metno_seamless",
            "jma_msm",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    "Warsaw": {
        "lat": 52.2297,
        "lon": 21.0122,
        "tz": "Europe/Warsaw",
        "temperature_unit": "celsius",
        "primary_station": "EPWA",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
            "gfs_graphcast025",
            "icon_eu",
            "knmi_harmonie_arome_europe",
            "metno_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {},
    },
    # ── New cities (2026-03-23) — data collection only, trade_enabled=False ──
    "Austin": {
        "lat": 30.2672,
        "lon": -97.7431,
        "tz": "America/Chicago",
        "temperature_unit": "fahrenheit",
        "primary_station": "KAUS",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {"KAUS": {"iem_id": "AUS", "network": "TX_ASOS", "role": "primary"}},
    },
    "Denver": {
        "lat": 39.7392,
        "lon": -104.9903,
        "tz": "America/Denver",
        "temperature_unit": "fahrenheit",
        "primary_station": "KDEN",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {"KDEN": {"iem_id": "DEN", "network": "CO_ASOS", "role": "primary"}},
    },
    "Houston": {
        "lat": 29.7604,
        "lon": -95.3698,
        "tz": "America/Chicago",
        "temperature_unit": "fahrenheit",
        "primary_station": "KIAH",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {"KIAH": {"iem_id": "IAH", "network": "TX_ASOS", "role": "primary"}},
    },
    "Los Angeles": {
        "lat": 34.0522,
        "lon": -118.2437,
        "tz": "America/Los_Angeles",
        "temperature_unit": "fahrenheit",
        "primary_station": "KLAX",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {"KLAX": {"iem_id": "LAX", "network": "CA_ASOS", "role": "primary"}},
    },
    "San Francisco": {
        "lat": 37.7749,
        "lon": -122.4194,
        "tz": "America/Los_Angeles",
        "temperature_unit": "fahrenheit",
        "primary_station": "KSFO",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "ncep_nbm_conus",
            "ncep_hrrr_conus",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {"KSFO": {"iem_id": "SFO", "network": "CA_ASOS", "role": "primary"}},
    },
    "Beijing": {
        "lat": 39.9042,
        "lon": 116.4074,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZBAA",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {},
    },
    "Chengdu": {
        "lat": 30.5728,
        "lon": 104.0668,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZUUU",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {},
    },
    "Chongqing": {
        "lat": 29.4316,
        "lon": 106.9123,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZUCK",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {},
    },
    "Shenzhen": {
        "lat": 22.5431,
        "lon": 114.0579,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZGSZ",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {},
    },
    "Wuhan": {
        "lat": 30.5928,
        "lon": 114.3055,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZHHH",
        "nwp_models": [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "ukmo_seamless",
            "jma_seamless",
            "kma_seamless",
            "cma_grapes_global",
            "arpege_seamless",
        ],
        "bias_direction": "unknown",
        "trade_enabled": False,
        "stations": {},
    },
}

# Backward-compatible: KLGA coordinates and flat STATIONS dict
KLGA = {"lat": CITIES["NYC"]["lat"], "lon": CITIES["NYC"]["lon"]}

# Build flat STATIONS dict from all cities (used by station_collector)
STATIONS = {}
for _city_name, _city_cfg in CITIES.items():
    for _icao, _info in _city_cfg["stations"].items():
        if _icao not in STATIONS and "iem_id" in _info:
            STATIONS[_icao] = {
                "lat": _city_cfg["lat"],
                "lon": _city_cfg["lon"],
                "iem_id": _info["iem_id"],
                "role": _info["role"],
                "city": _city_name,
                "iem_network": _info.get("iem_network", _city_cfg.get("iem_network")),
            }

# Keep NYC upstream stations that aren't tied to a specific city
for _icao, _info in {
    "KPHL": {
        "lat": 39.8721,
        "lon": -75.2411,
        "iem_id": "PHL",
        "role": "upstream_warm",
        "city": "NYC",
        "iem_network": "PA_ASOS",
    },
    "KALB": {
        "lat": 42.7483,
        "lon": -73.8014,
        "iem_id": "ALB",
        "role": "upstream_cold",
        "city": "NYC",
        "iem_network": "NY_ASOS",
    },
    "KISP": {
        "lat": 40.7952,
        "lon": -73.1002,
        "iem_id": "ISP",
        "role": "coastal",
        "city": "NYC",
        "iem_network": "NY_ASOS",
    },
}.items():
    STATIONS[_icao] = _info

NWP_MODELS = [
    "gfs_seamless",
    "ecmwf_ifs025",
    "ncep_nbm_conus",
    "ncep_hrrr_conus",
    "icon_seamless",
    "gem_seamless",
    "ukmo_seamless",
    "jma_seamless",
    "kma_seamless",
    "cma_grapes_global",
    "arpege_seamless",
]
ENSEMBLE_MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless"]

OPEN_METEO_BASE = "https://api.open-meteo.com/v1"
IEM_BASE = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
NWS_BASE = "https://api.weather.gov"
GAMMA_API = "https://gamma-api.polymarket.com"

# ── City allocation weights (% of bankroll per city) ──────────────────
# Derived from walk-forward D-0 backtest (2026-03-12, 7113 predictions).
# Tiers based on hit rate + MAE. Sum = 1.00.
CITY_ALLOCATIONS = {
    # Tier 1 — High conviction (D-0 hit ≥70% + MAE <1.0°C)
    "Shanghai": 0.08,  # 84% hit, 0.28°C MAE (limited history)
    "London": 0.08,  # 86% hit, 0.41 MAE
    "Paris": 0.08,  # 78% hit, 0.59 MAE
    "Dallas": 0.07,  # 70% hit, 0.83 MAE
    # Tier 2 — Standard (D-0 hit 65-75%)
    "Hong Kong": 0.05,  # 70% D-0 hit, 0.32°C MAE
    "Toronto": 0.05,  # 75% hit, 1.08 MAE
    "Chicago": 0.06,  # 70% hit, 1.08 MAE
    "Munich": 0.06,  # 69% hit, 0.98 MAE
    "Tel Aviv": 0.06,  # 69% hit, 0.75 MAE
    "Miami": 0.05,  # 67% hit, 0.98 MAE
    # Tier 3 — Light (D-0 hit 60-65%)
    "Lucknow": 0.03,  # 65% hit, 0.81 MAE
    "Ankara": 0.03,  # 63% hit, 0.97 MAE
    "Tokyo": 0.03,  # 63% hit, 1.18 MAE
    "Seoul": 0.03,  # 61% hit, 1.23 MAE
    "Sao Paulo": 0.03,  # 61% hit, 1.24 MAE
    "Wellington": 0.03,  # 60% hit, 0.79 MAE
    # Tier 4 — Minimal (D-0 hit <60% or new/unvalidated)
    "NYC": 0.03,  # 48% hit, 1.87 MAE — top P&L city (+$16K), raised from 0.02
    "Buenos Aires": 0.02,  # Demoted from T2: -$1,575 P&L, systematic NWP cold bias, 1W/5L
    "Atlanta": 0.01,  # 34.7% hit (below random), -$3,308 P&L. Watchlist — review at 30 days.
    "Seattle": 0.02,  # 51% hit, 1.13 MAE
    "Singapore": 0.02,  # 49% D-0 hit, tropical narrow range
    "Madrid": 0.02,  # New — 13 NWP models, European regional coverage
    "Milan": 0.02,  # New — 16 NWP models, best European coverage
    "Taipei": 0.02,  # New — 12 models, jma_msm regional
    "Warsaw": 0.02,  # New — 13 models, European regional coverage
    # ── New cities (2026-03-23) — data collection only, 0% allocation ──
    "Austin": 0.0,
    "Denver": 0.0,
    "Houston": 0.0,
    "Los Angeles": 0.0,
    "San Francisco": 0.0,
    "Beijing": 0.0,
    "Chengdu": 0.0,
    "Chongqing": 0.0,
    "Shenzhen": 0.0,
    "Wuhan": 0.0,
}

USER_AGENT = "PolymarketWeatherBot/3.0"

# ── Weather Underground API (resolution source) ─────────────────────
WU_TRAIN_ENABLED = True  # Train model against WU actuals (matches Polymarket resolution)

# ── XGBoost Confidence Filter ────────────────────────────────────────
# When True, OLS signals are sized down when XGBoost disagrees significantly.
# Uses disagreement magnitude as a position sizing modifier (not as a direct prediction).
XGB_CONFIDENCE_ENABLED = False  # Disabled: disagreement doesn't predict OLS accuracy (backtest shows reduced band has higher ROI)
WU_API_KEY = "e1f10a1e78da46f5b10a1e78da96f525"
WU_API_BASE = "https://api.weather.com/v1/location"

# ICAO → WU country code (WU URL format: {ICAO}:9:{COUNTRY})
WU_COUNTRY_CODES = {
    "KLGA": "US",
    "KORD": "US",
    "KDAL": "US",
    "KMIA": "US",
    "KATL": "US",
    "KSEA": "US",
    "CYYZ": "CA",
    "EGLC": "GB",
    "LFPG": "FR",
    "EDDM": "DE",
    "RKSI": "KR",
    "RJTT": "JP",
    "LLBG": "IL",
    "LTAC": "TR",
    "VILK": "IN",
    "SAEZ": "AR",
    "SBGR": "BR",
    "NZWN": "NZ",
    "WSSS": "SG",
    "ZSPD": "CN",
    "VHHH": "HK",
    "LEMD": "ES",
    "LIMC": "IT",
    "RCTP": "TW",
    "EPWA": "PL",
    # New US cities
    "KAUS": "US",
    "KDEN": "US",
    "KIAH": "US",
    "KLAX": "US",
    "KSFO": "US",
    # New China cities
    "ZBAA": "CN",
    "ZUUU": "CN",
    "ZUCK": "CN",
    "ZGSZ": "CN",
    "ZHHH": "CN",
}


def is_celsius_city(city: str) -> bool:
    """Return True if this city uses °C (international markets)."""
    return CITIES.get(city, {}).get("temperature_unit") == "celsius"


# Re-export from utils.py for backward compatibility.
# New code should import directly from utils.
from utils import c_to_f as _c_to_f  # noqa: E402, F401
from utils import f_to_c as _f_to_c  # noqa: E402, F401
