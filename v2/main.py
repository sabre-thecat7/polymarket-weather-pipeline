"""V2 process entry point: async event loop running alongside V1 scheduler.py.

Starts all V2 components as concurrent asyncio tasks:
  - Sync bridge (SQLite → Redis, every 60s)
  - Model trainer (refit every 6h)
  - Model server (in-memory predictions)
  - CLOB websocket (real-time price feed)

Usage:
    python -m v2.main
    python -m v2.main --no-trainer   # Skip model training (use existing state)
    python -m v2.main --no-ws        # Skip websocket (REST prices only)
"""

import asyncio
import logging
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from v2 import config as v2cfg
from v2.clob_ws import ClobWebsocket, ws_refresh_loop
from v2.event_bus import EventBus
from v2.model_server import ModelServer
from v2.model_trainer import trainer_loop
from v2.redis_client import get_async_redis, get_redis, hydrate_from_sqlite
from v2.signal_engine import SignalEngine
from v2.sync_bridge import SyncBridge

log = logging.getLogger(__name__)


async def _model_reload_loop(bus, model_server, redis):
    """Subscribe to model_refit events and hot-reload the model server."""
    streams = [v2cfg.STREAM_MODEL.format(city=city) for city in config.CITIES]
    log.info("Model reload loop subscribing to %d model streams", len(streams))

    async def _on_refit(stream, msg_id, data):
        city = data.get("city", "")
        if city and data.get("type") == "model_refit":
            await model_server.on_model_refit(redis, city)

    await bus.subscribe(
        streams,
        group="model_reload",
        consumer="mr_1",
        handler=_on_refit,
    )


async def main(skip_trainer: bool = False, skip_ws: bool = False):
    """V2 event loop. Runs alongside V1 scheduler.py."""
    config.setup_logging()
    log.info("V2 process starting...")

    # 1. Hydrate Redis from SQLite (sync, one-time)
    log.info("Hydrating Redis from SQLite...")
    try:
        r_sync = get_redis()
        counts = hydrate_from_sqlite(r=r_sync, flush=True)
        log.info("Hydration: %s", counts)
        r_sync.close()
    except Exception:
        log.exception("Redis hydration failed — is Redis running?")
        sys.exit(1)

    # 2. Connect async Redis
    redis = get_async_redis()
    bus = EventBus(redis)

    # 3. Load model server
    model_server = ModelServer()
    loaded = await model_server.load_all_from_redis(redis)
    if loaded == 0:
        log.warning("No models loaded — predictions will fail until trainer runs")
    else:
        log.info("Model server: %d/%d cities loaded", loaded, len(config.CITIES))

    # 4. Start components
    bridge = SyncBridge(redis, bus)
    ws_client = ClobWebsocket(redis, bus)
    signal_engine = SignalEngine(model_server, redis, bus)

    tasks = [
        asyncio.create_task(bridge.run(), name="sync_bridge"),
        asyncio.create_task(signal_engine.run(bus), name="signal_engine"),
        asyncio.create_task(_model_reload_loop(bus, model_server, redis), name="model_reload"),
    ]

    if not skip_trainer:
        tasks.append(asyncio.create_task(trainer_loop(redis, bus), name="trainer"))

    if not skip_ws:
        tasks.append(asyncio.create_task(ws_client.run(), name="clob_ws"))
        tasks.append(asyncio.create_task(ws_refresh_loop(ws_client), name="ws_refresh"))

    log.info(
        "V2 running: %d tasks (%s)",
        len(tasks),
        ", ".join(t.get_name() for t in tasks),
    )

    # 5. Wait for shutdown
    shutdown_event = asyncio.Event()

    def _shutdown(sig):
        log.info("Received signal %s, shutting down...", sig)
        bus.stop()
        ws_client.stop()
        shutdown_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _shutdown, sig)

    try:
        # Wait until shutdown signal or a task crashes
        shutdown_task = asyncio.create_task(shutdown_event.wait(), name="shutdown")
        done, pending = await asyncio.wait(
            tasks + [shutdown_task],
            return_when=asyncio.FIRST_COMPLETED,
        )

        # Check if any task failed
        for task in done:
            if task.get_name() != "shutdown":
                try:
                    exc = task.exception()
                except asyncio.CancelledError:
                    continue
                if exc:
                    log.error("Task %s failed: %s", task.get_name(), exc)

    finally:
        # Cancel remaining tasks with timeout
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=10.0)
        except asyncio.TimeoutError:
            log.warning("Tasks did not terminate within 10s")

        await redis.aclose()
        log.info("V2 process stopped.")


if __name__ == "__main__":
    skip = "--no-trainer" in sys.argv
    no_ws = "--no-ws" in sys.argv
    asyncio.run(main(skip_trainer=skip, skip_ws=no_ws))
