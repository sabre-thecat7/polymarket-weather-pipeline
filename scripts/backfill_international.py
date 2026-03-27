"""
Backfill ERA5 climatology + recent actuals for international cities.

Uses Open-Meteo APIs:
  - ERA5 Archive API: 65 years of climatology (1960-2024)
  - Historical Weather API: recent daily actuals (2025-01-01 to present)

Usage:
    python -m scripts.backfill_international              # All international cities
    python -m scripts.backfill_international --city London # Single city
    python -m scripts.backfill_international --all        # All 18 cities (including US)
"""

import json
import os
import sys
import time
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import get_db, init_db, log_collection, store_raw_response
from config import CITIES, OPEN_METEO_ARCHIVE_BASE, OPEN_METEO_BASE, USER_AGENT
from utils import add_open_meteo_key

ERA5_URL = f"{OPEN_METEO_ARCHIVE_BASE}/era5"
HISTORICAL_URL = f"{OPEN_METEO_ARCHIVE_BASE}/era5"
# Open-Meteo forecast API with past_days gives recent obs-quality reanalysis
FORECAST_URL = f"{OPEN_METEO_BASE}/forecast"

# International cities (no IEM stations)
INTL_CITIES = [
    "Toronto",
    "London",
    "Paris",
    "Munich",
    "Seoul",
    "Tokyo",
    "Tel Aviv",
    "Ankara",
    "Lucknow",
    "Buenos Aires",
    "Sao Paulo",
    "Wellington",
]

ALL_CITIES = list(CITIES.keys())


def backfill_era5(city_name: str, client: httpx.Client) -> int:
    """Fetch and store ERA5 climatology (1960-2024) for one city."""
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
        print(f"  {city_name}: ERA5 already has {existing} rows, skipping")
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

    resp = _fetch_with_retry(client, ERA5_URL, params)
    data = resp.json()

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
                None,
                None,
                None,
                "era5",
            )
        )

    conn = get_db()
    try:
        store_raw_response(
            conn,
            fetch_ts,
            "open_meteo_era5",
            f"era5_{city_name}",
            json.dumps(data)[:50000],  # truncate large responses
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
        print(f"  {city_name}: ERA5 — {inserted} days inserted ({len(dates)} fetched)")
        return inserted
    finally:
        conn.close()


def _fetch_with_retry(
    client: httpx.Client, url: str, params: dict, max_retries: int = 3
) -> httpx.Response:
    """Fetch with exponential backoff on 429."""
    for attempt in range(max_retries):
        resp = client.get(url, params=add_open_meteo_key(params))
        if resp.status_code == 429:
            wait = 30 * (2**attempt)  # 30s, 60s, 120s
            print(f"    Rate limited, waiting {wait}s...")
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp
    resp.raise_for_status()  # raise on final failure
    return resp


def backfill_actuals(city_name: str, client: httpx.Client, start_date: str = "2025-01-01") -> int:
    """
    Fetch recent daily actuals from Open-Meteo.

    Uses the forecast API with past_days for recent data (no ERA5 lag).
    For longer history, uses ERA5 archive.
    """
    cfg = CITIES[city_name]
    station = cfg["primary_station"]

    # Check existing actuals
    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT COUNT(*) FROM station_daily "
            "WHERE station = ? AND source IN ('open_meteo', 'iem', 'obs_rollup') "
            "AND max_temp_f IS NOT NULL",
            [station],
        ).fetchone()[0]
    finally:
        conn.close()

    if existing > 0:
        # Find the latest date we have and start from there
        conn = get_db()
        try:
            row = conn.execute(
                "SELECT MAX(date) FROM station_daily "
                "WHERE station = ? AND source IN ('open_meteo', 'iem', 'obs_rollup')",
                [station],
            ).fetchone()
            if row and row[0]:
                start_date = row[0]
        finally:
            conn.close()

    end_date = datetime.now().strftime("%Y-%m-%d")

    print(f"  {city_name} ({station}): fetching actuals {start_date} → {end_date}...")

    # Use ERA5 archive for historical data (better quality)
    params = {
        "latitude": cfg["lat"],
        "longitude": cfg["lon"],
        "daily": "temperature_2m_max,temperature_2m_min",
        "temperature_unit": "fahrenheit",
        "timezone": cfg["tz"],
        "start_date": start_date,
        "end_date": end_date,
    }

    resp = _fetch_with_retry(client, ERA5_URL, params)
    data = resp.json()

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])

    rows = []
    for i, date in enumerate(dates):
        high = highs[i] if i < len(highs) else None
        low = lows[i] if i < len(lows) else None
        if high is None:
            continue
        rows.append(
            (
                station,
                date,
                high,
                low,
                None,
                None,
                None,
                "open_meteo",
            )
        )

    conn = get_db()
    try:
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_daily "
            "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
            "dominant_wind_dir, total_precip_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        inserted = cur.rowcount
        conn.commit()
        print(f"  {city_name}: Actuals — {inserted} days inserted ({len(rows)} fetched)")
        return inserted
    finally:
        conn.close()


def backfill_recent_actuals(city_name: str, client: httpx.Client) -> int:
    """
    Fetch very recent actuals (last 7 days) from Open-Meteo forecast API.

    ERA5 has a ~5-day lag, so we supplement with the forecast API's
    past_days feature for the most recent observations.
    """
    cfg = CITIES[city_name]
    station = cfg["primary_station"]

    params = {
        "latitude": cfg["lat"],
        "longitude": cfg["lon"],
        "daily": "temperature_2m_max,temperature_2m_min",
        "temperature_unit": "fahrenheit",
        "timezone": cfg["tz"],
        "past_days": 7,
        "forecast_days": 0,
    }

    resp = client.get(FORECAST_URL, params=add_open_meteo_key(params))
    resp.raise_for_status()
    data = resp.json()

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])

    rows = []
    for i, date in enumerate(dates):
        high = highs[i] if i < len(highs) else None
        low = lows[i] if i < len(lows) else None
        if high is None:
            continue
        rows.append(
            (
                station,
                date,
                high,
                low,
                None,
                None,
                None,
                "open_meteo",
            )
        )

    conn = get_db()
    try:
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_daily "
            "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
            "dominant_wind_dir, total_precip_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        inserted = cur.rowcount
        conn.commit()
        if inserted:
            print(f"  {city_name}: Recent — {inserted} days inserted")
        return inserted
    finally:
        conn.close()


def main():
    init_db()

    # Parse flags
    cities = INTL_CITIES
    if "--all" in sys.argv:
        cities = ALL_CITIES
    elif "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            city = sys.argv[idx + 1]
            if city not in CITIES:
                print(f"Unknown city: {city}")
                print(f"Available: {list(CITIES.keys())}")
                return
            cities = [city]

    skip_era5 = "--actuals-only" in sys.argv
    skip_actuals = "--era5-only" in sys.argv

    print(f"International backfill for {len(cities)} cities\n")

    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120)
    total_era5 = 0
    total_actuals = 0

    try:
        for city in cities:
            try:
                if not skip_actuals:
                    inserted = backfill_actuals(city, client)
                    total_actuals += inserted
                    time.sleep(2)  # rate limit
                    # Supplement with recent days from forecast API
                    total_actuals += backfill_recent_actuals(city, client)
                    time.sleep(2)

                if not skip_era5:
                    inserted = backfill_era5(city, client)
                    total_era5 += inserted
                    if inserted > 0:
                        time.sleep(10)  # ERA5 is a huge request, need longer pause

            except Exception as e:
                print(f"  {city}: ERROR — {e}")
    finally:
        client.close()

    log_collection(
        "backfill_international",
        "ok",
        f"{len(cities)} cities, era5={total_era5} actuals={total_actuals}",
        total_era5 + total_actuals,
    )
    print(f"\nBackfill complete: ERA5={total_era5}, Actuals={total_actuals}")


if __name__ == "__main__":
    main()
