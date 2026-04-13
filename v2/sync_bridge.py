"""SQLite → Redis sync bridge.

Periodically reads latest data from SQLite (written by V1 collectors)
and updates Redis so V2 components can read from cache. Publishes events
to Redis Streams so SignalEngine triggers on new data. Temporary bridge
until V2 Phase 2 (#26) adds dual-write collectors.
"""

import asyncio
import logging
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from v2 import config as v2cfg
from v2.redis_client import (
    _hydrate_ensemble,
    _hydrate_forecasts,
    _hydrate_market_prices,
    _hydrate_obs,
)

log = logging.getLogger(__name__)

# Backoff constants
_BACKOFF_BASE = 2
_BACKOFF_MAX = 60
_BACKOFF_RESET_AFTER = 3  # consecutive successes to reset backoff


class SyncBridge:
    """Syncs SQLite → Redis on a timer."""

    def __init__(self, redis, bus):
        self.redis = redis
        self.bus = bus
        self._consecutive_errors = 0
        self._consecutive_ok = 0

    async def run(self):
        """Main sync loop with exponential backoff on errors."""
        while True:
            try:
                await asyncio.to_thread(self._sync_cycle)
                self._consecutive_errors = 0
                self._consecutive_ok += 1
                # Reset backoff state after sustained recovery
                if self._consecutive_ok >= _BACKOFF_RESET_AFTER:
                    self._consecutive_ok = _BACKOFF_RESET_AFTER  # cap
            except Exception:
                self._consecutive_errors += 1
                self._consecutive_ok = 0
                backoff = min(
                    _BACKOFF_BASE**self._consecutive_errors,
                    _BACKOFF_MAX,
                )
                log.exception(
                    "Sync bridge error (attempt %d, next retry in %ds)",
                    self._consecutive_errors,
                    backoff,
                )
                await asyncio.sleep(backoff)
                continue
            await asyncio.sleep(v2cfg.SYNC_BRIDGE_INTERVAL)

    def _sync_cycle(self):
        """One sync cycle (runs in thread pool).

        Uses a single sync Redis connection and SQLite connection per cycle.
        Publishes events to streams so SignalEngine can trigger.

        IMPORTANT: sync Redis client must be created AND closed per cycle.
        Keeping a persistent sync client across cycles causes connection pool
        exhaustion when running inside asyncio.to_thread alongside async Redis.
        """
        import redis as redis_sync

        pool = redis_sync.ConnectionPool.from_url(v2cfg.REDIS_URL, decode_responses=True)
        r = redis_sync.Redis(connection_pool=pool)
        weather_conn = get_conn("weather")
        weather_conn.row_factory = sqlite3.Row
        market_conn = get_conn("market")
        market_conn.row_factory = sqlite3.Row

        try:
            fc = _hydrate_forecasts(r, weather_conn)
            ens = _hydrate_ensemble(r, weather_conn)
            obs = _hydrate_obs(r, weather_conn)
            mkt = _hydrate_market_prices(r, market_conn)
            total = fc + ens + obs + mkt
            if total == 0:
                log.warning("Sync cycle: 0 keys updated (possible stale data)")
            else:
                log.debug(
                    "Sync cycle: fc=%d ens=%d obs=%d mkt=%d",
                    fc,
                    ens,
                    obs,
                    mkt,
                )
                # Publish events so SignalEngine triggers on new data
                self._publish_sync_events(r, fc, obs)
        finally:
            weather_conn.close()
            market_conn.close()
            r.close()
            pool.disconnect()

    def _publish_sync_events(self, r, forecast_count, obs_count):
        """Publish forecast/station events to streams for SignalEngine."""
        from datetime import datetime, timezone

        ts = datetime.now(timezone.utc).isoformat()

        if forecast_count > 0:
            for city in config.CITIES:
                stream = v2cfg.STREAM_FORECAST.format(city=city)
                r.xadd(
                    stream,
                    {"type": "forecast_sync", "city": city, "ts": ts},
                    maxlen=v2cfg.STREAM_MAXLEN,
                    approximate=True,
                )

        if obs_count > 0:
            for city in config.CITIES:
                stream = v2cfg.STREAM_STATION.format(city=city)
                r.xadd(
                    stream,
                    {"type": "station_sync", "city": city, "ts": ts},
                    maxlen=v2cfg.STREAM_MAXLEN,
                    approximate=True,
                )
