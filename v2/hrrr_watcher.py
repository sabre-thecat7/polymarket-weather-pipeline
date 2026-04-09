"""HRRR Watcher — dedicated fast-polling for US D-0 forecast shifts (#68).

Polls Open-Meteo HRRR (ncep_hrrr_conus) every 20s during the HH:35-55 window
for 11 US cities. When the forecast high shifts >= 1.5F from the cached value,
publishes an 'hrrr_update' priority event to the signal engine.

Separate from the smart poller — this is a dedicated coroutine that only runs
during expected HRRR publication windows (12:00-23:00 UTC).

Data-driven design decisions (from 12,827 consecutive HRRR pairs):
  - Delta threshold >= 1.5F: 95.7% bucket crossing rate, 4.9% trigger rate
  - Active window 12-23 UTC: peak shift rates at 14/17/20 UTC
  - 73% of HRRR shifts move TOWARD the actual (+1.65F avg improvement)
  - ~2 city-date events per day across 11 cities
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import redis.asyncio as aioredis

import config as app_cfg
from utils import add_open_meteo_key
from v2 import config as v2cfg
from v2.event_bus import EventBus

log = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────────

# Delta threshold: 95.7% bucket crossing rate at 1.5F (data-validated)
HRRR_DELTA_THRESHOLD_F = 1.5

# Polling: 20s interval during HH:35-55 window
HRRR_POLL_INTERVAL_S = 20
HRRR_WINDOW_START_MIN = 35  # Start polling at HH:35
HRRR_WINDOW_END_MIN = 55  # Stop polling at HH:55

# Active hours: 12-23 UTC (08-19 ET). Peak shift rates at 14/17/20 UTC.
HRRR_ACTIVE_START_UTC = 12
HRRR_ACTIVE_END_UTC = 23

# Redis key for HRRR cached values
KEY_HRRR = "pm:hrrr:{city}:{date}"
TTL_HRRR = 7200  # 2 hours

# HRRR model name on Open-Meteo
HRRR_MODEL = "ncep_hrrr_conus"

# Open-Meteo forecast URL
FORECAST_URL = f"{app_cfg.OPEN_METEO_BASE}/forecast"


def _get_hrrr_cities() -> list[str]:
    """Return cities with HRRR coverage (US CONUS only)."""
    return [city for city, cfg in app_cfg.CITIES.items() if HRRR_MODEL in cfg.get("nwp_models", [])]


class HrrrWatcher:
    """Dedicated HRRR fast-poller for US D-0 forecast shift detection.

    Lifecycle:
        1. Sleep until next HH:35 within active window (12-23 UTC)
        2. Poll all 11 HRRR cities in parallel every 20s until HH:55
        3. Compare new forecast high vs Redis cached value
        4. If delta >= 1.5F → publish 'hrrr_update' event
        5. Sleep until next HH:35, repeat
    """

    def __init__(self, redis: aioredis.Redis, bus: EventBus):
        self._redis = redis
        self._bus = bus
        self._running = True
        self._cities = _get_hrrr_cities()
        self._stats = {
            "polls": 0,
            "fetches": 0,
            "triggers": 0,
            "errors": 0,
            "skipped_no_change": 0,
        }

    async def run(self):
        """Main loop — sleep between windows, poll aggressively during windows."""
        log.info(
            "HrrrWatcher starting: %d cities, delta>=%.1fF, window HH:%d-%d, active %d-%d UTC",
            len(self._cities),
            HRRR_DELTA_THRESHOLD_F,
            HRRR_WINDOW_START_MIN,
            HRRR_WINDOW_END_MIN,
            HRRR_ACTIVE_START_UTC,
            HRRR_ACTIVE_END_UTC,
        )

        while self._running:
            try:
                now = datetime.now(timezone.utc)

                # Outside active hours? Sleep until active window starts.
                if now.hour < HRRR_ACTIVE_START_UTC or now.hour >= HRRR_ACTIVE_END_UTC:
                    next_active = now.replace(
                        hour=HRRR_ACTIVE_START_UTC,
                        minute=HRRR_WINDOW_START_MIN,
                        second=0,
                        microsecond=0,
                    )
                    if next_active <= now:
                        next_active += timedelta(days=1)
                    sleep_s = (next_active - now).total_seconds()
                    log.debug(
                        "HrrrWatcher: outside active hours (%02d UTC), sleeping %.0fs",
                        now.hour,
                        sleep_s,
                    )
                    await asyncio.sleep(min(sleep_s, 3600))  # Cap at 1h to re-check
                    continue

                # Inside active hours but not in polling window (HH:35-55)?
                if now.minute < HRRR_WINDOW_START_MIN:
                    sleep_s = (HRRR_WINDOW_START_MIN - now.minute) * 60 - now.second
                    log.debug(
                        "HrrrWatcher: waiting for window at %02d:%02d UTC (%.0fs)",
                        now.hour,
                        HRRR_WINDOW_START_MIN,
                        sleep_s,
                    )
                    await asyncio.sleep(max(1, sleep_s))
                    continue

                if now.minute >= HRRR_WINDOW_END_MIN:
                    # Past window, wait for next hour
                    next_window = now.replace(minute=HRRR_WINDOW_START_MIN, second=0, microsecond=0)
                    next_window += timedelta(hours=1)
                    sleep_s = (next_window - now).total_seconds()
                    await asyncio.sleep(max(1, min(sleep_s, 3600)))
                    continue

                # Inside polling window — fetch all cities in parallel
                self._stats["polls"] += 1
                await self._poll_all_cities()
                await asyncio.sleep(HRRR_POLL_INTERVAL_S)

            except asyncio.CancelledError:
                log.info("HrrrWatcher cancelled")
                self._running = False
                break
            except Exception:
                log.exception("HrrrWatcher: unexpected error in main loop")
                self._stats["errors"] += 1
                await asyncio.sleep(30)  # Back off on unexpected errors

        self._log_stats()

    async def _poll_all_cities(self):
        """Fetch HRRR for all cities in parallel, check for deltas."""
        async with httpx.AsyncClient() as client:
            tasks = [self._poll_city(client, city) for city in self._cities]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        for city, result in zip(self._cities, results):
            if isinstance(result, Exception):
                log.warning("HrrrWatcher: fetch failed for %s: %s", city, result)
                self._stats["errors"] += 1

    async def _poll_city(self, client: httpx.AsyncClient, city: str):
        """Fetch HRRR forecast for one city, compare against cached value."""
        city_cfg = app_cfg.CITIES[city]
        tz = ZoneInfo(city_cfg["tz"])
        today_local = datetime.now(tz).date().isoformat()

        params = {
            "latitude": city_cfg["lat"],
            "longitude": city_cfg["lon"],
            "daily": "temperature_2m_max",
            "temperature_unit": "fahrenheit",
            "timezone": city_cfg["tz"],
            "forecast_days": 1,
            "models": HRRR_MODEL,
        }
        params = add_open_meteo_key(params)

        self._stats["fetches"] += 1
        try:
            resp = await client.get(FORECAST_URL, params=params, timeout=15)
            resp.raise_for_status()
        except (httpx.HTTPError, httpx.TransportError, OSError) as e:
            log.warning("HrrrWatcher: HTTP error for %s: %s", city, e)
            raise

        data = resp.json()
        daily = data.get("daily", {})
        highs = daily.get("temperature_2m_max", [])
        dates = daily.get("time", [])

        if not highs or not dates:
            log.warning("HrrrWatcher: empty HRRR response for %s", city)
            return

        # Find today's forecast in the response
        new_high = None
        for d, h in zip(dates, highs):
            if d == today_local and h is not None:
                new_high = float(h)
                break

        if new_high is None:
            log.debug("HrrrWatcher: no D-0 forecast for %s (%s)", city, today_local)
            return

        # Compare against cached value
        cache_key = KEY_HRRR.format(city=city, date=today_local)
        try:
            cached_raw = await self._redis.hget(cache_key, "high_f")
        except Exception:
            log.warning("HrrrWatcher: Redis read failed for %s", city)
            cached_raw = None

        cached_high = float(cached_raw) if cached_raw else None
        delta = abs(new_high - cached_high) if cached_high is not None else 0.0

        # Always update cache
        try:
            await self._redis.hset(
                cache_key,
                mapping={
                    "high_f": str(new_high),
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "prev_high_f": str(cached_high) if cached_high is not None else "",
                    "delta_f": str(round(delta, 2)),
                },
            )
            await self._redis.expire(cache_key, TTL_HRRR)
        except Exception:
            log.warning("HrrrWatcher: Redis write failed for %s", city)

        # Check threshold
        if cached_high is None:
            log.debug(
                "HrrrWatcher: first fetch for %s %s, caching %.1fF", city, today_local, new_high
            )
            return

        if delta < HRRR_DELTA_THRESHOLD_F:
            self._stats["skipped_no_change"] += 1
            return

        # H14: Update main forecast Redis cache so signal engine sees the new HRRR value
        try:
            forecast_key = v2cfg.KEY_FORECASTS.format(city=city, date=today_local)
            await self._redis.hset(forecast_key, "ncep_hrrr_conus", str(new_high))
            log.debug("HrrrWatcher: updated forecast cache %s hrrr=%.1f", city, new_high)
        except Exception:
            log.warning("HrrrWatcher: failed to update forecast cache for %s", city)

        # Threshold crossed — determine if bucket boundary crossed
        old_bucket = int(cached_high // 2) * 2
        new_bucket = int(new_high // 2) * 2
        bucket_crossed = old_bucket != new_bucket

        log.info(
            "HrrrWatcher TRIGGER: %s %s HRRR %.1f->%.1fF (delta=%.1f, bucket_cross=%s)",
            city,
            today_local,
            cached_high,
            new_high,
            delta,
            bucket_crossed,
        )
        self._stats["triggers"] += 1

        # Publish hrrr_update event
        try:
            stream = v2cfg.STREAM_HRRR.format(city=city)
            await self._bus.publish(
                stream,
                {
                    "type": "hrrr_update",
                    "city": city,
                    "market_date": today_local,
                    "old_high_f": str(round(cached_high, 1)),
                    "new_high_f": str(round(new_high, 1)),
                    "delta_f": str(round(new_high - cached_high, 1)),
                    "bucket_crossed": str(bucket_crossed),
                    "ts": datetime.now(timezone.utc).isoformat(),
                },
            )
        except Exception:
            log.exception("HrrrWatcher: failed to publish hrrr_update for %s", city)

    def stop(self):
        """Signal the watcher to stop."""
        self._running = False

    def _log_stats(self):
        """Log cumulative stats."""
        log.info(
            "HrrrWatcher stats: polls=%d fetches=%d triggers=%d errors=%d skipped=%d",
            self._stats["polls"],
            self._stats["fetches"],
            self._stats["triggers"],
            self._stats["errors"],
            self._stats["skipped_no_change"],
        )


async def run_hrrr_watcher(redis: aioredis.Redis, bus: EventBus):
    """Entry point for running HrrrWatcher as a supervised task."""
    watcher = HrrrWatcher(redis, bus)
    await watcher.run()
