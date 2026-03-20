"""Database connection, schema init, logging helpers, and shared utilities."""

import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

from config import DB_PATH

log = logging.getLogger(__name__)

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
    city TEXT DEFAULT 'NYC',
    shortwave_radiation_sum REAL,
    sunshine_hours REAL,
    precip_hours REAL,
    wind_gust_mph REAL,
    et0_mm REAL,
    UNIQUE(fetch_ts, model, valid_date, city)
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
    city TEXT DEFAULT 'NYC',
    UNIQUE(fetch_ts, model, valid_date, city)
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
    clob_token_no TEXT,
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

CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts TEXT DEFAULT (datetime('now')),
    market_date TEXT NOT NULL,
    city TEXT NOT NULL DEFAULT 'NYC',
    bucket TEXT NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_price REAL NOT NULL,
    shares REAL NOT NULL DEFAULT 0,
    cost_basis REAL NOT NULL DEFAULT 0,
    order_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    model_fair_value REAL,
    tp_price REAL,
    sl_price REAL,
    trail_high REAL,
    runner_pct REAL DEFAULT 0.25,
    updated_ts TEXT DEFAULT (datetime('now')),
    UNIQUE(market_date, city, bucket, side)
);

CREATE TABLE IF NOT EXISTS exits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    position_id INTEGER REFERENCES positions(id),
    exit_type TEXT NOT NULL,
    exit_price REAL NOT NULL,
    shares_exited REAL NOT NULL,
    pnl REAL NOT NULL,
    order_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_positions_market ON positions(market_date);
CREATE INDEX IF NOT EXISTS idx_exits_position ON exits(position_id);

CREATE TABLE IF NOT EXISTS model_calibration (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cal_ts TEXT NOT NULL,
    model TEXT NOT NULL,
    lead_hours INTEGER NOT NULL,
    window TEXT NOT NULL,
    n_samples INTEGER NOT NULL,
    bias REAL NOT NULL,
    mae REAL NOT NULL,
    rmse REAL NOT NULL,
    cold_pct REAL,
    UNIQUE(cal_ts, model, lead_hours, window)
);

CREATE INDEX IF NOT EXISTS idx_cal_model ON model_calibration(model, lead_hours, window, cal_ts DESC);

CREATE INDEX IF NOT EXISTS idx_raw_source ON raw_responses(source, fetch_ts);
CREATE INDEX IF NOT EXISTS idx_nwp_valid ON nwp_forecasts(valid_date, model);
CREATE INDEX IF NOT EXISTS idx_nwp_fetch ON nwp_forecasts(fetch_ts);
CREATE INDEX IF NOT EXISTS idx_obs_station_time ON station_obs_hourly(station, obs_time);
CREATE INDEX IF NOT EXISTS idx_daily_station ON station_daily(station, date);
CREATE INDEX IF NOT EXISTS idx_market_date ON market_snapshots(market_date, city, fetch_ts);
CREATE INDEX IF NOT EXISTS idx_market_condition ON market_snapshots(condition_id, fetch_ts);
CREATE INDEX IF NOT EXISTS idx_log_collector ON collector_log(collector, ts DESC);

CREATE TABLE IF NOT EXISTS spread_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    token_id TEXT,
    best_bid REAL,
    best_ask REAL,
    spread REAL,
    signal_price REAL,
    fill_price REAL,
    slippage REAL,
    order_id TEXT,
    status TEXT DEFAULT 'placed'
);

CREATE TABLE IF NOT EXISTS live_equity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    wallet_balance REAL,
    realized_equity REAL,
    effective_bankroll REAL,
    open_positions_value REAL,
    total_equity REAL,
    daily_loss_cap REAL,
    n_open_positions INTEGER
);

CREATE TABLE IF NOT EXISTS xgb_calibration_state (
    id INTEGER PRIMARY KEY,
    model_version TEXT NOT NULL,
    n_samples INTEGER,
    feature_names TEXT,
    city_encoding TEXT,
    model_q50 BLOB,
    model_q10 BLOB,
    model_q90 BLOB,
    residual_std REAL,
    residual_std_by_lead TEXT,
    feature_importances TEXT,
    train_metrics TEXT,
    last_updated TEXT
);

CREATE TABLE IF NOT EXISTS xgb_signal_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    run_id TEXT NOT NULL,
    market_date TEXT NOT NULL,
    city TEXT NOT NULL,
    lead_hours INTEGER NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    edge REAL,
    our_prob REAL,
    mkt_prob REAL,
    size_usd REAL,
    tier TEXT,
    xgb_mean REAL,
    xgb_std REAL,
    ols_edge REAL,
    ols_side TEXT,
    ols_our_prob REAL,
    ols_mean REAL,
    ols_std REAL,
    resolved INTEGER DEFAULT 0,
    won INTEGER,
    pnl REAL,
    actual_temp REAL
);

CREATE INDEX IF NOT EXISTS idx_xgb_signal_city_date ON xgb_signal_log(city, market_date);
CREATE INDEX IF NOT EXISTS idx_xgb_signal_resolved ON xgb_signal_log(resolved);

CREATE TABLE IF NOT EXISTS tp_tracking (
    condition_id TEXT PRIMARY KEY,
    original_size REAL NOT NULL,
    entry_price REAL,
    tp_taken_at TEXT,
    tp_sell_order_id TEXT
);
"""


def get_db():
    """Open a new database connection with standard pragmas."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def open_db():
    """Context manager for database connections."""
    conn = get_db()
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    with open_db() as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate(conn)


def _migrate(conn):
    """Apply schema migrations for columns added after initial creation."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_snapshots)").fetchall()}
    if "clob_token_no" not in cols:
        conn.execute("ALTER TABLE market_snapshots ADD COLUMN clob_token_no TEXT")
        conn.commit()

    # Atmospheric columns for XGBoost features
    nwp_cols = {r[1] for r in conn.execute("PRAGMA table_info(nwp_forecasts)").fetchall()}
    for col, ctype in [
        ("shortwave_radiation_sum", "REAL"),
        ("sunshine_hours", "REAL"),
        ("precip_hours", "REAL"),
        ("wind_gust_mph", "REAL"),
        ("et0_mm", "REAL"),
    ]:
        if col not in nwp_cols:
            conn.execute(f"ALTER TABLE nwp_forecasts ADD COLUMN {col} {ctype}")
    conn.commit()

    # Multi-city support: ensure nwp_forecasts and ensemble_forecasts have city column
    # and UNIQUE constraint includes city.
    for table, rebuild_sql in [
        (
            "nwp_forecasts",
            """
            CREATE TABLE {t}_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fetch_ts TEXT NOT NULL, model TEXT NOT NULL, valid_date TEXT NOT NULL,
                lead_hours INTEGER, high_f REAL, low_f REAL, wind_max_mph REAL,
                wind_dir_dominant INTEGER, precip_sum_in REAL,
                raw_response_id INTEGER REFERENCES raw_responses(id),
                city TEXT DEFAULT 'NYC',
                UNIQUE(fetch_ts, model, valid_date, city)
            );
            INSERT INTO {t}_new SELECT id, fetch_ts, model, valid_date, lead_hours,
                high_f, low_f, wind_max_mph, wind_dir_dominant, precip_sum_in,
                raw_response_id, COALESCE(city, 'NYC') FROM {t};
            DROP TABLE {t};
            ALTER TABLE {t}_new RENAME TO {t};
            CREATE INDEX idx_nwp_valid ON {t}(valid_date, model, city);
            CREATE INDEX idx_nwp_fetch ON {t}(fetch_ts);
        """,
        ),
        (
            "ensemble_forecasts",
            """
            CREATE TABLE {t}_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fetch_ts TEXT NOT NULL, model TEXT NOT NULL, valid_date TEXT NOT NULL,
                member_count INTEGER, high_mean_f REAL, high_min_f REAL,
                high_max_f REAL, high_spread_f REAL, high_std_f REAL,
                raw_response_id INTEGER REFERENCES raw_responses(id),
                city TEXT DEFAULT 'NYC',
                UNIQUE(fetch_ts, model, valid_date, city)
            );
            INSERT INTO {t}_new SELECT id, fetch_ts, model, valid_date, member_count,
                high_mean_f, high_min_f, high_max_f, high_spread_f, high_std_f,
                raw_response_id, COALESCE(city, 'NYC') FROM {t};
            DROP TABLE {t};
            ALTER TABLE {t}_new RENAME TO {t};
        """,
        ),
    ]:
        table_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", [table]
        ).fetchone()
        if not table_sql:
            continue
        ddl = table_sql[0]
        # Rebuild if: no city column, or UNIQUE doesn't include city
        has_city_col = "city" in ddl
        has_city_unique = "valid_date, city" in ddl or "valid_date,city" in ddl
        if not has_city_col or not has_city_unique:
            if not has_city_col:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN city TEXT DEFAULT 'NYC'")
                conn.commit()
            log.info("Rebuilding %s for multi-city UNIQUE constraint", table)
            conn.executescript(rebuild_sql.replace("{t}", table))


def store_raw_response(conn, fetch_ts, source, model, raw_json):
    """Insert a raw API response and return its row ID."""
    cur = conn.execute(
        "INSERT INTO raw_responses (fetch_ts, source, model, raw_json) VALUES (?, ?, ?, ?)",
        (fetch_ts, source, model, raw_json),
    )
    return cur.lastrowid


def log_collection(collector, status, message="", rows=0):
    with open_db() as conn:
        conn.execute(
            "INSERT INTO collector_log (ts, collector, status, message, rows_inserted) "
            "VALUES (datetime('now'), ?, ?, ?, ?)",
            (collector, status, message, rows),
        )
        conn.commit()


def fetch_with_retry(client, url, *, params=None, timeout=30, max_retries=3):
    """HTTP GET with exponential backoff on 429/5xx/connection errors."""
    import httpx

    last_exc = None
    for attempt in range(max_retries):
        try:
            resp = client.get(url, params=params, timeout=timeout)
        except (httpx.TransportError, OSError) as e:
            # Covers timeouts, connection refused, DNS failures,
            # server disconnects (RemoteProtocolError), read errors
            last_exc = e
            if attempt < max_retries - 1:
                wait = 2 ** (attempt + 1)
                log.warning(
                    "Connection error on %s (attempt %d): %s, retrying in %ds...",
                    url,
                    attempt + 1,
                    type(e).__name__,
                    wait,
                )
                time.sleep(wait)
                continue
            raise

        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt < max_retries - 1:
                wait = 2**attempt
                log.warning("HTTP %d from %s, retrying in %ds...", resp.status_code, url, wait)
                time.sleep(wait)
                continue
        resp.raise_for_status()
        return resp
    if last_exc:
        raise last_exc
    raise httpx.HTTPStatusError(
        f"Failed after {max_retries} retries",
        request=resp.request,
        response=resp,
    )


# ── Shared parsing helpers (used by V1 collectors, V2 collectors, scripts) ──


def parse_float(val):
    """Safely parse a value to float. Returns None for None, '', or 'M' (IEM missing)."""
    if val is None or val == "" or val == "M":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def parse_int(val):
    """Safely parse a value to int. Handles float strings like '180.0'."""
    if val is None or val == "" or val == "M":
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


def nws_extract(props, key):
    """Extract value from NWS API nested {'value': X, 'unitCode': ...} fields."""
    obj = props.get(key)
    if isinstance(obj, dict):
        return obj.get("value")
    return obj


def kmh_to_kt(kmh):
    """Convert km/h to knots."""
    return round(kmh / 1.852, 1) if kmh is not None else None


def compute_lead_hours(fetch_dt, valid_date_str, tz_name):
    """Compute lead hours from fetch time to noon local of the valid date.

    Uses the city's timezone for noon calculation, not UTC.
    """
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(tz_name)
    valid_noon = datetime.strptime(valid_date_str, "%Y-%m-%d").replace(hour=12, tzinfo=tz)
    delta_hours = (valid_noon - fetch_dt.astimezone(tz)).total_seconds() / 3600
    return max(0, round(delta_hours))


if __name__ == "__main__":
    init_db()
    print(f"Database initialized at {DB_PATH}")
