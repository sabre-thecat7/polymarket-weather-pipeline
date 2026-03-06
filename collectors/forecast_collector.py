"""
Collect NWP point forecasts from Open-Meteo for KLGA coordinates.
Models: GFS, ECMWF, HRRR, NBM — all fetched hourly.
"""

import json
import sys
import os
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import KLGA, NWP_MODELS, OPEN_METEO_BASE, USER_AGENT
from collectors.db import get_db, log_collection, store_raw_response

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


def fetch_model(client, model):
    """Fetch forecast for a single model. Returns (data_dict, rows)."""
    params = {**COMMON_PARAMS, "models": model}

    resp = client.get(FORECAST_URL, params=params, timeout=30)
    resp.raise_for_status()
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
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    client = httpx.Client(headers={"User-Agent": USER_AGENT})

    try:
        for model in NWP_MODELS:
            try:
                data, rows = fetch_model(client, model)

                conn = get_db()
                try:
                    raw_id = store_raw_response(
                        conn, fetch_ts, "open_meteo_forecast", model, json.dumps(data)
                    )

                    cur = conn.executemany(
                        "INSERT OR IGNORE INTO nwp_forecasts "
                        "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
                        "wind_max_mph, wind_dir_dominant, precip_sum_in, raw_response_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            (fetch_ts, model, r["valid_date"], None,
                             r["high_f"], r["low_f"], r["wind_max_mph"],
                             r["wind_dir_dominant"], r["precip_sum_in"], raw_id)
                            for r in rows
                        ],
                    )
                    inserted = cur.rowcount
                    conn.commit()
                    total_inserted += inserted
                    print(f"  {model}: {inserted} rows inserted")
                finally:
                    conn.close()

            except Exception as e:
                errors.append(f"{model}: {e}")
                print(f"  {model}: ERROR — {e}")
    finally:
        client.close()

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("forecast", status, msg, total_inserted)
    print(f"Forecast collection done: {total_inserted} rows, status={status}")
    return total_inserted


if __name__ == "__main__":
    collect_forecasts()
