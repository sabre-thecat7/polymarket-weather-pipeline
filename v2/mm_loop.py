"""MM requote loop + adverse selection defense.

Async runner that:
  1. Runs a 30s base requote cycle across all cities/buckets
  2. Reacts to events: BBO change >1c, model reprice, METAR alert
  3. Pulls quotes on adverse selection triggers (METAR surprise, price spike)
  4. Circuit breaker: pull all if daily P&L < -10% bankroll

Wired into v2/main.py as a peer task alongside signal_engine.

Usage:
    loop = MMLoop(quote_engine, mm_oms, redis, bus, model_server)
    await loop.run()  # runs forever as async task
"""

import asyncio
import logging
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from db_router import get_conn
from v2 import config as v2cfg
from v2 import mm_config as mmcfg
from v2.mm_bankroll import effective_mm_bankroll

log = logging.getLogger(__name__)


class MMLoop:
    """Async requote loop with adverse selection defense."""

    def __init__(
        self,
        quote_engine,
        mm_oms,
        redis=None,
        bus=None,
        model_server=None,
    ):
        self.qe = quote_engine
        self.oms = mm_oms
        self.redis = redis
        self.bus = bus
        self.model_server = model_server
        self._running = True
        self._circuit_broken = False

        # Cooldown timers: city → expiry timestamp
        self._metar_cooldowns: dict[str, float] = {}
        self._spike_cooldowns: dict[str, float] = {}

        # Last BBO mid per (city, bucket) for spike detection
        self._last_mid: dict[tuple, float] = {}
        self._mid_history: dict[tuple, list] = {}  # (city, bucket) → [(ts, mid), ...]

        # Dry-run fill simulator — checks BBO crossing on each cycle
        self._dry_sim = None  # lazy init

    async def run(self):
        """Main loop. Runs forever."""
        log.info(
            "MMLoop started: %d cities, %ds cycle, mode=%s",
            len(config.CITIES),
            mmcfg.REQUOTE_INTERVAL_S,
            mmcfg.MM_TRADE_MODE,
        )

        if not mmcfg.MM_ENABLED:
            log.info("MM disabled (MM_ENABLED=false). Loop sleeping.")
            while self._running:
                await asyncio.sleep(60)
            return

        # Start event listener + EOD jobs + REST BBO poller in background
        event_task = asyncio.create_task(self._event_listener(), name="mm_events")
        eod_task = asyncio.create_task(self._eod_loop(), name="mm_eod")
        bbo_task = asyncio.create_task(self._rest_bbo_poller(), name="mm_bbo_poller")

        cycle = 0
        while self._running:
            try:
                cycle += 1
                await self._requote_cycle(cycle)
            except Exception:
                log.exception("MMLoop cycle %d failed", cycle)

            await asyncio.sleep(mmcfg.REQUOTE_INTERVAL_S)

        bbo_task.cancel()
        event_task.cancel()
        eod_task.cancel()

    async def _requote_cycle(self, cycle: int):
        """One full requote pass across all cities."""
        # Circuit breaker check
        if self._circuit_broken:
            if cycle % 10 == 0:  # check every 5 min if we can resume
                if self._check_circuit_resume():
                    self._circuit_broken = False
                    log.info("MM circuit breaker CLEARED — resuming quotes")
                else:
                    return
            else:
                return

        if not self._check_daily_loss():
            self._circuit_broken = True
            await self.oms.pull_all(reason="circuit_breaker")
            log.error("MM CIRCUIT BREAKER: daily loss exceeded, all quotes pulled")
            return

        bankroll = effective_mm_bankroll()
        now = time.time()
        total_quotes = 0
        cities_quoted = 0
        bbo_sources = {"ws": 0, "rest_mid": 0, "rest": 0, "no_bbo": 0}

        for city, cfg in config.CITIES.items():
            # Skip if in METAR cooldown
            if self._metar_cooldowns.get(city, 0) > now:
                continue

            # Get BBO for this city's buckets from Redis
            bbo = await self._get_city_bbo(city)
            if not bbo:
                bbo_sources["no_bbo"] += 1
                continue

            # Track BBO source for observability
            for b_data in bbo.values():
                src = b_data.get("source", "ws")
                bbo_sources[src] = bbo_sources.get(src, 0) + 1

            # Dry-run fill detection: check if BBO crosses active quotes
            if self.oms.mode == "dry":
                await self._check_dry_fills(city, bbo)

            # Get buckets (from Redis market data)
            buckets = await self._get_city_buckets(city)
            if not buckets:
                continue

            # Get forecasts for model prediction
            forecasts = await self._get_forecasts(city)

            # Compute quotes
            quotes = self.qe.compute_quotes(
                city=city,
                market_date=self._get_market_date(city),
                buckets=buckets,
                bbo=bbo,
                mm_bankroll=bankroll,
                forecasts=forecasts,
                lead_hours=24,  # D-1 by default
            )

            # Post quotes
            for q in quotes:
                # Apply spike cooldown: widen spread if active
                if self._spike_cooldowns.get(city, 0) > now:
                    q["price"] = self._widen_for_spike(q)

                await self.oms.post_quote(q)
                total_quotes += 1

            if quotes:
                cities_quoted += 1

        if cycle % 6 == 0:  # Log stats every 3 min
            log.info(
                "MM cycle %d: %d quotes across %d cities, bankroll=$%.0f, active=%d, bbo=[ws=%d rest=%d mid=%d none=%d]",
                cycle,
                total_quotes,
                cities_quoted,
                bankroll,
                self.oms.active_quote_count(),
                bbo_sources.get("ws", 0),
                bbo_sources.get("rest", 0),
                bbo_sources.get("rest_mid", 0),
                bbo_sources.get("no_bbo", 0),
            )

    async def _check_dry_fills(self, city: str, bbo: dict):
        """Check if BBO crosses any active MM quotes → simulate fill.

        Called every requote cycle for each city with BBO data.
        """
        if self._dry_sim is None:
            from v2.mm_dry_sim import MMDrySimulator

            self._dry_sim = MMDrySimulator(self.oms)

        for bucket_label, book in bbo.items():
            best_bid = book.get("best_bid", 0)
            best_ask = book.get("best_ask", 0)
            if best_bid <= 0 and best_ask <= 0:
                continue

            # Pull actual quote metadata from active orders for fill context
            order_fv, order_edge, order_mode = 0.0, 0.0, "symmetric"
            for qside in ("bid", "ask"):
                oid = self.oms._active.get((city, bucket_label, qside))
                if oid:
                    order_fv, order_edge, order_mode = self._get_order_context(oid)
                    break

            context = {
                "fair_value": order_fv or book.get("mid", 0),
                "model_edge": order_edge,
                "quote_mode": order_mode,
                "seconds_since_metar": None,
                "metar_temp": None,
                "seconds_since_nwp": None,
                "signal_source": "mm",
                "calibrated_prob": order_fv or book.get("mid", 0),
                "bbo_source": book.get("source", "unknown"),
            }
            try:
                fills = await self._dry_sim.on_bbo_update(
                    city, bucket_label, best_bid, best_ask, context
                )
                if fills:
                    log.info(
                        "MM DRY FILL: %s %s — %d fills, bbo=[%.2f, %.2f]",
                        city,
                        bucket_label[:40],
                        len(fills),
                        best_bid,
                        best_ask,
                    )
            except Exception:
                log.debug("_check_dry_fills error: %s/%s", city, bucket_label[:30])

    def _get_order_context(self, order_id: int) -> tuple[float, float, str]:
        """Read fair_value, model_edge, quote_mode from an mm_order."""
        conn = None
        try:
            conn = get_conn("trading")
            row = conn.execute(
                "SELECT fair_value, model_edge, quote_mode FROM mm_orders WHERE id=?",
                [order_id],
            ).fetchone()
            if row:
                return (row[0] or 0.0, row[1] or 0.0, row[2] or "symmetric")
        except Exception:
            pass
        finally:
            if conn:
                conn.close()
        return (0.0, 0.0, "symmetric")

    async def _rest_bbo_poller(self):
        """Periodically fetch order books via REST for tokens missing WS BBO.

        Runs every 5 min. For each city/bucket without pm:prices data,
        fetches the order book from CLOB REST API and writes BBO to Redis.
        Rate-limited to avoid API throttling (~10 req/s).
        """
        await asyncio.sleep(10)  # Let WS connect first
        interval = mmcfg.REST_BBO_POLL_INTERVAL_S

        while self._running:
            try:
                if not self.redis:
                    await asyncio.sleep(interval)
                    continue

                refreshed = 0
                skipped = 0

                for city in config.CITIES:
                    if not self._running:
                        break
                    market_date = self._get_market_date(city)
                    token_key = v2cfg.KEY_TOKENS.format(city=city, date=market_date)
                    tokens = await self.redis.hgetall(token_key)
                    if not tokens:
                        continue

                    for label_bytes, val_bytes in tokens.items():
                        val = val_bytes.decode() if isinstance(val_bytes, bytes) else val_bytes
                        parts = val.split("|")
                        if len(parts) < 2:
                            continue
                        token_yes = parts[1]

                        # Skip if WS already has fresh data
                        price_key = v2cfg.KEY_PRICES.format(token_id=token_yes)
                        existing = await self.redis.hgetall(price_key)
                        if existing:
                            skipped += 1
                            continue

                        # Fetch via REST
                        try:
                            book = await self._fetch_rest_book(token_yes)
                            if book:
                                await self.redis.hset(price_key, mapping=book)
                                await self.redis.expire(price_key, v2cfg.TTL_PRICES)
                                refreshed += 1
                        except Exception:
                            pass  # Non-critical, log at debug

                        # Rate limit: ~10 req/s
                        await asyncio.sleep(0.1)

                if refreshed > 0:
                    log.info(
                        "MM REST BBO poller: refreshed %d tokens, %d already fresh",
                        refreshed,
                        skipped,
                    )

            except Exception:
                log.exception("MM REST BBO poller cycle failed")

            await asyncio.sleep(interval)

    async def _fetch_rest_book(self, token_id: str) -> dict | None:
        """Fetch order book for a single token via CLOB REST API."""
        try:
            if not hasattr(self, "_clob_client") or self._clob_client is None:
                from trading.executor import _get_clob_client

                self._clob_client = _get_clob_client()

            loop = asyncio.get_event_loop()
            book = await loop.run_in_executor(None, self._clob_client.get_order_book, token_id)

            bids = getattr(book, "bids", []) or []
            asks = getattr(book, "asks", []) or []

            best_bid = max((float(b.price) for b in bids), default=0)
            best_ask = min((float(a.price) for a in asks), default=1)

            now = datetime.now(timezone.utc).isoformat()
            result = {
                "best_bid": str(best_bid),
                "best_ask": str(best_ask),
                "spread": str(round(best_ask - best_bid, 4)),
                "ts": now,
                "source": "rest",
            }
            if best_bid > 0 and best_ask < 1:
                result["mid"] = str(round((best_bid + best_ask) / 2, 4))
            return result
        except Exception:
            return None

    async def _event_listener(self):
        """Listen to Redis streams for event-driven requotes."""
        if not self.bus or not self.redis:
            log.info("MMLoop: no Redis/bus — event listener disabled (dry-run OK)")
            return

        streams = []
        for city in config.CITIES:
            streams.append(v2cfg.STREAM_STATION.format(city=city))
            streams.append(v2cfg.STREAM_FORECAST.format(city=city))

        try:
            await self.bus.subscribe(
                streams=streams,
                group="mm_engine",
                consumer="mm_loop",
                handler=self._on_event,
                block_ms=5000,
            )
        except Exception:
            log.exception("MM event listener crashed")

    async def _on_event(self, stream: str, msg_id: str, data: dict):
        """Handle a Redis stream event."""
        # Extract city from stream name (pm:stream:station:{city})
        parts = stream.split(":")
        if len(parts) < 4:
            return
        city = parts[3]

        if "station" in stream:
            await self._on_station_update(city, data)
        elif "forecast" in stream:
            await self._on_forecast_update(city, data)

    async def _on_station_update(self, city: str, data: dict):
        """METAR/station update — check for surprise, pull if needed."""
        try:
            temp = float(data.get("temp", 0))
            expected = float(data.get("expected", 0)) if "expected" in data else None

            if expected is not None:
                surprise = abs(temp - expected)
                cfg = config.CITIES.get(city, {})
                threshold = (
                    mmcfg.METAR_SURPRISE_C
                    if cfg.get("temperature_unit") == "celsius"
                    else mmcfg.METAR_SURPRISE_F
                )

                if surprise > threshold:
                    log.warning(
                        "MM METAR surprise: %s temp=%.1f expected=%.1f (Δ=%.1f > %.1f) — pulling quotes %ds",
                        city,
                        temp,
                        expected,
                        surprise,
                        threshold,
                        mmcfg.METAR_PULL_DURATION_S,
                    )
                    self._metar_cooldowns[city] = time.time() + mmcfg.METAR_PULL_DURATION_S
                    # Cancel active quotes for this city
                    await self._pull_city_quotes(city, reason="metar_surprise")
        except Exception:
            log.debug("_on_station_update failed for %s (non-critical)", city)

    async def _on_forecast_update(self, city: str, data: dict):
        """NWP forecast revision — requote this city immediately."""
        # Forecast update = model may have new prediction → requote
        # Don't pull, just trigger early requote on next cycle
        # (The 30s cycle will pick it up; this could be optimized to immediate)
        pass

    def check_price_spike(self, city: str, bucket: str, mid: float) -> bool:
        """Detect >5c move in 5 min. Called from BBO callback.

        Returns True if spike detected (triggers spread widening).
        """
        key = (city, bucket)
        now = time.time()

        # Maintain 5-min history
        history = self._mid_history.setdefault(key, [])
        history.append((now, mid))

        # Trim to 5-min window
        cutoff = now - 300
        self._mid_history[key] = [(t, m) for t, m in history if t > cutoff]

        if len(self._mid_history[key]) < 2:
            return False

        oldest_mid = self._mid_history[key][0][1]
        if abs(mid - oldest_mid) > mmcfg.PRICE_SPIKE_THRESHOLD:
            self._spike_cooldowns[city] = now + mmcfg.PRICE_SPIKE_COOLDOWN_S
            log.warning(
                "MM price spike: %s/%s mid=%.3f→%.3f (Δ=%.3f) — widening %ds",
                city,
                bucket,
                oldest_mid,
                mid,
                abs(mid - oldest_mid),
                mmcfg.PRICE_SPIKE_COOLDOWN_S,
            )
            return True
        return False

    def _widen_for_spike(self, quote: dict) -> float:
        """During spike cooldown, widen spread by 2x (move price further from mid)."""
        fv = quote.get("fair_value", quote["price"])
        spread = quote.get("spread_posted", 0.06)
        if quote["quote_side"] == "bid":
            return round(max(fv - spread, 0.01), 2)  # push bid lower
        else:
            return round(min(fv + spread, 0.99), 2)  # push ask higher

    def _check_daily_loss(self) -> bool:
        """Returns True if MM can continue. False if loss cap breached."""
        try:
            conn = get_conn("trading")
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            row = conn.execute(
                """SELECT COALESCE(SUM(pnl), 0) FROM mm_positions
                   WHERE mode = ? AND status = 'closed' AND DATE(exit_ts) = ?""",
                [mmcfg.MM_TRADE_MODE, today],
            ).fetchone()
            conn.close()
            realized = row[0] if row else 0.0

            bankroll = effective_mm_bankroll()
            cap = -bankroll * mmcfg.DAILY_LOSS_CAP_PCT
            if realized < cap:
                log.error(
                    "MM daily loss: $%.0f < cap $%.0f (%.0f%% of $%.0f)",
                    realized,
                    cap,
                    mmcfg.DAILY_LOSS_CAP_PCT * 100,
                    bankroll,
                )
                return False
            return True
        except Exception:
            log.error("_check_daily_loss failed — BLOCKING (fail-closed for safety)")
            return False

    def _check_circuit_resume(self) -> bool:
        """Check if circuit breaker can be cleared (new day or loss recovered)."""
        return self._check_daily_loss()

    async def _pull_city_quotes(self, city: str, reason: str):
        """Cancel all active MM quotes for a specific city."""
        count = 0
        for key in list(self.oms._active.keys()):
            if key[0] == city:
                await self.oms.cancel_quote(key[0], key[1], key[2], reason=reason)
                count += 1
        if count:
            log.info("Pulled %d quotes for %s (%s)", count, city, reason)

    async def _get_city_bbo(self, city: str) -> dict:
        """Get BBO data for all buckets in a city.

        Priority: pm:prices (WS) → pm:market (REST mid) with synthetic spread.
        One-sided books (bid=0 or ask=0) are included so MM can provide the
        missing side.
        """
        if not self.redis:
            return {}
        try:
            market_date = self._get_market_date(city)
            market_key = v2cfg.KEY_MARKET.format(city=city, date=market_date)
            market_data = await self.redis.hgetall(market_key)
            if not market_data:
                return {}

            bbo = {}
            for label_bytes, price_bytes in market_data.items():
                label = label_bytes.decode() if isinstance(label_bytes, bytes) else label_bytes
                rest_mid = float(
                    price_bytes.decode() if isinstance(price_bytes, bytes) else price_bytes
                )

                # Get token mapping
                token_key = v2cfg.KEY_TOKENS.format(city=city, date=market_date)
                token_data = await self.redis.hget(token_key, label)
                if not token_data:
                    continue
                token_str = token_data.decode() if isinstance(token_data, bytes) else token_data
                parts = token_str.split("|")
                if len(parts) < 2:
                    continue
                token_yes = parts[1]

                # Try WS BBO first
                price_key = v2cfg.KEY_PRICES.format(token_id=token_yes)
                prices = await self.redis.hgetall(price_key)
                if prices:
                    bb = float(prices.get(b"best_bid", prices.get("best_bid", 0)) or 0)
                    ba = float(prices.get(b"best_ask", prices.get("best_ask", 0)) or 0)
                    if bb > 0 or ba > 0:
                        # Accept one-sided books — MM provides the missing side
                        if ba <= bb and ba > 0:
                            ba = bb + 0.01  # Crossed book — use 1-tick spread
                        bbo[label] = {
                            "best_bid": bb,
                            "best_ask": ba if ba > 0 else min(bb + 0.05, 0.99),
                            "mid": (bb + ba) / 2 if bb > 0 and ba > 0 else rest_mid,
                            "spread": (ba - bb) if bb > 0 and ba > 0 else 0.05,
                            "source": "ws",
                        }
                        continue

                # Fallback: use REST mid price with synthetic spread
                if 0.01 < rest_mid < 0.99:
                    synthetic_spread = max(0.03, rest_mid * 0.10)  # 10% of mid, floor 3c
                    bbo[label] = {
                        "best_bid": round(max(rest_mid - synthetic_spread / 2, 0.01), 2),
                        "best_ask": round(min(rest_mid + synthetic_spread / 2, 0.99), 2),
                        "mid": rest_mid,
                        "spread": round(synthetic_spread, 2),
                        "source": "rest_mid",
                    }

            return bbo
        except Exception:
            log.debug("_get_city_bbo failed for %s", city)
            return {}

    async def _get_city_buckets(self, city: str) -> list[dict]:
        """Get active buckets for a city from Redis tokens."""
        if not self.redis:
            return []
        try:
            market_date = self._get_market_date(city)
            token_key = v2cfg.KEY_TOKENS.format(city=city, date=market_date)
            tokens = await self.redis.hgetall(token_key)
            if not tokens:
                return []

            buckets = []
            for label_bytes, val_bytes in tokens.items():
                label = label_bytes.decode() if isinstance(label_bytes, bytes) else label_bytes
                val = val_bytes.decode() if isinstance(val_bytes, bytes) else val_bytes
                parts = val.split("|")
                if len(parts) >= 3:
                    buckets.append(
                        {
                            "label": label,
                            "condition_id": parts[0],
                            "token_yes": parts[1],
                            "token_no": parts[2],
                        }
                    )
            return buckets
        except Exception:
            log.debug("_get_city_buckets failed for %s", city)
            return []

    async def _get_forecasts(self, city: str) -> dict | None:
        """Get latest forecasts from Redis for model prediction."""
        if not self.redis:
            return None
        try:
            market_date = self._get_market_date(city)
            fc_key = v2cfg.KEY_FORECASTS.format(city=city, date=market_date)
            data = await self.redis.hgetall(fc_key)
            if not data:
                return None
            return {
                (k.decode() if isinstance(k, bytes) else k): float(v)
                for k, v in data.items()
                if k not in (b"ts", "ts")
            }
        except Exception:
            return None

    def _get_market_date(self, city: str) -> str:
        """Get the target market date for MM quotes (tomorrow = D-1)."""
        from zoneinfo import ZoneInfo

        cfg = config.CITIES.get(city, {})
        tz_name = cfg.get("tz", "America/New_York")
        try:
            from datetime import timedelta

            city_now = datetime.now(ZoneInfo(tz_name))
            # Quote D-1 (tomorrow's market)
            tomorrow = (city_now + timedelta(days=1)).strftime("%Y-%m-%d")
            return tomorrow
        except Exception:
            from datetime import timedelta

            return (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")

    async def _eod_loop(self):
        """End-of-day jobs: resolve positions + compute daily rollup.

        Runs at 00:15 UTC daily (after WU publishes, after markets resolve).
        """
        from v2.mm_dry_sim import MMDrySimulator

        sim = MMDrySimulator(self.oms)

        while self._running:
            try:
                now_utc = datetime.now(timezone.utc)
                # Calculate seconds until next 00:15 UTC
                target_hour, target_min = 0, 15
                next_run = now_utc.replace(
                    hour=target_hour, minute=target_min, second=0, microsecond=0
                )
                if now_utc >= next_run:
                    from datetime import timedelta

                    next_run += timedelta(days=1)
                wait_s = (next_run - now_utc).total_seconds()
                log.info(
                    "MM EOD: next run in %.0f min at %s", wait_s / 60, next_run.isoformat()[:16]
                )
                await asyncio.sleep(wait_s)

                if not self._running:
                    break

                # 1. Resolve yesterday's MM positions
                yesterday = (
                    datetime.now(timezone.utc) - __import__("datetime").timedelta(days=1)
                ).strftime("%Y-%m-%d")
                log.info("MM EOD: resolving positions for %s", yesterday)
                resolve_stats = sim.resolve_positions(target_date=yesterday)
                log.info(
                    "MM EOD resolve: %d resolved (%d polymarket, %d wu), %d skipped",
                    resolve_stats["resolved"],
                    resolve_stats["polymarket"],
                    resolve_stats["wu"],
                    resolve_stats["skipped"],
                )

                # 2. Compute daily rollup for yesterday
                rollup = sim.daily_rollup(date=yesterday)
                if rollup:
                    log.info(
                        "MM EOD rollup: date=%s net_pnl=$%.2f fills=%d RT=%d",
                        yesterday,
                        rollup["net_pnl"],
                        rollup["total_fills"],
                        rollup["rt_matched"],
                    )
                else:
                    log.warning("MM EOD rollup: no data for %s", yesterday)

            except Exception:
                log.exception("MM EOD job failed")
                await asyncio.sleep(300)  # retry in 5 min

    def stop(self):
        """Graceful shutdown."""
        self._running = False
        # Note: stop() is sync — schedule pull_all in the event loop if available
        try:
            import asyncio

            loop = asyncio.get_running_loop()
            loop.create_task(self.oms.pull_all(reason="shutdown"))
        except RuntimeError:
            log.warning("MMLoop.stop: no event loop — quotes may remain active")
        log.info("MMLoop stopped")
