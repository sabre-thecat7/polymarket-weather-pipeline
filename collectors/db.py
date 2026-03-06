"""Database connection, schema init, and logging helpers."""

import sqlite3
import os
from config import DB_PATH

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_responses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetch_ts TEXT NOT NULL,
    source TEXT NOT NULL,
    model TEXT,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nwp_forecasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetch_ts TEXT NOT NULL,
    model TEXT NOT NULL,
    valid_date TEXT NOT NULL,
    lead_hours INTEGER,
    high_f REAL,
    low_f REAL,
    wind_max_mph REAL,
    wind_dir_dominant INTEGER,
    precip_sum_in REAL,
    raw_response_id INTEGER REFERENCES raw_responses(id),
    UNIQUE(fetch_ts, model, valid_date)
);

CREATE TABLE IF NOT EXISTS ensemble_forecasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetch_ts TEXT NOT NULL,
    model TEXT NOT NULL,
    valid_date TEXT NOT NULL,
    member_count INTEGER,
    high_mean_f REAL,
    high_min_f REAL,
    high_max_f REAL,
    high_spread_f REAL,
    high_std_f REAL,
    raw_response_id INTEGER REFERENCES raw_responses(id),
    UNIQUE(fetch_ts, model, valid_date)
);

CREATE TABLE IF NOT EXISTS station_obs_hourly (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station TEXT NOT NULL,
    obs_time TEXT NOT NULL,
    temp_f REAL,
    dewpoint_f REAL,
    wind_dir INTEGER,
    wind_speed_kt REAL,
    wind_gust_kt REAL,
    pressure_mb REAL,
    visibility_mi REAL,
    sky_condition TEXT,
    precip_1hr_in REAL,
    source TEXT DEFAULT 'iem',
    UNIQUE(station, obs_time, source)
);

CREATE TABLE IF NOT EXISTS station_daily (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station TEXT NOT NULL,
    date TEXT NOT NULL,
    max_temp_f REAL,
    min_temp_f REAL,
    max_wind_kt REAL,
    dominant_wind_dir INTEGER,
    total_precip_in REAL,
    source TEXT DEFAULT 'iem',
    UNIQUE(station, date, source)
);

CREATE TABLE IF NOT EXISTS market_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetch_ts TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket_label TEXT NOT NULL,
    bucket_mid_f REAL,
    yes_price REAL,
    no_price REAL,
    volume REAL,
    condition_id TEXT,
    clob_token_yes TEXT,
    lifecycle TEXT,
    is_favorite INTEGER DEFAULT 0,
    UNIQUE(fetch_ts, market_date, city, bucket_label)
);

CREATE TABLE IF NOT EXISTS collector_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    collector TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT,
    rows_inserted INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_raw_source ON raw_responses(source, fetch_ts);
CREATE INDEX IF NOT EXISTS idx_nwp_valid ON nwp_forecasts(valid_date, model);
CREATE INDEX IF NOT EXISTS idx_nwp_fetch ON nwp_forecasts(fetch_ts);
CREATE INDEX IF NOT EXISTS idx_obs_station_time ON station_obs_hourly(station, obs_time);
CREATE INDEX IF NOT EXISTS idx_daily_station ON station_daily(station, date);
CREATE INDEX IF NOT EXISTS idx_market_date ON market_snapshots(market_date, city, fetch_ts);
CREATE INDEX IF NOT EXISTS idx_log_ts ON collector_log(ts, collector);
"""


def get_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    try:
        conn.executescript(SCHEMA_SQL)
    finally:
        conn.close()


def store_raw_response(conn, fetch_ts, source, model, raw_json):
    """Insert a raw API response and return its row ID."""
    cur = conn.execute(
        "INSERT INTO raw_responses (fetch_ts, source, model, raw_json) "
        "VALUES (?, ?, ?, ?)",
        (fetch_ts, source, model, raw_json),
    )
    return cur.lastrowid


def log_collection(collector, status, message="", rows=0):
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO collector_log (ts, collector, status, message, rows_inserted) "
            "VALUES (datetime('now'), ?, ?, ?, ?)",
            (collector, status, message, rows),
        )
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Database initialized at {DB_PATH}")
