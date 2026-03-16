"""
Collect NWP point forecasts from Open-Meteo for all configured cities.
Models: GFS, ECMWF, HRRR, NBM — all fetched hourly.
"""

import json
import logging
import os
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import fetch_with_retry, log_collection, open_db, store_raw_response
from config import CITIES, NWP_MODELS, OPEN_METEO_BASE, USER_AGENT, _c_to_f

log = logging.getLogger(__name__)

FORECAST_URL = f"{OPEN_METEO_BASE}/forecast"


def _compute_lead_hours(fetch_dt, valid_date_str, tz_name):
    """Compute lead hours from fetch time to noon local of the valid date."""
    tz = ZoneInfo(tz_name)
    valid_noon = datetime.strptime(valid_date_str, "%Y-%m-%d").replace(hour=12, tzinfo=tz)
    delta_hours = (valid_noon - fetch_dt.astimezone(tz)).total_seconds() / 3600
    return max(0, round(delta_hours))


_FULL_DAILY = "temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_direction_10m_dominant,precipitation_sum,shortwave_radiation_sum,sunshine_duration,precipitation_hours,wind_gusts_10m_max,et0_fao_evapotranspiration"
_TEMP_ONLY_DAILY = "temperature_2m_max,temperature_2m_min"

# Regional models that don't support full daily parameter set
_TEMP_ONLY_MODELS = {
    "ukmo_uk_deterministic_2km",
    "icon_d2",
    "arome_seamless",
    "arome_france",
    "knmi_harmonie_arome_europe",
}


def fetch_model(client, model, city_cfg, fetch_dt):
    """Fetch forecast for a single model + city. Returns (data_dict, rows)."""
    daily_params = _TEMP_ONLY_DAILY if model in _TEMP_ONLY_MODELS else _FULL_DAILY
    native_unit = city_cfg.get("temperature_unit", "fahrenheit")
    params = {
        "latitude": city_cfg["lat"],
        "longitude": city_cfg["lon"],
        "daily": daily_params,
        "temperature_unit": native_unit,
        "wind_speed_unit": "mph",
        "timezone": city_cfg["tz"],
        "forecast_days": 3,
        "models": model,
    }

    resp = fetch_with_retry(client, FORECAST_URL, params=params, timeout=30)
    data = resp.json()

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])
    winds = daily.get("wind_speed_10m_max", [])
    wind_dirs = daily.get("wind_direction_10m_dominant", [])
    precips = daily.get("precipitation_sum", [])
    shortwave = daily.get("shortwave_radiation_sum", [])
    sunshine = daily.get("sunshine_duration", [])
    precip_hrs = daily.get("precipitation_hours", [])
    gusts = daily.get("wind_gusts_10m_max", [])
    et0 = daily.get("et0_fao_evapotranspiration", [])

    is_celsius = native_unit == "celsius"
    rows = []
    for i, date in enumerate(dates):
        raw_high = highs[i] if i < len(highs) else None
        raw_low = lows[i] if i < len(lows) else None
        rows.append(
            {
                "valid_date": date,
                "lead_hours": _compute_lead_hours(fetch_dt, date, city_cfg["tz"]),
                # °F column: native for US, converted for international
                "high_f": _c_to_f(raw_high) if is_celsius and raw_high is not None else raw_high,
                "low_f": _c_to_f(raw_low) if is_celsius and raw_low is not None else raw_low,
                # °C column: native for international, None for US
                "high_c": raw_high if is_celsius else None,
                "low_c": raw_low if is_celsius else None,
                "wind_max_mph": winds[i] if i < len(winds) else None,
                "wind_dir_dominant": wind_dirs[i] if i < len(wind_dirs) else None,
                "precip_sum_in": precips[i] if i < len(precips) else None,
                "shortwave_radiation_sum": shortwave[i] if i < len(shortwave) else None,
                "sunshine_hours": (sunshine[i] / 3600.0)
                if i < len(sunshine) and sunshine[i] is not None
                else None,
                "precip_hours": precip_hrs[i] if i < len(precip_hrs) else None,
                "wind_gust_mph": gusts[i] if i < len(gusts) else None,
                "et0_mm": et0[i] if i < len(et0) else None,
            }
        )

    return data, rows


def collect_forecasts():
    """Fetch all NWP models for all cities and insert into nwp_forecasts."""
    total_inserted = 0
    errors = []
    fetch_dt = datetime.now(timezone.utc)
    fetch_ts = fetch_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    with httpx.Client(headers={"User-Agent": USER_AGENT}) as client:
        for city_name, city_cfg in CITIES.items():
            models = city_cfg.get("nwp_models", NWP_MODELS)
            for model in models:
                try:
                    data, rows = fetch_model(client, model, city_cfg, fetch_dt)

                    with open_db() as conn:
                        raw_id = store_raw_response(
                            conn,
                            fetch_ts,
                            "open_meteo_forecast",
                            f"{model}_{city_name}",
                            json.dumps(data),
                        )
                        cur = conn.executemany(
                            "INSERT OR IGNORE INTO nwp_forecasts "
                            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
                            "wind_max_mph, wind_dir_dominant, precip_sum_in, "
                            "raw_response_id, city, high_c, low_c, "
                            "shortwave_radiation_sum, sunshine_hours, precip_hours, "
                            "wind_gust_mph, et0_mm) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            [
                                (
                                    fetch_ts,
                                    model,
                                    r["valid_date"],
                                    r["lead_hours"],
                                    r["high_f"],
                                    r["low_f"],
                                    r["wind_max_mph"],
                                    r["wind_dir_dominant"],
                                    r["precip_sum_in"],
                                    raw_id,
                                    city_name,
                                    r["high_c"],
                                    r["low_c"],
                                    r["shortwave_radiation_sum"],
                                    r["sunshine_hours"],
                                    r["precip_hours"],
                                    r["wind_gust_mph"],
                                    r["et0_mm"],
                                )
                                for r in rows
                            ],
                        )
                        inserted = cur.rowcount
                        conn.commit()
                        total_inserted += inserted
                        if inserted:
                            log.info("%s/%s: %d rows", city_name, model, inserted)

                except Exception as e:
                    errors.append(f"{city_name}/{model}: {e}")
                    log.error("%s/%s: %s", city_name, model, e)

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("forecast", status, msg, total_inserted)
    log.info(
        "Forecast collection done: %d rows (%d cities), status=%s",
        total_inserted,
        len(CITIES),
        status,
    )
    return total_inserted


if __name__ == "__main__":
    from config import setup_logging

    setup_logging()
    collect_forecasts()
