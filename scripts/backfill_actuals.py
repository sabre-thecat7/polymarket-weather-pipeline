"""
Backfill historical daily highs/lows from IEM for all US city stations.
Covers Jan 1 2025 to present.

Usage:
    python -m scripts.backfill_actuals                # All US stations
    python -m scripts.backfill_actuals --city Chicago  # Single city
"""

import csv
import io
import os
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import get_db, init_db, log_collection
from config import CITIES, STATIONS, USER_AGENT

IEM_DAILY_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/daily.py"

START_YEAR = 2025
START_MONTH = 1
START_DAY = 1

# US cities with IEM stations
US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]


def backfill_station_daily(station_icao, iem_id, network):
    """Fetch daily summaries from IEM daily.py for one station."""
    now = datetime.now(timezone.utc)

    params = {
        "station": iem_id,
        "network": network,
        "year1": str(START_YEAR),
        "month1": str(START_MONTH),
        "day1": str(START_DAY),
        "year2": now.strftime("%Y"),
        "month2": now.strftime("%m"),
        "day2": now.strftime("%d"),
        "format": "comma",
    }

    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60)
    try:
        resp = client.get(IEM_DAILY_URL, params=params)
        resp.raise_for_status()
    finally:
        client.close()

    cleaned = "\n".join(line for line in resp.text.splitlines() if not line.startswith("#"))
    reader = csv.DictReader(io.StringIO(cleaned))

    rows = []
    for rec in reader:
        date = rec.get("day")
        if not date:
            continue
        rows.append(
            (
                station_icao,
                date,
                _float(rec.get("max_temp_f")),
                _float(rec.get("min_temp_f")),
                _float(rec.get("max_wind_speed_kts")),
                _int(rec.get("avg_wind_drct")),
                _float(rec.get("precip_in")),
                "iem",
            )
        )

    return rows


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
                return
            cities = [city]

    # Build station list from selected cities
    stations_to_fetch = []
    for city_name in cities:
        cfg = CITIES[city_name]
        network = cfg.get("iem_network")
        if not network:
            print(f"  {city_name}: no IEM network configured, skipping")
            continue
        for icao, info in cfg["stations"].items():
            stn_network = info.get("iem_network", network)
            stations_to_fetch.append((icao, info["iem_id"], stn_network, city_name))

    # Also include NYC upstream stations
    if "NYC" in cities:
        for icao, info in STATIONS.items():
            if info.get("city") == "NYC" and icao not in [s[0] for s in stations_to_fetch]:
                stations_to_fetch.append((icao, info["iem_id"], info["iem_network"], "NYC"))

    print(f"Backfilling {len(stations_to_fetch)} stations from {len(cities)} cities\n")

    total = 0
    for icao, iem_id, network, city_name in stations_to_fetch:
        print(f"  {icao} ({city_name})...")
        try:
            rows = backfill_station_daily(icao, iem_id, network)
            if not rows:
                print("    no data returned")
                continue

            conn = get_db()
            try:
                cur = conn.executemany(
                    "INSERT OR IGNORE INTO station_daily "
                    "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
                    "dominant_wind_dir, total_precip_in, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                conn.commit()
                inserted = cur.rowcount
                total += inserted
                print(f"    {inserted} days inserted ({len(rows)} fetched)")
            finally:
                conn.close()
        except Exception as e:
            print(f"    ERROR — {e}")

    log_collection(
        "backfill_actuals",
        "ok",
        f"{len(cities)} cities from {START_YEAR}-{START_MONTH:02d}-{START_DAY:02d}",
        total,
    )
    print(f"\nBackfill complete: {total} total daily rows inserted")


def _float(val):
    if val is None or val == "" or val == "M" or val == "None":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _int(val):
    if val is None or val == "" or val == "M" or val == "None":
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


if __name__ == "__main__":
    main()
