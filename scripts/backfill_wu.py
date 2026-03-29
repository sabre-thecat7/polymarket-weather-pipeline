"""
Backfill Weather Underground daily max temperatures for all cities.

Fetches historical daily max from WU API and stores in wu_daily table.
This is the resolution source — matches what Polymarket uses.

Usage:
    python -m scripts.backfill_wu                    # backfill all cities, last 30 days
    python -m scripts.backfill_wu --days 7           # last 7 days
    python -m scripts.backfill_wu --city NYC         # single city
    python -m scripts.backfill_wu --compare          # compare WU vs station_daily
"""

import argparse
import logging
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger(__name__)


def init_wu_table(conn):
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


def fetch_wu_day(icao: str, country: str, obs_date: str, units: str = "e") -> dict | None:
    """Fetch one day of WU observations."""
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
        with httpx.Client(timeout=15) as client:
            resp = client.get(url, params=params)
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


def backfill_city(conn, city: str, days: int = 30):
    """Backfill WU daily data for one city."""
    cfg = config.CITIES.get(city)
    if not cfg:
        log.warning("Unknown city: %s", city)
        return 0

    icao = cfg["primary_station"]
    country = config.WU_COUNTRY_CODES.get(icao)
    if not country:
        log.warning("No WU country code for %s (%s)", city, icao)
        return 0

    is_c = cfg.get("temperature_unit") == "celsius"
    # Always fetch in imperial (°F) — some stations (e.g., LTBA Istanbul) return
    # empty metric fields with units=m. Convert to °C ourselves for INTL cities.
    units = "e"
    unit_label = "°C" if is_c else "°F"

    # Check existing data
    existing = set()
    for row in conn.execute("SELECT date FROM wu_daily WHERE station = ?", [icao]).fetchall():
        existing.add(row[0])

    today = date.today()
    count = 0

    for d in range(1, days + 1):
        obs_date = (today - timedelta(days=d)).isoformat()
        if obs_date in existing:
            continue

        result = fetch_wu_day(icao, country, obs_date, units)
        if result is None:
            log.info("  %s %s: no data", city, obs_date)
            continue

        max_temp = result["max_temp"]
        store_units = "m" if is_c else "e"
        if is_c:
            # Convert °F → °C for international cities
            max_temp = round((max_temp - 32) * 5.0 / 9.0, 1)
        conn.execute(
            """INSERT OR REPLACE INTO wu_daily
               (station, city, date, max_temp, units, n_obs, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                icao,
                city,
                obs_date,
                max_temp,
                store_units,
                result["n_obs"],
                datetime.now(timezone.utc).isoformat(),
            ],
        )
        count += 1
        log.info(
            "  %s %s: %.1f%s (%d obs)",
            city,
            obs_date,
            result["max_temp"],
            unit_label,
            result["n_obs"],
        )

        # Rate limit: ~1 req/sec to be polite
        time.sleep(0.5)

    conn.commit()
    return count


def compare_sources(conn):
    """Compare WU vs station_daily for all overlapping city-dates."""
    rows = conn.execute("""
        SELECT w.city, w.date, w.max_temp as wu_temp, w.units,
               sd.max_temp_f as station_f, sd.max_temp_c as station_c
        FROM wu_daily w
        JOIN station_daily sd ON sd.station = w.station AND sd.date = w.date
        ORDER BY w.city, w.date
    """).fetchall()

    if not rows:
        print("No overlapping data to compare.")
        return

    print(f"\n{'City':<15} {'Date':<12} {'WU':>7} {'Station':>7} {'Diff':>7} {'Unit'}")
    print("-" * 55)

    diffs = []
    for r in rows:
        wu = r["wu_temp"]
        st = r["station_c"] if r["units"] == "m" else r["station_f"]
        if wu is None or st is None:
            continue
        diff = wu - st
        unit = "°C" if r["units"] == "m" else "°F"
        flag = " ***" if abs(diff) >= 2 else " *" if abs(diff) >= 1 else ""
        print(f"{r['city']:<15} {r['date']:<12} {wu:>7.1f} {st:>7.1f} {diff:>+7.1f} {unit}{flag}")
        diffs.append(abs(diff))

    if diffs:
        print(f"\n--- Summary ({len(diffs)} city-dates) ---")
        print(f"Mean |diff|: {sum(diffs) / len(diffs):.2f}")
        print(f"Median |diff|: {sorted(diffs)[len(diffs) // 2]:.1f}")
        print(f"Max |diff|: {max(diffs):.1f}")
        print(f"Within ±1: {sum(1 for d in diffs if d <= 1)}/{len(diffs)}")
        print(f"Off by >2: {sum(1 for d in diffs if d > 2)}/{len(diffs)}")


def main():
    parser = argparse.ArgumentParser(description="Backfill WU daily temperatures")
    parser.add_argument("--days", type=int, default=30, help="Days to backfill")
    parser.add_argument("--city", type=str, help="Single city to backfill")
    parser.add_argument("--compare", action="store_true", help="Compare WU vs station_daily")
    args = parser.parse_args()

    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    init_wu_table(conn)

    if args.compare:
        compare_sources(conn)
        conn.close()
        return

    cities = [args.city] if args.city else list(config.CITIES.keys())
    total = 0

    for city in cities:
        log.info("Backfilling %s (last %d days)...", city, args.days)
        n = backfill_city(conn, city, args.days)
        total += n

    print(f"\nBackfilled {total} city-dates across {len(cities)} cities.")
    conn.close()


if __name__ == "__main__":
    main()
