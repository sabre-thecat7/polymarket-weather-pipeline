"""Polymarket CLOB websocket price feed (#22).

Persistent websocket connection to Polymarket CLOB. Subscribes to active
temperature market tokens and writes real-time prices to Redis.

Message types from the CLOB websocket:
  - Initial snapshot (list): [{market, asset_id, bids, asks, timestamp}]
  - Price changes (dict): {market, price_changes: [{asset_id, price, best_bid, best_ask, side, size}]}

Usage:
    Started automatically by v2/main.py as an asyncio task.
    python -m v2.clob_ws   # standalone test
"""

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone

import websockets

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2 import config as v2cfg

log = logging.getLogger(__name__)

# Max tokens per websocket subscription message
_MAX_TOKENS_PER_SUB = 50


class ClobWebsocket:
    """Persistent websocket client for Polymarket CLOB price feed."""

    def __init__(self, redis, bus=None):
        self.redis = redis
        self.bus = bus
        self._ws = None
        self._reconnect_delay = v2cfg.WS_RECONNECT_BASE
        self._running = True
        self._subscribed_tokens: set[str] = set()
        # Track token → (city, date, bucket) for stream publishing
        self._token_meta: dict[str, dict] = {}

    async def run(self):
        """Main loop: connect, subscribe, process messages. Auto-reconnects."""
        while self._running:
            try:
                await self._connect_and_listen()
            except asyncio.CancelledError:
                break
            except websockets.exceptions.ConnectionClosedError:
                # Polymarket drops WS connections every ~10 min (server-side).
                # This is expected — just reconnect quietly.
                log.debug("Websocket closed by server, reconnecting...")
                await asyncio.sleep(v2cfg.WS_RECONNECT_BASE)
            except Exception:
                log.exception(
                    "Websocket error, reconnecting in %ds",
                    self._reconnect_delay,
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2,
                    v2cfg.WS_RECONNECT_MAX,
                )

    async def _connect_and_listen(self):
        """Single connection lifecycle: connect → subscribe → read loop."""
        log.info("Connecting to CLOB websocket: %s", v2cfg.CLOB_WS_URL)

        async with websockets.connect(
            v2cfg.CLOB_WS_URL,
            ping_interval=v2cfg.WS_HEARTBEAT,
            ping_timeout=v2cfg.WS_HEARTBEAT * 2,
            close_timeout=5,
        ) as ws:
            self._ws = ws
            self._reconnect_delay = v2cfg.WS_RECONNECT_BASE
            log.info("CLOB websocket connected")

            # Load and subscribe to active tokens
            await self._subscribe_active_tokens()

            # Read loop
            async for raw_msg in ws:
                try:
                    await self._handle_message(raw_msg)
                except Exception:
                    log.exception("Error handling websocket message")

        self._ws = None
        log.debug("CLOB websocket disconnected")

    async def _subscribe_active_tokens(self):
        """Load active token IDs from Redis and subscribe."""
        tokens = await self.redis.smembers(v2cfg.KEY_TOKENS_ACTIVE)
        if not tokens:
            log.warning("No active tokens in Redis — nothing to subscribe")
            return

        # Load token metadata from Redis market keys
        await self._load_token_metadata()

        # Subscribe in batches to avoid oversized messages
        token_list = list(tokens)
        for i in range(0, len(token_list), _MAX_TOKENS_PER_SUB):
            batch = token_list[i : i + _MAX_TOKENS_PER_SUB]
            msg = json.dumps({"type": "market", "assets_ids": batch})
            await self._ws.send(msg)
            self._subscribed_tokens.update(batch)

        log.info(
            "Subscribed to %d tokens (%d batches)",
            len(token_list),
            (len(token_list) + _MAX_TOKENS_PER_SUB - 1) // _MAX_TOKENS_PER_SUB,
        )

    async def _load_token_metadata(self):
        """Build token_id → {city, date, bucket} mapping from Redis market keys."""
        # Token → bucket metadata is not available in Redis market keys
        # (they only store bucket_label → yes_price). The signal engine
        # will map tokens to buckets via market_snapshots when needed.
        pass

    async def _handle_message(self, raw_msg: str):
        """Route message to snapshot or price_change handler."""
        if not raw_msg or not raw_msg.strip():
            return

        try:
            data = json.loads(raw_msg)
        except json.JSONDecodeError:
            return

        if isinstance(data, list):
            # Initial book snapshot
            for book in data:
                await self._handle_snapshot(book)
        elif isinstance(data, dict):
            if "price_changes" in data:
                await self._handle_price_changes(data)
        elif isinstance(data, str) and "INVALID" in data:
            log.warning("CLOB websocket: %s", data)

    async def _handle_snapshot(self, book: dict):
        """Process initial order book snapshot.

        book: {market, asset_id, timestamp, bids: [{price, size}], asks: [{price, size}]}
        """
        asset_id = book.get("asset_id")
        if not asset_id:
            return

        bids = book.get("bids", [])
        asks = book.get("asks", [])

        best_bid = max((float(b["price"]) for b in bids), default=0)
        best_ask = min((float(a["price"]) for a in asks), default=1)
        mid = (best_bid + best_ask) / 2 if best_bid > 0 and best_ask < 1 else None

        now = datetime.now(timezone.utc).isoformat()

        price_data = {
            "best_bid": str(best_bid),
            "best_ask": str(best_ask),
            "spread": str(round(best_ask - best_bid, 4)),
            "ts": now,
        }
        if mid is not None:
            price_data["mid"] = str(round(mid, 4))

        key = v2cfg.KEY_PRICES.format(token_id=asset_id)
        try:
            await self.redis.hset(key, mapping=price_data)
            await self.redis.expire(key, v2cfg.TTL_PRICES)
        except Exception:
            log.warning("Redis write failed for snapshot %s", asset_id)

    async def _handle_price_changes(self, data: dict):
        """Process price change update.

        data: {market, price_changes: [{asset_id, price, size, side, best_bid, best_ask}]}
        """
        changes = data.get("price_changes", [])

        for change in changes:
            asset_id = change.get("asset_id")
            if not asset_id:
                continue

            best_bid = change.get("best_bid", "0")
            best_ask = change.get("best_ask", "1")

            try:
                bid_f = float(best_bid)
                ask_f = float(best_ask)
                spread = round(ask_f - bid_f, 4)
                mid = round((bid_f + ask_f) / 2, 4) if bid_f > 0 and ask_f < 1 else None
            except (ValueError, TypeError):
                continue

            now = datetime.now(timezone.utc).isoformat()

            price_data = {
                "best_bid": str(best_bid),
                "best_ask": str(best_ask),
                "spread": str(spread),
                "ts": now,
            }
            if mid is not None:
                price_data["mid"] = str(round(mid, 4))

            key = v2cfg.KEY_PRICES.format(token_id=asset_id)
            try:
                await self.redis.hset(key, mapping=price_data)
                await self.redis.expire(key, v2cfg.TTL_PRICES)
            except Exception:
                log.warning("Redis write failed for price change %s", asset_id)
                continue

            # Publish price event to stream
            if self.bus:
                await self.bus.publish(
                    v2cfg.STREAM_BOOK.format(token_id=asset_id),
                    {
                        "type": "price_update",
                        "asset_id": asset_id,
                        "best_bid": str(best_bid),
                        "best_ask": str(best_ask),
                        "mid": str(mid) if mid else "",
                    },
                )

    async def refresh_subscriptions(self):
        """Re-check active tokens and subscribe to any new ones."""
        if not self._ws:
            return

        current = await self.redis.smembers(v2cfg.KEY_TOKENS_ACTIVE)
        new_tokens = current - self._subscribed_tokens

        if new_tokens:
            token_list = list(new_tokens)
            for i in range(0, len(token_list), _MAX_TOKENS_PER_SUB):
                ws = self._ws
                if not ws:
                    return
                batch = token_list[i : i + _MAX_TOKENS_PER_SUB]
                msg = json.dumps({"type": "market", "assets_ids": batch})
                await ws.send(msg)
                self._subscribed_tokens.update(batch)
            log.info("Subscribed to %d new tokens", len(new_tokens))

    def stop(self):
        """Signal the websocket loop to stop."""
        self._running = False


async def ws_refresh_loop(ws_client: ClobWebsocket, interval: int = 300):
    """Periodically refresh websocket subscriptions (every 5 min)."""
    while ws_client._running:
        await asyncio.sleep(interval)
        try:
            await ws_client.refresh_subscriptions()
        except Exception:
            log.exception("Error refreshing websocket subscriptions")


# ── CLI ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import config
    from v2.redis_client import get_async_redis

    config.setup_logging()
    logging.getLogger().setLevel(logging.INFO)

    async def main():
        redis = get_async_redis()

        # Ensure we have tokens
        count = await redis.scard(v2cfg.KEY_TOKENS_ACTIVE)
        if count == 0:
            print("No active tokens in Redis. Run: python -m v2.redis_client --flush")
            return

        print(f"Active tokens in Redis: {count}")
        ws = ClobWebsocket(redis)

        try:
            await ws.run()
        except KeyboardInterrupt:
            ws.stop()
        finally:
            await redis.aclose()

    asyncio.run(main())
