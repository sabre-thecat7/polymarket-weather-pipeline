"""Redis connection factory and SQLite → Redis hydration (#20).

Hydrates Redis from SQLite on startup so V2 components can read from
Redis instead of hitting the database. SQLite remains canonical.

Usage:
    python -m v2.redis_client            # Hydrate and verify
    python -m v2.redis_client --flush    # Flush and re-hydrate
"""

import logging
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone

import redis as redis_lib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn
from v2 import config as v2cfg

log = logging.getLogger(__name__)


def get_redis(**kwargs) -> redis_lib.Redis:
    """Get a synchronous Redis client."""
    return redis_lib.from_url(v2cfg.REDIS_URL, decode_responses=True, **kwargs)


def get_async_redis(**kwargs):
    """Get an async Redis client."""
    import redis.asyncio as aioredis

    return aioredis.from_url(v2cfg.REDIS_URL, decode_responses=True, **kwargs)


# ── Hydration ────────────────────────────────────────────────────────


def hydrate_from_sqlite(
    db_path: str = config.DB_PATH,
    r: redis_lib.Redis | None = None,
    flush: bool = True,
) -> dict:
    """Load latest state from SQLite into Redis.

    Returns dict of key counts for verification.
    """
    if r is None:
        r = get_redis()

    t0 = time.time()

    # Verify Redis is reachable before flushing
    r.ping()

    trading_conn = get_conn("trading")
    trading_conn.row_factory = sqlite3.Row
    weather_conn = get_conn("weather")
    weather_conn.row_factory = sqlite3.Row
    market_conn = get_conn("market")
    market_conn.row_factory = sqlite3.Row

    try:
        if flush:
            r.flushdb()

        counts = {}
        counts["models"] = _hydrate_models(r, trading_conn)
        counts["forecasts"] = _hydrate_forecasts(r, weather_conn)
        counts["ensemble"] = _hydrate_ensemble(r, weather_conn)
        counts["obs"] = _hydrate_obs(r, weather_conn)
        counts["market"] = _hydrate_market_prices(r, market_conn)
        counts["tokens"] = _hydrate_active_tokens(r, market_conn)
        counts["positions"] = _hydrate_positions(r, trading_conn)
        counts["risk"] = _hydrate_risk_state(r, trading_conn)
    finally:
        trading_conn.close()
        weather_conn.close()
        market_conn.close()

    elapsed = time.time() - t0
    total = sum(counts.values())
    log.info(
        "Hydration complete: %d keys in %.2fs — %s",
        total,
        elapsed,
        ", ".join(f"{k}={v}" for k, v in counts.items()),
    )
    return counts


def _hydrate_models(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load calibration_state (model coefficients) into Redis."""
    rows = conn.execute("SELECT * FROM calibration_state").fetchall()
    count = 0
    for row in rows:
        city = row["city"]
        key = v2cfg.KEY_MODEL.format(city=city)
        data = {
            "city": city,
            "intercept": str(row["intercept"] or 0),
            "regression_coefs": row["regression_coefs"] or "{}",
            "residual_std": str(row["residual_std"] or 0),
            "residual_std_by_lead": row["residual_std_by_lead"] or "{}",
            "delta": str(row["delta"] or 0.15),
            "delta_n": str(row["delta_n"] or 0),
            "delta_calibrated": str(int(row["delta_calibrated"] or 0)),
            "mean_spread": str(row["mean_spread"] or 0),
            "rolling_bias": row["rolling_bias"] or "{}",
            "rolling_n": row["rolling_n"] or "{}",
            "models_used": row["models_used"] or "[]",
            "n_samples": str(row["n_samples"] or 0),
            "last_updated": row["last_updated"] or "",
        }
        # Defensively read optional columns
        cols = row.keys()

        # model_biases — always present, "{}" when empty or column missing
        if "model_biases" in cols:
            data["model_biases"] = row["model_biases"] or "{}"
        else:
            data["model_biases"] = "{}"

        if "per_lead_state" in cols and row["per_lead_state"]:
            data["per_lead_state"] = row["per_lead_state"]
        if "trade_enabled" in cols:
            data["trade_enabled"] = str(int(row["trade_enabled"] or 0))

        r.hset(key, mapping=data)
        count += 1
    return count


def _hydrate_forecasts(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load latest forecast per city/date/model into Redis.

    Uses native temperature units: high_c for international (°C) cities,
    high_f for US (°F) cities. The model was trained on native units.
    """
    today = date.today().isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    day_after = (date.today() + timedelta(days=2)).isoformat()
    target_dates = [today, tomorrow, day_after]

    count = 0
    for target in target_dates:
        rows = conn.execute(
            """
            SELECT city, model, high_f, high_c, MAX(fetch_ts) as latest
            FROM nwp_forecasts
            WHERE valid_date = ? AND (high_f IS NOT NULL OR high_c IS NOT NULL)
            GROUP BY city, model
            """,
            [target],
        ).fetchall()

        by_city = {}
        for row in rows:
            city = row["city"]
            if city not in by_city:
                by_city[city] = {}
            # Use native units: °C for international cities, °F for US
            if config.is_celsius_city(city):
                temp = (
                    row["high_c"]
                    if row["high_c"] is not None
                    else round((row["high_f"] - 32) * 5.0 / 9.0, 2)
                )
            else:
                temp = row["high_f"]
            by_city[city][row["model"]] = str(temp)

        for city, models in by_city.items():
            key = v2cfg.KEY_FORECASTS.format(city=city, date=target)
            r.hset(key, mapping=models)
            r.expire(key, v2cfg.TTL_FORECASTS)
            count += 1

    return count


def _hydrate_ensemble(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load latest ensemble spread per city/date.

    Uses native temperature units: °C for international cities, °F for US.
    """
    today = date.today().isoformat()
    rows = conn.execute(
        """
        SELECT city, valid_date, high_spread_f, high_mean_f,
               high_spread_c, high_mean_c, MAX(fetch_ts) as latest
        FROM ensemble_forecasts
        WHERE valid_date >= ? AND high_spread_f IS NOT NULL
        GROUP BY city, valid_date
        """,
        [today],
    ).fetchall()

    count = 0
    for row in rows:
        city = row["city"]
        # Use native units: °C for international cities, °F for US
        if config.is_celsius_city(city):
            spread = (
                row["high_spread_c"]
                if row["high_spread_c"] is not None
                else round(row["high_spread_f"] * 5.0 / 9.0, 2)
            )
            mean = (
                row["high_mean_c"]
                if row["high_mean_c"] is not None
                else round((row["high_mean_f"] - 32) * 5.0 / 9.0, 2)
            )
        else:
            spread = row["high_spread_f"]
            mean = row["high_mean_f"]
        key = v2cfg.KEY_ENSEMBLE.format(city=city, date=row["valid_date"])
        r.hset(
            key,
            mapping={
                "spread": str(spread),
                "mean": str(mean),
                "ts": row["latest"] or "",
            },
        )
        r.expire(key, v2cfg.TTL_ENSEMBLE)
        count += 1
    return count


def _hydrate_obs(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load latest station observations per city.

    Uses native temperature units: °C for international cities, °F for US.
    """
    today = date.today().isoformat()
    count = 0

    # Build station → city mapping
    station_to_city = {}
    for city_name, city_cfg in config.CITIES.items():
        station = city_cfg.get("primary_station")
        if station:
            station_to_city[station] = city_name

    # Get today's max from station_daily if available
    daily_rows = conn.execute(
        "SELECT station, date, max_temp_f, max_temp_c FROM station_daily WHERE date = ?",
        [today],
    ).fetchall()
    daily_by_station = {r_["station"]: r_ for r_ in daily_rows}

    for station, city_name in station_to_city.items():
        is_celsius = config.is_celsius_city(city_name)

        obs = conn.execute(
            """
            SELECT temp_f, temp_c, obs_time FROM station_obs_hourly
            WHERE station = ? AND DATE(obs_time) = ?
            ORDER BY obs_time DESC LIMIT 1
            """,
            [station, today],
        ).fetchone()

        data = {"city": city_name}
        if obs:
            if is_celsius:
                temp = (
                    obs["temp_c"]
                    if obs["temp_c"] is not None
                    else (
                        round((obs["temp_f"] - 32) * 5.0 / 9.0, 2)
                        if obs["temp_f"] is not None
                        else None
                    )
                )
            else:
                temp = obs["temp_f"]
            if temp is not None:
                data["latest_temp"] = str(temp)
                data["latest_time"] = obs["obs_time"]

        daily = daily_by_station.get(station)
        if daily:
            if is_celsius:
                max_temp = (
                    daily["max_temp_c"]
                    if daily["max_temp_c"] is not None
                    else (
                        round((daily["max_temp_f"] - 32) * 5.0 / 9.0, 2)
                        if daily["max_temp_f"] is not None
                        else None
                    )
                )
            else:
                max_temp = daily["max_temp_f"]
            if max_temp is not None:
                data["max_so_far"] = str(max_temp)
        elif obs:
            temp_col = "temp_c" if is_celsius else "temp_f"
            max_row = conn.execute(
                f"""
                SELECT MAX(COALESCE({temp_col}, ROUND((temp_f - 32) * 5.0 / 9.0, 2))) as mx
                FROM station_obs_hourly
                WHERE station = ? AND DATE(obs_time) = ?
                """,
                [station, today],
            ).fetchone()
            if max_row and max_row["mx"]:
                data["max_so_far"] = str(max_row["mx"])

        if len(data) > 1:
            key = v2cfg.KEY_OBS.format(city=city_name)
            r.hset(key, mapping=data)
            r.expire(key, v2cfg.TTL_OBS)
            count += 1

    return count


def _hydrate_market_prices(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load latest market snapshot prices per city/date."""
    today = date.today().isoformat()
    rows = conn.execute(
        """
        SELECT city, market_date, bucket_label, yes_price,
               clob_token_yes, MAX(fetch_ts) as latest
        FROM market_snapshots
        WHERE market_date >= ?
        GROUP BY city, market_date, bucket_label
        """,
        [today],
    ).fetchall()

    # Group by city+date
    by_key = {}
    for row in rows:
        k = (row["city"], row["market_date"])
        if k not in by_key:
            by_key[k] = {}
        by_key[k][row["bucket_label"]] = str(row["yes_price"])

    count = 0
    for (city, mdate), prices in by_key.items():
        key = v2cfg.KEY_MARKET.format(city=city, date=mdate)
        r.hset(key, mapping=prices)
        r.expire(key, v2cfg.TTL_MARKET)
        count += 1

    return count


def _hydrate_active_tokens(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load active token IDs (YES + NO) for websocket subscription.

    Both sides needed: NO positions hold NO tokens which need price feeds
    for unrealized P&L, ExitMonitor, and TP tracking.
    """
    today = date.today().isoformat()
    rows = conn.execute(
        """
        SELECT DISTINCT clob_token_yes, clob_token_no
        FROM market_snapshots
        WHERE market_date >= ? AND (clob_token_yes IS NOT NULL OR clob_token_no IS NOT NULL)
        """,
        [today],
    ).fetchall()

    tokens = set()
    for r_ in rows:
        if r_["clob_token_yes"]:
            tokens.add(r_["clob_token_yes"])
        if r_["clob_token_no"]:
            tokens.add(r_["clob_token_no"])
    if tokens:
        r.sadd(v2cfg.KEY_TOKENS_ACTIVE, *tokens)
    return len(tokens)


def _hydrate_positions(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load open positions into Redis."""
    try:
        rows = conn.execute(
            "SELECT id FROM positions WHERE status IN ('pending', 'open')"
        ).fetchall()
    except sqlite3.OperationalError:
        return 0

    ids = [str(row["id"]) for row in rows]
    if ids:
        r.sadd(v2cfg.KEY_POSITIONS_OPEN, *ids)
    return len(ids)


def _hydrate_risk_state(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Compute and cache today's risk state."""
    today = date.today().isoformat()

    try:
        pnl_row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) as total FROM order_log WHERE market_date = ? AND resolved = 1",
            [today],
        ).fetchone()
        daily_pnl = pnl_row["total"] if pnl_row else 0

        open_row = conn.execute(
            "SELECT COUNT(*) as n FROM positions WHERE status IN ('pending', 'open')"
        ).fetchone()
        open_count = open_row["n"] if open_row else 0
    except sqlite3.OperationalError:
        daily_pnl = 0
        open_count = 0

    r.hset(
        v2cfg.KEY_RISK,
        mapping={
            "daily_pnl": str(daily_pnl),
            "open_count": str(open_count),
            "consecutive_sl": "0",
            "updated_ts": datetime.now(timezone.utc).isoformat(),
        },
    )
    return 1


# ── Verification ─────────────────────────────────────────────────────


def verify_hydration(r: redis_lib.Redis | None = None) -> dict:
    """Verify Redis state matches expectations. Returns summary."""
    if r is None:
        r = get_redis()

    results = {}

    # Count model keys
    model_keys = r.keys("pm:model:*")
    results["models"] = len(model_keys)

    # Count forecast keys
    forecast_keys = r.keys("pm:forecasts:*")
    results["forecasts"] = len(forecast_keys)

    # Count active tokens
    results["active_tokens"] = r.scard(v2cfg.KEY_TOKENS_ACTIVE)

    # Check risk state
    results["risk_state"] = bool(r.exists(v2cfg.KEY_RISK))

    # Total keys
    results["total_keys"] = r.dbsize()

    return results


# ── CLI ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    config.setup_logging()

    flush = "--flush" in sys.argv

    print("Hydrating Redis from SQLite...")
    r = get_redis()
    print(f"  Redis: {v2cfg.REDIS_URL}")
    print(f"  SQLite: {config.DB_PATH}")
    print(f"  Flush: {flush}")
    print()

    counts = hydrate_from_sqlite(r=r, flush=flush)
    print("Hydration results:")
    for k, v in counts.items():
        print(f"  {k}: {v} keys")
    print()

    verification = verify_hydration(r)
    print("Verification:")
    for k, v in verification.items():
        print(f"  {k}: {v}")
    print()

    print(f"Total Redis keys: {r.dbsize()}")
    print(f"Memory usage: {r.info('memory')['used_memory_human']}")
