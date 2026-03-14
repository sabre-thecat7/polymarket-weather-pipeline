"""Research and onboard a new city for the weather trading system.

Tests available NWP models, backfills historical forecasts, and validates
data quality for a given location.

Usage:
    python -m scripts.agents.research_city --city Dubai --lat 25.25 --lon 55.36
    python -m scripts.agents.research_city --city Dubai --lat 25.25 --lon 55.36 --backfill --days 60
    python -m scripts.agents.research_city --models-only --lat 40.77 --lon -73.87
"""

import argparse
import json
import logging
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import config

log = logging.getLogger(__name__)

# All models available on Open-Meteo
ALL_MODELS = [
    # Global
    "gfs_seamless",
    "ecmwf_ifs025",
    "icon_seamless",
    "gem_seamless",
    "ukmo_seamless",
    "jma_seamless",
    "kma_seamless",
    "cma_grapes_global",
    "arpege_seamless",
    # AI
    "gfs_graphcast025",
    "ecmwf_aifs025",
    # US regional
    "ncep_hrrr_conus",
    "ncep_nbm_conus",
    # European regional
    "icon_eu",
    "icon_d2",
    "arome_seamless",
    "knmi_harmonie_arome_europe",
    "ukmo_uk_deterministic_2km",
    "metno_seamless",
    # Asian regional
    "jma_msm",
    "kma_ldps",
    # Canadian regional
    "gem_hrdps_continental",
    "gem_regional",
    # Southern hemisphere
    "bom_access_global",
]

PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HISTORICAL_URL = "https://archive-api.open-meteo.com/v1/archive"


def test_models(lat, lon, unit="celsius"):
    """Test which Open-Meteo models return data for a location."""
    results = []
    temp_unit = "fahrenheit" if unit == "fahrenheit" else "celsius"

    with httpx.Client(timeout=20) as client:
        for model in ALL_MODELS:
            try:
                resp = client.get(
                    FORECAST_URL,
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "daily": "temperature_2m_max,temperature_2m_min",
                        "models": model,
                        "forecast_days": 3,
                        "temperature_unit": temp_unit,
                    },
                )
                data = resp.json()

                if "error" in data:
                    results.append(
                        {"model": model, "status": "ERROR", "detail": data.get("reason", "")}
                    )
                    continue

                temps = data.get("daily", {}).get("temperature_2m_max", [])
                non_null = sum(1 for t in temps if t is not None)

                if non_null > 0:
                    results.append(
                        {
                            "model": model,
                            "status": "OK",
                            "days": non_null,
                            "sample": temps,
                        }
                    )
                else:
                    results.append(
                        {"model": model, "status": "NO_DATA", "detail": "All null values"}
                    )

            except Exception as e:
                results.append({"model": model, "status": "FAIL", "detail": str(e)})

    return results


def test_previous_runs(lat, lon, model, days=30, unit="celsius"):
    """Check if historical forecasts are available via previous-runs API."""
    temp_unit = "fahrenheit" if unit == "fahrenheit" else "celsius"
    try:
        resp = httpx.get(
            PREVIOUS_RUNS_URL,
            params={
                "latitude": lat,
                "longitude": lon,
                "daily": "temperature_2m_max,temperature_2m_min",
                "models": model,
                "past_days": days,
                "temperature_unit": temp_unit,
            },
            timeout=20,
        )
        data = resp.json()
        if "error" in data:
            return 0, data.get("reason", "")
        temps = data.get("daily", {}).get("temperature_2m_max", [])
        non_null = sum(1 for t in temps if t is not None)
        return non_null, f"{non_null}/{len(temps)} days"
    except Exception as e:
        return 0, str(e)


def backfill_forecasts(city_name, lat, lon, models, days=90, unit="celsius"):
    """Backfill historical NWP forecasts from Open-Meteo previous-runs API."""
    temp_unit = "fahrenheit" if unit == "fahrenheit" else "celsius"
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout = 5000")
    total_inserted = 0

    with httpx.Client(timeout=30) as client:
        for model in models:
            try:
                resp = client.get(
                    PREVIOUS_RUNS_URL,
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "daily": "temperature_2m_max,temperature_2m_min,wind_speed_10m_max,"
                        "wind_direction_10m_dominant,precipitation_sum",
                        "models": model,
                        "past_days": days,
                        "temperature_unit": temp_unit,
                    },
                )
                data = resp.json()
                if "error" in data:
                    print(f"  {model}: ERROR - {data.get('reason', '')}")
                    continue

                daily = data.get("daily", {})
                dates = daily.get("time", [])
                highs = daily.get("temperature_2m_max", [])
                lows = daily.get("temperature_2m_min", [])
                winds = daily.get("wind_speed_10m_max", [])
                wind_dirs = daily.get("wind_direction_10m_dominant", [])
                precips = daily.get("precipitation_sum", [])

                rows = []
                fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                for i, date in enumerate(dates):
                    high = highs[i] if i < len(highs) else None
                    low = lows[i] if i < len(lows) else None
                    if high is None:
                        continue

                    # Compute lead hours from fetch date perspective
                    try:
                        valid = datetime.strptime(date, "%Y-%m-%d")
                        lead_hours = max(0, (valid - datetime.now()).days * 24)
                    except ValueError:
                        lead_hours = 0

                    if unit == "fahrenheit":
                        high_f, low_f = high, low
                        high_c = round((high - 32) * 5 / 9, 2) if high else None
                        low_c = round((low - 32) * 5 / 9, 2) if low else None
                    else:
                        high_c, low_c = high, low
                        high_f = round(high * 9 / 5 + 32, 1) if high else None
                        low_f = round(low * 9 / 5 + 32, 1) if low else None

                    wind_mph = (
                        round(winds[i] * 0.621371, 1) if i < len(winds) and winds[i] else None
                    )
                    wind_dir = int(wind_dirs[i]) if i < len(wind_dirs) and wind_dirs[i] else None
                    precip_in = (
                        round(precips[i] * 0.03937, 3) if i < len(precips) and precips[i] else None
                    )

                    rows.append(
                        (
                            fetch_ts,
                            model,
                            date,
                            lead_hours,
                            high_f,
                            low_f,
                            wind_mph,
                            wind_dir,
                            precip_in,
                            None,
                            city_name,
                            high_c,
                            low_c,
                        )
                    )

                if rows:
                    conn.executemany(
                        "INSERT OR IGNORE INTO nwp_forecasts "
                        "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
                        "wind_max_mph, wind_dir_dominant, precip_sum_in, "
                        "raw_response_id, city, high_c, low_c) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    conn.commit()
                    total_inserted += len(rows)
                    print(f"  {model}: {len(rows)} rows backfilled")
                else:
                    print(f"  {model}: no data")

            except Exception as e:
                print(f"  {model}: FAIL - {e}")

    conn.close()
    return total_inserted


def backfill_station_obs(city_name, lat, lon, days=90, unit="celsius"):
    """Backfill historical station observations from Open-Meteo archive API."""
    temp_unit = "fahrenheit" if unit == "fahrenheit" else "celsius"
    end_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")

    try:
        resp = httpx.get(
            HISTORICAL_URL,
            params={
                "latitude": lat,
                "longitude": lon,
                "daily": "temperature_2m_max,temperature_2m_min",
                "start_date": start_date,
                "end_date": end_date,
                "temperature_unit": temp_unit,
            },
            timeout=30,
        )
        data = resp.json()
        if "error" in data:
            print(f"  Station obs: ERROR - {data.get('reason', '')}")
            return 0

        daily = data.get("daily", {})
        dates = daily.get("time", [])
        highs = daily.get("temperature_2m_max", [])
        lows = daily.get("temperature_2m_min", [])

        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("PRAGMA busy_timeout = 5000")
        inserted = 0

        # Use city's primary station or a placeholder
        station = config.CITIES.get(city_name, {}).get(
            "primary_station", f"OM_{city_name[:4].upper()}"
        )

        for i, date in enumerate(dates):
            high = highs[i] if i < len(highs) else None
            low = lows[i] if i < len(lows) else None
            if high is None:
                continue

            if unit == "fahrenheit":
                high_f, low_f = high, low
                high_c = round((high - 32) * 5 / 9, 2) if high else None
                low_c = round((low - 32) * 5 / 9, 2) if low else None
            else:
                high_c, low_c = high, low
                high_f = round(high * 9 / 5 + 32, 1) if high else None
                low_f = round(low * 9 / 5 + 32, 1) if low else None

            conn.execute(
                "INSERT OR IGNORE INTO station_daily "
                "(station, date, max_temp_f, min_temp_f, source, max_temp_c, min_temp_c) "
                "VALUES (?, ?, ?, ?, 'open_meteo', ?, ?)",
                (station, date, high_f, low_f, high_c, low_c),
            )
            inserted += 1

        conn.commit()
        conn.close()
        print(f"  Station obs: {inserted} days backfilled for {station}")
        return inserted

    except Exception as e:
        print(f"  Station obs: FAIL - {e}")
        return 0


def main():
    parser = argparse.ArgumentParser(description="Research and onboard a new city")
    parser.add_argument("--city", help="City name")
    parser.add_argument("--lat", type=float, required=True, help="Latitude")
    parser.add_argument("--lon", type=float, required=True, help="Longitude")
    parser.add_argument("--unit", default="celsius", choices=["celsius", "fahrenheit"])
    parser.add_argument("--models-only", action="store_true", help="Only test model availability")
    parser.add_argument("--backfill", action="store_true", help="Backfill historical data")
    parser.add_argument("--days", type=int, default=90, help="Days to backfill")
    parser.add_argument("--json", action="store_true", help="JSON output")
    args = parser.parse_args()

    city = args.city or f"({args.lat},{args.lon})"

    # Step 1: Test all models
    print(f"{'=' * 60}")
    print(f"  CITY RESEARCH: {city} ({args.lat}, {args.lon})")
    print(f"{'=' * 60}")

    print(f"\n--- Testing {len(ALL_MODELS)} NWP models ---")
    results = test_models(args.lat, args.lon, args.unit)

    working = [r for r in results if r["status"] == "OK"]
    no_data = [r for r in results if r["status"] == "NO_DATA"]
    errors = [r for r in results if r["status"] in ("ERROR", "FAIL")]

    print(f"\n  Working: {len(working)} models")
    for r in working:
        print(f"    {r['model']:<30} {r['days']} days, sample={r['sample']}")

    if no_data:
        print(f"\n  No data: {len(no_data)} models")
        for r in no_data:
            print(f"    {r['model']:<30} {r.get('detail', '')}")

    if errors:
        print(f"\n  Errors: {len(errors)} models")
        for r in errors:
            print(f"    {r['model']:<30} {r.get('detail', '')}")

    if args.models_only:
        if args.json:
            print(json.dumps(results, indent=2))
        return

    # Step 2: Check previous-runs availability
    print("\n--- Historical data availability (previous-runs API) ---")
    for r in working:
        count, detail = test_previous_runs(args.lat, args.lon, r["model"], 30, args.unit)
        print(f"  {r['model']:<30} {detail}")

    # Step 3: Backfill if requested
    if args.backfill:
        working_models = [r["model"] for r in working]
        print(f"\n--- Backfilling {args.days} days of forecasts ---")
        total = backfill_forecasts(city, args.lat, args.lon, working_models, args.days, args.unit)
        print(f"\n  Total forecast rows inserted: {total}")

        print("\n--- Backfilling station observations ---")
        obs = backfill_station_obs(city, args.lat, args.lon, args.days, args.unit)
        print(f"  Total obs days inserted: {obs}")

    # Step 4: Recommend config
    working_models = [r["model"] for r in working]
    print("\n--- Recommended config entry ---")
    print(f'    "{city}": {{')
    print(f'        "lat": {args.lat},')
    print(f'        "lon": {args.lon},')
    print('        "tz": "FILL_IN",  # e.g., "Asia/Dubai"')
    print(f'        "temperature_unit": "{args.unit}",')
    print('        "primary_station": "FILL_IN",  # ICAO code')
    print(f'        "nwp_models": {json.dumps(working_models, indent=12)},')
    print('        "bias_direction": "unknown",')
    print('        "trade_enabled": True,')
    print('        "stations": {},')
    print("    },")

    if args.json:
        print(
            json.dumps(
                {
                    "city": city,
                    "lat": args.lat,
                    "lon": args.lon,
                    "working_models": working_models,
                    "no_data_models": [r["model"] for r in no_data],
                    "error_models": [r["model"] for r in errors],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    config.setup_logging()
    main()
