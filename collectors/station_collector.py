"""
Collect hourly ASOS observations from IEM and NWS for 8 stations.
Primary: KLGA. Cross-checks: KEWR, KJFK, KNYC, KTEB, KPHL, KALB, KISP.
"""

import csv
import io
import logging
import os
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import fetch_with_retry, log_collection
from config import CITIES, IEM_BASE, NWS_BASE, OPEN_METEO_BASE, STATIONS, USER_AGENT, _c_to_f
from db_router import get_conn

log = logging.getLogger(__name__)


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

    resp = fetch_with_retry(client, IEM_BASE, params=params, timeout=30)

    rows = []
    # IEM prefixes responses with #DEBUG comment lines — strip them
    cleaned = "\n".join(line for line in resp.text.splitlines() if not line.startswith("#"))
    reader = csv.DictReader(io.StringIO(cleaned))
    for rec in reader:
        obs_time = rec.get("valid")
        if not obs_time:
            continue
        rows.append(
            (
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
            )
        )

    return rows


def fetch_nws_latest(client, station_icao):
    """Fetch latest observation from NWS API for one station."""
    url = f"{NWS_BASE}/stations/{station_icao}/observations/latest"
    resp = fetch_with_retry(client, url, timeout=30)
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

    return [
        (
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
        )
    ]


def collect_stations():
    """Fetch observations from all stations via IEM + NWS and insert."""
    total_inserted = 0
    errors = []

    with httpx.Client(
        headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
        follow_redirects=True,
    ) as client:
        for icao, info in STATIONS.items():
            # IEM hourly
            try:
                rows = fetch_iem_hourly(client, icao, info["iem_id"])
                inserted = _insert_obs(rows)
                total_inserted += inserted
                log.info("%s IEM: %d rows inserted", icao, inserted)
            except (httpx.HTTPError, ValueError, KeyError) as e:
                errors.append(f"{icao}/iem: {e}")
                log.error("%s IEM: %s", icao, e)

            # NWS latest
            try:
                rows = fetch_nws_latest(client, icao)
                inserted = _insert_obs(rows)
                total_inserted += inserted
                log.info("%s NWS: %d rows inserted", icao, inserted)
            except (httpx.HTTPError, ValueError, KeyError) as e:
                errors.append(f"{icao}/nws: {e}")
                log.error("%s NWS: %s", icao, e)

        # Roll up hourly obs into daily summaries for any missing dates.
        try:
            rollup_count = rollup_daily()
            total_inserted += rollup_count
        except (ValueError,) as e:
            errors.append(f"rollup: {e}")
            log.error("Daily rollup: %s", e)

        # Retry IEM daily for dates that only have obs_rollup.
        try:
            retry_count = retry_iem_daily(client)
            total_inserted += retry_count
        except (httpx.HTTPError, ValueError, KeyError) as e:
            errors.append(f"iem_daily_retry: {e}")
            log.error("IEM daily retry: %s", e)

        # Collect international city hourly obs from Open-Meteo
        try:
            intl_hourly_count = collect_international_hourly()
            total_inserted += intl_hourly_count
        except Exception as e:
            errors.append(f"intl_hourly: {e}")
            log.error("International hourly obs: %s", e)

        # Collect international city daily actuals from Open-Meteo
        try:
            intl_count = collect_international_actuals()
            total_inserted += intl_count
        except Exception as e:
            errors.append(f"intl_actuals: {e}")
            log.error("International actuals: %s", e)

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("station", status, msg, total_inserted)
    log.info("Station collection done: %d rows, status=%s", total_inserted, status)
    return total_inserted


def _et_offset_hours():
    """Return current UTC→ET offset as a string like '-4 hours' or '-5 hours'.
    Handles EST/EDT automatically via system timezone data."""
    now = datetime.now(timezone.utc)
    et_offset = now.astimezone(ZoneInfo("America/New_York")).utcoffset()
    hours = int(et_offset.total_seconds() // 3600)
    return f"{hours} hours"


def rollup_daily():
    """
    Synthesize station_daily rows from station_obs_hourly for dates
    that have hourly obs but no daily summary yet.

    Handles mixed timestamp formats:
      - IEM: local ET strings like '2026-03-09 14:51'
      - NWS: UTC ISO strings like '2026-03-09T19:45:00+00:00'

    We normalize to ET local date using:
      - IEM (no '+'/T with +): date(obs_time) — already local
      - NWS (contains '+'): date(obs_time, offset) — UTC to ET

    Only rolls up dates that are complete (yesterday or earlier) with
    >= 18 hourly obs to avoid partial days.
    """
    et_offset = _et_offset_hours()
    with closing(get_conn("weather")) as conn:
        rows = conn.execute(
            """
            WITH obs_local AS (
                SELECT station, temp_f, wind_speed_kt,
                       CASE
                           WHEN obs_time LIKE '%+%'
                           THEN date(obs_time, ?)
                           ELSE date(obs_time)
                       END AS local_date
                FROM station_obs_hourly
                WHERE temp_f IS NOT NULL
            ),
            hourly_days AS (
                SELECT station,
                       local_date,
                       MAX(temp_f) AS max_temp_f,
                       MIN(temp_f) AS min_temp_f,
                       MAX(wind_speed_kt) AS max_wind_kt,
                       COUNT(*) AS obs_count
                FROM obs_local
                WHERE local_date < date('now', ?)
                GROUP BY station, local_date
                HAVING obs_count >= 18
            )
            SELECT h.station, h.local_date, h.max_temp_f, h.min_temp_f,
                   h.max_wind_kt
            FROM hourly_days h
            LEFT JOIN station_daily d
              ON h.station = d.station
             AND h.local_date = d.date
             AND d.source = 'obs_rollup'
            LEFT JOIN station_daily iem
              ON h.station = iem.station
             AND h.local_date = iem.date
             AND iem.source = 'iem'
            WHERE d.id IS NULL
              AND iem.id IS NULL
            ORDER BY h.station, h.local_date
        """,
            [et_offset, et_offset],
        ).fetchall()

        if not rows:
            updated = _update_stale_rollups(conn, et_offset)
            return updated

        # Add max_temp_c and min_temp_c conversions for international cities
        rows_with_c = [
            (
                r[0],
                r[1],
                r[2],
                r[3],
                r[4],
                round((r[2] - 32) * 5.0 / 9.0, 2) if r[2] is not None else None,
                round((r[3] - 32) * 5.0 / 9.0, 2) if r[3] is not None else None,
            )
            for r in rows
        ]
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_daily "
            "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
            "dominant_wind_dir, total_precip_in, source, max_temp_c, min_temp_c) "
            "VALUES (?, ?, ?, ?, ?, NULL, NULL, 'obs_rollup', ?, ?)",
            rows_with_c,
        )
        conn.commit()
        inserted = cur.rowcount
        if inserted:
            log.info("Daily rollup: %d days synthesized from hourly obs", inserted)

        updated = _update_stale_rollups(conn, et_offset)
        return inserted + updated


def _update_stale_rollups(conn, et_offset):
    """
    Update obs_rollup rows where the hourly max has changed
    (e.g., rollup ran on a partial day that's now complete).
    """
    rows = conn.execute(
        """
        WITH obs_local AS (
            SELECT station, temp_f,
                   CASE
                       WHEN obs_time LIKE '%+%'
                       THEN date(obs_time, ?)
                       ELSE date(obs_time)
                   END AS local_date
            FROM station_obs_hourly
            WHERE temp_f IS NOT NULL
        ),
        hourly_max AS (
            SELECT station, local_date, MAX(temp_f) AS hourly_max_f
            FROM obs_local
            WHERE local_date < date('now', ?)
            GROUP BY station, local_date
        )
        SELECT d.id, h.hourly_max_f
        FROM station_daily d
        JOIN hourly_max h
          ON d.station = h.station AND d.date = h.local_date
        WHERE d.source = 'obs_rollup'
          AND ABS(d.max_temp_f - h.hourly_max_f) > 0.1
    """,
        [et_offset, et_offset],
    ).fetchall()

    if not rows:
        return 0

    for row_id, new_max in rows:
        new_max_c = round((new_max - 32) * 5.0 / 9.0, 2) if new_max is not None else None
        conn.execute(
            "UPDATE station_daily SET max_temp_f = ?, max_temp_c = ? WHERE id = ?",
            [new_max, new_max_c, row_id],
        )
    conn.commit()
    if rows:
        log.info("Daily rollup: %d stale rows updated", len(rows))
    return len(rows)


IEM_DAILY_API = "https://mesonet.agron.iastate.edu/api/1/daily.json"


def retry_iem_daily(client):
    """
    Replace obs_rollup entries with authoritative IEM daily summaries.

    Polls the IEM daily JSON API for dates that only have obs_rollup
    source. When IEM has the real value, updates station_daily.
    """
    with closing(get_conn("weather")) as conn:
        rollup_dates = conn.execute("""
            SELECT r.station, r.date, r.id, r.max_temp_f
            FROM station_daily r
            WHERE r.source = 'obs_rollup'
            AND NOT EXISTS (
                SELECT 1 FROM station_daily d
                WHERE d.station = r.station AND d.date = r.date
                AND d.source = 'iem'
            )
            ORDER BY r.date
        """).fetchall()

        if not rollup_dates:
            return 0

        # Group by station to minimize API calls.
        by_station = {}
        for station, date, row_id, old_max in rollup_dates:
            if station not in by_station:
                by_station[station] = []
            by_station[station].append((date, row_id, old_max))

        updated = 0
        for station, entries in by_station.items():
            info = STATIONS.get(station)
            if not info:
                continue
            iem_id = info["iem_id"]

            dates = [e[0] for e in entries]
            min_date = min(dates)
            max_date = max(dates)

            try:
                network = info.get("iem_network")
                if not network:
                    log.warning("No iem_network for station %s, skipping retry", station)
                    continue
                resp = fetch_with_retry(
                    client,
                    IEM_DAILY_API,
                    params={
                        "station": iem_id,
                        "network": network,
                        "year1": min_date[:4],
                        "month1": str(int(min_date[5:7])),
                        "day1": str(int(min_date[8:10])),
                        "year2": max_date[:4],
                        "month2": str(int(max_date[5:7])),
                        "day2": str(int(max_date[8:10])),
                    },
                    timeout=30,
                )
                api_data = resp.json()
            except (httpx.HTTPError, ValueError) as e:
                log.warning("IEM daily retry %s: API error — %s", station, e)
                continue

            # Build lookup of date → max_tmpf from API response.
            iem_by_date = {}
            for row in api_data.get("data", []):
                d = row.get("date")
                max_t = row.get("max_tmpf")
                if d and max_t is not None:
                    iem_by_date[d] = max_t

            # Update obs_rollup → iem for dates where API has data.
            for date, row_id, old_max in entries:
                if date in iem_by_date:
                    new_max = iem_by_date[date]
                    conn.execute(
                        "UPDATE station_daily SET max_temp_f = ?, source = 'iem' WHERE id = ?",
                        [new_max, row_id],
                    )
                    if abs(new_max - old_max) > 0.1:
                        log.info(
                            "IEM daily retry: %s %s %.1f→%.1f°F", station, date, old_max, new_max
                        )
                    updated += 1

        conn.commit()
        if updated:
            log.info("IEM daily retry: %d rows upgraded from obs_rollup → iem", updated)
        return updated


def collect_international_hourly():
    """
    Fetch recent hourly temperature observations for international cities
    from Open-Meteo and insert into station_obs_hourly.

    Uses the forecast API with past_days=2 to get hourly temperature_2m
    (observation-quality reanalysis for past hours). This enables the
    live tracker to work for international cities the same way it works
    for US cities via IEM/NWS.

    Fetches in native °C for international cities, stores both temp_f
    (backward compat) and temp_c (native) columns.
    """
    FORECAST_URL = f"{OPEN_METEO_BASE}/forecast"
    intl_cities = {
        name: cfg
        for name, cfg in CITIES.items()
        if not cfg.get("stations")  # no IEM stations = international
    }

    if not intl_cities:
        return 0

    total = 0
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60)
    try:
        for city_name, cfg in intl_cities.items():
            station = cfg["primary_station"]
            native_unit = cfg.get("temperature_unit", "fahrenheit")
            try:
                resp = fetch_with_retry(
                    client,
                    FORECAST_URL,
                    params={
                        "latitude": cfg["lat"],
                        "longitude": cfg["lon"],
                        "hourly": "temperature_2m",
                        "temperature_unit": native_unit,
                        "timezone": cfg["tz"],
                        "past_days": 2,
                        "forecast_days": 0,
                    },
                    timeout=30,
                )
                data = resp.json()
            except (httpx.HTTPError, ValueError) as e:
                log.warning("Intl hourly %s: %s", city_name, e)
                continue

            hourly = data.get("hourly", {})
            times = hourly.get("time", [])
            temps = hourly.get("temperature_2m", [])

            is_celsius = native_unit == "celsius"
            rows = []
            for i, obs_time in enumerate(times):
                raw_temp = temps[i] if i < len(temps) else None
                if raw_temp is None:
                    continue
                temp_f = _c_to_f(raw_temp) if is_celsius else raw_temp
                temp_c = raw_temp if is_celsius else None
                rows.append(
                    (
                        station,
                        obs_time,  # local ISO string like '2026-03-08T14:00'
                        temp_f,
                        None,  # dewpoint_f
                        None,  # wind_dir
                        None,  # wind_speed_kt
                        None,  # wind_gust_kt
                        None,  # pressure_mb
                        None,  # visibility_mi
                        None,  # sky_condition
                        None,  # precip_1hr_in
                        "open_meteo",
                        temp_c,
                    )
                )

            if rows:
                inserted = _insert_obs_with_celsius(rows)
                total += inserted
                if inserted:
                    log.info("%s: %d intl hourly obs inserted", city_name, inserted)
    finally:
        client.close()

    if total:
        log.info("International hourly obs: %d total rows inserted", total)
    return total


def collect_international_actuals():
    """
    Fetch recent daily actuals for international cities from Open-Meteo.

    Uses the forecast API with past_days=7 to get observation-quality
    daily max/min temperatures. Fetches in native °C, stores both _f
    (backward compat) and _c (native) columns.
    """
    FORECAST_URL = f"{OPEN_METEO_BASE}/forecast"
    intl_cities = {
        name: cfg
        for name, cfg in CITIES.items()
        if not cfg.get("stations")  # no IEM stations = international
    }

    if not intl_cities:
        return 0

    total = 0
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60)
    try:
        for city_name, cfg in intl_cities.items():
            station = cfg["primary_station"]
            native_unit = cfg.get("temperature_unit", "fahrenheit")
            is_celsius = native_unit == "celsius"
            try:
                resp = client.get(
                    FORECAST_URL,
                    params={
                        "latitude": cfg["lat"],
                        "longitude": cfg["lon"],
                        "daily": "temperature_2m_max,temperature_2m_min",
                        "temperature_unit": native_unit,
                        "timezone": cfg["tz"],
                        "past_days": 7,
                        "forecast_days": 0,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
            except (httpx.HTTPError, ValueError) as e:
                log.warning("Intl actuals %s: %s", city_name, e)
                continue

            daily = data.get("daily", {})
            dates = daily.get("time", [])
            highs = daily.get("temperature_2m_max", [])
            lows = daily.get("temperature_2m_min", [])

            rows = []
            for i, date in enumerate(dates):
                raw_high = highs[i] if i < len(highs) else None
                raw_low = lows[i] if i < len(lows) else None
                if raw_high is None:
                    continue
                high_f = _c_to_f(raw_high) if is_celsius else raw_high
                low_f = _c_to_f(raw_low) if is_celsius and raw_low is not None else raw_low
                high_c = raw_high if is_celsius else None
                low_c = raw_low if is_celsius else None
                rows.append(
                    (station, date, high_f, low_f, None, None, None, "open_meteo", high_c, low_c)
                )

            if rows:
                conn = get_conn("weather")
                try:
                    cur = conn.executemany(
                        "INSERT OR IGNORE INTO station_daily "
                        "(station, date, max_temp_f, min_temp_f, max_wind_kt, "
                        "dominant_wind_dir, total_precip_in, source, "
                        "max_temp_c, min_temp_c) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    conn.commit()
                    inserted = cur.rowcount
                    total += inserted
                    if inserted:
                        log.info("%s: %d intl actuals inserted", city_name, inserted)
                finally:
                    conn.close()
    finally:
        client.close()

    if total:
        log.info("International actuals: %d total rows inserted", total)
    return total


# ------------------------------------------------------------------
# METAR collector (aviationweather.gov) — all 21 cities, single call
# ------------------------------------------------------------------

METAR_URL = "https://aviationweather.gov/api/data/metar"

# Build the list of all primary station ICAOs from config
_ALL_ICAOS = [cfg["primary_station"] for cfg in CITIES.values()]


def fetch_metar_all(client: httpx.Client, hours: int = 2) -> list[dict]:
    """
    Fetch recent METARs for all 21 primary stations in a single API call.

    Returns list of parsed observation dicts:
        {station, obs_time_utc, temp_c, dewpoint_c, wind_speed_kt,
         wind_dir, wind_gust_kt, pressure_mb, visibility_mi, sky_condition}
    """
    ids = ",".join(_ALL_ICAOS)
    resp = fetch_with_retry(
        client,
        METAR_URL,
        params={"ids": ids, "format": "json", "hours": hours},
        timeout=30,
    )
    raw = resp.json()
    if not isinstance(raw, list):
        log.warning("METAR API returned unexpected format: %s", type(raw))
        return []

    observations = []
    for obs in raw:
        icao = obs.get("icaoId")
        if not icao or icao not in _ALL_ICAOS:
            continue

        # obsTime is unix timestamp (seconds)
        obs_ts = obs.get("obsTime")
        if obs_ts is None:
            continue
        obs_dt = datetime.fromtimestamp(obs_ts, tz=timezone.utc)
        obs_time_str = obs_dt.strftime("%Y-%m-%d %H:%M:%S")

        temp_c = obs.get("temp")
        dewp_c = obs.get("dewp")
        wspd = obs.get("wspd")
        wdir = obs.get("wdir")
        if isinstance(wdir, str) and wdir == "VRB":
            wdir = None
        wgst = obs.get("wgst")
        # altim is altimeter in hPa
        altim = obs.get("altim")
        visib = obs.get("visib")
        # Cloud layers
        clouds = obs.get("clouds", [])
        sky = clouds[0].get("cover", "") if clouds else None

        observations.append(
            {
                "station": icao,
                "obs_time_utc": obs_time_str,
                "obs_dt": obs_dt,
                "temp_c": temp_c,
                "dewpoint_c": dewp_c,
                "wind_speed_kt": wspd,
                "wind_dir": wdir,
                "wind_gust_kt": wgst,
                "pressure_mb": altim,
                "visibility_mi": visib,
                "sky_condition": sky,
            }
        )

    return observations


def collect_metar() -> dict:
    """
    Fetch METARs for all 21 stations, insert into DB, and return
    per-city running max temperatures for the current local date.

    Returns:
        {city_name: {"max_so_far": float, "unit": "F"|"C",
                     "last_obs_utc": str, "n_obs": int}}
    """
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30)
    try:
        observations = fetch_metar_all(client)
    except (httpx.HTTPError, ValueError) as e:
        log.error("METAR fetch failed: %s", e)
        return {}
    finally:
        client.close()

    if not observations:
        return {}

    # Build station→city lookup
    station_to_city = {}
    for city_name, cfg in CITIES.items():
        station_to_city[cfg["primary_station"]] = city_name

    # Insert into station_obs_hourly and compute running max per city-date
    rows_to_insert = []
    city_obs: dict[str, list] = {}

    for obs in observations:
        icao = obs["station"]
        city_name = station_to_city.get(icao)
        if not city_name:
            continue

        cfg = CITIES[city_name]
        is_celsius = cfg.get("temperature_unit") == "celsius"
        temp_c = obs["temp_c"]
        if temp_c is None:
            continue

        temp_f = _c_to_f(temp_c)

        # Convert obs time to city's local date for running max tracking
        tz = ZoneInfo(cfg["tz"])
        local_dt = obs["obs_dt"].astimezone(tz)

        rows_to_insert.append(
            (
                icao,
                obs["obs_time_utc"],
                temp_f,
                _c_to_f(obs["dewpoint_c"]) if obs["dewpoint_c"] is not None else None,
                obs["wind_dir"],
                obs["wind_speed_kt"],
                obs["wind_gust_kt"],
                obs["pressure_mb"],
                obs["visibility_mi"],
                obs["sky_condition"],
                None,  # precip_1hr_in
                "metar",
                temp_c,
            )
        )

        if city_name not in city_obs:
            city_obs[city_name] = []
        # Track native temp for running max
        native_temp = temp_c if is_celsius else temp_f
        city_obs[city_name].append(
            {
                "temp": native_temp,
                "obs_utc": obs["obs_time_utc"],
                "local_dt": local_dt,
            }
        )

    # Insert observations
    if rows_to_insert:
        inserted = _insert_obs_with_celsius(rows_to_insert)
        log.info("METAR: %d/%d obs inserted", inserted, len(rows_to_insert))

    # Compute running max for today's local date per city
    running_maxes = {}
    for city_name, obs_list in city_obs.items():
        cfg = CITIES[city_name]
        tz = ZoneInfo(cfg["tz"])
        today_local = datetime.now(tz).strftime("%Y-%m-%d")
        is_celsius = cfg.get("temperature_unit") == "celsius"

        today_obs = [o for o in obs_list if o["local_dt"].strftime("%Y-%m-%d") == today_local]
        if not today_obs:
            continue

        max_temp = max(o["temp"] for o in today_obs)
        last_obs = max(o["obs_utc"] for o in today_obs)

        running_maxes[city_name] = {
            "max_so_far": max_temp,
            "unit": "C" if is_celsius else "F",
            "last_obs_utc": last_obs,
            "n_obs": len(today_obs),
        }

    if running_maxes:
        log.info("METAR running max: %d cities with data", len(running_maxes))

    return running_maxes


def get_running_max_from_db(city: str, target_date: str) -> dict | None:
    """
    Get the running max temperature from DB for a city on a given local date.

    Queries station_obs_hourly for the primary station, converts obs times
    to the city's local timezone, and returns the max for the target date.

    Returns:
        {"max_so_far": float, "unit": "F"|"C", "n_obs": int, "last_obs_utc": str}
        or None if no observations found.
    """
    cfg = CITIES.get(city)
    if not cfg:
        return None

    station = cfg["primary_station"]
    is_celsius = cfg.get("temperature_unit") == "celsius"
    tz = ZoneInfo(cfg["tz"])

    # Query all obs for this station from the past 48h
    # (wider window to catch timezone edge cases)
    conn = get_conn("weather")
    try:
        rows = conn.execute(
            """SELECT obs_time, temp_f, temp_c FROM station_obs_hourly
               WHERE station = ? AND temp_f IS NOT NULL
               ORDER BY obs_time DESC
               LIMIT 200""",
            (station,),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

    max_temp = None
    n_obs = 0
    last_obs = None

    for row in rows:
        obs_time_str = row[0]
        temp_f = row[1]
        temp_c = row[2]

        # Parse obs_time to determine local date
        try:
            if "T" in obs_time_str:
                obs_dt = datetime.fromisoformat(obs_time_str.replace("Z", "+00:00"))
            else:
                obs_dt = datetime.strptime(obs_time_str, "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
        except (ValueError, AttributeError):
            continue

        local_dt = obs_dt.astimezone(tz)
        if local_dt.strftime("%Y-%m-%d") != target_date:
            continue

        native_temp = temp_c if (is_celsius and temp_c is not None) else temp_f
        if is_celsius and temp_c is None:
            # Convert from °F if native °C not available
            native_temp = round((temp_f - 32) * 5.0 / 9.0, 1)

        n_obs += 1
        if max_temp is None or native_temp > max_temp:
            max_temp = native_temp
            last_obs = obs_time_str

    if max_temp is None:
        return None

    return {
        "max_so_far": max_temp,
        "unit": "C" if is_celsius else "F",
        "n_obs": n_obs,
        "last_obs_utc": last_obs,
    }


def _insert_obs(rows):
    if not rows:
        return 0
    with closing(get_conn("weather")) as conn:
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


def _insert_obs_with_celsius(rows):
    """Insert hourly obs with temp_c column (13 values per row)."""
    if not rows:
        return 0
    with closing(get_conn("weather")) as conn:
        cur = conn.executemany(
            "INSERT OR IGNORE INTO station_obs_hourly "
            "(station, obs_time, temp_f, dewpoint_f, wind_dir, wind_speed_kt, "
            "wind_gust_kt, pressure_mb, visibility_mi, sky_condition, "
            "precip_1hr_in, source, temp_c) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        return cur.rowcount


def _nested_val(props, key):
    """Extract value from NWS {'value': X, 'unitCode': ...} fields."""
    obj = props.get(key)
    if isinstance(obj, dict):
        return obj.get("value")
    return obj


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
    from config import setup_logging

    setup_logging()
    collect_stations()
