"""
Collect daily max temperatures from Weather Underground for all 21 cities.

WU is the resolution source — matches what Polymarket uses to settle markets.
Fetches yesterday's data once daily (scheduled at 08:00 UTC).

Usage:
    python -m collectors.wu_collector          # collect yesterday for all cities
    python -m collectors.wu_collector --city NYC  # single city
"""

import argparse
import logging
import time
from datetime import date, datetime, timedelta, timezone

import httpx

import config
from collectors.db import log_collection
from db_router import get_conn

log = logging.getLogger(__name__)

# Derive US cities from config — NOT a hardcoded list (Austin, Denver, Houston, LA, SF were missing)
US_CITIES = {
    name for name, cfg in config.CITIES.items() if cfg.get("temperature_unit") != "celsius"
}


def _init_wu_table(conn):
    """Ensure wu_daily table exists."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS wu_daily (
            station TEXT NOT NULL,
            city TEXT NOT NULL,
            date TEXT NOT NULL,
            max_temp REAL,
            units TEXT NOT NULL,
            n_obs INTEGER,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (station, date)
        )
    """)
    conn.commit()


def fetch_wu_day(
    client: httpx.Client, icao: str, country: str, obs_date: str, units: str = "e"
) -> dict | None:
    """Fetch one day of WU observations for a single station.

    Args:
        client: httpx client (reused across cities for connection pooling)
        icao: ICAO station code (e.g. KLGA)
        country: WU country code (e.g. US)
        obs_date: ISO date string (YYYY-MM-DD)
        units: 'e' for imperial (Fahrenheit), 'm' for metric (Celsius)

    Returns:
        {"max_temp": float, "n_obs": int} or None on failure
    """
    location = f"{icao}:9:{country}"
    date_str = obs_date.replace("-", "")
    url = f"{config.WU_API_BASE}/{location}/observations/historical.json"
    params = {
        "apiKey": config.WU_API_KEY,
        "units": units,
        "startDate": date_str,
        "endDate": date_str,
    }

    try:
        resp = client.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        obs_list = data.get("observations", [])
        if not obs_list:
            return None

        temps = [o["temp"] for o in obs_list if o.get("temp") is not None]
        if not temps:
            return None

        return {
            "max_temp": max(temps),
            "n_obs": len(obs_list),
        }
    except Exception as e:
        log.warning("WU API failed for %s %s: %s", icao, obs_date, e)
        return None


def collect_wu_daily(target_date: str | None = None, city_filter: str | None = None) -> int:
    """Collect WU daily max temps for all (or one) city.

    Fetches yesterday's data by default. Skips cities that already have
    data for the target date in wu_daily.

    Args:
        target_date: ISO date string (YYYY-MM-DD). Defaults to yesterday.
        city_filter: If set, only collect for this city.

    Returns:
        Number of rows inserted.
    """
    if target_date is None:
        target_date = (date.today() - timedelta(days=1)).isoformat()

    if city_filter and city_filter not in config.CITIES:
        log.warning("Unknown city: %s", city_filter)
        return 0
    cities = {city_filter: config.CITIES[city_filter]} if city_filter else config.CITIES

    total = 0
    errors = []

    conn = get_conn("weather")
    try:
        _init_wu_table(conn)

        # Check which cities already have data for this date
        existing = set()
        for row in conn.execute(
            "SELECT station FROM wu_daily WHERE date = ?", [target_date]
        ).fetchall():
            existing.add(row[0])

        with httpx.Client(timeout=15) as client:
            for city_name, cfg in cities.items():
                icao = cfg["primary_station"]

                # Skip if already collected
                if icao in existing:
                    log.debug(
                        "WU %s (%s) %s: already exists, skipping", city_name, icao, target_date
                    )
                    continue

                country = config.WU_COUNTRY_CODES.get(icao)
                if not country:
                    log.warning("No WU country code for %s (%s)", city_name, icao)
                    errors.append(f"{city_name}: no country code")
                    continue

                # International cities use metric (Celsius), US cities use imperial
                is_intl = city_name not in US_CITIES
                units = "m" if is_intl else "e"
                unit_label = "C" if is_intl else "F"

                try:
                    result = fetch_wu_day(client, icao, country, target_date, units)
                except Exception as e:
                    log.error("WU %s (%s) %s: %s", city_name, icao, target_date, e)
                    errors.append(f"{city_name}: {e}")
                    time.sleep(0.5)
                    continue

                if result is None:
                    log.info("WU %s (%s) %s: no data", city_name, icao, target_date)
                    time.sleep(0.5)
                    continue

                conn.execute(
                    """INSERT OR REPLACE INTO wu_daily
                       (station, city, date, max_temp, units, n_obs, fetched_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    [
                        icao,
                        city_name,
                        target_date,
                        result["max_temp"],
                        units,
                        result["n_obs"],
                        datetime.now(timezone.utc).isoformat(),
                    ],
                )
                total += 1
                log.info(
                    "WU %s (%s) %s: %.1f%s (%d obs)",
                    city_name,
                    icao,
                    target_date,
                    result["max_temp"],
                    unit_label,
                    result["n_obs"],
                )

                # Rate limit: 0.5 sec between requests
                time.sleep(0.5)

        conn.commit()
    finally:
        conn.close()

    status = "ok" if not errors else "partial" if total > 0 else "error"
    msg = f"{total}/{len(cities)} cities collected for {target_date}"
    if errors:
        msg += f"; errors: {'; '.join(errors[:5])}"
    log_collection("wu_daily", status, msg, total)

    log.info("WU daily collection: %d cities for %s (status=%s)", total, target_date, status)
    return total


if __name__ == "__main__":
    from config import setup_logging

    setup_logging()

    parser = argparse.ArgumentParser(description="Collect WU daily temperatures")
    parser.add_argument("--city", type=str, help="Single city to collect")
    parser.add_argument("--date", type=str, help="Target date (YYYY-MM-DD, default: yesterday)")
    args = parser.parse_args()

    n = collect_wu_daily(target_date=args.date, city_filter=args.city)
    print(f"Collected {n} city-dates.")
