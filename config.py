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

KLGA = {"lat": 40.7731, "lon": -73.8712}

STATIONS = {
    "KLGA": {"lat": 40.7731, "lon": -73.8712, "iem_id": "LGA", "role": "primary"},
    "KEWR": {"lat": 40.6895, "lon": -74.1745, "iem_id": "EWR", "role": "crosscheck"},
    "KJFK": {"lat": 40.6413, "lon": -73.7781, "iem_id": "JFK", "role": "crosscheck"},
    "KNYC": {"lat": 40.7789, "lon": -73.9692, "iem_id": "NYC", "role": "urban_heat"},
    "KTEB": {"lat": 40.8501, "lon": -74.0608, "iem_id": "TEB", "role": "crosscheck"},
    "KPHL": {"lat": 39.8721, "lon": -75.2411, "iem_id": "PHL", "role": "upstream_warm"},
    "KALB": {"lat": 42.7483, "lon": -73.8014, "iem_id": "ALB", "role": "upstream_cold"},
    "KISP": {"lat": 40.7952, "lon": -73.1002, "iem_id": "ISP", "role": "coastal"},
}

NWP_MODELS = ["gfs_seamless", "ecmwf_ifs025", "ncep_nbm_conus"]
ENSEMBLE_MODELS = ["gfs_seamless", "ecmwf_ifs025"]

OPEN_METEO_BASE = "https://api.open-meteo.com/v1"
IEM_BASE = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
NWS_BASE = "https://api.weather.gov"
GAMMA_API = "https://gamma-api.polymarket.com"

USER_AGENT = "PolymarketWeatherBot/3.0"
