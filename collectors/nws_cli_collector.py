"""NWS CLI (Climatological Report) collector — Kalshi resolution source.

Fetches official daily max/min temperatures from NWS Climatological Reports
published via api.weather.gov. This is what Kalshi actually resolves against.

Published once daily ~4-5 PM local per NWS office. We collect every 6h
in the V2 trainer loop to catch all timezone windows.

Usage:
    python -m collectors.nws_cli_collector          # Collect latest CLI products
    python -m collectors.nws_cli_collector --test    # Test parse one product

Stores in: nws_cli_daily table (weather.db)
"""

import json
import logging
import os
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn

log = logging.getLogger(__name__)

API_BASE = "https://api.weather.gov"
USER_AGENT = "polymarket-weather/1.0 (sabre@polymarket)"

# NWS office → Kalshi city mapping
# Each office covers one or more Kalshi cities via their CLI product
OFFICE_CITY_MAP = {
    "KOKX": [("NYC", "KNYC")],
    "KLOT": [("Chicago", "KMDW")],
    "KMFL": [("Miami", "KMIA")],
    "KLOX": [("Los Angeles", "KLAX")],
    "KEWX": [("Austin", "KAUS"), ("San Antonio", "KSAT")],
    "KPSR": [("Phoenix", "KPHX")],
    "KMTR": [("San Francisco", "KSFO")],
    "KFFC": [("Atlanta", "KATL")],
    "KPHI": [("Philadelphia", "KPHL"), ("Washington DC", "KDCA")],
    "KBOU": [("Denver", "KDEN")],
    "KSEW": [("Seattle", "KSEA")],
    "KHGX": [("Houston", "KHOU")],
    "KMPX": [("Minneapolis", "KMSP")],
    "KBOX": [("Boston", "KBOS")],
    "KVEF": [("Las Vegas", "KLAS")],
    "KOUN": [("Oklahoma City", "KOKC")],
    "KLIX": [("New Orleans", "KMSY")],
    "KFWD": [("Dallas", "KDFW")],
}

# All target offices
ALL_OFFICES = list(OFFICE_CITY_MAP.keys())


def _fetch_json(url: str) -> dict:
    """Fetch JSON from NWS API with retry."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/geo+json",
    }
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read())
        except Exception:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
            else:
                raise
    return {}


def _parse_cli_text(text: str) -> dict:
    """Parse NWS CLI product text to extract max/min temps and date.

    Returns dict with: date, max_temp, min_temp, station_name, or empty if parse fails.
    """
    result = {}

    lines = text.split("\n")

    # Extract date from header — multiple formats:
    #   "...CLIMATE SUMMARY FOR APRIL 6 2026..."
    #   "...CLIMATE SUMMARY FOR 06 APR 2026..."
    #   "...FOR 04/06/2026..."
    #   "630 PM PDT MON APR 06 2026"
    months = "JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER"
    months_short = "JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC"
    for line in lines[:25]:
        if "date" in result:
            break

        # "APRIL 6 2026" or "APRIL 06 2026"
        m = re.search(rf"({months})\s+(\d{{1,2}})\s+(\d{{4}})", line, re.IGNORECASE)
        if m:
            try:
                result["date"] = datetime.strptime(
                    f"{m.group(2)} {m.group(1)[:3]} {m.group(3)}", "%d %b %Y"
                ).strftime("%Y-%m-%d")
            except ValueError:
                pass

        # "06 APR 2026"
        m2 = re.search(rf"(\d{{1,2}})\s+({months_short})\s+(\d{{4}})", line, re.IGNORECASE)
        if m2 and "date" not in result:
            try:
                result["date"] = datetime.strptime(
                    f"{m2.group(1)} {m2.group(2)} {m2.group(3)}", "%d %b %Y"
                ).strftime("%Y-%m-%d")
            except ValueError:
                pass

        # "04/06/2026"
        m3 = re.search(r"(\d{2}/\d{2}/\d{4})", line)
        if m3 and "date" not in result:
            try:
                result["date"] = datetime.strptime(m3.group(1), "%m/%d/%Y").strftime("%Y-%m-%d")
            except ValueError:
                pass

        # Extract station code from CLI header (e.g., "CLISMX", "CLINYC")
        if line.strip().startswith("CLI") and len(line.strip()) <= 10:
            result["station_code"] = line.strip()

    # Extract temperatures
    for line in lines:
        upper = line.upper().strip()

        # MAXIMUM temperature line: "MAXIMUM    88    89"
        if upper.startswith("MAXIMUM") and "max_temp" not in result:
            nums = re.findall(r"-?\d+", line)
            if nums:
                try:
                    val = int(nums[0])
                    if -50 < val < 150:
                        result["max_temp"] = val
                except ValueError:
                    pass

        # MINIMUM temperature line
        if upper.startswith("MINIMUM") and "min_temp" not in result:
            nums = re.findall(r"-?\d+", line)
            if nums:
                try:
                    val = int(nums[0])
                    if -60 < val < 130:
                        result["min_temp"] = val
                except ValueError:
                    pass

    return result


def _ensure_table(conn: sqlite3.Connection):
    """Create nws_cli_daily table if not exists."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS nws_cli_daily (
            city TEXT NOT NULL,
            icao TEXT NOT NULL,
            date TEXT NOT NULL,
            max_temp INTEGER,
            min_temp INTEGER,
            nws_office TEXT,
            product_id TEXT,
            fetched_at TEXT,
            PRIMARY KEY (city, date)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_nws_cli_icao_date
        ON nws_cli_daily(icao, date)
    """)


def collect_nws_cli() -> int:
    """Fetch latest NWS CLI products and extract max/min temps.

    Returns number of rows inserted/updated.
    """
    # Fetch recent CLI products (covers ~24h of products across all offices)
    try:
        data = _fetch_json(f"{API_BASE}/products?type=CLI&limit=500")
    except Exception as e:
        log.error("Failed to fetch CLI product list: %s", e)
        return 0

    products = data.get("@graph", [])
    if not products:
        log.warning("No CLI products returned from API")
        return 0

    # Group by office, keep latest per office
    office_products = {}
    for p in products:
        office = p.get("issuingOffice", "")
        if office in OFFICE_CITY_MAP and office not in office_products:
            office_products[office] = p

    log.info(
        "NWS CLI: found %d/%d target offices in %d products",
        len(office_products),
        len(ALL_OFFICES),
        len(products),
    )

    conn = get_conn("weather")
    _ensure_table(conn)

    inserted = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    for office, product in office_products.items():
        product_url = product.get("@id", "")
        if not product_url:
            continue

        try:
            detail = _fetch_json(product_url)
            text = detail.get("productText", "")
            if not text:
                continue

            parsed = _parse_cli_text(text)
            if not parsed.get("date") or not parsed.get("max_temp"):
                log.debug("CLI %s: failed to parse date/max_temp", office)
                continue

            # Insert for each city this office covers
            for city, icao in OFFICE_CITY_MAP[office]:
                try:
                    conn.execute(
                        """INSERT OR REPLACE INTO nws_cli_daily
                           (city, icao, date, max_temp, min_temp, nws_office, product_id, fetched_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            city,
                            icao,
                            parsed["date"],
                            parsed.get("max_temp"),
                            parsed.get("min_temp"),
                            office,
                            product_url.split("/")[-1] if "/" in product_url else "",
                            now_iso,
                        ),
                    )
                    inserted += 1
                except sqlite3.IntegrityError:
                    pass  # Already exists for this city+date

            # Rate limit: 0.5s between product fetches
            time.sleep(0.5)

        except Exception as e:
            log.warning("CLI %s: fetch/parse error: %s", office, e)

    conn.commit()
    conn.close()

    if inserted:
        log.info(
            "NWS CLI: %d rows inserted/updated across %d offices", inserted, len(office_products)
        )

    return inserted


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if "--test" in sys.argv:
        # Test: fetch and parse one product
        data = _fetch_json(f"{API_BASE}/products?type=CLI&limit=10")
        for p in data.get("@graph", []):
            office = p.get("issuingOffice", "")
            if office in OFFICE_CITY_MAP:
                detail = _fetch_json(p["@id"])
                text = detail.get("productText", "")
                parsed = _parse_cli_text(text)
                cities = OFFICE_CITY_MAP[office]
                print(f"{office} → {cities}: {parsed}")
                break
    else:
        n = collect_nws_cli()
        print(f"Collected: {n} rows")

        # Show current data
        conn = get_conn("weather")
        try:
            rows = conn.execute(
                "SELECT city, icao, date, max_temp, min_temp FROM nws_cli_daily ORDER BY date DESC, city LIMIT 20"
            ).fetchall()
            print(f"\nLatest NWS CLI data ({len(rows)} rows):")
            for r in rows:
                print(f"  {r[0]:20s} {r[1]} {r[2]} MAX={r[3]}°F MIN={r[4]}°F")
        finally:
            conn.close()
