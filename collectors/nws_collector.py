"""NWS/NOAA daily temperature collector (K1).

Fetches daily TMAX and TMIN from NCEI Data Service for 20 Kalshi US stations.
Decoupled from existing WU pipeline — writes to nws_daily table only.
Nothing in the signal engine or models reads this table until explicitly wired.

Data source: NCEI Access Data Service v1 (GHCND daily-summaries)
  - No API token required (public data)
  - Rate limit: undisclosed, use 1 req/sec conservative
  - Data lag: 5-7 days (quality control processing)
  - Units: °F via units=standard

Usage:
    python -m collectors.nws_collector                    # fetch all stations, yesterday-7d
    python -m collectors.nws_collector --days 90          # backfill 90 days
    python -m collectors.nws_collector --station KNYC     # single station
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

log = logging.getLogger(__name__)

# ── NCEI Data Service ────────────────────────────────────────────────────────
NCEI_BASE = "https://www.ncei.noaa.gov/access/services/data/v1"
USER_AGENT = "PolymarketWeatherBot/3.0 (NWS collector)"

# ── Station mapping: ICAO → GHCND ID ────────────────────────────────────────
# 20 Kalshi US cities. All resolve via NWS CLI (°F).
# GHCND IDs verified against NCEI daily-summaries dataset.
NWS_STATIONS = {
    "KNYC": {"ghcnd": "USW00094728", "city": "NYC", "name": "Central Park"},
    "KMIA": {"ghcnd": "USW00012839", "city": "Miami", "name": "Miami Intl"},
    "KLAX": {"ghcnd": "USW00023174", "city": "Los Angeles", "name": "LAX Airport"},
    "KAUS": {"ghcnd": "USW00013904", "city": "Austin", "name": "Austin-Bergstrom"},
    "KMDW": {"ghcnd": "USW00014819", "city": "Chicago", "name": "Midway Airport"},
    "KPHX": {"ghcnd": "USW00023183", "city": "Phoenix", "name": "Sky Harbor"},
    "KSFO": {"ghcnd": "USW00023234", "city": "San Francisco", "name": "SFO Airport"},
    "KATL": {"ghcnd": "USW00013874", "city": "Atlanta", "name": "Hartsfield-Jackson"},
    "KPHL": {"ghcnd": "USW00013739", "city": "Philadelphia", "name": "PHL Airport"},
    "KDCA": {"ghcnd": "USW00013743", "city": "Washington DC", "name": "Reagan National"},
    "KDEN": {"ghcnd": "USW00003017", "city": "Denver", "name": "Denver Intl"},
    "KSEA": {"ghcnd": "USW00024233", "city": "Seattle", "name": "Sea-Tac"},
    "KHOU": {"ghcnd": "USW00012918", "city": "Houston", "name": "Hobby Airport"},
    "KMSP": {"ghcnd": "USW00014922", "city": "Minneapolis", "name": "MSP Airport"},
    "KBOS": {"ghcnd": "USW00014739", "city": "Boston", "name": "Logan Intl"},
    "KLAS": {"ghcnd": "USW00023169", "city": "Las Vegas", "name": "Harry Reid Intl"},
    "KOKC": {"ghcnd": "USW00013967", "city": "Oklahoma City", "name": "Will Rogers"},
    "KMSY": {"ghcnd": "USW00012916", "city": "New Orleans", "name": "Louis Armstrong"},
    "KDFW": {"ghcnd": "USW00003927", "city": "Dallas", "name": "DFW Airport"},
    "KSAT": {"ghcnd": "USW00012921", "city": "San Antonio", "name": "San Antonio Intl"},
}

# ── Table creation ───────────────────────────────────────────────────────────

_CREATE_NWS_DAILY = """
CREATE TABLE IF NOT EXISTS nws_daily (
    station TEXT NOT NULL,
    icao TEXT NOT NULL,
    city TEXT NOT NULL,
    date TEXT NOT NULL,
    max_temp REAL,
    min_temp REAL,
    units TEXT NOT NULL DEFAULT 'F',
    source TEXT NOT NULL DEFAULT 'ncei',
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (station, date)
)
"""


def _ensure_table(conn: sqlite3.Connection):
    conn.execute(_CREATE_NWS_DAILY)
    conn.commit()


# ── Fetch logic ──────────────────────────────────────────────────────────────


def fetch_ncei_daily(
    client: httpx.Client,
    ghcnd_ids: list[str],
    start_date: str,
    end_date: str,
) -> list[dict]:
    """Fetch daily TMAX/TMIN from NCEI for multiple stations.

    Returns list of {STATION, DATE, TMAX, TMIN} dicts.
    """
    params = {
        "dataset": "daily-summaries",
        "dataTypes": "TMAX,TMIN",
        "stations": ",".join(ghcnd_ids),
        "startDate": start_date,
        "endDate": end_date,
        "format": "json",
        "units": "standard",  # °F
    }

    try:
        resp = client.get(NCEI_BASE, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return data
        return []
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 429:
            log.warning("NCEI rate limit hit — waiting 60s")
            time.sleep(60)
            return fetch_ncei_daily(client, ghcnd_ids, start_date, end_date)
        log.warning("NCEI API error: %s", e)
        return []
    except Exception as e:
        log.warning("NCEI fetch failed: %s", e)
        return []


# ── Main collector ───────────────────────────────────────────────────────────


def collect_nws_daily(
    target_start: str | None = None,
    target_end: str | None = None,
    station_filter: str | None = None,
    days_back: int = 7,
) -> int:
    """Collect NWS daily temps for all (or one) station.

    Default: fetches last 7 days (accounts for NCEI data lag).
    """
    if target_end is None:
        target_end = (date.today() - timedelta(days=1)).isoformat()
    if target_start is None:
        target_start = (date.today() - timedelta(days=days_back)).isoformat()

    # Filter stations
    stations = NWS_STATIONS
    if station_filter:
        if station_filter in stations:
            stations = {station_filter: stations[station_filter]}
        else:
            log.warning("Unknown station: %s", station_filter)
            return 0

    # Build GHCND ID list
    ghcnd_to_icao = {v["ghcnd"]: k for k, v in stations.items()}
    ghcnd_ids = list(ghcnd_to_icao.keys())

    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA busy_timeout=5000")
    _ensure_table(conn)

    try:
        # Batch fetch — NCEI supports multiple stations in one call
        # Split into chunks of 5 to avoid URL length issues
        total = 0
        now = datetime.now(timezone.utc).isoformat()

        with httpx.Client(headers={"User-Agent": USER_AGENT}) as client:
            for i in range(0, len(ghcnd_ids), 5):
                chunk = ghcnd_ids[i : i + 5]
                log.info(
                    "Fetching NCEI data: %d stations, %s to %s",
                    len(chunk),
                    target_start,
                    target_end,
                )

                rows = fetch_ncei_daily(client, chunk, target_start, target_end)

                for row in rows:
                    ghcnd = row.get("STATION", "")
                    icao = ghcnd_to_icao.get(ghcnd, "")
                    if not icao:
                        continue

                    info = stations[icao]
                    row_date = row.get("DATE", "")[:10]
                    tmax = row.get("TMAX")
                    tmin = row.get("TMIN")

                    if tmax is None:
                        continue

                    conn.execute(
                        """INSERT OR REPLACE INTO nws_daily
                           (station, icao, city, date, max_temp, min_temp, units, source, fetched_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [ghcnd, icao, info["city"], row_date, tmax, tmin, "F", "ncei", now],
                    )
                    total += 1

                conn.commit()
                time.sleep(1)  # Conservative rate limiting

        log.info("NWS collector: %d rows inserted (%s to %s)", total, target_start, target_end)
        return total

    except Exception:
        log.exception("NWS collector failed")
        return 0
    finally:
        conn.close()


# ── CLI ──────────────────────────────────────────────────────────────────────


def main():
    config.setup_logging()
    parser = argparse.ArgumentParser(description="NWS/NOAA daily temp collector")
    parser.add_argument("--days", type=int, default=7, help="Days to look back (default 7)")
    parser.add_argument("--station", type=str, help="Single ICAO station (e.g., KNYC)")
    parser.add_argument("--start", type=str, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end", type=str, help="End date (YYYY-MM-DD)")
    args = parser.parse_args()

    n = collect_nws_daily(
        target_start=args.start,
        target_end=args.end,
        station_filter=args.station,
        days_back=args.days,
    )
    print(f"Collected {n} rows")


if __name__ == "__main__":
    main()
