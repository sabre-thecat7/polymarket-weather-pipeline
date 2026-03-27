"""
Backfill historical ensemble forecast spreads from Open-Meteo's Ensemble API.
Fetches ~92 days of past ensemble runs and computes spread statistics
(mean, min, max, spread, std) matching the live ensemble_collector.py logic.

Usage: python -m scripts.backfill_ensembles
"""

import json
import math
import os
import sys
import time
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import get_db, init_db, log_collection, store_raw_response
from config import ENSEMBLE_MODELS, KLGA, OPEN_METEO_ENSEMBLE_BASE, USER_AGENT
from utils import add_open_meteo_key

ENSEMBLE_URL = f"{OPEN_METEO_ENSEMBLE_BASE}/ensemble"

COMMON_PARAMS = {
    "latitude": KLGA["lat"],
    "longitude": KLGA["lon"],
    "daily": "temperature_2m_max",
    "temperature_unit": "fahrenheit",
    "timezone": "America/New_York",
    "past_days": 92,
    "forecast_days": 3,
}


def fetch_ensemble_history(client, model):
    """
    Fetch ~92 days of ensemble spread history for one model.
    Returns (raw_data, rows) with computed spread statistics.
    """
    params = {**COMMON_PARAMS, "models": model}

    resp = client.get(ENSEMBLE_URL, params=add_open_meteo_key(params), timeout=120)
    resp.raise_for_status()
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
                }
            )
            continue

        mean_val = sum(members) / len(members)
        variance = sum((x - mean_val) ** 2 for x in members) / len(members)

        rows.append(
            {
                "valid_date": date,
                "member_count": len(members),
                "high_mean_f": round(mean_val, 2),
                "high_min_f": round(min(members), 2),
                "high_max_f": round(max(members), 2),
                "high_spread_f": round(max(members) - min(members), 2),
                "high_std_f": round(math.sqrt(variance), 2),
            }
        )

    return data, rows


def main():
    init_db()
    total = 0
    errors = []
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    client = httpx.Client(headers={"User-Agent": USER_AGENT})

    try:
        for idx, model in enumerate(ENSEMBLE_MODELS):
            print(f"Backfilling ensemble {model}...")
            try:
                data, rows = fetch_ensemble_history(client, model)

                conn = get_db()
                try:
                    raw_id = store_raw_response(
                        conn, fetch_ts, "open_meteo_ensemble_backfill", model, json.dumps(data)
                    )

                    cur = conn.executemany(
                        "INSERT OR IGNORE INTO ensemble_forecasts "
                        "(fetch_ts, model, valid_date, member_count, high_mean_f, "
                        "high_min_f, high_max_f, high_spread_f, high_std_f, "
                        "raw_response_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                            )
                            for r in rows
                        ],
                    )
                    inserted = cur.rowcount
                    conn.commit()
                    total += inserted
                    print(f"  {model}: {inserted} rows inserted ({len(rows)} dates fetched)")
                finally:
                    conn.close()

            except Exception as e:
                errors.append(f"{model}: {e}")
                print(f"  {model}: ERROR — {e}")

            # Be respectful of the API — small delay between models
            if idx < len(ENSEMBLE_MODELS) - 1:
                time.sleep(2)
    finally:
        client.close()

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else "past_days=92 forecast_days=3"
    log_collection("backfill_ensembles", status, msg, total)
    print(f"\nEnsemble backfill complete: {total} total rows inserted, status={status}")


if __name__ == "__main__":
    main()
