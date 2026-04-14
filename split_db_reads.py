"""Explicit cross-tier read helpers for split SQLite databases.

These helpers open the correct tier directly and query the tier's main schema,
so callers do not depend on ATTACH-based name resolution.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from db_router import get_conn


def _normalize_pairs(pairs: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    return sorted({(left, right) for left, right in pairs if left and right})


def get_wu_latest_date() -> str | None:
    """Return the latest date present in weather.main.wu_daily."""
    conn = get_conn("weather")
    try:
        row = conn.execute("SELECT MAX(date) FROM main.wu_daily").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def load_wu_city_actuals(
    city_dates: Iterable[tuple[str, str]], *, include_units: bool = False
) -> dict[tuple[str, str], dict[str, float | str]]:
    """Load WU actuals keyed by (city, date) from weather.main.wu_daily."""
    unique_pairs = _normalize_pairs(city_dates)
    if not unique_pairs:
        return {}

    cities = sorted({city for city, _ in unique_pairs})
    min_date = min(obs_date for _, obs_date in unique_pairs)
    max_date = max(obs_date for _, obs_date in unique_pairs)
    placeholders = ",".join("?" for _ in cities)
    columns = "city, date, max_temp" + (", units" if include_units else "")

    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT {columns}
            FROM main.wu_daily
            WHERE city IN ({placeholders})
              AND date BETWEEN ? AND ?
              AND max_temp IS NOT NULL
            """,
            [*cities, min_date, max_date],
        ).fetchall()
    finally:
        conn.close()

    needed = set(unique_pairs)
    actuals: dict[tuple[str, str], dict[str, float | str]] = {}
    for row in rows:
        key = (row["city"], row["date"])
        if key not in needed:
            continue
        value: dict[str, float | str] = {"temp": row["max_temp"]}
        if include_units:
            value["units"] = row["units"]
        actuals[key] = value
    return actuals


def load_wu_station_actuals(
    station_dates: Iterable[tuple[str, str]], *, include_units: bool = False
) -> dict[tuple[str, str], dict[str, float | str]]:
    """Load WU actuals keyed by (station, date) from weather.main.wu_daily."""
    unique_pairs = _normalize_pairs(station_dates)
    if not unique_pairs:
        return {}

    stations = sorted({station for station, _ in unique_pairs})
    min_date = min(obs_date for _, obs_date in unique_pairs)
    max_date = max(obs_date for _, obs_date in unique_pairs)
    placeholders = ",".join("?" for _ in stations)
    columns = "station, date, max_temp" + (", units" if include_units else "")

    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT {columns}
            FROM main.wu_daily
            WHERE station IN ({placeholders})
              AND date BETWEEN ? AND ?
              AND max_temp IS NOT NULL
            """,
            [*stations, min_date, max_date],
        ).fetchall()
    finally:
        conn.close()

    needed = set(unique_pairs)
    actuals: dict[tuple[str, str], dict[str, float | str]] = {}
    for row in rows:
        key = (row["station"], row["date"])
        if key not in needed:
            continue
        value: dict[str, float | str] = {"temp": row["max_temp"]}
        if include_units:
            value["units"] = row["units"]
        actuals[key] = value
    return actuals


def load_station_daily_actuals(
    station_dates: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, float | None]]:
    """Load station daily actuals keyed by (station, date) from weather.main.station_daily."""
    unique_pairs = _normalize_pairs(station_dates)
    if not unique_pairs:
        return {}

    stations = sorted({station for station, _ in unique_pairs})
    min_date = min(obs_date for _, obs_date in unique_pairs)
    max_date = max(obs_date for _, obs_date in unique_pairs)
    placeholders = ",".join("?" for _ in stations)

    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT station, date, max_temp_f, max_temp_c
            FROM main.station_daily
            WHERE station IN ({placeholders})
              AND date BETWEEN ? AND ?
              AND (max_temp_f IS NOT NULL OR max_temp_c IS NOT NULL)
            """,
            [*stations, min_date, max_date],
        ).fetchall()
    finally:
        conn.close()

    needed = set(unique_pairs)
    actuals: dict[tuple[str, str], dict[str, float | None]] = {}
    for row in rows:
        key = (row["station"], row["date"])
        if key not in needed:
            continue
        actuals[key] = {"f": row["max_temp_f"], "c": row["max_temp_c"]}
    return actuals


def load_station_hourly_actuals(
    station_dates: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, float | None]]:
    """Load hourly running max actuals keyed by (station, date) from weather.main.station_obs_hourly."""
    unique_pairs = _normalize_pairs(station_dates)
    if not unique_pairs:
        return {}

    stations = sorted({station for station, _ in unique_pairs})
    min_date = min(obs_date for _, obs_date in unique_pairs)
    max_date = max(obs_date for _, obs_date in unique_pairs)
    placeholders = ",".join("?" for _ in stations)

    conn = get_conn("weather")
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT station,
                   DATE(obs_time) AS obs_date,
                   MAX(temp_f) AS mx_f,
                   MAX(temp_c) AS mx_c
            FROM main.station_obs_hourly
            WHERE station IN ({placeholders})
              AND DATE(obs_time) BETWEEN ? AND ?
              AND (temp_f IS NOT NULL OR temp_c IS NOT NULL)
            GROUP BY station, DATE(obs_time)
            """,
            [*stations, min_date, max_date],
        ).fetchall()
    finally:
        conn.close()

    needed = set(unique_pairs)
    actuals: dict[tuple[str, str], dict[str, float | None]] = {}
    for row in rows:
        key = (row["station"], row["obs_date"])
        if key not in needed:
            continue
        actuals[key] = {"f": row["mx_f"], "c": row["mx_c"]}
    return actuals


def load_market_snapshot_winners(
    city_dates: Iterable[tuple[str, str]], *, min_yes_price: float = 0.97
) -> dict[tuple[str, str], str]:
    """Load winning market buckets keyed by (city, date) from market.main.market_snapshots."""
    unique_pairs = _normalize_pairs(city_dates)
    if not unique_pairs:
        return {}

    from models.signals import _short_label

    conn = get_conn("market")
    conn.row_factory = sqlite3.Row
    try:
        winners: dict[tuple[str, str], str] = {}
        for city, market_date in unique_pairs:
            row = conn.execute(
                """
                SELECT bucket_label, yes_price
                FROM main.market_snapshots
                WHERE city = ? AND market_date = ?
                  AND fetch_ts = (
                      SELECT MAX(fetch_ts)
                      FROM main.market_snapshots
                      WHERE city = ? AND market_date = ?
                  )
                ORDER BY yes_price DESC
                LIMIT 1
                """,
                [city, market_date, city, market_date],
            ).fetchone()
            if row and row["yes_price"] is not None and row["yes_price"] >= min_yes_price:
                winners[(city, market_date)] = _short_label(row["bucket_label"])
        return winners
    finally:
        conn.close()


def load_market_snapshot_labels(
    city_dates: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], list[str]]:
    """Load latest snapshot bucket labels keyed by (city, date) from market.main.market_snapshots."""
    unique_pairs = _normalize_pairs(city_dates)
    if not unique_pairs:
        return {}

    from models.signals import _short_label

    conn = get_conn("market")
    conn.row_factory = sqlite3.Row
    try:
        labels: dict[tuple[str, str], list[str]] = {}
        for city, market_date in unique_pairs:
            rows = conn.execute(
                """
                SELECT bucket_label
                FROM main.market_snapshots
                WHERE city = ? AND market_date = ?
                  AND fetch_ts = (
                      SELECT MAX(fetch_ts)
                      FROM main.market_snapshots
                      WHERE city = ? AND market_date = ?
                  )
                ORDER BY yes_price DESC, bucket_label
                """,
                [city, market_date, city, market_date],
            ).fetchall()
            labels[(city, market_date)] = [_short_label(row["bucket_label"]) for row in rows]
        return labels
    finally:
        conn.close()
