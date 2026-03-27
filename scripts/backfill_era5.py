"""
Backfill ERA5 climatology from Open-Meteo archive API.
65 years of daily high temps for building climatological priors.

Usage:
    python -m scripts.backfill_era5                # All US cities
    python -m scripts.backfill_era5 --city Chicago # Single city
"""

import json
import os
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import get_db, init_db, log_collection, store_raw_response
from config import CITIES, OPEN_METEO_ARCHIVE_BASE, USER_AGENT
from utils import add_open_meteo_key

ERA5_URL = f"{OPEN_METEO_ARCHIVE_BASE}/era5"

# US cities that have IEM stations (ERA5 is useful globally but
# these are the ones we can train models for right now)
US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]


def backfill_city(city_name: str):
    """Fetch and store ERA5 climatology for one city."""
    cfg = CITIES[city_name]
    station = cfg["primary_station"]
    era5_station = f"{station}_ERA5"

    # Check if already backfilled
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT COUNT(*) FROM station_daily WHERE station = ? AND source = 'era5'",
            [era5_station],
        ).fetchone()[0]
    finally:
        conn.close()

    if existing > 20000:
        print(f"  {city_name}: already has {existing} ERA5 rows, skipping")
        return 0

    params = {
        "latitude": cfg["lat"],
        "longitude": cfg["lon"],
        "daily": "temperature_2m_max,temperature_2m_min",
        "temperature_unit": "fahrenheit",
        "timezone": cfg["tz"],
        "start_date": "1960-01-01",
        "end_date": "2024-12-31",
    }

    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"  {city_name} ({station}): fetching ERA5 1960-2024...")

    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120)
    try:
        resp = client.get(ERA5_URL, params=add_open_meteo_key(params))
        resp.raise_for_status()
        data = resp.json()
    finally:
        client.close()

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])

    rows = []
    for i, date in enumerate(dates):
        rows.append(
            (
                era5_station,
                date,
                highs[i] if i < len(highs) else None,
                lows[i] if i < len(lows) else None,
                None,  # max_wind_kt
                None,  # dominant_wind_dir
                None,  # total_precip_in
                "era5",
            )
        )

    conn = get_db()
    try:
        store_raw_response(conn, fetch_ts, "open_meteo_era5", f"era5_{city_name}", json.dumps(data))
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_daily "
            "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
            "dominant_wind_dir, total_precip_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        inserted = cur.rowcount
        conn.commit()
        print(f"  {city_name}: {inserted} days inserted ({len(dates)} fetched)")
        return inserted
    finally:
        conn.close()


def main():
    init_db()

    # Parse --city flag
    cities = US_CITIES
    if "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            city = sys.argv[idx + 1]
            if city not in CITIES:
                print(f"Unknown city: {city}")
                print(f"Available: {list(CITIES.keys())}")
                return
            cities = [city]

    print(f"ERA5 backfill for {len(cities)} cities\n")

    total = 0
    for city in cities:
        try:
            inserted = backfill_city(city)
            total += inserted
        except Exception as e:
            print(f"  {city}: ERROR — {e}")

    log_collection("backfill_era5", "ok", f"{len(cities)} cities, 1960-2024", total)
    print(f"\nERA5 backfill complete: {total} total rows inserted")


if __name__ == "__main__":
    main()
