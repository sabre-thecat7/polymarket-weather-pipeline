"""
Backfill historical NWP forecasts with lead-time data from Open-Meteo's
Previous Runs API.

Uses hourly variable suffixes (temperature_2m_previous_day1, etc.) to get
what each model predicted 0, 1, 2, and 3 days before the valid date.
Aggregates hourly → daily max/min per date, then stores each lead as a
separate row with lead_hours ∈ {0, 24, 48, 72}.

Usage:
    python -m scripts.backfill_forecasts                # All US cities
    python -m scripts.backfill_forecasts --city Chicago  # Single city
"""

import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import get_db, init_db, log_collection, store_raw_response
from config import CITIES, NWP_MODELS, OPEN_METEO_PREVIOUS_RUNS_BASE, USER_AGENT
from utils import add_open_meteo_key

PREVIOUS_RUNS_URL = f"{OPEN_METEO_PREVIOUS_RUNS_BASE}/forecast"

# Lead-time suffixes: D-0 = latest run, D-1 = run from 1 day ago, etc.
LEAD_CONFIGS = [
    (0, ""),  # D-0: latest model run
    (24, "_previous_day1"),  # D-1: run from 1 day earlier
    (48, "_previous_day2"),  # D-2: run from 2 days earlier
    (72, "_previous_day3"),  # D-3: run from 3 days earlier
]

HOURLY_VARS = ["temperature_2m"]

US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]


def _build_hourly_param():
    """Build the hourly variable list with all lead-time suffixes."""
    parts = []
    for _, suffix in LEAD_CONFIGS:
        for var in HOURLY_VARS:
            parts.append(f"{var}{suffix}")
    return ",".join(parts)


def _aggregate_hourly_to_daily(hourly_data):
    """Convert hourly temperature data into daily max per lead time."""
    times = hourly_data.get("time", [])
    result = defaultdict(dict)

    for lead_hours, suffix in LEAD_CONFIGS:
        key = f"temperature_2m{suffix}"
        values = hourly_data.get(key, [])

        day_vals = defaultdict(list)
        for i, tm in enumerate(times):
            if i < len(values) and values[i] is not None:
                date = tm[:10]
                day_vals[date].append(values[i])

        for date, temps in day_vals.items():
            result[date][lead_hours] = round(max(temps), 1)

    return result


def fetch_model_previous_runs(client, model, city_cfg):
    """Fetch hourly data with _previous_dayN suffixes for one model + city."""
    params = {
        "latitude": city_cfg["lat"],
        "longitude": city_cfg["lon"],
        "hourly": _build_hourly_param(),
        "temperature_unit": "fahrenheit",
        "timezone": city_cfg["tz"],
        "past_days": 92,
        "forecast_days": 3,
        "models": model,
    }

    resp = client.get(PREVIOUS_RUNS_URL, params=add_open_meteo_key(params), timeout=120)
    resp.raise_for_status()
    data = resp.json()

    if not data.get("hourly", {}).get("time"):
        return data, {}

    daily = _aggregate_hourly_to_daily(data["hourly"])
    return data, daily


def main():
    init_db()

    # Parse flags
    cities = US_CITIES
    if "--all" in sys.argv:
        cities = list(CITIES.keys())
    elif "--intl" in sys.argv:
        cities = [c for c in CITIES if not CITIES[c].get("stations")]
    elif "--city" in sys.argv:
        idx = sys.argv.index("--city")
        if idx + 1 < len(sys.argv):
            city = sys.argv[idx + 1]
            if city not in CITIES:
                print(f"Unknown city: {city}")
                return
            cities = [city]

    total = 0
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    client = httpx.Client(headers={"User-Agent": USER_AGENT})

    try:
        for city_name in cities:
            city_cfg = CITIES[city_name]
            models = city_cfg.get("nwp_models", NWP_MODELS)
            print(f"\n=== {city_name} ({len(models)} models) ===")

            for idx, model in enumerate(models):
                print(f"  {model}...")
                try:
                    data, daily = fetch_model_previous_runs(client, model, city_cfg)

                    if not daily:
                        print("    no data returned")
                        continue

                    rows = []
                    for date in sorted(daily):
                        for lead_hours, high_f in daily[date].items():
                            run_day_offset = lead_hours // 24
                            dt = datetime.strptime(date, "%Y-%m-%d")
                            run_date = (dt - timedelta(days=run_day_offset)).strftime(
                                "%Y-%m-%dT00:00:00Z"
                            )
                            rows.append(
                                (
                                    run_date,
                                    model,
                                    date,
                                    lead_hours,
                                    high_f,
                                    None,
                                    None,
                                    None,
                                    None,  # low, wind, wind_dir, precip
                                )
                            )

                    conn = get_db()
                    try:
                        raw_id = store_raw_response(
                            conn,
                            fetch_ts,
                            "open_meteo_previous_runs",
                            f"{model}_{city_name}",
                            json.dumps(data),
                        )

                        cur = conn.executemany(
                            "INSERT OR IGNORE INTO nwp_forecasts "
                            "(fetch_ts, model, valid_date, lead_hours, high_f, "
                            "low_f, wind_max_mph, wind_dir_dominant, "
                            "precip_sum_in, raw_response_id, city) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            [r + (raw_id, city_name) for r in rows],
                        )
                        inserted = cur.rowcount
                        conn.commit()
                        total += inserted

                        lead_counts = defaultdict(int)
                        for r in rows:
                            lead_counts[r[3]] += 1
                        summary = ", ".join(
                            f"D-{lh // 24}({c})" for lh, c in sorted(lead_counts.items())
                        )
                        print(f"    {inserted} rows inserted ({len(rows)} fetched — {summary})")
                    finally:
                        conn.close()

                except Exception as e:
                    print(f"    ERROR — {e}")

                if idx < len(models) - 1:
                    time.sleep(2)

            # Rate limit between cities
            time.sleep(3)
    finally:
        client.close()

    log_collection(
        "backfill_forecasts", "ok", f"{len(cities)} cities, previous_runs D-0/D-1/D-2/D-3", total
    )
    print(f"\nBackfill complete: {total} total forecast rows inserted")


if __name__ == "__main__":
    main()
