"""
Backfill NWP forecast history for specific models/cities from Open-Meteo.

Two API strategies:
  1. Historical Forecast API (start_date/end_date, daily vars, 2022+)
     - Best for: filling gaps in specific models over a date range
     - Gives the "best" forecast for each date (first available run)
     - URL: https://historical-forecast-api.open-meteo.com/v1/forecast

  2. Previous Runs API (past_days, hourly with _previous_dayN suffixes)
     - Best for: getting lead-time-specific forecasts (D-0, D-1, D-2, D-3)
     - Limited to ~92 days lookback
     - URL: https://previous-runs-api.open-meteo.com/v1/forecast

Usage:
    # Check coverage gaps for US cities (dry run)
    python -m scripts.backfill_nwp --check

    # Backfill a specific model for a city
    python -m scripts.backfill_nwp --city NYC --model icon_seamless --start-date 2025-01-01

    # Backfill all missing models for a city
    python -m scripts.backfill_nwp --city NYC --start-date 2025-01-01

    # Backfill all US cities, all configured models
    python -m scripts.backfill_nwp --start-date 2025-01-01

    # Use previous-runs API for lead-time data (last 92 days)
    python -m scripts.backfill_nwp --city NYC --model gfs_graphcast025 --previous-runs

    # Dry run (show what would be fetched, don't insert)
    python -m scripts.backfill_nwp --city NYC --start-date 2025-01-01 --dry-run

    # Backfill atmospheric columns (shortwave, sunshine, precip_hours, gusts, ET0)
    python -m scripts.backfill_nwp --atmospheric --all-cities --start-date 2025-12-04

    # Atmospheric backfill dry run
    python -m scripts.backfill_nwp --atmospheric --city NYC --start-date 2025-12-04 --dry-run
"""

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import get_db, init_db, log_collection, store_raw_response
from config import (
    CITIES,
    NWP_MODELS,
    OPEN_METEO_API_KEY,
    OPEN_METEO_HISTORICAL_FORECAST_BASE,
    OPEN_METEO_PREVIOUS_RUNS_BASE,
    USER_AGENT,
    _c_to_f,
)

HISTORICAL_FORECAST_URL = f"{OPEN_METEO_HISTORICAL_FORECAST_BASE}/forecast"
PREVIOUS_RUNS_URL = f"{OPEN_METEO_PREVIOUS_RUNS_BASE}/forecast"


# Attach API key to params if configured
def _add_api_key(params: dict) -> dict:
    if OPEN_METEO_API_KEY:
        return {**params, "apikey": OPEN_METEO_API_KEY}
    return params


US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]

# Models that only support temperature (no wind/precip daily vars)
_TEMP_ONLY_MODELS = {
    "ukmo_uk_deterministic_2km",
    "icon_d2",
    "arome_seamless",
    "arome_france",
    "knmi_harmonie_arome_europe",
}

# Rate limiting: seconds between API calls
RATE_LIMIT_BETWEEN_CALLS = 2.0
RATE_LIMIT_BETWEEN_CITIES = 5.0

# Maximum days per request (to avoid timeouts on large ranges)
MAX_DAYS_PER_CHUNK = 90


def check_coverage(cities: list[str]) -> dict:
    """Check NWP forecast coverage for given cities. Returns gap info."""
    conn = get_db()
    try:
        results = {}
        for city in cities:
            cfg = CITIES[city]
            configured_models = cfg.get("nwp_models", NWP_MODELS)

            rows = conn.execute(
                """
                SELECT model, MIN(valid_date), MAX(valid_date),
                       COUNT(DISTINCT valid_date) as n_dates
                FROM nwp_forecasts
                WHERE city = ?
                GROUP BY model
                ORDER BY n_dates DESC
                """,
                [city],
            ).fetchall()

            model_coverage = {}
            for model, min_date, max_date, n_dates in rows:
                model_coverage[model] = {
                    "min_date": min_date,
                    "max_date": max_date,
                    "n_dates": n_dates,
                }

            results[city] = {
                "configured": configured_models,
                "coverage": model_coverage,
            }

        return results
    finally:
        conn.close()


def print_coverage_report(results: dict, reference_start: str = "2025-12-14"):
    """Print a human-readable coverage report."""
    for city, info in results.items():
        print(f"\n{'=' * 60}")
        print(f"{city} ({len(info['configured'])} configured models)")
        print(f"{'=' * 60}")

        configured = set(info["configured"])
        covered = set(info["coverage"].keys())
        missing = configured - covered
        extra = covered - configured

        if missing:
            print("\n  MISSING models (no data at all):")
            for m in sorted(missing):
                print(f"    - {m}")

        if extra:
            print("\n  Extra models (data exists, not in config):")
            for m in sorted(extra):
                cov = info["coverage"][m]
                print(
                    f"    + {m:<30} {cov['min_date']} to {cov['max_date']} ({cov['n_dates']} dates)"
                )

        print(f"\n  {'Model':<32} {'Start':<12} {'End':<12} {'Dates':>6}  {'Status'}")
        print(f"  {'-' * 32} {'-' * 12} {'-' * 12} {'-' * 6}  {'-' * 20}")

        for model in info["configured"]:
            if model in info["coverage"]:
                cov = info["coverage"][model]
                start = cov["min_date"]
                n = cov["n_dates"]

                # Check if data starts late (after reference)
                if start > reference_start:
                    status = f"LATE START (after {reference_start})"
                elif n < 30:
                    status = "LOW COVERAGE"
                else:
                    status = "OK"

                print(f"  {model:<32} {cov['min_date']:<12} {cov['max_date']:<12} {n:>6}  {status}")
            else:
                print(f"  {model:<32} {'---':<12} {'---':<12} {'0':>6}  MISSING")


def _get_existing_dates(city: str, model: str) -> set[str]:
    """Get set of valid_dates already in DB for this city+model."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT DISTINCT valid_date FROM nwp_forecasts WHERE city = ? AND model = ?",
            [city, model],
        ).fetchall()
        return {r[0] for r in rows}
    finally:
        conn.close()


def _date_range(start: str, end: str) -> list[str]:
    """Generate list of date strings from start to end (inclusive)."""
    s = datetime.strptime(start, "%Y-%m-%d")
    e = datetime.strptime(end, "%Y-%m-%d")
    dates = []
    while s <= e:
        dates.append(s.strftime("%Y-%m-%d"))
        s += timedelta(days=1)
    return dates


def _chunk_date_range(start: str, end: str, chunk_days: int = MAX_DAYS_PER_CHUNK):
    """Split a date range into chunks to avoid API timeouts."""
    s = datetime.strptime(start, "%Y-%m-%d")
    e = datetime.strptime(end, "%Y-%m-%d")
    chunks = []
    while s <= e:
        chunk_end = min(s + timedelta(days=chunk_days - 1), e)
        chunks.append((s.strftime("%Y-%m-%d"), chunk_end.strftime("%Y-%m-%d")))
        s = chunk_end + timedelta(days=1)
    return chunks


def fetch_historical_forecast(
    client: httpx.Client,
    model: str,
    city_name: str,
    city_cfg: dict,
    start_date: str,
    end_date: str,
) -> tuple[dict, list[dict]]:
    """
    Fetch historical forecasts from Open-Meteo Historical Forecast API.

    Returns (raw_data, rows) where rows are dicts ready for DB insertion.
    """
    native_unit = city_cfg.get("temperature_unit", "fahrenheit")
    is_celsius = native_unit == "celsius"
    daily_params = (
        "temperature_2m_max,temperature_2m_min"
        if model in _TEMP_ONLY_MODELS
        else "temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_direction_10m_dominant,precipitation_sum"
    )

    params = {
        "latitude": city_cfg["lat"],
        "longitude": city_cfg["lon"],
        "daily": daily_params,
        "temperature_unit": native_unit,
        "wind_speed_unit": "mph",
        "timezone": city_cfg["tz"],
        "start_date": start_date,
        "end_date": end_date,
        "models": model,
    }

    resp = client.get(HISTORICAL_FORECAST_URL, params=_add_api_key(params), timeout=120)
    resp.raise_for_status()
    data = resp.json()

    if "error" in data:
        raise ValueError(f"API error: {data.get('reason', data.get('error', 'unknown'))}")

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    highs = daily.get("temperature_2m_max", [])
    lows = daily.get("temperature_2m_min", [])
    winds = daily.get("wind_speed_10m_max", [])
    wind_dirs = daily.get("wind_direction_10m_dominant", [])
    precips = daily.get("precipitation_sum", [])

    rows = []
    for i, date in enumerate(dates):
        raw_high = highs[i] if i < len(highs) else None
        raw_low = lows[i] if i < len(lows) else None

        if raw_high is None:
            continue

        rows.append(
            {
                "valid_date": date,
                "lead_hours": 0,  # Historical API gives "best" forecast, treat as D-0
                "high_f": _c_to_f(raw_high) if is_celsius else raw_high,
                "low_f": _c_to_f(raw_low) if is_celsius and raw_low is not None else raw_low,
                "high_c": raw_high if is_celsius else None,
                "low_c": raw_low if is_celsius else None,
                "wind_max_mph": winds[i] if i < len(winds) else None,
                "wind_dir_dominant": (
                    int(wind_dirs[i]) if i < len(wind_dirs) and wind_dirs[i] is not None else None
                ),
                "precip_sum_in": precips[i] if i < len(precips) else None,
            }
        )

    return data, rows


def fetch_previous_runs(
    client: httpx.Client,
    model: str,
    city_name: str,
    city_cfg: dict,
    past_days: int = 92,
) -> tuple[dict, dict[str, dict[int, float]]]:
    """
    Fetch from Open-Meteo Previous Runs API with _previous_dayN suffixes.

    Returns (raw_data, daily_by_lead) where daily_by_lead maps
    date -> {lead_hours: high_temp}.
    """
    native_unit = city_cfg.get("temperature_unit", "fahrenheit")

    # Build hourly vars with previous_day suffixes
    lead_configs = [
        (0, ""),
        (24, "_previous_day1"),
        (48, "_previous_day2"),
        (72, "_previous_day3"),
    ]
    hourly_parts = [f"temperature_2m{suffix}" for _, suffix in lead_configs]

    params = {
        "latitude": city_cfg["lat"],
        "longitude": city_cfg["lon"],
        "hourly": ",".join(hourly_parts),
        "temperature_unit": native_unit,
        "timezone": city_cfg["tz"],
        "past_days": past_days,
        "forecast_days": 3,
        "models": model,
    }

    resp = client.get(PREVIOUS_RUNS_URL, params=_add_api_key(params), timeout=120)
    resp.raise_for_status()
    data = resp.json()

    if "error" in data:
        raise ValueError(f"API error: {data.get('reason', data.get('error', 'unknown'))}")

    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    if not times:
        return data, {}

    # Aggregate hourly to daily max per lead time
    is_celsius = native_unit == "celsius"
    daily_by_lead = defaultdict(dict)

    for lead_hours, suffix in lead_configs:
        key = f"temperature_2m{suffix}"
        values = hourly.get(key, [])
        day_highs = defaultdict(list)
        day_lows = defaultdict(list)

        for i, tm in enumerate(times):
            if i < len(values) and values[i] is not None:
                date = tm[:10]
                day_highs[date].append(values[i])
                day_lows[date].append(values[i])

        for date in day_highs:
            raw_high = round(max(day_highs[date]), 1)
            raw_low = round(min(day_lows[date]), 1)
            daily_by_lead[date][lead_hours] = {
                "high_f": _c_to_f(raw_high) if is_celsius else raw_high,
                "low_f": _c_to_f(raw_low) if is_celsius else raw_low,
                "high_c": raw_high if is_celsius else None,
                "low_c": raw_low if is_celsius else None,
            }

    return data, daily_by_lead


def insert_historical_rows(
    city_name: str, model: str, rows: list[dict], fetch_ts: str, raw_data: dict
) -> int:
    """Insert historical forecast rows into nwp_forecasts. Returns count inserted."""
    conn = get_db()
    try:
        raw_id = store_raw_response(
            conn,
            fetch_ts,
            "open_meteo_historical_forecast",
            f"{model}_{city_name}",
            json.dumps(raw_data)[:100000],  # truncate very large responses
        )

        cur = conn.executemany(
            "INSERT OR IGNORE INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
            "wind_max_mph, wind_dir_dominant, precip_sum_in, "
            "raw_response_id, city, high_c, low_c) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    fetch_ts,
                    model,
                    r["valid_date"],
                    r["lead_hours"],
                    r["high_f"],
                    r["low_f"],
                    r.get("wind_max_mph"),
                    r.get("wind_dir_dominant"),
                    r.get("precip_sum_in"),
                    raw_id,
                    city_name,
                    r.get("high_c"),
                    r.get("low_c"),
                )
                for r in rows
            ],
        )
        inserted = cur.rowcount
        conn.commit()
        return inserted
    finally:
        conn.close()


def insert_previous_runs_rows(
    city_name: str,
    model: str,
    daily_by_lead: dict,
    fetch_ts: str,
    raw_data: dict,
) -> int:
    """Insert previous-runs forecast rows into nwp_forecasts. Returns count inserted."""
    conn = get_db()
    try:
        raw_id = store_raw_response(
            conn,
            fetch_ts,
            "open_meteo_previous_runs",
            f"{model}_{city_name}",
            json.dumps(raw_data)[:100000],
        )

        db_rows = []
        for date in sorted(daily_by_lead):
            for lead_hours, temps in daily_by_lead[date].items():
                # Compute a synthetic fetch_ts based on lead offset
                run_day_offset = lead_hours // 24
                dt = datetime.strptime(date, "%Y-%m-%d")
                run_date = (dt - timedelta(days=run_day_offset)).strftime("%Y-%m-%dT00:00:00Z")
                db_rows.append(
                    (
                        run_date,
                        model,
                        date,
                        lead_hours,
                        temps["high_f"],
                        temps["low_f"],
                        None,  # wind
                        None,  # wind_dir
                        None,  # precip
                        raw_id,
                        city_name,
                        temps.get("high_c"),
                        temps.get("low_c"),
                    )
                )

        cur = conn.executemany(
            "INSERT OR IGNORE INTO nwp_forecasts "
            "(fetch_ts, model, valid_date, lead_hours, high_f, low_f, "
            "wind_max_mph, wind_dir_dominant, precip_sum_in, "
            "raw_response_id, city, high_c, low_c) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            db_rows,
        )
        inserted = cur.rowcount
        conn.commit()
        return inserted
    finally:
        conn.close()


def fetch_atmospheric_data(
    client: httpx.Client,
    model: str,
    city_name: str,
    city_cfg: dict,
    start_date: str,
    end_date: str,
) -> tuple[dict, list[dict]]:
    """
    Fetch atmospheric daily data from Open-Meteo Historical Forecast API.

    Returns (raw_data, rows) where rows have valid_date + atmospheric columns.
    Skips _TEMP_ONLY_MODELS (they don't support atmospheric params).
    """
    if model in _TEMP_ONLY_MODELS:
        return {}, []

    native_unit = city_cfg.get("temperature_unit", "fahrenheit")
    daily_params = (
        "shortwave_radiation_sum,sunshine_duration,precipitation_hours,"
        "wind_gusts_10m_max,et0_fao_evapotranspiration"
    )

    params = {
        "latitude": city_cfg["lat"],
        "longitude": city_cfg["lon"],
        "daily": daily_params,
        "temperature_unit": native_unit,
        "wind_speed_unit": "mph",
        "timezone": city_cfg["tz"],
        "start_date": start_date,
        "end_date": end_date,
        "models": model,
    }

    resp = client.get(HISTORICAL_FORECAST_URL, params=_add_api_key(params), timeout=120)
    resp.raise_for_status()
    data = resp.json()

    if "error" in data:
        raise ValueError(f"API error: {data.get('reason', data.get('error', 'unknown'))}")

    daily = data.get("daily", {})
    dates = daily.get("time", [])
    shortwave = daily.get("shortwave_radiation_sum", [])
    sunshine = daily.get("sunshine_duration", [])
    precip_hrs = daily.get("precipitation_hours", [])
    gusts = daily.get("wind_gusts_10m_max", [])
    et0 = daily.get("et0_fao_evapotranspiration", [])

    rows = []
    for i, date in enumerate(dates):
        sr = shortwave[i] if i < len(shortwave) else None
        sun = sunshine[i] if i < len(sunshine) else None
        ph = precip_hrs[i] if i < len(precip_hrs) else None
        g = gusts[i] if i < len(gusts) else None
        e = et0[i] if i < len(et0) else None

        # Skip if all atmospheric values are None
        if all(v is None for v in [sr, sun, ph, g, e]):
            continue

        rows.append(
            {
                "valid_date": date,
                "shortwave_radiation_sum": sr,
                "sunshine_hours": (sun / 3600.0) if sun is not None else None,
                "precip_hours": ph,
                "wind_gust_mph": g,
                "et0_mm": e,
            }
        )

    return data, rows


def update_atmospheric_rows(
    city_name: str,
    model: str,
    rows: list[dict],
) -> int:
    """UPDATE existing nwp_forecasts rows with atmospheric data. Returns count updated."""
    conn = get_db()
    try:
        updated = 0
        for r in rows:
            cur = conn.execute(
                """UPDATE nwp_forecasts SET
                    shortwave_radiation_sum = ?,
                    sunshine_hours = ?,
                    precip_hours = ?,
                    wind_gust_mph = ?,
                    et0_mm = ?
                WHERE city = ? AND model = ? AND valid_date = ?
                  AND shortwave_radiation_sum IS NULL""",
                (
                    r["shortwave_radiation_sum"],
                    r["sunshine_hours"],
                    r["precip_hours"],
                    r["wind_gust_mph"],
                    r["et0_mm"],
                    city_name,
                    model,
                    r["valid_date"],
                ),
            )
            updated += cur.rowcount
        conn.commit()
        return updated
    finally:
        conn.close()


def backfill_atmospheric(
    cities: list[str],
    models_filter: list[str] | None,
    start_date: str,
    end_date: str,
    dry_run: bool = False,
) -> int:
    """Backfill atmospheric columns on existing nwp_forecasts rows."""
    init_db()
    total_updated = 0
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120)

    try:
        for city_name in cities:
            city_cfg = CITIES[city_name]
            configured_models = city_cfg.get("nwp_models", NWP_MODELS)

            if models_filter:
                models = [m for m in models_filter if m in configured_models]
            else:
                models = configured_models

            # Skip temp-only models
            models = [m for m in models if m not in _TEMP_ONLY_MODELS]
            if not models:
                continue

            # Check how many rows need atmospheric data
            conn = get_db()
            try:
                null_count = conn.execute(
                    """SELECT COUNT(*) FROM nwp_forecasts
                    WHERE city = ? AND shortwave_radiation_sum IS NULL
                      AND valid_date BETWEEN ? AND ?""",
                    [city_name, start_date, end_date],
                ).fetchone()[0]
            finally:
                conn.close()

            if null_count == 0:
                print(f"  {city_name}: atmospheric data complete, skipping")
                continue

            print(f"\n{'=' * 50}")
            print(f"{city_name} ({len(models)} models, {null_count} rows need atmospheric)")
            print(f"{'=' * 50}")

            for idx, model in enumerate(models):
                if dry_run:
                    print(f"  {model:<30} would fetch {start_date}->{end_date}")
                    continue

                chunks = _chunk_date_range(start_date, end_date)
                model_updated = 0

                for chunk_start, chunk_end in chunks:
                    try:
                        data, rows = fetch_atmospheric_data(
                            client, model, city_name, city_cfg, chunk_start, chunk_end
                        )

                        if not rows:
                            print(f"  {model:<30} {chunk_start}->{chunk_end}: no data")
                            continue

                        updated = update_atmospheric_rows(city_name, model, rows)
                        model_updated += updated
                        print(
                            f"  {model:<30} {chunk_start}->{chunk_end}: "
                            f"{updated} updated ({len(rows)} fetched)"
                        )

                    except Exception as e:
                        print(f"  {model:<30} {chunk_start}->{chunk_end}: ERROR - {e}")

                    time.sleep(RATE_LIMIT_BETWEEN_CALLS)

                total_updated += model_updated

                if idx < len(models) - 1:
                    time.sleep(RATE_LIMIT_BETWEEN_CALLS)

            time.sleep(RATE_LIMIT_BETWEEN_CITIES)

    finally:
        client.close()

    return total_updated


def backfill_historical(
    cities: list[str],
    models_filter: list[str] | None,
    start_date: str,
    end_date: str,
    dry_run: bool = False,
) -> int:
    """Backfill using the Historical Forecast API."""
    init_db()
    total = 0
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120)

    try:
        for city_name in cities:
            city_cfg = CITIES[city_name]
            configured_models = city_cfg.get("nwp_models", NWP_MODELS)

            if models_filter:
                models = [m for m in models_filter if m in configured_models]
                if not models:
                    print(f"\n{city_name}: no matching models in config, skipping")
                    continue
            else:
                models = configured_models

            print(f"\n{'=' * 50}")
            print(f"{city_name} ({len(models)} models, {start_date} to {end_date})")
            print(f"{'=' * 50}")

            for idx, model in enumerate(models):
                # Check existing coverage
                existing = _get_existing_dates(city_name, model)
                all_dates = set(_date_range(start_date, end_date))
                missing = all_dates - existing

                if not missing:
                    print(f"  {model:<30} fully covered, skipping")
                    continue

                print(f"  {model:<30} {len(missing)}/{len(all_dates)} dates missing")

                if dry_run:
                    continue

                # Chunk the date range to avoid API timeouts
                chunks = _chunk_date_range(start_date, end_date)
                model_total = 0

                for chunk_start, chunk_end in chunks:
                    try:
                        data, rows = fetch_historical_forecast(
                            client, model, city_name, city_cfg, chunk_start, chunk_end
                        )

                        if not rows:
                            print(f"    {chunk_start}->{chunk_end}: no data")
                            continue

                        inserted = insert_historical_rows(city_name, model, rows, fetch_ts, data)
                        model_total += inserted
                        print(
                            f"    {chunk_start}->{chunk_end}: "
                            f"{inserted} inserted ({len(rows)} fetched)"
                        )

                    except Exception as e:
                        print(f"    {chunk_start}->{chunk_end}: ERROR - {e}")

                    time.sleep(RATE_LIMIT_BETWEEN_CALLS)

                total += model_total

                if idx < len(models) - 1:
                    time.sleep(RATE_LIMIT_BETWEEN_CALLS)

            time.sleep(RATE_LIMIT_BETWEEN_CITIES)

    finally:
        client.close()

    return total


def backfill_previous_runs(
    cities: list[str],
    models_filter: list[str] | None,
    past_days: int = 92,
    dry_run: bool = False,
) -> int:
    """Backfill using the Previous Runs API (lead-time aware)."""
    init_db()
    total = 0
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=120)

    try:
        for city_name in cities:
            city_cfg = CITIES[city_name]
            configured_models = city_cfg.get("nwp_models", NWP_MODELS)

            if models_filter:
                models = [m for m in models_filter if m in configured_models]
                if not models:
                    print(f"\n{city_name}: no matching models in config, skipping")
                    continue
            else:
                models = configured_models

            print(f"\n{'=' * 50}")
            print(f"{city_name} ({len(models)} models, previous-runs {past_days}d)")
            print(f"{'=' * 50}")

            for idx, model in enumerate(models):
                if dry_run:
                    print(f"  {model:<30} would fetch {past_days}d")
                    continue

                print(f"  {model}...")
                try:
                    data, daily_by_lead = fetch_previous_runs(
                        client, model, city_name, city_cfg, past_days
                    )

                    if not daily_by_lead:
                        print("    no data returned")
                        continue

                    inserted = insert_previous_runs_rows(
                        city_name, model, daily_by_lead, fetch_ts, data
                    )

                    # Summarize by lead
                    lead_counts = defaultdict(int)
                    for date_leads in daily_by_lead.values():
                        for lh in date_leads:
                            lead_counts[lh] += 1
                    summary = ", ".join(
                        f"D-{lh // 24}({c})" for lh, c in sorted(lead_counts.items())
                    )
                    print(f"    {inserted} inserted ({summary})")
                    total += inserted

                except Exception as e:
                    print(f"    ERROR - {e}")

                if idx < len(models) - 1:
                    time.sleep(RATE_LIMIT_BETWEEN_CALLS)

            time.sleep(RATE_LIMIT_BETWEEN_CITIES)

    finally:
        client.close()

    return total


def main():
    parser = argparse.ArgumentParser(description="Backfill NWP forecasts from Open-Meteo APIs")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check coverage gaps only (no backfill)",
    )
    parser.add_argument(
        "--city",
        type=str,
        help="Single city to backfill (default: all US cities)",
    )
    parser.add_argument(
        "--model",
        type=str,
        action="append",
        help="Specific model(s) to backfill (can repeat). Default: all configured for city",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default="2025-01-01",
        help="Start date for backfill (YYYY-MM-DD). Default: 2025-01-01",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=None,
        help="End date for backfill (YYYY-MM-DD). Default: yesterday",
    )
    parser.add_argument(
        "--previous-runs",
        action="store_true",
        help="Use Previous Runs API (lead-time aware) instead of Historical Forecast API",
    )
    parser.add_argument(
        "--past-days",
        type=int,
        default=92,
        help="Days of history for Previous Runs API. Default: 92",
    )
    parser.add_argument(
        "--atmospheric",
        action="store_true",
        help="Backfill atmospheric columns (shortwave, sunshine, precip_hours, gusts, ET0) on existing rows",
    )
    parser.add_argument(
        "--all-cities",
        action="store_true",
        help="Process all 21 cities, not just US",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be fetched without inserting",
    )

    args = parser.parse_args()

    # Determine city list
    if args.city:
        if args.city not in CITIES:
            print(f"Unknown city: {args.city}")
            print(f"Available: {list(CITIES.keys())}")
            sys.exit(1)
        cities = [args.city]
    elif args.all_cities:
        cities = list(CITIES.keys())
    else:
        cities = US_CITIES

    # Default end date = yesterday
    if not args.end_date:
        args.end_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    # Check mode
    if args.check:
        results = check_coverage(cities)
        print_coverage_report(results, reference_start=args.start_date)

        # Summary of what needs backfill
        print(f"\n{'=' * 60}")
        print("BACKFILL RECOMMENDATIONS")
        print(f"{'=' * 60}")
        for city, info in results.items():
            configured = set(info["configured"])
            covered = set(info["coverage"].keys())
            missing = configured - covered
            late_start = [
                m for m in configured & covered if info["coverage"][m]["min_date"] > args.start_date
            ]
            if missing or late_start:
                print(f"\n  {city}:")
                for m in sorted(missing):
                    print(
                        f"    python -m scripts.backfill_nwp --city {city} --model {m} --start-date {args.start_date}"
                    )
                for m in sorted(late_start):
                    actual_start = info["coverage"][m]["min_date"]
                    print(
                        f"    python -m scripts.backfill_nwp --city {city} --model {m} "
                        f"--start-date {args.start_date} --end-date {actual_start}  "
                        f"# data starts {actual_start}"
                    )
        return

    # Atmospheric backfill mode
    if args.atmospheric:
        print(f"Backfill atmospheric data for {len(cities)} cities")
        print(f"Models: {args.model or 'all configured (excl. temp-only)'}")
        print(f"Date range: {args.start_date} to {args.end_date}")
        if args.dry_run:
            print("MODE: DRY RUN (no data will be updated)")
        print()

        total = backfill_atmospheric(
            cities, args.model, args.start_date, args.end_date, args.dry_run
        )

        if not args.dry_run:
            log_collection(
                "backfill_atmospheric",
                "ok",
                f"{len(cities)} cities",
                total,
            )

        print(f"\nAtmospheric backfill complete: {total} rows updated")
        return

    # Backfill mode
    print(f"Backfill NWP forecasts for {len(cities)} cities")
    print(f"Models: {args.model or 'all configured'}")
    if args.previous_runs:
        print(f"API: Previous Runs ({args.past_days}d lookback)")
    else:
        print(f"API: Historical Forecast ({args.start_date} to {args.end_date})")
    if args.dry_run:
        print("MODE: DRY RUN (no data will be inserted)")
    print()

    if args.previous_runs:
        total = backfill_previous_runs(cities, args.model, args.past_days, args.dry_run)
    else:
        total = backfill_historical(
            cities, args.model, args.start_date, args.end_date, args.dry_run
        )

    if not args.dry_run:
        api_name = "previous_runs" if args.previous_runs else "historical_forecast"
        log_collection(
            "backfill_nwp",
            "ok",
            f"{len(cities)} cities, api={api_name}",
            total,
        )

    print(f"\nBackfill complete: {total} total rows inserted")


if __name__ == "__main__":
    main()
