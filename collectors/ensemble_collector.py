"""
Collect ensemble forecast spreads from Open-Meteo for all configured cities.
Models: GEFS (31 members), ECMWF ENS (51 members) — fetched every 6 hours.
"""

import json
import logging
import math
import os
import sqlite3
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import fetch_with_retry, log_collection, open_db, store_raw_response
from config import CITIES, ENSEMBLE_MODELS, OPEN_METEO_ENSEMBLE_BASE, USER_AGENT, _c_to_f

log = logging.getLogger(__name__)

ENSEMBLE_URL = f"{OPEN_METEO_ENSEMBLE_BASE}/ensemble"

MEMBER_COUNTS = {
    "gfs_seamless": 31,
    "ecmwf_ifs025": 51,
}


def fetch_ensemble(client, model, city_cfg):
    """Fetch ensemble spread for a single model + city. Returns (data_dict, rows)."""
    native_unit = city_cfg.get("temperature_unit", "fahrenheit")
    params = {
        "latitude": city_cfg["lat"],
        "longitude": city_cfg["lon"],
        "daily": "temperature_2m_max",
        "temperature_unit": native_unit,
        "timezone": city_cfg["tz"],
        "forecast_days": 3,
        "models": model,
    }

    resp = fetch_with_retry(client, ENSEMBLE_URL, params=params, timeout=30)
    data = resp.json()

    daily = data.get("daily", {})
    dates = daily.get("time", [])

    # Collect all member columns: temperature_2m_max_member01, etc.
    member_values_by_day = {i: [] for i in range(len(dates))}
    for key, values in daily.items():
        if key.startswith("temperature_2m_max_member"):
            for i, val in enumerate(values):
                if val is not None:
                    member_values_by_day[i].append(val)

    is_celsius = native_unit == "celsius"
    rows = []
    for i, date in enumerate(dates):
        members = member_values_by_day[i]
        if not members:
            rows.append(
                {
                    "valid_date": date,
                    "member_count": 0,
                    "high_mean_f": None,
                    "high_min_f": None,
                    "high_max_f": None,
                    "high_spread_f": None,
                    "high_std_f": None,
                    "high_mean_c": None,
                    "high_min_c": None,
                    "high_max_c": None,
                    "high_spread_c": None,
                    "high_std_c": None,
                }
            )
            continue

        mean_val = sum(members) / len(members)
        variance = sum((x - mean_val) ** 2 for x in members) / len(members)
        std_val = math.sqrt(variance)
        min_val = min(members)
        max_val = max(members)
        spread_val = max_val - min_val

        if is_celsius:
            # Native °C: store native in _c, convert for backward-compat _f
            rows.append(
                {
                    "valid_date": date,
                    "member_count": len(members),
                    "high_mean_c": round(mean_val, 2),
                    "high_min_c": round(min_val, 2),
                    "high_max_c": round(max_val, 2),
                    "high_spread_c": round(spread_val, 2),
                    "high_std_c": round(std_val, 2),
                    "high_mean_f": round(_c_to_f(mean_val), 2),
                    "high_min_f": round(_c_to_f(min_val), 2),
                    "high_max_f": round(_c_to_f(max_val), 2),
                    "high_spread_f": round(spread_val * 9 / 5, 2),  # spread scales linearly
                    "high_std_f": round(std_val * 9 / 5, 2),  # std scales linearly
                }
            )
        else:
            rows.append(
                {
                    "valid_date": date,
                    "member_count": len(members),
                    "high_mean_f": round(mean_val, 2),
                    "high_min_f": round(min_val, 2),
                    "high_max_f": round(max_val, 2),
                    "high_spread_f": round(spread_val, 2),
                    "high_std_f": round(std_val, 2),
                    "high_mean_c": None,
                    "high_min_c": None,
                    "high_max_c": None,
                    "high_spread_c": None,
                    "high_std_c": None,
                }
            )

    return data, rows


def collect_ensembles():
    """Fetch all ensemble models for all cities and insert into ensemble_forecasts."""
    total_inserted = 0
    errors = []
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with httpx.Client(headers={"User-Agent": USER_AGENT}) as client:
        for city_name, city_cfg in CITIES.items():
            for model in ENSEMBLE_MODELS:
                try:
                    data, rows = fetch_ensemble(client, model, city_cfg)

                    with open_db() as conn:
                        raw_id = store_raw_response(
                            conn,
                            fetch_ts,
                            "open_meteo_ensemble",
                            f"{model}_{city_name}",
                            json.dumps(data),
                        )
                        cur = conn.executemany(
                            "INSERT OR IGNORE INTO ensemble_forecasts "
                            "(fetch_ts, model, valid_date, member_count, high_mean_f, "
                            "high_min_f, high_max_f, high_spread_f, high_std_f, "
                            "raw_response_id, city, high_mean_c, high_min_c, "
                            "high_max_c, high_spread_c, high_std_c) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            [
                                (
                                    fetch_ts,
                                    model,
                                    r["valid_date"],
                                    r["member_count"],
                                    r["high_mean_f"],
                                    r["high_min_f"],
                                    r["high_max_f"],
                                    r["high_spread_f"],
                                    r["high_std_f"],
                                    raw_id,
                                    city_name,
                                    r["high_mean_c"],
                                    r["high_min_c"],
                                    r["high_max_c"],
                                    r["high_spread_c"],
                                    r["high_std_c"],
                                )
                                for r in rows
                            ],
                        )
                        inserted = cur.rowcount
                        conn.commit()
                        total_inserted += inserted
                        if inserted:
                            log.info("%s/%s: %d rows", city_name, model, inserted)

                except (httpx.HTTPError, ValueError, KeyError, sqlite3.OperationalError) as e:
                    errors.append(f"{city_name}/{model}: {e}")
                    log.error("%s/%s: %s", city_name, model, e)

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("ensemble", status, msg, total_inserted)
    log.info(
        "Ensemble collection done: %d rows (%d cities), status=%s",
        total_inserted,
        len(CITIES),
        status,
    )
    return total_inserted


if __name__ == "__main__":
    from config import setup_logging

    setup_logging()
    collect_ensembles()
