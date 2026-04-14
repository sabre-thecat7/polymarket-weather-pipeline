import sqlite3
from datetime import datetime, timedelta, timezone

import config
from scripts import health_check
from scripts.health_check import _latest_station_obs_time, _probe_db_file


def test_probe_db_file_reports_readable_schema(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE v2_orders (id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE v2_signals (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    result = _probe_db_file("trading", str(db_path), ["v2_orders", "v2_signals"])

    assert result["error"] is None
    assert result["missing_tables"] == []
    assert result["probe_table"] == "v2_orders"
    assert result["required_count"] == 2


def test_probe_db_file_reports_missing_required_tables(tmp_path):
    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_daily (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    result = _probe_db_file("weather", str(db_path), ["station_daily", "wu_daily"])

    assert result["error"] is None
    assert result["missing_tables"] == ["wu_daily"]


def test_latest_station_obs_time_normalizes_mixed_timestamp_formats(tmp_path):
    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, source TEXT)")
    conn.executemany(
        "INSERT INTO station_obs_hourly (station, obs_time, source) VALUES (?, ?, ?)",
        [
            ("CYYZ", "2026-04-14T10:45", "current"),
            ("CYYZ", "2026-04-14 14:00:00", "metar"),
            ("KJFK", "2026-04-14T12:15", "current"),
        ],
    )
    conn.commit()

    assert _latest_station_obs_time(conn, station="CYYZ") == "2026-04-14 14:00:00"
    assert _latest_station_obs_time(conn) == "2026-04-14 14:00:00"

    conn.close()


def test_latest_station_obs_time_skips_far_future_rows(tmp_path):
    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, source TEXT)")

    now = datetime.now(timezone.utc)
    future_local = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    fresh_metar = (now - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")
    conn.executemany(
        "INSERT INTO station_obs_hourly (station, obs_time, source) VALUES (?, ?, ?)",
        [("EDDM", future_local, "current"), ("EDDM", fresh_metar, "metar")],
    )
    conn.commit()

    assert _latest_station_obs_time(conn, station="EDDM") == fresh_metar

    conn.close()


def test_check_obs_freshness_uses_normalized_db_time_over_stale_redis(tmp_path, monkeypatch):
    db_path = tmp_path / "weather.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, source TEXT)")

    now = datetime.now(timezone.utc)
    stale_redis = (now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M")
    fresh_metar = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    conn.executemany(
        "INSERT INTO station_obs_hourly (station, obs_time, source) VALUES (?, ?, ?)",
        [("CYYZ", stale_redis, "current"), ("CYYZ", fresh_metar, "metar")],
    )
    conn.commit()
    conn.close()

    class FakeRedis:
        def keys(self, pattern):
            return ["pm:obs:Toronto"]

        def hgetall(self, key):
            return {"latest_time": stale_redis}

    monkeypatch.setattr(health_check, "get_conn", lambda tier: sqlite3.connect(db_path))
    monkeypatch.setattr(config, "CITIES", {"Toronto": {"primary_station": "CYYZ"}})

    issues = []
    health_check._check_obs_freshness(FakeRedis(), issues)

    assert issues == []
