"""Database connection router — tier-aware connection factory.

Routes DB access to the correct SQLite file per tier.
Initially all tiers point to the same monolithic DB.
After Phase 3 (DB split), each tier points to its own file.

Tiers:
  - trading:  orders, positions, signals, calibration (~200MB)
  - weather:  nwp_forecasts, station_daily, wu_daily, ensemble (~8GB)
  - market:   market_snapshots, bbo_history, raw_responses (~2-5GB)

Usage:
    from db_router import get_conn
    conn = get_conn("trading")  # → sqlite3.Connection to trading DB
    conn = get_conn("weather")  # → sqlite3.Connection to weather DB
    conn = get_conn("market")   # → sqlite3.Connection to market DB
"""

import logging
import os
import sqlite3

import config

log = logging.getLogger(__name__)

# ── Tier → DB path mapping ──────────────────────────────────────────
# Phase 2: all point to same file (zero behavior change)
# Phase 3: update to separate files
# Phase 3 ACTIVE: split into separate files
_DATA_DIR = os.path.dirname(config.DB_PATH)
DB_PATHS: dict[str, str] = {
    "trading": os.environ.get("DB_TRADING", os.path.join(_DATA_DIR, "trading.db")),
    "weather": os.environ.get("DB_WEATHER", os.path.join(_DATA_DIR, "weather.db")),
    "market": os.environ.get("DB_MARKET", os.path.join(_DATA_DIR, "market_ts.db")),
}

# Required operational tables per tier.
# Optional analysis tables are tracked separately so live validation probes
# do not flag them as missing when they have never been backfilled.
TIER_TABLES: dict[str, list[str]] = {
    "trading": [
        "v2_orders",
        "v2_positions",
        "v2_fills",
        "v2_signals",
        "order_log",
        "positions",
        "exits",
        "calibration_state",
        "bucket_calibration_state",
        "xgb_calibration_state",
        "xgb_signal_log",
        "backtest_results",
        "spread_log",
        "live_equity_log",
        "redemption_log",
        "data_quality_log",
    ],
    "weather": [
        "nwp_forecasts",
        "station_daily",
        "station_obs_hourly",
        "wu_daily",
        "nws_daily",
        "ensemble_forecasts",
        "model_calibration",
    ],
    "market": [
        "market_snapshots",
        "bbo_history",
        "raw_responses",
        "collector_log",
    ],
}

OPTIONAL_TIER_TABLES: dict[str, list[str]] = {
    # Created by scripts.xgb_backtest_batch on demand; not required for live ops.
    "trading": ["xgb_backtest_results"],
    # ERA5 climatology is stored in station_daily with source='era5', not a separate table.
    "weather": [],
    "market": [],
}


def get_tier_tables(include_optional: bool = False) -> dict[str, list[str]]:
    """Return tier table expectations.

    By default this returns only required operational tables. Optional tables are
    included only for migration or archival verification workflows.
    """
    tables = {tier: list(required) for tier, required in TIER_TABLES.items()}
    if include_optional:
        for tier, optional_tables in OPTIONAL_TIER_TABLES.items():
            tables[tier].extend(optional_tables)
    return tables


def get_conn(tier: str = "trading", **kwargs) -> sqlite3.Connection:
    """Get a connection to the appropriate DB tier.

    Args:
        tier: One of "trading", "weather", "market".
        **kwargs: Passed to sqlite3.connect (e.g., timeout, check_same_thread).

    Returns:
        sqlite3.Connection with busy_timeout set.

    Raises:
        ValueError: If tier is not recognized.
    """
    if tier not in DB_PATHS:
        raise ValueError(f"Unknown DB tier '{tier}'. Valid: {list(DB_PATHS.keys())}")

    path = DB_PATHS[tier]
    conn = sqlite3.connect(path, **kwargs)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA journal_mode=WAL")  # concurrent reads + single writer (16 async tasks)
    conn.execute("PRAGMA journal_size_limit=1073741824")  # cap retained WAL at 1GB after checkpoint

    # Disable FK enforcement for split DBs — cross-tier FKs (e.g.,
    # nwp_forecasts.raw_response_id REFERENCES raw_responses) can't resolve
    # when the referenced table is in a different tier file.
    if is_split():
        conn.execute("PRAGMA foreign_keys=OFF")

    # When DBs are split, ATTACH other tiers so cross-tier JOINs still work.
    # Tables from attached DBs are accessible as-is (no schema prefix needed)
    # because SQLite searches all attached databases for unqualified table names.
    if is_split():
        for other_tier, other_path in DB_PATHS.items():
            if other_tier != tier:
                try:
                    conn.execute(f'ATTACH DATABASE "{other_path}" AS {other_tier}')
                except Exception:
                    pass  # Already attached or file not found

    return conn


def get_path(tier: str) -> str:
    """Get the file path for a DB tier."""
    if tier not in DB_PATHS:
        raise ValueError(f"Unknown DB tier '{tier}'. Valid: {list(DB_PATHS.keys())}")
    return DB_PATHS[tier]


def is_split() -> bool:
    """Check if the DB is actually split into separate files."""
    paths = set(DB_PATHS.values())
    return len(paths) > 1
