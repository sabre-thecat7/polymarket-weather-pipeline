"""Redis Streams event bus for V2 (#21).

Thin abstraction over Redis Streams providing publish/subscribe
with consumer groups for reliable delivery.

Events are flat dicts with 'type' and 'ts' fields.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Callable

import redis.asyncio as aioredis

from v2 import config as v2cfg

log = logging.getLogger(__name__)


class EventBus:
    """Publish/subscribe over Redis Streams."""

    def __init__(self, redis: aioredis.Redis):
        self.redis = redis
        self._running = True

    async def publish(self, stream: str, data: dict) -> str:
        """XADD to a stream. Returns message ID.

        Automatically adds 'ts' if not present.
        Trims stream to STREAM_MAXLEN.
        """
        # Shallow copy to avoid mutating caller's dict
        event = dict(data)
        if "ts" not in event:
            event["ts"] = datetime.now(timezone.utc).isoformat()

        msg_id = await self.redis.xadd(stream, event, maxlen=v2cfg.STREAM_MAXLEN, approximate=True)
        return msg_id

    async def subscribe(
        self,
        streams: list[str],
        group: str,
        consumer: str,
        handler: Callable,
        block_ms: int = 5000,
    ):
        """XREADGROUP loop. Calls handler(stream, msg_id, data) per message.

        Creates consumer group if it doesn't exist.
        Blocks for up to block_ms waiting for new messages.
        """
        # Ensure consumer groups exist
        for stream in streams:
            try:
                await self.redis.xgroup_create(stream, group, id="0", mkstream=True)
            except aioredis.ResponseError as e:
                if "BUSYGROUP" not in str(e):
                    raise

        stream_dict = {s: ">" for s in streams}

        while self._running:
            try:
                results = await self.redis.xreadgroup(
                    group, consumer, stream_dict, count=10, block=block_ms
                )

                if not results:
                    continue

                for stream_name, messages in results:
                    for msg_id, data in messages:
                        try:
                            await handler(stream_name, msg_id, data)
                        except Exception:
                            log.exception("Handler error on %s/%s", stream_name, msg_id)
                        # ACK regardless — failed messages are logged, not retried
                        # indefinitely (would cause infinite retry loops). Downstream
                        # handlers should be idempotent; next sync cycle will re-publish.
                        await self.redis.xack(stream_name, group, msg_id)

            except asyncio.CancelledError:
                break
            except aioredis.ConnectionError:
                log.warning("Redis connection lost, retrying in 2s...")
                await asyncio.sleep(2)
            except Exception:
                log.exception("Subscribe loop error")
                await asyncio.sleep(1)

    async def subscribe_pattern(
        self,
        pattern: str,
        group: str,
        consumer: str,
        handler: Callable,
        block_ms: int = 5000,
        scan_interval: int = 30,
    ):
        """Subscribe to streams matching a pattern (e.g., 'pm:stream:forecast:*').

        Rescans for new streams every scan_interval seconds.
        """
        known_streams: set[str] = set()
        last_scan = 0.0

        while self._running:
            # Discover streams matching pattern (throttled)
            now = time.monotonic()
            if now - last_scan >= scan_interval:
                try:
                    cursor = 0
                    discovered: set[str] = set()
                    while True:
                        cursor, keys = await self.redis.scan(
                            cursor, match=pattern, count=100, _type="stream"
                        )
                        discovered.update(keys)
                        if cursor == 0:
                            break

                    # Create groups for newly discovered streams only
                    new_streams = discovered - known_streams
                    for stream in new_streams:
                        try:
                            await self.redis.xgroup_create(stream, group, id="0", mkstream=True)
                        except aioredis.ResponseError as e:
                            if "BUSYGROUP" not in str(e):
                                raise
                    if new_streams:
                        log.info("Discovered %d new streams matching %s", len(new_streams), pattern)
                    known_streams = discovered
                    last_scan = now
                except asyncio.CancelledError:
                    break
                except aioredis.ConnectionError:
                    log.warning("Redis connection lost during scan, retrying in 2s...")
                    await asyncio.sleep(2)
                    continue

            if known_streams:
                # Read from all known streams
                stream_dict = {s: ">" for s in known_streams}
                try:
                    results = await self.redis.xreadgroup(
                        group, consumer, stream_dict, count=10, block=block_ms
                    )
                    if not results:
                        continue
                    for stream_name, messages in results:
                        for msg_id, data in messages:
                            try:
                                await handler(stream_name, msg_id, data)
                            except Exception:
                                log.exception(
                                    "Handler error on %s/%s",
                                    stream_name,
                                    msg_id,
                                )
                            await self.redis.xack(stream_name, group, msg_id)
                except asyncio.CancelledError:
                    break
                except aioredis.ConnectionError:
                    log.warning("Redis connection lost, retrying in 2s...")
                    await asyncio.sleep(2)
                except Exception:
                    log.exception("Subscribe pattern read error")
                    await asyncio.sleep(1)
            else:
                await asyncio.sleep(block_ms / 1000)

    def stop(self):
        """Signal the subscribe loops to stop."""
        self._running = False
