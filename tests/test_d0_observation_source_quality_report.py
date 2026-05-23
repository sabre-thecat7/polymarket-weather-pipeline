from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from scripts.report_d0_observation_source_quality import (
    build_observation_source_quality_report,
    format_markdown,
)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE wu_daily (
            station TEXT NOT NULL,
            city TEXT NOT NULL,
            date TEXT NOT NULL,
            max_temp REAL,
            units TEXT NOT NULL,
            n_obs INTEGER,
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (station, date)
        );

        CREATE TABLE station_obs_hourly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            station TEXT NOT NULL,
            obs_time TEXT NOT NULL,
            temp_f REAL,
            temp_c REAL,
            source TEXT
        );
        """
    )


def _source_row(report: dict, *, source: str, window_days: int = 7) -> dict:
    rows = [
        row
        for row in report["rows"]
        if row["window_days"] == window_days and row["group"] == "source" and row["label"] == source
    ]
    assert len(rows) == 1
    return rows[0]


def test_source_quality_uses_city_local_date_and_native_units() -> None:
    conn = _conn()
    _create_schema(conn)
    conn.executemany(
        "INSERT INTO wu_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("KLGA", "NYC", "2026-05-20", 72.0, "e", 24, "2026-05-21T08:00:00+00:00"),
            ("EGLC", "London", "2026-05-20", 22.0, "m", 24, "2026-05-21T08:00:00+00:00"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO station_obs_hourly (station, obs_time, temp_f, temp_c, source)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            # 2026-05-19 23:30 in NYC, so this must not count for 2026-05-20 local date.
            ("KLGA", "2026-05-20T03:30:00+00:00", 80.0, 26.7, "metar"),
            ("KLGA", "2026-05-20T15:00:00+00:00", 71.0, 21.7, "metar"),
            ("KLGA", "2026-05-20T16:00:00+00:00", 73.0, 22.8, "nws"),
            ("KLGA", "2026-05-20T17:00:00+00:00", 70.0, 21.1, ""),
            # Open-Meteo/current historical rows are local naive timestamps.
            ("KLGA", "2026-05-20 14:00:00", 69.0, 20.6, "open_meteo"),
            ("EGLC", "2026-05-20T12:00:00+00:00", 73.4, 23.0, "metar"),
        ],
    )

    report = build_observation_source_quality_report(
        conn,
        as_of=datetime(2026, 5, 23, tzinfo=timezone.utc),
        windows=(7,),
    )

    metar = _source_row(report, source="metar")
    assert metar["n_city_dates"] == 2
    assert metar["mean_error"] == 0.0
    assert metar["mean_abs_error"] == 1.0
    assert metar["p50_abs_error"] == 1.0
    assert metar["p95_abs_error"] == 1.0
    assert metar["coverage_vs_wu"] == 1.0
    assert metar["within_1"] == 1.0

    nws = _source_row(report, source="nws_latest")
    assert nws["n_city_dates"] == 1
    assert nws["mean_error"] == 1.0
    assert nws["coverage_vs_wu"] == 0.5

    open_meteo = _source_row(report, source="open_meteo_proxy")
    assert open_meteo["mean_error"] == -3.0
    assert open_meteo["mean_abs_error"] == 3.0

    unknown = _source_row(report, source="unknown")
    assert unknown["mean_error"] == -2.0


def test_markdown_labels_report_as_source_quality_not_trading_pf() -> None:
    conn = _conn()
    _create_schema(conn)
    conn.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 72.0, 'e', 24, ?)",
        ("2026-05-20T16:00:00+00:00",),
    )
    conn.execute(
        """
        INSERT INTO station_obs_hourly (station, obs_time, temp_f, temp_c, source)
        VALUES ('KLGA', '2026-05-20T15:00:00+00:00', 71.0, 21.7, 'metar')
        """
    )

    report = build_observation_source_quality_report(
        conn,
        as_of=datetime(2026, 5, 23, tzinfo=timezone.utc),
        windows=(7,),
    )
    markdown = format_markdown(report)

    assert "# D0 Observation Source Quality Report" in markdown
    assert "This is not a trading PF report" in markdown
    assert "city-local market date" in markdown
    assert "| source | metar | 1 |" in markdown


def test_source_quality_excludes_observations_after_as_of() -> None:
    conn = _conn()
    _create_schema(conn)
    conn.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-20', 72.0, 'e', 24, ?)",
        ("2026-05-20T16:00:00+00:00",),
    )
    conn.executemany(
        """
        INSERT INTO station_obs_hourly (station, obs_time, temp_f, temp_c, source)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            ("KLGA", "2026-05-20T15:00:00+00:00", 71.0, 21.7, "metar"),
            ("KLGA", "2026-05-20T18:00:00+00:00", 90.0, 32.2, "metar"),
        ],
    )

    report = build_observation_source_quality_report(
        conn,
        as_of=datetime(2026, 5, 20, 16, 0, tzinfo=timezone.utc),
        windows=(7,),
    )

    metar = _source_row(report, source="metar")
    assert metar["mean_error"] == -1.0
    assert metar["mean_abs_error"] == 1.0
    assert metar["p95_abs_error"] == 1.0
    assert "90.0" not in format_markdown(report)
