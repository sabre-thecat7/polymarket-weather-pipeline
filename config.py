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
    # Suppress httpx request logging (leaks API keys in URL query params)
    logging.getLogger("httpx").setLevel(logging.WARNING)


DB_PATH = os.path.expanduser("~/polymarket/data/weather_trading.db")

MIN_CALIBRATION_SAMPLES = 30
BANKROLL = 5_000.0  # Strategy J clean slate (was $2,500, raised Apr 6)

# ── Shared live bankroll base ─────────────────────────────────────
# V2 effective_bankroll(mode="live") reads this as the live compounding base.
# V1 autoexec.py / equity.py also still reference it for backward compat.
LIVE_BANKROLL_START = 2_500.0  # $2.5K, top-8 live scale-up (was $1K)
LIVE_COMPOUNDING = True
LIVE_MAX_EXPOSURE = 0.80
LIVE_DAILY_LOSS_PCT = 0.08
LIVE_MAX_LEAD_HOURS = 24
LIVE_EXCLUDED_CITIES = set()  # All 10 live cities enabled (was {"Hong Kong"})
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
            "icon_eu",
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
            "icon_eu",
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
    # ── New cities (2026-03-24) — T3 evaluation, trade_enabled=True ──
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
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
        "trade_enabled": True,  # enabled 2026-03-24
        "stations": {},
    },
    # ── New cities onboarded 2026-03-29 ────────────────────────────
    "Istanbul": {
        "lat": 41.2753,
        "lon": 28.7519,
        "tz": "Europe/Istanbul",
        "temperature_unit": "celsius",
        "primary_station": "LTBA",  # Ataturk Airport — WU resolution source (LTFM not in WU)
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
            "icon_eu",  # European regional ~7km (best short-range for this region)
            "metno_seamless",  # MET Norway global
            "gfs_graphcast025",  # AI model
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,  # onboarded 2026-03-29, T3
        "stations": {},
    },
    "Mexico City": {
        "lat": 19.4326,
        "lon": -99.1332,
        "tz": "America/Mexico_City",
        "temperature_unit": "celsius",
        "primary_station": "MMMX",  # Benito Juárez International Airport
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
            "metno_seamless",
            "gfs_graphcast025",
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,  # onboarded 2026-03-29, T3
        "stations": {},
    },
    # ── New city onboarded 2026-03-30 ────────────────────────────────
    "Moscow": {
        "lat": 55.7558,
        "lon": 37.6173,
        "tz": "Europe/Moscow",  # UTC+3, no DST (Russia abolished DST 2014)
        "temperature_unit": "celsius",
        "primary_station": "UUWW",  # Vnukovo Airport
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
            "icon_eu",  # European regional ~7km, covers Moscow
            "metno_seamless",  # MET Norway global
        ],
        "bias_direction": "unknown",
        "trade_enabled": True,  # onboarded 2026-03-30, T3
        "stations": {},
    },
    # ── New cities (2026-04-07) ──────────────────────────────────────
    "Amsterdam": {
        "lat": 52.31,
        "lon": 4.77,
        "tz": "Europe/Amsterdam",
        "temperature_unit": "celsius",
        "primary_station": "EHAM",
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
        "trade_enabled": True,  # onboarded 2026-04-07, T4
        "stations": {},
    },
    "Busan": {
        "lat": 35.18,
        "lon": 128.94,
        "tz": "Asia/Seoul",
        "temperature_unit": "celsius",
        "primary_station": "RKPK",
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
        "trade_enabled": True,  # onboarded 2026-04-07, T4
        "stations": {},
    },
    "Helsinki": {
        "lat": 60.32,
        "lon": 24.97,
        "tz": "Europe/Helsinki",
        "temperature_unit": "celsius",
        "primary_station": "EFHK",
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
        "trade_enabled": True,  # onboarded 2026-04-07, T4
        "stations": {},
    },
    "Jakarta": {
        "lat": -6.13,
        "lon": 106.65,
        "tz": "Asia/Jakarta",
        "temperature_unit": "celsius",
        "primary_station": "WIII",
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
        "trade_enabled": True,  # onboarded 2026-04-07, T4
        "stations": {},
    },
    "Kuala Lumpur": {
        "lat": 3.13,
        "lon": 101.55,
        "tz": "Asia/Kuala_Lumpur",
        "temperature_unit": "celsius",
        "primary_station": "WMKK",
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
        "trade_enabled": True,  # onboarded 2026-04-07, T4
        "stations": {},
    },
    "Panama City": {
        "lat": 9.07,
        "lon": -79.38,
        "tz": "America/Panama",
        "temperature_unit": "celsius",
        "primary_station": "MPTO",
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
        "trade_enabled": True,  # onboarded 2026-04-07, T4
        "stations": {},
    },
    # New cities (2026-04-19)
    "Cape Town": {
        "lat": -33.96,
        "lon": 18.60,
        "tz": "Africa/Johannesburg",
        "temperature_unit": "celsius",
        "primary_station": "FACT",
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
        "trade_enabled": True,  # onboarded 2026-04-19, T4
        "stations": {},
    },
    "Guangzhou": {
        "lat": 23.39,
        "lon": 113.30,
        "tz": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "primary_station": "ZGGG",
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
        "trade_enabled": True,  # onboarded 2026-04-19, T4
        "stations": {},
    },
    "Jeddah": {
        "lat": 21.68,
        "lon": 39.16,
        "tz": "Asia/Riyadh",
        "temperature_unit": "celsius",
        "primary_station": "OEJN",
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
        "trade_enabled": True,  # onboarded 2026-04-19, T4
        "stations": {},
    },
    "Karachi": {
        "lat": 24.91,
        "lon": 67.16,
        "tz": "Asia/Karachi",
        "temperature_unit": "celsius",
        "primary_station": "OPKC",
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
        "trade_enabled": True,  # onboarded 2026-04-19, T4
        "stations": {},
    },
    "Lagos": {
        "lat": 6.58,
        "lon": 3.32,
        "tz": "Africa/Lagos",
        "temperature_unit": "celsius",
        "primary_station": "DNMM",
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
        "trade_enabled": True,  # onboarded 2026-04-19, T4
        "stations": {},
    },
    "Manila": {
        "lat": 14.51,
        "lon": 121.02,
        "tz": "Asia/Manila",
        "temperature_unit": "celsius",
        "primary_station": "RPLL",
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
        "trade_enabled": True,  # onboarded 2026-04-19, T4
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


# Open-Meteo Professional API (€99/month, unlimited calls, commercial license)
# 3-layer resolution: env var → .env file → macOS Keychain
def _get_open_meteo_key() -> str:
    key = os.environ.get("OPEN_METEO_API_KEY", "")
    if key:
        return key
    try:
        import subprocess

        result = subprocess.run(
            ["security", "find-generic-password", "-s", "openmeteo", "-a", "apikey", "-w"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return ""


OPEN_METEO_API_KEY = _get_open_meteo_key()
# Customer URLs for paid tier (higher reliability, no rate limits)
_OM_PREFIX = "customer-" if OPEN_METEO_API_KEY else ""
OPEN_METEO_BASE = f"https://{_OM_PREFIX}api.open-meteo.com/v1"
OPEN_METEO_ENSEMBLE_BASE = f"https://{_OM_PREFIX}ensemble-api.open-meteo.com/v1"
OPEN_METEO_ARCHIVE_BASE = f"https://{_OM_PREFIX}archive-api.open-meteo.com/v1"
OPEN_METEO_HISTORICAL_FORECAST_BASE = (
    f"https://{_OM_PREFIX}historical-forecast-api.open-meteo.com/v1"
)
OPEN_METEO_PREVIOUS_RUNS_BASE = f"https://{_OM_PREFIX}previous-runs-api.open-meteo.com/v1"
IEM_BASE = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
NWS_BASE = "https://api.weather.gov"
GAMMA_API = "https://gamma-api.polymarket.com"

# ── City allocation weights (% of bankroll per city) ──────────────────
# Derived from walk-forward D-0 backtest (2026-03-12, 7113 predictions).
# Tiers based on hit rate + MAE. Sum = 1.00.
CITY_ALLOCATIONS = {
    # Rebalanced 2026-04-07 (44 cities, sum=1.00). Tiers: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3%.
    # Trimmed losing cities (London, Paris, Miami, Chicago, Munich) and Singapore.
    # T2 — High conviction
    "Shanghai": 0.06,  # PF 5.33, +$423 V2 P&L
    "London": 0.02,  # PF 0.15 — kill candidate, trimmed for new cities
    "Paris": 0.02,  # PF 0.29 — kill candidate, trimmed for new cities
    "Dallas": 0.05,  # PF 3.13, +$246 V2 P&L
    "NYC": 0.05,  # PF 1.43, +$134 V2 P&L
    # T3 — Standard
    "Hong Kong": 0.04,  # PF 4.48, +$264 V2 P&L
    "Toronto": 0.03,  # PF 2.23, +$142 V2 P&L
    "Chicago": 0.01,  # PF 0.60, trimmed for new cities
    "Munich": 0.02,  # PF 0.54, trimmed from 0.03
    "Tel Aviv": 0.03,  # PF 2.94, +$80 V2 P&L
    "Miami": 0.01,  # PF 0.18 — kill candidate, trimmed for new cities
    "Istanbul": 0.03,  # 100% backtest HR, 12 models, T3
    "Mexico City": 0.03,  # 100% backtest HR, 11 models, T3
    "Moscow": 0.03,  # 100% backtest HR, 12 models, T3 — new 2026-03-30
    # T4 — Light / evaluation
    "Lucknow": 0.02,
    "Ankara": 0.02,
    "Tokyo": 0.02,
    "Seoul": 0.02,
    "Sao Paulo": 0.02,
    "Wellington": 0.02,
    "Buenos Aires": 0.02,
    "Seattle": 0.02,
    "Madrid": 0.02,
    "Milan": 0.02,
    "Taipei": 0.02,
    "Warsaw": 0.02,
    "Austin": 0.02,  # new US, 93 samples, model maturing
    "Denver": 0.02,  # new US, 98 samples
    "Houston": 0.02,  # new US, 97 samples
    "Los Angeles": 0.02,  # new US, 98 samples
    "San Francisco": 0.02,  # new US, 98 samples
    "Beijing": 0.02,
    "Chengdu": 0.02,
    "Chongqing": 0.02,
    "Shenzhen": 0.02,
    "Wuhan": 0.02,
    "Singapore": 0.005,  # PF -10%, near-kill — no change
    "Atlanta": 0.005,  # watchlist, near-kill — no change
    # New cities (2026-04-07)
    "Amsterdam": 0.01,  # new INTL, T4, onboarded 2026-04-07
    "Busan": 0.01,  # new INTL, T4, onboarded 2026-04-07
    "Helsinki": 0.01,  # new INTL, T4, onboarded 2026-04-07
    "Jakarta": 0.01,  # new INTL, T4, onboarded 2026-04-07
    "Kuala Lumpur": 0.01,  # new INTL, T4, onboarded 2026-04-07
    "Panama City": 0.01,  # new INTL, T4, onboarded 2026-04-07
    # New cities (2026-04-19)
    "Cape Town": 0.01,  # new INTL, T4, onboarded 2026-04-19
    "Guangzhou": 0.01,  # new INTL, T4, onboarded 2026-04-19
    "Jeddah": 0.01,  # new INTL, T4, onboarded 2026-04-19
    "Karachi": 0.01,  # new INTL, T4, onboarded 2026-04-19
    "Lagos": 0.01,  # new INTL, T4, onboarded 2026-04-19
    "Manila": 0.01,  # new INTL, T4, onboarded 2026-04-19
}

# ── Hemisphere classification (seasonal bias correction) ─────────
# NH: spring equinox Mar 20 (day 79), SH: Sep 20 (day 263), EQ: no shift
HEMISPHERE = {
    "NH": [
        "Ankara",
        "Atlanta",
        "Austin",
        "Beijing",
        "Chengdu",
        "Chicago",
        "Chongqing",
        "Dallas",
        "Denver",
        "Hong Kong",
        "Houston",
        "London",
        "Los Angeles",
        "Lucknow",
        "Madrid",
        "Miami",
        "Milan",
        "Munich",
        "NYC",
        "Paris",
        "San Francisco",
        "Seattle",
        "Seoul",
        "Shanghai",
        "Shenzhen",
        "Taipei",
        "Tel Aviv",
        "Tokyo",
        "Toronto",
        "Warsaw",
        "Wuhan",
        "Istanbul",
        "Mexico City",
        "Moscow",
        "Amsterdam",
        "Busan",
        "Helsinki",
        "Kuala Lumpur",
        "Panama City",
        "Guangzhou",
        "Jeddah",
        "Karachi",
        "Lagos",
        "Manila",
    ],
    "SH": ["Buenos Aires", "Cape Town", "Jakarta", "Sao Paulo", "Wellington"],
    "EQ": ["Singapore"],
}
# Derived lookup: city → hemisphere
CITY_HEMISPHERE = {}
for _hemi, _hemi_cities in HEMISPHERE.items():
    for _c in _hemi_cities:
        CITY_HEMISPHERE[_c] = _hemi

USER_AGENT = "PolymarketWeatherBot/3.0"

# ── Weather Underground API (resolution source) ─────────────────────
WU_TRAIN_ENABLED = True  # Train model against WU actuals (matches Polymarket resolution)

# ── XGBoost Confidence Filter (V1 — superseded by Strategy G contrarian signal) ──
XGB_CONFIDENCE_ENABLED = False  # Kept for signals.py backward compat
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
    # New cities (2026-03-29)
    "LTBA": "TR",  # Istanbul Ataturk (WU resolution source — LTFM not in WU)
    "MMMX": "MX",  # Mexico City Benito Juárez
    "UUWW": "RU",  # Moscow Vnukovo
    # New cities (2026-04-07)
    "EHAM": "NL",  # Amsterdam Schiphol
    "RKPK": "KR",  # Busan Gimhae
    "EFHK": "FI",  # Helsinki Vantaa
    "WIII": "ID",  # Jakarta Soekarno-Hatta
    "WMKK": "MY",  # Kuala Lumpur KLIA
    "MPTO": "PA",  # Panama City Tocumen
    # New cities (2026-04-19)
    "FACT": "ZA",  # Cape Town International
    "ZGGG": "CN",  # Guangzhou Baiyun
    "OEJN": "SA",  # Jeddah King Abdulaziz
    "OPKC": "PK",  # Karachi Jinnah
    "DNMM": "NG",  # Lagos Murtala Muhammed
    "RPLL": "PH",  # Manila Ninoy Aquino
}


def is_celsius_city(city: str) -> bool:
    """Return True if this city uses °C (international markets)."""
    return CITIES.get(city, {}).get("temperature_unit") == "celsius"


# Re-export from utils.py for backward compatibility.
# New code should import directly from utils.
from utils import c_to_f as _c_to_f  # noqa: E402, F401
from utils import f_to_c as _f_to_c  # noqa: E402, F401
