"""
Collect hourly ASOS observations from IEM and NWS for 8 stations.
Primary: KLGA. Cross-checks: KEWR, KJFK, KNYC, KTEB, KPHL, KALB, KISP.
"""

import csv
import io
import sys
import os
from datetime import datetime, timezone, timedelta

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import STATIONS, IEM_BASE, NWS_BASE, USER_AGENT
from collectors.db import get_db, log_collection


def fetch_iem_hourly(client, station_icao, iem_id):
    """Fetch last 2 hours of obs from IEM ASOS for one station."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=2)

    params = {
        "station": iem_id,
        "data": "tmpf,dwpf,drct,sknt,gust,p01i,vsby,skyc1,mslp",
        "tz": "UTC",
        "format": "comma",
        "latlon": "no",
        "elev": "no",
        "year1": start.strftime("%Y"),
        "month1": start.strftime("%m"),
        "day1": start.strftime("%d"),
        "year2": now.strftime("%Y"),
        "month2": now.strftime("%m"),
        "day2": now.strftime("%d"),
    }

    resp = client.get(IEM_BASE, params=params, timeout=30)
    resp.raise_for_status()

    rows = []
    # IEM prefixes responses with #DEBUG comment lines — strip them
    cleaned = "\n".join(
        line for line in resp.text.splitlines() if not line.startswith("#")
    )
    reader = csv.DictReader(io.StringIO(cleaned))
    for rec in reader:
        obs_time = rec.get("valid")
        if not obs_time:
            continue
        rows.append((
            station_icao,
            obs_time,
            _float(rec.get("tmpf")),
            _float(rec.get("dwpf")),
            _int(rec.get("drct")),
            _float(rec.get("sknt")),
            _float(rec.get("gust")),
            _float(rec.get("mslp")),
            _float(rec.get("vsby")),
            rec.get("skyc1"),
            _float(rec.get("p01i")),
            "iem",
        ))

    return rows


def fetch_nws_latest(client, station_icao):
    """Fetch latest observation from NWS API for one station."""
    url = f"{NWS_BASE}/stations/{station_icao}/observations/latest"
    resp = client.get(url, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    props = data.get("properties", {})
    obs_time = props.get("timestamp")
    if not obs_time:
        return []

    temp_c = _nested_val(props, "temperature")
    dewpoint_c = _nested_val(props, "dewpoint")
    temp_f = _c_to_f(temp_c) if temp_c is not None else None
    dewpoint_f = _c_to_f(dewpoint_c) if dewpoint_c is not None else None

    wind_dir = _nested_val(props, "windDirection")
    wind_speed_kmh = _nested_val(props, "windSpeed")
    wind_gust_kmh = _nested_val(props, "windGust")
    wind_speed_kt = _kmh_to_kt(wind_speed_kmh) if wind_speed_kmh is not None else None
    wind_gust_kt = _kmh_to_kt(wind_gust_kmh) if wind_gust_kmh is not None else None

    pressure_pa = _nested_val(props, "barometricPressure")
    pressure_mb = round(pressure_pa / 100, 1) if pressure_pa is not None else None

    visibility_m = _nested_val(props, "visibility")
    visibility_mi = round(visibility_m / 1609.344, 1) if visibility_m is not None else None

    sky = None
    cloud_layers = props.get("cloudLayers") or []
    if cloud_layers:
        sky = cloud_layers[0].get("amount")

    precip_mm = _nested_val(props, "precipitationLastHour")
    precip_in = round(precip_mm / 25.4, 2) if precip_mm is not None else None

    return [(
        station_icao,
        obs_time,
        temp_f,
        dewpoint_f,
        _int(wind_dir),
        wind_speed_kt,
        wind_gust_kt,
        pressure_mb,
        visibility_mi,
        sky,
        precip_in,
        "nws",
    )]


def collect_stations():
    """Fetch observations from all stations via IEM + NWS and insert."""
    total_inserted = 0
    errors = []

    client = httpx.Client(
        headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
        follow_redirects=True,
    )

    try:
        for icao, info in STATIONS.items():
            # IEM hourly
            try:
                rows = fetch_iem_hourly(client, icao, info["iem_id"])
                inserted = _insert_obs(rows)
                total_inserted += inserted
                print(f"  {icao} IEM: {inserted} rows inserted")
            except Exception as e:
                errors.append(f"{icao}/iem: {e}")
                print(f"  {icao} IEM: ERROR — {e}")

            # NWS latest
            try:
                rows = fetch_nws_latest(client, icao)
                inserted = _insert_obs(rows)
                total_inserted += inserted
                print(f"  {icao} NWS: {inserted} rows inserted")
            except Exception as e:
                errors.append(f"{icao}/nws: {e}")
                print(f"  {icao} NWS: ERROR — {e}")
    finally:
        client.close()

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("station", status, msg, total_inserted)
    print(f"Station collection done: {total_inserted} rows, status={status}")
    return total_inserted


def _insert_obs(rows):
    if not rows:
        return 0
    conn = get_db()
    try:
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_obs_hourly "
            "(station, obs_time, temp_f, dewpoint_f, wind_dir, wind_speed_kt, "
            "wind_gust_kt, pressure_mb, visibility_mi, sky_condition, "
            "precip_1hr_in, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _nested_val(props, key):
    """Extract value from NWS {'value': X, 'unitCode': ...} fields."""
    obj = props.get(key)
    if isinstance(obj, dict):
        return obj.get("value")
    return obj


def _c_to_f(c):
    return round(c * 9 / 5 + 32, 1) if c is not None else None


def _kmh_to_kt(kmh):
    return round(kmh / 1.852, 1) if kmh is not None else None


def _float(val):
    if val is None or val == "" or val == "M":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _int(val):
    if val is None or val == "" or val == "M":
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


if __name__ == "__main__":
    collect_stations()
