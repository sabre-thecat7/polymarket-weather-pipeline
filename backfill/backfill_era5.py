"""
Backfill ERA5 climatology from Open-Meteo archive API.
62 years of daily high temps at KLGA for building climatological priors.

Usage: python -m backfill.backfill_era5
"""

import json
import sys
import os
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import KLGA, USER_AGENT
from collectors.db import get_db, init_db, log_collection, store_raw_response

ERA5_URL = "https://archive-api.open-meteo.com/v1/era5"

# ERA5 data goes up to ~5 days ago
PARAMS = {
    "latitude": KLGA["lat"],
    "longitude": KLGA["lon"],
    "daily": "temperature_2m_max,temperature_2m_min",
    "temperature_unit": "fahrenheit",
    "timezone": "America/New_York",
    "start_date": "1960-01-01",
    "end_date": "2024-12-31",
}


def main():
    init_db()
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    print("Fetching ERA5 climatology (1960-2024)... this may take a moment.")

    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120)
    try:
        resp = client.get(ERA5_URL, params=PARAMS)
        resp.raise_for_status()
        data = resp.json()
    finally:
        client.close()

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])

    print(f"  Received {len(dates)} days of ERA5 data")

    # Store in station_daily with source='era5' and station='KLGA_ERA5'
    rows = []
    for i, date in enumerate(dates):
        rows.append((
            "KLGA_ERA5",
            date,
            highs[i] if i < len(highs) else None,
            lows[i] if i < len(lows) else None,
            None,  # max_wind_kt
            None,  # dominant_wind_dir
            None,  # total_precip_in
            "era5",
        ))

    conn = get_db()
    try:
        raw_id = store_raw_response(
            conn, fetch_ts, "open_meteo_era5", "era5", json.dumps(data)
        )

        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_daily "
            "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
            "dominant_wind_dir, total_precip_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        inserted = cur.rowcount
        conn.commit()
        print(f"  {inserted} days inserted into station_daily")
    finally:
        conn.close()

    log_collection("backfill_era5", "ok", "1960-2024", inserted)
    print(f"\nERA5 backfill complete: {inserted} days")


if __name__ == "__main__":
    main()
