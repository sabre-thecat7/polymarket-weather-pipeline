"""Normalize historical Open-Meteo/current station_obs_hourly timestamps to UTC.

Historically, `source in ('current', 'open_meteo')` rows were stored as city-local
naive timestamps such as `2026-04-14T11:30`. Freshness checks treat timestamps as
absolute instants, so these rows need to be rewritten to UTC ISO strings.
"""

from __future__ import annotations

import argparse
import sqlite3

import config
from db_router import get_conn
from v2.collectors.station import _normalize_obs_time_to_utc


def _station_timezones() -> dict[str, str]:
    station_tz: dict[str, str] = {}
    for city_cfg in config.CITIES.values():
        tz_name = city_cfg.get("tz")
        if not tz_name:
            continue

        primary_station = city_cfg.get("primary_station")
        if primary_station:
            station_tz[primary_station] = tz_name

        for station_code in city_cfg.get("stations", {}):
            station_tz.setdefault(station_code, tz_name)

    return station_tz


def normalize(dry_run: bool = False, commit_every: int = 1000) -> tuple[int, int, int, int]:
    station_tz = _station_timezones()
    conn = get_conn("weather")
    conn.execute("PRAGMA busy_timeout=10000")

    updated = 0
    deleted = 0
    skipped = 0

    try:
        rows = conn.execute(
            """
            SELECT id, station, obs_time
            FROM station_obs_hourly
            WHERE source IN ('current', 'open_meteo')
              AND instr(obs_time, 'T') > 0
              AND instr(obs_time, 'Z') = 0
            ORDER BY id
            """
        ).fetchall()

        for index, (row_id, station, obs_time) in enumerate(rows, start=1):
            tz_name = station_tz.get(station)
            if not tz_name:
                skipped += 1
                continue

            normalized = _normalize_obs_time_to_utc(obs_time, tz_name)
            if normalized == obs_time:
                skipped += 1
                continue

            if not dry_run:
                try:
                    conn.execute(
                        "UPDATE station_obs_hourly SET obs_time = ? WHERE id = ?",
                        [normalized, row_id],
                    )
                    updated += 1
                except sqlite3.IntegrityError:
                    conn.execute("DELETE FROM station_obs_hourly WHERE id = ?", [row_id])
                    deleted += 1
            else:
                updated += 1

            if not dry_run and index % commit_every == 0:
                conn.commit()

        if not dry_run:
            conn.commit()

        remaining = conn.execute(
            """
            SELECT COUNT(*)
            FROM station_obs_hourly
            WHERE source IN ('current', 'open_meteo')
              AND instr(obs_time, 'T') > 0
              AND instr(obs_time, 'Z') = 0
            """
        ).fetchone()[0]

        return len(rows), updated, deleted, remaining
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="Report affected rows without updating"
    )
    parser.add_argument(
        "--commit-every",
        type=int,
        default=1000,
        help="Commit frequency for live normalization runs",
    )
    args = parser.parse_args()

    total, updated, deleted, remaining = normalize(
        dry_run=args.dry_run,
        commit_every=max(1, args.commit_every),
    )

    print(f"candidate_rows={total}")
    print(f"normalized={updated}")
    print(f"deleted_conflicts={deleted}")
    print(f"remaining_naive_rows={remaining}")


if __name__ == "__main__":
    main()
