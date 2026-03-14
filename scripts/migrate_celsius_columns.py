"""
Add native °C columns to DB tables for international city data.

Adds parallel _c columns alongside existing _f columns:
  nwp_forecasts:      high_c, low_c
  ensemble_forecasts: high_mean_c, high_min_c, high_max_c, high_spread_c, high_std_c
  station_daily:      max_temp_c, min_temp_c
  station_obs_hourly: temp_c

Also backfills _c columns from existing _f data using (F-32)*5/9.

Usage:
    python -m scripts.migrate_celsius_columns          # Add columns + backfill
    python -m scripts.migrate_celsius_columns --dry    # Show what would change
"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

# International stations (cities with temperature_unit=celsius)
INTL_STATIONS = set()
for name, cfg in config.CITIES.items():
    if cfg.get("temperature_unit") == "celsius":
        station = cfg.get("primary_station")
        if station:
            INTL_STATIONS.add(station)

INTL_CITIES = {
    name for name, cfg in config.CITIES.items() if cfg.get("temperature_unit") == "celsius"
}

COLUMN_ADDITIONS = [
    ("nwp_forecasts", "high_c", "REAL"),
    ("nwp_forecasts", "low_c", "REAL"),
    ("ensemble_forecasts", "high_mean_c", "REAL"),
    ("ensemble_forecasts", "high_min_c", "REAL"),
    ("ensemble_forecasts", "high_max_c", "REAL"),
    ("ensemble_forecasts", "high_spread_c", "REAL"),
    ("ensemble_forecasts", "high_std_c", "REAL"),
    ("station_daily", "max_temp_c", "REAL"),
    ("station_daily", "min_temp_c", "REAL"),
    ("station_obs_hourly", "temp_c", "REAL"),
]

# Backfill queries: convert existing °F data to °C for international rows
BACKFILL_QUERIES = [
    # nwp_forecasts: backfill for international cities
    (
        "nwp_forecasts",
        """UPDATE nwp_forecasts
        SET high_c = ROUND((high_f - 32) * 5.0 / 9.0, 2),
            low_c = ROUND((low_f - 32) * 5.0 / 9.0, 2)
        WHERE city IN ({placeholders}) AND high_f IS NOT NULL AND high_c IS NULL""",
    ),
    # ensemble_forecasts: backfill for international cities
    (
        "ensemble_forecasts",
        """UPDATE ensemble_forecasts
        SET high_mean_c = ROUND((high_mean_f - 32) * 5.0 / 9.0, 2),
            high_min_c = ROUND((high_min_f - 32) * 5.0 / 9.0, 2),
            high_max_c = ROUND((high_max_f - 32) * 5.0 / 9.0, 2),
            high_spread_c = ROUND(high_spread_f * 5.0 / 9.0, 2),
            high_std_c = ROUND(high_std_f * 5.0 / 9.0, 2)
        WHERE city IN ({placeholders}) AND high_mean_f IS NOT NULL AND high_mean_c IS NULL""",
    ),
    # station_daily: backfill for international stations
    (
        "station_daily",
        """UPDATE station_daily
        SET max_temp_c = ROUND((max_temp_f - 32) * 5.0 / 9.0, 2),
            min_temp_c = ROUND((min_temp_f - 32) * 5.0 / 9.0, 2)
        WHERE station IN ({station_placeholders}) AND max_temp_f IS NOT NULL AND max_temp_c IS NULL""",
    ),
    # station_obs_hourly: backfill for international stations
    (
        "station_obs_hourly",
        """UPDATE station_obs_hourly
        SET temp_c = ROUND((temp_f - 32) * 5.0 / 9.0, 2)
        WHERE station IN ({station_placeholders}) AND temp_f IS NOT NULL AND temp_c IS NULL""",
    ),
]


def run_migration(dry_run=False):
    conn = sqlite3.connect(config.DB_PATH)

    # 1. Add columns
    existing = {}
    for table, col, typedef in COLUMN_ADDITIONS:
        if table not in existing:
            existing[table] = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}

        if col in existing[table]:
            print(f"  [SKIP] {table}.{col} already exists")
            continue

        if dry_run:
            print(f"  [DRY] Would add {table}.{col} {typedef}")
        else:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typedef}")
            print(f"  [OK] Added {table}.{col} {typedef}")

    if not dry_run:
        conn.commit()

    # 2. Backfill °F → °C for existing international data
    city_list = sorted(INTL_CITIES)
    station_list = sorted(INTL_STATIONS)
    city_placeholders = ",".join(["?"] * len(city_list))
    station_placeholders = ",".join(["?"] * len(station_list))

    for table, query_template in BACKFILL_QUERIES:
        query = query_template.format(
            placeholders=city_placeholders,
            station_placeholders=station_placeholders,
        )
        params = station_list if "station IN" in query else city_list

        if dry_run:
            # Count how many rows would be affected
            where_part = query.split("WHERE")[1] if "WHERE" in query else ""
            count_q = f"SELECT COUNT(*) FROM {table} WHERE {where_part}"
            try:
                count = conn.execute(count_q, params).fetchone()[0]
                print(f"  [DRY] Would backfill {count} rows in {table}")
            except Exception as e:
                print(f"  [DRY] Would backfill {table} (count failed: {e})")
        else:
            cur = conn.execute(query, params)
            conn.commit()
            print(f"  [OK] Backfilled {cur.rowcount} rows in {table}")

    # 3. Summary
    if not dry_run:
        for table in ["nwp_forecasts", "ensemble_forecasts"]:
            total = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE city IN ({city_placeholders})",
                city_list,
            ).fetchone()[0]
            filled = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE city IN ({city_placeholders}) "
                f"AND {'high_c' if table == 'nwp_forecasts' else 'high_mean_c'} IS NOT NULL",
                city_list,
            ).fetchone()[0]
            print(f"  {table}: {filled}/{total} intl rows have °C data")

        for table, col in [("station_daily", "max_temp_c"), ("station_obs_hourly", "temp_c")]:
            total = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE station IN ({station_placeholders})",
                station_list,
            ).fetchone()[0]
            filled = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE station IN ({station_placeholders}) "
                f"AND {col} IS NOT NULL",
                station_list,
            ).fetchone()[0]
            print(f"  {table}: {filled}/{total} intl rows have °C data")

    conn.close()
    print("\nMigration complete." if not dry_run else "\nDry run complete.")


if __name__ == "__main__":
    dry = "--dry" in sys.argv
    print(f"=== °C Column Migration {'[DRY RUN]' if dry else ''} ===")
    print(f"International cities: {sorted(INTL_CITIES)}")
    print(f"International stations: {sorted(INTL_STATIONS)}")
    print()
    run_migration(dry_run=dry)
