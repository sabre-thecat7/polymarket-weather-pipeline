# Redis Infrastructure Issues — 2026-03-21

> Status: FIXED — all three issues resolved 2026-03-21 21:14 UTC
> Discovered: 2026-03-21 during health check + V2 validation audit

---

## Issue 1: Forecast/Ensemble TTL Expiry (Data Blackout)

### What is TTL?

**TTL = Time To Live.** When you store a key in Redis, you can set an expiration timer.
After that many seconds, Redis automatically deletes the key. It's a self-destruct timer.

```
SET pm:forecasts:NYC:2026-03-21 {data}    ← key created
EXPIRE pm:forecasts:NYC:2026-03-21 7200   ← auto-deletes in 7200s (2 hours)
```

TTLs are a standard Redis pattern to prevent stale data from living forever. The problem
here is that our TTL (2 hours) is shorter than the gap between forecast fetches (can be
6+ hours when smart poller has nothing to poll). So keys expire and nobody refreshes them.

### What

Redis hash keys for NWP forecasts (`pm:forecasts:{city}:{date}`) and ensemble data
(`pm:ensemble:{city}:{date}`) have a **2-hour TTL** (`v2/config.py:TTL_FORECASTS = 7200`).
When the smart poller determines no NWP models need refreshing (outside availability windows),
no new keys get written. Existing keys expire. Result: **0 forecast keys in Redis** despite
70,000+ rows in SQLite.

### Why It Matters

The V2 signal engine (`v2/signal_engine.py`) is **fully Redis-dependent** for predictions.
When forecast keys expire, the signal engine hits `if not forecasts: return` at line 222
and **silently produces zero signals**. On 2026-03-21, forecasts disappeared at ~14:09 UTC.
Signal volume dropped from 1,000+/day normal to 263 — a 75% drop with zero alerts.

This is a **data availability failure** in the prediction pipeline. The data exists in SQLite
(the collectors work correctly), but the in-memory layer that the signal engine reads from
goes empty for hours at a time.

### Timeline of the Incident

```
12:09 UTC — Last forecast collector API fetch (smart poller stops: no models in window)
12:09 UTC — Last forecast hash keys written with 2h TTL
14:09 UTC — All forecast hash keys expire (TTL_FORECASTS = 7200s)
14:09-20:30 UTC — Signal engine silently produces nothing for 6+ hours
20:30 UTC — Discovered during health check: "Forecasts: 0 keys"
```

### Root Cause Chain

```
Smart Poller → "no models need fetching" → Forecast Collector skips API call
                                          → No Redis hash keys written
                                          → Existing keys expire (2h TTL)
                                          → Signal engine: `if not forecasts: return` (silent)
                                          → Zero signals generated
                                          → No alert, no log, no metric
```

The **sync bridge** (`v2/sync_bridge.py`) was designed as a safety net — it re-hydrates
Redis from SQLite every 60 seconds. But it is **intentionally disabled** when async collectors
are active (`v2/main.py:132: "sync bridge disabled"`). The rationale was that collectors
would keep Redis fresh. That assumption breaks when the smart poller legitimately has nothing
to fetch.

### Fix

**Run the sync bridge alongside collectors as a fallback.** Change `v2/main.py:132` to
always start the sync bridge. It re-hydrates forecast/ensemble hash keys from SQLite with
no TTL, ensuring keys never go empty regardless of smart poller state.

Alternative: remove TTLs from forecast/ensemble hash keys entirely. They're always
overwritten with fresh data when available — TTLs are defensive but cause this gap.

### Which fix is better?

**Sync bridge (recommended)** is better than removing TTLs. Here's why:

| | Sync Bridge | Remove TTLs |
|---|---|---|
| **Prevents blackout?** | Yes — re-hydrates every 60s from SQLite | Yes — keys never expire |
| **Stale data risk?** | Low — SQLite always has latest collector data | Medium — if a city is removed or a date passes, the key stays forever |
| **Cleanup?** | Automatic — sync bridge only writes current data | Manual — need separate cleanup for old keys |
| **Defense in depth?** | Yes — two systems keep Redis fresh (collectors + bridge) | No — single path, if collector writes break, keys go stale silently |
| **Complexity?** | One line change (`v2/main.py:132`) | Config change + need to add cleanup logic |

The sync bridge already exists and works. It was disabled because we thought collectors
alone were sufficient. They're not (smart poller gaps). Re-enabling it is the lowest-risk fix.

Removing TTLs is simpler conceptually but creates a new problem: keys for yesterday's
dates, removed cities, or stale forecasts linger forever. You'd need to build cleanup
logic that the sync bridge already handles naturally (it only writes current data).

### Impact If Not Fixed

- **#29 validation**: Moderate risk. Collectors write to SQLite correctly (the #29 scope),
  but signal volume is unreliable during forecast blackouts.
- **Wave 7 OMS**: Critical. The OMS will consume signals from the signal engine. If the
  signal engine silently produces nothing for 6+ hours/day, the trading system is offline
  without anyone knowing.
- **Current dry-run**: V1 autoexec still runs independently (reads SQLite directly), so
  dry-run trading continues. V2 signals are the only casualty.

---

## Issue 2: Book Stream Memory Bloat (120MB Dead Weight)

### What

94 book streams (`pm:stream:book:{token_id}`) accumulate ~10,000 entries each, consuming
**~120MB** of Redis memory. These streams have `MAXLEN=10,000` (set in `v2/config.py:
STREAM_MAXLEN = 10000`) but **zero consumer groups** — nobody reads them.

Redis memory grew from 3.5MB to 125MB in a single day because of these streams.

### Why It Matters

1. **Wasted memory**: 120MB of the 125MB total is dead weight. Redis runs on the same
   machine as everything else. While 125MB isn't catastrophic, unbounded growth is.

2. **Write amplification**: Every CLOB websocket price tick writes to both a hash key
   (`pm:prices:{token_id}`, the actual data path used by V2) AND a stream entry. The stream
   write is pure overhead — ~10,000 writes per token per day with zero readers.

3. **Scaling risk**: As Polymarket adds cities (10 new ones detected), more tokens = more
   streams. At 200 tokens × 10K entries × 160 bytes = 320MB. At 500 tokens = 800MB.

### Why The Streams Exist

The CLOB websocket handler (`v2/clob_ws.py:224-235`) publishes every price tick to an
event bus stream for potential downstream consumers. This was built speculatively for the
execution layer (Wave 7) to have a real-time price feed for order book analysis.

However, the execution layer doesn't exist yet, and when it does, it will read prices from
the `pm:prices:{token_id}` hash keys (which have the latest price with 2-min TTL) or
directly from the websocket. Historical tick data in streams is not needed for order placement.

### Fix

**Stop writing book streams** in `v2/clob_ws.py:224-235`. The `KEY_PRICES` hash (line 217)
is the actual data path. This:
- Eliminates ~120MB immediately
- Stops ~50,000 stream writes/hour of dead weight
- Has zero impact on any consumer (none exist)

If the Wave 7 execution layer later needs order book history for iceberg pacing or market
impact analysis, add it back with `MAXLEN 100` and a dedicated `STREAM_MAXLEN_BOOK` config.

### Will this cause any issues with current or future data?

**Current data: No.** The book streams are write-only — zero consumer groups, zero readers.
No part of V2 (signal engine, model server, collectors) reads from them. The actual price
data path is `pm:prices:{token_id}` hash keys, which are written separately at `clob_ws.py:217`
and are unaffected. Removing the stream write does not touch the hash write.

**Historical data: No.** Book stream entries are ephemeral — they're not persisted to SQLite
or used in backtests. Market snapshot prices (which ARE persisted) come from the market
collector writing to SQLite, not from these Redis streams. All our simulation and analysis
reads from `market_snapshots` in SQLite, not Redis streams.

**Future data / Wave 7 execution layer:** When we build iceberg order pacing (#31), we may
want short-term order book depth history (last 30-60 seconds) to size chunks. At that point,
re-add book streams with `MAXLEN 100` (not 10,000). 100 entries at 10-second intervals =
~16 minutes of history, which is more than enough for pacing decisions. This would use
~1.3MB total instead of 120MB. The execution layer can also read depth directly from the
websocket in real-time without needing a stream buffer at all.

### Why Not Alternative Approaches?

| Alternative              | Why Not                                            |
| ------------------------ | -------------------------------------------------- |
| Increase MAXLEN          | Treats symptom, still no readers                   |
| Periodic XTRIM           | Extra complexity for dead data                     |
| Increase Redis maxmemory | Pays memory tax for zero value                     |
| Flush all streams        | Breaks consumer groups on forecast/station streams |

Removing the write is the cleanest fix because the data has zero consumers.

---

## Issue 3: Signal Engine Silent Failures (Observability Gap)

### What

The V2 signal engine (`v2/signal_engine.py`) has **18 silent `return` statements** that
exit without logging, vs only **2 logged exits** (exceptions). When Redis keys expire,
data is missing, or budget caps are hit, the engine simply returns nothing — no warning,
no metric, no alert.

### Why It Matters

This is the difference between "the system decided not to trade" and "the system is broken."
Both look identical from the outside: zero signals. Without observability, we can't distinguish:

- Redis forecast keys expired (bug) → zero signals
- No edge today (correct) → zero signals
- Model failed to load (bug) → zero signals
- Budget fully deployed (correct) → zero signals
- Market prices unavailable (bug) → zero signals

The 2026-03-21 forecast blackout produced zero signals for 6+ hours. No alert fired.
Nobody would have noticed until the next manual health check.

### The 18 Silent Exit Points

```
Line 147: City not in config → return (acceptable: startup edge case)
Line 201: Model not loaded → return *** SHOULD WARN
Line 209: Invalid target date → return (acceptable)
Line 213: Lead > 24h (D-2+ killed) → return (acceptable: by design)
Line 222: No forecasts in Redis → return *** CRITICAL: the TTL bug hits here
Line 233: No valid forecast values → return *** SHOULD WARN
Line 249: No market prices → return *** SHOULD WARN (market may be dead)
Line 276: No valid buckets → return *** SHOULD WARN
Line 291: Prediction exception → return (logged via log.exception ✓)
Line 311: Portfolio cap reached → return *** SHOULD LOG (useful metric)
Line 319: City budget exhausted → return *** SHOULD LOG (useful metric)
Line 456: Model not loaded (intraday) → return *** SHOULD WARN
Line 462: No obs data → return (acceptable: obs not yet available)
Line 467: Bad obs value → return *** SHOULD WARN
Line 474: Debounce → return (acceptable: by design)
Line 487: No market prices (intraday) → return *** SHOULD WARN
Line 505: No buckets (intraday) → return *** SHOULD WARN
Line 514: No forecasts (intraday) → return *** SHOULD WARN
Line 522: No valid forecasts (intraday) → return *** SHOULD WARN
Line 544: Prediction exception → return (logged via log.exception ✓)
```

### Recommended Fix: Add Structured Logging

Three categories of silent exits that need instrumentation:

**1. Critical (data pipeline broken):**
```python
# Line 222: No forecasts in Redis
if not forecasts:
    log.warning("No forecast data in Redis for %s %s — signal generation skipped", city, target_date)
    self._metrics['forecast_miss'] += 1
    return
```

**2. Warning (unexpected state):**
```python
# Line 249: No market prices
if not market_prices:
    log.warning("No market prices for %s %s — market may be inactive", city, target_date)
    return
```

**3. Metric (normal but trackable):**
```python
# Line 311: Portfolio cap
if self._budget_deployed >= max_portfolio:
    log.debug("Portfolio cap reached ($%.0f >= $%.0f)", self._budget_deployed, max_portfolio)
    return
```

### Signal Engine Health Metric

Add a per-cycle summary log after processing all cities:

```python
# At end of each event processing cycle
log.info(
    "Signal cycle: %d cities processed, %d signals generated, "
    "%d forecast_misses, %d market_misses, %d budget_caps",
    cities_processed, signals_generated,
    self._metrics['forecast_miss'],
    self._metrics['market_miss'],
    self._metrics['budget_cap'],
)
```

This single log line immediately reveals whether a quiet cycle is "nothing to trade"
(high cities_processed, low signals) vs "system broken" (low cities_processed, high misses).

### V2 Heartbeat Enhancement

The V2 heartbeat (`pm:v2:heartbeat`) currently stores only a timestamp. Extend it with
signal engine health:

```python
heartbeat = {
    "ts": now_iso,
    "signals_last_hour": signal_count,
    "forecast_keys": len(forecast_keys),
    "cities_with_data": cities_active,
}
```

The health check can then alert when `signals_last_hour == 0` and `forecast_keys == 0`
(pipeline broken) vs `signals_last_hour == 0` and `forecast_keys == 25` (no edge today).

### Implementation: Per-Cycle Summary Log

The core idea: after every signal generation cycle (triggered by a forecast or station
event), emit ONE log line that tells you the health of the entire pipeline. This replaces
guessing from silence.

**What a healthy cycle looks like:**
```
2026-03-21T14:30:00Z [signal_engine] INFO: Signal cycle complete:
  trigger=forecast_sync | cities=25/25 | signals=12 | skipped=13
  forecast_miss=0 | market_miss=0 | model_miss=0 | budget_cap=3
```

**What a broken cycle looks like (TTL expiry):**
```
2026-03-21T14:30:00Z [signal_engine] WARNING: Signal cycle degraded:
  trigger=forecast_sync | cities=0/25 | signals=0 | skipped=25
  forecast_miss=25 | market_miss=0 | model_miss=0 | budget_cap=0
  ^^^ ALERT: 25 cities had no forecast data in Redis
```

**What a partial failure looks like:**
```
2026-03-21T14:30:00Z [signal_engine] WARNING: Signal cycle degraded:
  trigger=station_sync | cities=18/25 | signals=4 | skipped=21
  forecast_miss=7 | market_miss=0 | model_miss=0 | budget_cap=2
```

**Implementation sketch:**

```python
class SignalEngine:
    def __init__(self):
        self._cycle_metrics = {
            'cities_attempted': 0,
            'cities_processed': 0,   # got past all checks, ran prediction
            'signals_generated': 0,
            'forecast_miss': 0,      # Redis had no forecast data
            'market_miss': 0,        # Redis had no market prices
            'model_miss': 0,         # model not loaded for city
            'budget_cap': 0,         # portfolio or city cap reached
            'no_edge': 0,            # prediction ran but no tradeable edge
        }

    def _reset_cycle_metrics(self):
        for k in self._cycle_metrics:
            self._cycle_metrics[k] = 0

    async def _on_event(self, event):
        """Called for each forecast/station Redis stream event."""
        self._reset_cycle_metrics()

        # ... process cities ...

        # Emit summary
        m = self._cycle_metrics
        total = m['cities_attempted']
        level = logging.WARNING if m['forecast_miss'] > total * 0.5 else logging.INFO

        log.log(level,
            "Signal cycle: trigger=%s cities=%d/%d signals=%d "
            "forecast_miss=%d market_miss=%d model_miss=%d budget_cap=%d no_edge=%d",
            event.trigger, m['cities_processed'], total, m['signals_generated'],
            m['forecast_miss'], m['market_miss'], m['model_miss'],
            m['budget_cap'], m['no_edge'],
        )

        # Write to heartbeat for health check consumption
        await self._update_heartbeat(m)
```

**The rule:** WARNING if >50% of cities have forecast_miss (pipeline broken).
INFO otherwise (normal operation, even if zero signals — that just means no edge).

### Health Check Integration

The health check (`scripts/health_check.py`) already reads the V2 heartbeat. Once the
heartbeat carries signal metrics, the health check can distinguish:

```
✓ V2 heartbeat: 29s ago, 25/25 cities, 12 signals  → healthy
⚠ V2 heartbeat: 29s ago, 0/25 cities, 0 signals, 25 forecast_miss  → BROKEN
✓ V2 heartbeat: 29s ago, 25/25 cities, 0 signals, 0 misses  → no edge today
```

This closes the observability gap: we go from "V2 is alive" (useless) to "V2 is alive
AND productive" (actionable).

---

## Changes Applied (2026-03-21)

All three fixes implemented and verified:

| Fix | File | Change |
|-----|------|--------|
| Sync bridge safety net | `v2/main.py:120-138` | Sync bridge always runs alongside collectors |
| Book stream removal | `v2/clob_ws.py:224-226` | Removed stream publish, kept hash write |
| Signal observability | `v2/signal_engine.py:113-228` | Per-cycle metrics + summary log (WARNING on misses) |

**Results after V2 restart:**
- Forecast keys: 0 → 75 (all cities × 3 dates)
- Ensemble keys: 0 → 84
- Obs keys: 6 → 25 (all cities)
- Book streams: 94 → 0
- Memory: 125MB → 3.18MB
- Signal engine now logs per-cycle: cities_processed, signals_generated, forecast_miss, etc.

## Priority Order

1. ~~**Forecast TTL fix**~~ DONE — sync bridge re-hydrates from SQLite every 60s
2. ~~**Signal engine observability**~~ DONE — per-cycle WARNING on any data miss
3. ~~**Book stream removal**~~ DONE — 120MB freed, zero impact

---

## Relationship to Wave 7

These fixes are **pre-Wave 7 infrastructure**. The Wave 7 execution layer (#30-34) assumes
a reliable signal pipeline. Without these fixes:

- The OMS would receive zero signals for 6+ hours/day (TTL expiry)
- Nobody would know (silent failures)
- Redis would grow 120MB/day (book streams)

The observability work (Issue 3) feeds directly into Wave 7 #35 (Observability), but the
minimum viable version (per-cycle log + heartbeat metrics) should ship before #30 OMS
starts consuming signals. The full observability suite (Prometheus metrics, Grafana
dashboards, PagerDuty alerts) can come later in #35.
