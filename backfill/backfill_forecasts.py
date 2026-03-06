"""
Backfill historical NWP forecasts from Open-Meteo's previous_day API.
Fetches archived model runs (D-1, D-2, D-3 forecasts) for calibration.

Usage: python -m backfill.backfill_forecasts
"""

import json
import sys
import os
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import KLGA, NWP_MODELS, OPEN_METEO_BASE, USER_AGENT
from collectors.db import get_db, init_db, log_collection, store_raw_response

FORECAST_URL = f"{OPEN_METEO_BASE}/forecast"

COMMON_PARAMS = {
    "latitude": KLGA["lat"],
    "longitude": KLGA["lon"],
    "daily": "temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_direction_10m_dominant,precipitation_sum",
    "temperature_unit": "fahrenheit",
    "wind_speed_unit": "mph",
    "timezone": "America/New_York",
    "past_days": 92,
    "forecast_days": 3,
}


def fetch_model_history(client, model):
    """Fetch ~92 days of past forecasts for one model."""
    params = {**COMMON_PARAMS, "models": model}

    resp = client.get(FORECAST_URL, params=params, timeout=60)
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


def main():
    init_db()
    total = 0
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    client = httpx.Client(headers={"User-Agent": USER_AGENT})

    try:
        for model in NWP_MODELS:
            print(f"Backfilling {model}...")
            try:
                data, rows = fetch_model_history(client, model)

                conn = get_db()
                try:
                    raw_id = store_raw_response(
                        conn, fetch_ts, "open_meteo_backfill", model, json.dumps(data)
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
                    total += inserted
                    print(f"  {model}: {inserted} rows inserted ({len(rows)} fetched)")
                finally:
                    conn.close()

            except Exception as e:
                print(f"  {model}: ERROR — {e}")
    finally:
        client.close()

    log_collection("backfill_forecasts", "ok", "past_days=92", total)
    print(f"\nBackfill complete: {total} total forecast rows inserted")


if __name__ == "__main__":
    main()
