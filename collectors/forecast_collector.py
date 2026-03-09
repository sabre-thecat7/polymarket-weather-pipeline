"""
Collect NWP point forecasts from Open-Meteo for KLGA coordinates.
Models: GFS, ECMWF, HRRR, NBM — all fetched hourly.
"""

import json
import logging
import sys
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

ET = ZoneInfo("America/New_York")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import KLGA, NWP_MODELS, OPEN_METEO_BASE, USER_AGENT
from collectors.db import open_db, log_collection, store_raw_response, fetch_with_retry

log = logging.getLogger(__name__)

FORECAST_URL = f"{OPEN_METEO_BASE}/forecast"

COMMON_PARAMS = {
    "latitude": KLGA["lat"],
    "longitude": KLGA["lon"],
    "daily": "temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_direction_10m_dominant,precipitation_sum",
    "temperature_unit": "fahrenheit",
    "wind_speed_unit": "mph",
    "timezone": "America/New_York",
    "forecast_days": 3,
}


def _compute_lead_hours(fetch_dt, valid_date_str):
    """Compute lead hours from fetch time to noon ET of the valid date."""
    valid_noon = datetime.strptime(valid_date_str, "%Y-%m-%d").replace(
        hour=12, tzinfo=ET
    )
    delta_hours = (valid_noon - fetch_dt.astimezone(ET)).total_seconds() / 3600
    return max(0, round(delta_hours))


def fetch_model(client, model, fetch_dt):
    """Fetch forecast for a single model. Returns (data_dict, rows)."""
    params = {**COMMON_PARAMS, "models": model}

    resp = fetch_with_retry(client, FORECAST_URL, params=params, timeout=30)
    data = resp.json()

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])
    winds = daily.get("wind_speed_10m_max", [])
    wind_dirs = daily.get("wind_direction_10m_dominant", [])
    precips = daily.get("precipitation_sum", [])

    rows = []
    for i, date in enumerate(dates):
        rows.append({
            "valid_date": date,
            "lead_hours": _compute_lead_hours(fetch_dt, date),
            "high_f": highs[i] if i < len(highs) else None,
            "low_f": lows[i] if i < len(lows) else None,
            "wind_max_mph": winds[i] if i < len(winds) else None,
            "wind_dir_dominant": wind_dirs[i] if i < len(wind_dirs) else None,
            "precip_sum_in": precips[i] if i < len(precips) else None,
        })

    return data, rows


def collect_forecasts():
    """Fetch all NWP models and insert into nwp_forecasts."""
    total_inserted = 0
    errors = []
    fetch_dt = datetime.now(timezone.utc)
    fetch_ts = fetch_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    with httpx.Client(headers={"User-Agent": USER_AGENT}) as client:
        for model in NWP_MODELS:
            try:
                data, rows = fetch_model(client, model, fetch_dt)

                with open_db() as conn:
                    raw_id = store_raw_response(
                        conn, fetch_ts, "open_meteo_forecast", model, json.dumps(data)
                    )
                    cur = conn.executemany(
                        "INSERT OR IGNORE INTO nwp_forecasts "
                        "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
                        "wind_max_mph, wind_dir_dominant, precip_sum_in, raw_response_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            (fetch_ts, model, r["valid_date"], r["lead_hours"],
                             r["high_f"], r["low_f"], r["wind_max_mph"],
                             r["wind_dir_dominant"], r["precip_sum_in"], raw_id)
                            for r in rows
                        ],
                    )
                    inserted = cur.rowcount
                    conn.commit()
                    total_inserted += inserted
                    log.info("%s: %d rows inserted", model, inserted)

            except (httpx.HTTPError, ValueError, KeyError) as e:
                errors.append(f"{model}: {e}")
                log.error("%s: %s", model, e)

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("forecast", status, msg, total_inserted)
    log.info("Forecast collection done: %d rows, status=%s", total_inserted, status)
    return total_inserted


if __name__ == "__main__":
    from config import setup_logging
    setup_logging()
    collect_forecasts()
