"""Collector runner: manages async collector lifecycle within V2 main loop.

Runs all 5 collectors (forecast, station, METAR fast, ensemble, market) on their
respective intervals, using the smart poller for forecast scheduling.
Each collector runs as its own async task with independent error handling.
"""

import asyncio
import logging

import redis.asyncio as aioredis

from v2 import config as v2cfg
from v2.collectors.ensemble import AsyncEnsembleCollector
from v2.collectors.forecast import AsyncForecastCollector
from v2.collectors.market import AsyncMarketCollector
from v2.collectors.metar_fast import AsyncMetarFastCollector
from v2.collectors.smart_poller import SmartPoller
from v2.collectors.station import AsyncStationCollector
from v2.event_bus import EventBus

log = logging.getLogger(__name__)

# Collection intervals (seconds)
STATION_INTERVAL = 900  # 15 min
ENSEMBLE_INTERVAL = 21600  # 6 hours
MARKET_INTERVAL = 180  # 3 min
METAR_FAST_INTERVAL = v2cfg.V2_METAR_FAST_INTERVAL_S


async def run_forecast_collector(
    redis: aioredis.Redis,
    bus: EventBus,
    poller: SmartPoller,
) -> None:
    """Run forecast collector with smart polling.

    Instead of a fixed interval, checks the smart poller every 60s
    to determine which models need fetching. Only fetches models
    that have new data available.
    """
    collector = AsyncForecastCollector()
    check_interval = 60  # check smart poller every 60s

    log.info(
        "Forecast collector started (smart polling, check every %ds)",
        check_interval,
    )

    while True:
        try:
            result = await collector.run_cycle(redis, bus, smart_poller=poller)
            if result.rows_inserted > 0:
                log.info(
                    "Forecast: %d rows, %d skipped, %.1fs",
                    result.rows_inserted,
                    result.rows_skipped,
                    result.duration_s,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Forecast collector cycle failed")

        await asyncio.sleep(check_interval)


async def run_station_collector(
    redis: aioredis.Redis,
    bus: EventBus,
) -> None:
    """Run station collector every 15 minutes."""
    collector = AsyncStationCollector()
    log.info("Station collector started (every %ds)", STATION_INTERVAL)

    while True:
        try:
            result = await collector.run_cycle(redis, bus)
            if result.rows_inserted > 0:
                log.info(
                    "Station: %d rows, %d skipped, %.1fs",
                    result.rows_inserted,
                    result.rows_skipped,
                    result.duration_s,
                )

            # Run daily rollup after station collection
            rollup_count = collector.run_rollup()
            if rollup_count > 0:
                log.info("Station rollup: %d rows", rollup_count)

        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Station collector cycle failed")

        await asyncio.sleep(STATION_INTERVAL)


async def run_metar_fast_collector(
    redis: aioredis.Redis,
    bus: EventBus,
) -> None:
    """Run the METAR fast freshness collector."""
    collector = AsyncMetarFastCollector()
    log.info("METAR fast collector started (every %ds)", METAR_FAST_INTERVAL)

    while True:
        try:
            result = await collector.run_cycle(redis, bus)
            if result.rows_inserted > 0:
                log.info(
                    "METAR fast: %d rows, %d skipped, %.1fs",
                    result.rows_inserted,
                    result.rows_skipped,
                    result.duration_s,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("METAR fast collector cycle failed")

        await asyncio.sleep(METAR_FAST_INTERVAL)


async def run_ensemble_collector(
    redis: aioredis.Redis,
    bus: EventBus,
) -> None:
    """Run ensemble collector every 6 hours."""
    collector = AsyncEnsembleCollector()
    log.info("Ensemble collector started (every %ds)", ENSEMBLE_INTERVAL)

    while True:
        try:
            result = await collector.run_cycle(redis, bus)
            if result.rows_inserted > 0:
                log.info(
                    "Ensemble: %d rows, %d skipped, %.1fs",
                    result.rows_inserted,
                    result.rows_skipped,
                    result.duration_s,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ensemble collector cycle failed")

        await asyncio.sleep(ENSEMBLE_INTERVAL)


async def run_market_collector(
    redis: aioredis.Redis,
    bus: EventBus,
) -> None:
    """Run market collector every 3 minutes."""
    collector = AsyncMarketCollector()
    log.info("Market collector started (every %ds)", MARKET_INTERVAL)

    while True:
        try:
            result = await collector.run_cycle(redis, bus)
            if result.rows_inserted > 0:
                log.info(
                    "Market: %d rows, %d skipped, %.1fs",
                    result.rows_inserted,
                    result.rows_skipped,
                    result.duration_s,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Market collector cycle failed")

        await asyncio.sleep(MARKET_INTERVAL)
