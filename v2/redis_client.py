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
from zoneinfo import ZoneInfo

import redis as redis_lib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from db_router import get_conn
from v2 import config as v2cfg
from v2.observation_sources import OBSERVATION_SOURCE_PRIORITY, normalize_observation_source

log = logging.getLogger(__name__)


def _active_city_local_dates(days_ahead: int = 2) -> list[str]:
    """Return city-local active market dates for Redis restart hydration."""
    now_utc = datetime.now(timezone.utc)
    dates: set[str] = set()
    for city_cfg in config.CITIES.values():
        tz = ZoneInfo(city_cfg.get("tz", "UTC"))
        local_date = now_utc.astimezone(tz).date()
        for offset in range(days_ahead + 1):
            dates.add((local_date + timedelta(days=offset)).isoformat())
    return sorted(dates)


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
    target_dates = _active_city_local_dates(days_ahead=2)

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
    target_dates = _active_city_local_dates(days_ahead=2)
    placeholders = ", ".join("?" for _ in target_dates)
    rows = conn.execute(
        f"""
        SELECT city, valid_date, high_spread_f, high_mean_f,
               high_spread_c, high_mean_c, MAX(fetch_ts) as latest
        FROM ensemble_forecasts
        WHERE valid_date IN ({placeholders}) AND high_spread_f IS NOT NULL
        GROUP BY city, valid_date
        """,
        target_dates,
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
    count = 0

    # Build station → city mapping
    station_to_city = {}
    for city_name, city_cfg in config.CITIES.items():
        station = city_cfg.get("primary_station")
        if station:
            station_to_city[station] = city_name

    for station, city_name in station_to_city.items():
        is_celsius = config.is_celsius_city(city_name)
        city_tz = ZoneInfo(config.CITIES[city_name]["tz"])
        now_utc = datetime.now(timezone.utc)
        local_today = now_utc.astimezone(city_tz).date().isoformat()

        source_rank = OBSERVATION_SOURCE_PRIORITY

        station_daily_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(station_daily)").fetchall()
        }
        daily_source_expr = "source" if "source" in station_daily_cols else "NULL AS source"
        daily_rows = conn.execute(
            f"""
            SELECT station, date, max_temp_f, max_temp_c, {daily_source_expr}
            FROM station_daily
            WHERE station = ? AND date = ?
            """,
            [station, local_today],
        ).fetchall()

        obs_rows = conn.execute(
            """
            SELECT temp_f, temp_c, obs_time, source FROM station_obs_hourly
            WHERE station = ? AND obs_time >= ?
            ORDER BY obs_time DESC
            """,
            [station, (now_utc - timedelta(days=2)).strftime("%Y-%m-%d")],
        ).fetchall()

        def _mapped_source(row) -> str | None:
            raw_source = row["source"] if "source" in row.keys() else None
            return normalize_observation_source(raw_source)

        def _obs_dt(row) -> datetime | None:
            text = str(row["obs_time"] or "").strip()
            if not text:
                return None
            try:
                if "T" in text:
                    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                else:
                    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                        try:
                            parsed = datetime.strptime(text, fmt)
                            break
                        except ValueError:
                            parsed = None
                    if parsed is None:
                        return None
            except ValueError:
                return None
            if parsed.tzinfo is None:
                raw_source = (row["source"] or "").strip().lower() if "source" in row.keys() else ""
                if raw_source in {"current", "open_meteo", "open_meteo_proxy"}:
                    parsed = parsed.replace(tzinfo=city_tz)
                else:
                    parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)

        def _is_fresh(obs_dt: datetime | None, source: str | None) -> bool:
            if obs_dt is None:
                return False
            age_min = (now_utc - obs_dt).total_seconds() / 60.0
            return -5.0 <= age_min <= v2cfg.d0_xgb_live_source_age_limit_min(source)

        obs_pairs = []
        for row in obs_rows:
            obs_dt = _obs_dt(row)
            if obs_dt is None:
                continue
            if obs_dt.astimezone(city_tz).date().isoformat() == local_today:
                obs_pairs.append((row, obs_dt))

        def _native_temp(row) -> float | None:
            cols = row.keys()
            temp_c = row["temp_c"] if "temp_c" in cols else None
            temp_f = row["temp_f"] if "temp_f" in cols else None
            max_temp_c = row["max_temp_c"] if "max_temp_c" in cols else None
            max_temp_f = row["max_temp_f"] if "max_temp_f" in cols else None
            if is_celsius:
                if temp_c is not None:
                    return temp_c
                if max_temp_c is not None:
                    return max_temp_c
                if temp_f is not None:
                    return round((temp_f - 32) * 5.0 / 9.0, 2)
                if max_temp_f is not None:
                    return round((max_temp_f - 32) * 5.0 / 9.0, 2)
                return None
            return temp_f if temp_f is not None else max_temp_f

        data = {"city": city_name, "observed_market_local_date": local_today}
        max_obs = None
        max_temp = None
        max_candidates = []
        daily_candidates = []
        unranked_obs_candidates = []
        if obs_pairs:
            valid_obs = [pair for pair in obs_pairs if _native_temp(pair[0]) is not None]
            if valid_obs:
                for pair in valid_obs:
                    mapped_source = _mapped_source(pair[0])
                    temp = _native_temp(pair[0])
                    if mapped_source in source_rank:
                        max_candidates.append((source_rank[mapped_source], temp, pair[0], pair[1]))
                    else:
                        unranked_obs_candidates.append((temp, pair[0]))

        for daily in daily_rows:
            temp = _native_temp(daily)
            mapped_source = _mapped_source(daily)
            if temp is not None and mapped_source in source_rank:
                daily_candidates.append((source_rank[mapped_source], temp, daily, None))

        if max_candidates:
            source_groups: dict[str, list[tuple[int, float, sqlite3.Row, datetime | None]]] = {}
            for rank, temp, row, obs_dt in max_candidates:
                mapped_source = _mapped_source(row)
                if mapped_source is None:
                    continue
                source_groups.setdefault(mapped_source, []).append((rank, temp, row, obs_dt))

            allowed_sources = [
                source
                for source in source_groups
                if source in v2cfg.V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES
            ]
            fresh_sources = []
            for source in allowed_sources:
                candidates = source_groups[source]
                if _is_fresh(
                    max(
                        (obs_dt for _rank, _temp, _row, obs_dt in candidates if obs_dt),
                        default=None,
                    ),
                    source,
                ):
                    fresh_sources.append(source)
            candidate_sources = fresh_sources or allowed_sources or list(source_groups)
            source_candidates = [
                candidate for source in candidate_sources for candidate in source_groups[source]
            ]
            if fresh_sources:
                source_candidates = [
                    candidate
                    for candidate in daily_candidates
                    if _mapped_source(candidate[2]) in fresh_sources
                ] + source_candidates
            else:
                source_candidates = daily_candidates + source_candidates
            best_rank = min(rank for rank, _temp, _row, _obs_dt in source_candidates)
            best_candidates = [
                (temp, row) for rank, temp, row, _obs_dt in source_candidates if rank == best_rank
            ]
            max_temp, max_obs = max(best_candidates, key=lambda candidate: candidate[0])
        elif daily_candidates:
            best_rank = min(rank for rank, _temp, _row, _obs_dt in daily_candidates)
            best_candidates = [
                (temp, row) for rank, temp, row, _obs_dt in daily_candidates if rank == best_rank
            ]
            max_temp, max_obs = max(best_candidates, key=lambda candidate: candidate[0])
        elif unranked_obs_candidates:
            max_temp, max_obs = max(unranked_obs_candidates, key=lambda candidate: candidate[0])

        observed_source = _mapped_source(max_obs) if max_obs is not None else None
        if observed_source:
            latest_pairs = [
                pair for pair in obs_pairs if _mapped_source(pair[0]) == observed_source
            ]
        else:
            latest_pairs = obs_pairs
        obs_pair = max(latest_pairs, key=lambda pair: pair[1]) if latest_pairs else None
        obs = obs_pair[0] if obs_pair else None
        obs_dt = obs_pair[1] if obs_pair else None

        if obs:
            temp = _native_temp(obs)
            if temp is not None:
                data["latest_temp"] = str(temp)
                if obs_dt is not None:
                    data["latest_time"] = obs_dt.isoformat()
                latest_source = _mapped_source(obs)
                if latest_source:
                    data["latest_source"] = latest_source

        if max_temp is not None:
            data["max_so_far"] = str(max_temp)
            if max_obs:
                obs_max_temp = _native_temp(max_obs)
                if obs_max_temp is not None and abs(float(obs_max_temp) - float(max_temp)) < 0.01:
                    if observed_source:
                        data["observed_max_source"] = observed_source

        if len(data) > 1:
            key = v2cfg.KEY_OBS.format(city=city_name)
            r.hdel(key, "observed_max_source")
            r.hdel(key, "latest_source")
            r.hdel(key, "latest_time")
            r.hdel(key, "latest_temp")
            r.hdel(key, "observed_market_local_date")
            r.hdel(key, "max_so_far")
            r.hset(key, mapping=data)
            r.expire(key, v2cfg.TTL_OBS)
            count += 1

    return count


def _hydrate_market_prices(r: redis_lib.Redis, conn: sqlite3.Connection) -> int:
    """Load latest market snapshot prices per city/date."""
    target_dates = _active_city_local_dates(days_ahead=2)
    placeholders = ", ".join("?" for _ in target_dates)
    rows = conn.execute(
        f"""
        SELECT city, market_date, bucket_label, yes_price,
               clob_token_yes, MAX(fetch_ts) as latest
        FROM market_snapshots
        WHERE market_date IN ({placeholders})
        GROUP BY city, market_date, bucket_label
        """,
        target_dates,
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
    target_dates = _active_city_local_dates(days_ahead=2)
    placeholders = ", ".join("?" for _ in target_dates)
    rows = conn.execute(
        f"""
        SELECT DISTINCT clob_token_yes, clob_token_no
        FROM market_snapshots
        WHERE market_date IN ({placeholders})
          AND (clob_token_yes IS NOT NULL OR clob_token_no IS NOT NULL)
        """,
        target_dates,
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
