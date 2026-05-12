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

    def __init__(self, redis, bus=None, exit_monitor=None, bbo_logger=None):
        self.redis = redis
        self.bus = bus
        self._exit_monitor = exit_monitor
        self._bbo_logger = bbo_logger
        self._ws = None
        self._reconnect_delay = v2cfg.WS_RECONNECT_BASE
        self._running = True
        self._subscribed_tokens: set[str] = set()
        # Track token → (city, date, bucket) for stream publishing
        self._token_meta: dict[str, dict] = {}
        # In-memory L2 order book per token: {token_id: {"bids": {price: size}, "asks": {price: size}}}
        self._books: dict[str, dict[str, dict[float, float]]] = {}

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

            # Read loop with application-level keepalive
            # Polymarket WS drops idle connections ~10min. Protocol-level pings
            # from websockets library aren't enough — need explicit JSON pings.
            import time

            last_ping = time.monotonic()
            _PING_INTERVAL = 30  # seconds

            async for raw_msg in ws:
                try:
                    await self._handle_message(raw_msg)
                except Exception:
                    log.exception("Error handling websocket message")

                # Send application-level ping periodically
                now_mono = time.monotonic()
                if now_mono - last_ping > _PING_INTERVAL:
                    try:
                        await ws.send(json.dumps({"type": "ping"}))
                        last_ping = now_mono
                    except Exception:
                        break  # Connection dead, reconnect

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
            msg = json.dumps(self._sub_msg(batch))
            await self._ws.send(msg)
            self._subscribed_tokens.update(batch)

        log.info(
            "Subscribed to %d tokens (%d batches, level=2)",
            len(token_list),
            (len(token_list) + _MAX_TOKENS_PER_SUB - 1) // _MAX_TOKENS_PER_SUB,
        )

    async def _load_token_metadata(self):
        """Build token_id → {city, bucket, side} mapping from Redis pm:tokens:* keys.

        Each pm:tokens:{city}:{date} hash has fields:
            bucket_label → "condition_id|clob_token_yes|clob_token_no"
        We invert this to: {token_id: {city, bucket, side}} for both YES and NO tokens.
        Passed to BboLogger for denormalization of bbo_history rows.
        """
        from models.signals import _short_label

        token_map: dict[str, dict] = {}
        cursor = b"0"
        try:
            while True:
                cursor, keys = await self.redis.scan(cursor, match="pm:tokens:*:*", count=200)
                for key in keys:
                    # Extract city from key: "pm:tokens:{city}:{date}"
                    key_str = key if isinstance(key, str) else key.decode()
                    parts = key_str.split(":")
                    if len(parts) < 4:
                        continue
                    city = parts[2]

                    data = await self.redis.hgetall(key)
                    for label, val in data.items():
                        pieces = val.split("|")
                        if len(pieces) != 3:
                            continue
                        _, tok_yes, tok_no = pieces

                        try:
                            bucket = _short_label(label)
                        except Exception:
                            bucket = label

                        token_map[tok_yes] = {"city": city, "bucket": bucket, "side": "YES"}
                        token_map[tok_no] = {"city": city, "bucket": bucket, "side": "NO"}

                if cursor == b"0" or cursor == 0:
                    break
        except Exception:
            log.warning("Failed to build token metadata map", exc_info=True)

        self._token_meta = token_map

        # Update BboLogger denormalization map
        if self._bbo_logger and token_map:
            self._bbo_logger.update_token_map(token_map)
            log.info("Token metadata: %d tokens mapped for BBO denormalization", len(token_map))

    @staticmethod
    def _sub_msg(assets_ids: list[str]) -> dict:
        """Build subscription message with L2 depth and custom events."""
        return {
            "type": "market",
            "assets_ids": assets_ids,
            "level": 2,
            "initial_dump": True,
            "custom_feature_enabled": True,
        }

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
            event_type = data.get("event_type")
            if event_type == "market_resolved":
                await self._handle_market_resolved(data)
            elif "price_changes" in data:
                await self._handle_price_changes(data)
        elif isinstance(data, str) and "INVALID" in data:
            log.warning("CLOB websocket: %s", data)

    async def _handle_snapshot(self, book: dict):
        """Process initial order book snapshot.

        book: {market, asset_id, timestamp, bids: [{price, size}], asks: [{price, size}]}
        Rebuilds in-memory L2 book and writes BBO + depth to Redis.
        """
        asset_id = book.get("asset_id")
        if not asset_id:
            return

        bids = book.get("bids", [])
        asks = book.get("asks", [])

        # Rebuild in-memory book from snapshot
        bid_book: dict[float, float] = {}
        for b in bids:
            try:
                bid_book[float(b["price"])] = float(b["size"])
            except (ValueError, TypeError, KeyError):
                continue

        ask_book: dict[float, float] = {}
        for a in asks:
            try:
                ask_book[float(a["price"])] = float(a["size"])
            except (ValueError, TypeError, KeyError):
                continue

        self._books[asset_id] = {"bids": bid_book, "asks": ask_book}

        best_bid = max(bid_book.keys(), default=0)
        best_ask = min(ask_book.keys(), default=1)
        mid = (best_bid + best_ask) / 2 if best_bid > 0 and best_ask < 1 else None

        now = datetime.now(timezone.utc).isoformat()

        # Write BBO to Redis (unchanged behavior)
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

        # Write L2 depth summary to Redis
        await self._write_depth(asset_id, best_bid, best_ask, now)

        # Notify ExitMonitor on snapshot (reconnect path)
        if self._exit_monitor and best_bid > 0 and best_ask < 1:
            self._exit_monitor.on_price_update(asset_id, best_bid, best_ask)

        # Log BBO history for spread analysis (#74)
        if self._bbo_logger and best_bid > 0 and best_ask < 1:
            self._bbo_logger.on_price_update(asset_id, best_bid, best_ask)

    async def _handle_price_changes(self, data: dict):
        """Process price change update.

        data: {market, price_changes: [{asset_id, price, size, side, best_bid, best_ask}]}
        Each price_change is a delta — size=0 means remove the level.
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

            # Apply delta to in-memory book
            delta_price = change.get("price")
            delta_size = change.get("size")
            delta_side = change.get("side")
            if delta_price is not None and delta_size is not None and delta_side:
                self._apply_book_delta(asset_id, delta_price, delta_size, delta_side)

            now = datetime.now(timezone.utc).isoformat()

            # Write BBO to Redis (unchanged behavior)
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

            # Write L2 depth summary to Redis
            await self._write_depth(asset_id, bid_f, ask_f, now)

            # Notify ExitMonitor for real-time TP/resolution checks
            if self._exit_monitor:
                self._exit_monitor.on_price_update(asset_id, bid_f, ask_f)

            # Log BBO history (#74)
            if self._bbo_logger:
                self._bbo_logger.on_price_update(asset_id, bid_f, ask_f)

    async def _handle_market_resolved(self, data: dict):
        """Handle market_resolved event — write resolution to Redis for position resolver.

        Event format: {event_type: "market_resolved", market: condition_id,
                       assets_ids: [token1, token2], winning_asset_id: "0x...",
                       winning_outcome: "Yes"/"No"}
        """
        condition_id = data.get("market")
        winning_token = data.get("winning_asset_id", "")
        winning_outcome = data.get("winning_outcome", "")

        if not condition_id:
            return

        now = datetime.now(timezone.utc).isoformat()
        resolution_data = {
            "winning_token_id": winning_token,
            "winning_outcome": winning_outcome,
            "ts": now,
            "source": "polymarket",
        }

        key = v2cfg.KEY_RESOLVED.format(condition_id=condition_id)
        try:
            await self.redis.hset(key, mapping=resolution_data)
            # No TTL — resolution is permanent
            log.info(
                "Market resolved: %s → %s (token=%s)",
                condition_id,
                winning_outcome,
                winning_token[:16] + "..." if len(winning_token) > 16 else winning_token,
            )
        except Exception:
            log.warning("Failed to write market resolution for %s", condition_id)

        # Clear stale BBO price keys for resolved tokens — prevents dashboard
        # from showing misleading unrealized P&L after resolution
        for tok in data.get("assets_ids", []):
            if tok:
                try:
                    await self.redis.delete(f"pm:prices:{tok}")
                except Exception:
                    pass

    def _apply_book_delta(self, asset_id: str, price: str, size: str, side: str):
        """Apply a price_change delta to the in-memory book.

        size="0" means remove the level. side is "BUY" (bid) or "SELL" (ask).
        """
        try:
            p = float(price)
            s = float(size)
        except (ValueError, TypeError):
            return

        if asset_id not in self._books:
            self._books[asset_id] = {"bids": {}, "asks": {}}

        book_side = "bids" if side == "BUY" else "asks"
        if s == 0:
            self._books[asset_id][book_side].pop(p, None)
        else:
            self._books[asset_id][book_side][p] = s

    def _compute_depth(
        self, asset_id: str, best_bid: float, best_ask: float, n_ticks: int = 5
    ) -> dict:
        """Compute depth summary from in-memory book.

        Returns dict with depth_at_ask, depth_at_bid (top level size in USD),
        total_ask_depth and total_bid_depth within n_ticks of BBO, and level count.
        """
        book = self._books.get(asset_id)
        if not book:
            return {}

        bids = book["bids"]
        asks = book["asks"]
        tick = 0.01  # Polymarket default tick size

        # Depth at best levels
        depth_at_ask = asks.get(best_ask, 0) * best_ask if best_ask < 1 else 0
        depth_at_bid = bids.get(best_bid, 0) * best_bid if best_bid > 0 else 0

        # Total depth within n_ticks of BBO
        ask_upper = best_ask + n_ticks * tick
        total_ask = sum(sz * px for px, sz in asks.items() if best_ask <= px <= ask_upper)

        bid_lower = best_bid - n_ticks * tick
        total_bid = sum(sz * px for px, sz in bids.items() if bid_lower <= px <= best_bid)

        return {
            "best_bid": round(best_bid, 4),
            "best_ask": round(best_ask, 4),
            "depth_at_ask": round(depth_at_ask, 2),
            "depth_at_bid": round(depth_at_bid, 2),
            "total_ask_5tick": round(total_ask, 2),
            "total_bid_5tick": round(total_bid, 2),
            "ask_levels": len(asks),
            "bid_levels": len(bids),
        }

    async def _write_depth(self, asset_id: str, best_bid: float, best_ask: float, ts: str):
        """Write L2 depth summary to Redis."""
        depth = self._compute_depth(asset_id, best_bid, best_ask)
        if not depth:
            return

        depth["ts"] = ts
        depth_key = v2cfg.KEY_DEPTH.format(token_id=asset_id)
        try:
            await self.redis.hset(depth_key, mapping={k: str(v) for k, v in depth.items()})
            await self.redis.expire(depth_key, v2cfg.TTL_DEPTH)
        except Exception:
            log.warning("Redis write failed for depth %s", asset_id)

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
                msg = json.dumps(self._sub_msg(batch))
                await ws.send(msg)
                self._subscribed_tokens.update(batch)
            log.info("Subscribed to %d new tokens (level=2)", len(new_tokens))

        # Refresh token metadata for BBO denormalization (picks up new markets)
        await self._load_token_metadata()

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


async def position_price_poller(redis, interval: int = 60):
    """Poll REST /book for open position tokens that WebSocket misses.

    Weather markets are thin — WebSocket only sends L2 updates when there's
    book activity. Many position tokens get zero WS updates. This poller
    ensures all open positions have fresh BBO in Redis for unrealized P&L,
    ExitMonitor, and dashboard.

    Runs every 60s. Only fetches tokens without recent WS data.
    """
    import httpx

    from db_router import get_conn

    log.info("Position price poller started (interval=%ds)", interval)

    def _get_open_tokens():
        conn = get_conn("trading")
        try:
            return conn.execute(
                """SELECT DISTINCT clob_token_id FROM v2_positions
                   WHERE status='open' AND clob_token_id IS NOT NULL"""
            ).fetchall()
        finally:
            conn.close()

    while True:
        try:
            tokens = await asyncio.to_thread(_get_open_tokens)

            if not tokens:
                await asyncio.sleep(interval)
                continue

            now = datetime.now(timezone.utc)
            fetched = 0

            async with httpx.AsyncClient(timeout=10) as client:
                for (token_id,) in tokens:
                    # Skip if WS already wrote recent data (< 2 min old)
                    existing = await redis.hget(f"pm:prices:{token_id}", "ts")
                    if existing:
                        ts_str = existing.decode() if isinstance(existing, bytes) else existing
                        try:
                            age = (now - datetime.fromisoformat(ts_str)).total_seconds()
                            if age < 120:
                                continue  # Fresh from WS, skip
                        except (ValueError, TypeError):
                            pass

                    # Fetch book from REST
                    try:
                        resp = await client.get(
                            "https://clob.polymarket.com/book",
                            params={"token_id": token_id},
                        )
                        if resp.status_code != 200:
                            continue

                        data = resp.json()
                        bids = data.get("bids", [])
                        asks = data.get("asks", [])

                        best_bid = max(
                            (float(b["price"]) for b in bids if b.get("price")),
                            default=0,
                        )
                        best_ask = min(
                            (float(a["price"]) for a in asks if a.get("price")),
                            default=1,
                        )

                        if best_bid > 0 or best_ask < 1:
                            price_data = {
                                "best_bid": str(best_bid),
                                "best_ask": str(best_ask),
                                "spread": str(round(best_ask - best_bid, 4)),
                                "ts": now.isoformat(),
                            }
                            mid = (best_bid + best_ask) / 2
                            if best_bid > 0 and best_ask < 1:
                                price_data["mid"] = str(round(mid, 4))

                            await redis.hset(f"pm:prices:{token_id}", mapping=price_data)
                            await redis.expire(f"pm:prices:{token_id}", v2cfg.TTL_PRICES)
                            fetched += 1
                    except Exception:
                        pass  # Non-fatal, try next token

                    # Rate limit: 100ms between REST calls
                    await asyncio.sleep(0.1)

            if fetched > 0:
                log.info(
                    "Position price poller: %d/%d tokens updated via REST", fetched, len(tokens)
                )

        except Exception:
            log.exception("Position price poller cycle failed")

        await asyncio.sleep(interval)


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
