# Phase: Wave 6 — V2 Async Collectors & Smart Polling
Mode: batch
Started: 2026-03-20
Last updated: 2026-03-20 (Batch 1 done, starting Batch 2)

Decisions:
- Same SQLite tables as V1 (no separate tables) + parsed-field fingerprint dedup
- Same process (v2/main.py), modular package (v2/collectors/)
- NWS alerts deferred to Wave 7
- Parsed field hash for forecasts/station/ensemble, full response hash for market
- Soft cutover: V1+V2 parallel (48h) → V2 primary + V1 backup (48h) → V1 off
- New branch per batch, merge to main via PR

---

## Story 1: Async Collector Base Class
Status: done

As the V2 collector framework, I want a shared async base class so that all
collectors follow the same dual-write (SQLite → Redis → event publish) pattern
with parsed-field fingerprint dedup and structured error handling.

Acceptance criteria:
- [x] Abstract base with: fetch(), parse(), store_sqlite(), store_redis(), fingerprint()
- [x] Concrete: async httpx client with retry, dual-write orchestration, event publish
- [x] Parsed-field fingerprint (SHA256 of data fields, not metadata)
- [x] Structured error collection logged to collector_log
- [x] Unit tests: mock API, verify dual-write, verify fingerprint dedup, verify error handling

### Chunks:
- [x] Chunk 1: Base class skeleton + async httpx client with retry + fingerprint logic — unit tests passing
- [x] Chunk 2: Dual-write orchestration (SQLite → Redis → event publish) + error handling — merged into Chunk 1 (natural fit)
- [x] Chunk 3: Unit tests for base class (20 tests passing)

Note: Chunks 1+2 merged — dual-write orchestration was integral to base class design, not separable.

E2e tests: deferred to Story 7 (integration)
Docs updated: yes (STORIES.md)
PR: #2 (merged)

---

## Story 2: Async Forecast Collector
Status: pending

As the V2 signal engine, I want NWP forecasts collected asynchronously and
dual-written so that I can react to new forecast data via Redis Streams events.

Acceptance criteria:
- [ ] httpx async client fetches all 25 cities x 11-16 models in parallel
- [ ] Write path: SQLite (durable) → Redis (pm:forecasts:{city}:{date}) → event publish
- [ ] Parsed-field fingerprint (city+model+valid_date+lead_hours+high_f+high_c)
- [ ] Produces identical rows to V1 forecast_collector.py for same API responses
- [ ] Unit tests: mock API responses, verify dual-write, verify fingerprint dedup

### Chunks:
- [ ] Chunk 4: Forecast collector extending base class + API integration
- [ ] Chunk 5: Unit tests for forecast collector

E2e tests: not yet written
Docs updated: no

---

## Story 3: Async Station Collector
Status: pending

As the V2 signal engine, I want station observations collected asynchronously
with dual-write so that intraday narrowing triggers from Redis events.

Acceptance criteria:
- [ ] Async fetch from IEM, NWS, Open-Meteo, METAR sources
- [ ] Dual-write: SQLite + Redis (pm:obs:{city}) + event publish
- [ ] obs_rollup logic preserved (max_temp_c for INTL cities)
- [ ] Produces identical rows to V1 station_collector.py
- [ ] Unit tests: cover F/C dual-write, obs_rollup, dedup

### Chunks:
- [ ] Chunk 6: Station collector extending base class + multi-source API integration
- [ ] Chunk 7: obs_rollup + daily synthesis logic
- [ ] Chunk 8: Unit tests for station collector

E2e tests: not yet written
Docs updated: no

---

## Story 4: Async Ensemble Collector
Status: pending

As the V2 risk gate, I want ensemble spread data collected asynchronously so
that regime-aware sizing has fresh spread data in Redis.

Acceptance criteria:
- [ ] Async fetch from Open-Meteo ensemble API (GFS, ECMWF, ICON)
- [ ] Dual-write: SQLite + Redis (pm:ensemble:{city}:{date}) + event publish
- [ ] Spread/std computed from ensemble members, stored in native units
- [ ] Produces identical rows to V1 ensemble_collector.py
- [ ] Unit tests: spread calculation, dual-write, dedup

### Chunks:
- [ ] Chunk 9: Ensemble collector extending base class + member stats computation
- [ ] Chunk 10: Unit tests for ensemble collector

E2e tests: not yet written
Docs updated: no

---

## Story 5: Async Market Collector
Status: pending

As the V2 signal engine, I want market snapshots collected asynchronously so
that edge computation uses fresh prices from Redis.

Acceptance criteria:
- [ ] Async fetch from Gamma REST API for all active markets
- [ ] Dual-write: SQLite + Redis (pm:market:{city}:{date}) + event publish
- [ ] Full-response fingerprint (all fields matter for market data)
- [ ] Token discovery: detect new markets/tokens automatically
- [ ] Produces identical rows to V1 market_collector.py
- [ ] Unit tests: token parsing, dual-write, new market detection

### Chunks:
- [ ] Chunk 11: Market collector extending base class + Gamma API + token discovery
- [ ] Chunk 12: Unit tests for market collector

E2e tests: not yet written
Docs updated: no

---

## Story 6: Smart Polling Scheduler
Status: pending

As the V2 system, I want NWP model polling rates tied to each model's update
schedule so that we reduce API calls from ~280/hr to ~80/hr without missing data.

Acceptance criteria:
- [ ] Tiered polling: RAPID 5min (HRRR, NBM), STANDARD 15min (GFS, ECMWF, ICON, UKMO), SLOW 30min (GEM), BACKGROUND 60min (GraphCast)
- [ ] Availability windows per model (e.g., GFS at 00/06/12/18Z + ~4h processing)
- [ ] Backoff when model hasn't updated (don't hammer during stale windows)
- [ ] Configurable tiers in v2/config.py
- [ ] Unit tests: tier assignment, schedule logic, backoff

### Chunks:
- [ ] Chunk 13: Smart polling scheduler with tier config + availability windows
- [ ] Chunk 14: Backoff logic + integration with forecast collector
- [ ] Chunk 15: Unit tests for smart polling

E2e tests: not yet written
Docs updated: no

---

## Story 7: V2 Collector Integration & Wiring
Status: pending

As the V2 system, I want all async collectors wired into v2/main.py as managed
async tasks so that they run alongside the existing signal engine and model server.

Acceptance criteria:
- [ ] All collectors registered as async tasks in v2/main.py
- [ ] Task supervisor auto-restarts crashed collectors with backoff
- [ ] Sync bridge can be disabled when V2 collectors are active (they replace it)
- [ ] CLI flags: --no-collectors (disable V2 collectors, keep sync bridge)
- [ ] E2e test: start V2, verify all collectors run and produce data

### Chunks:
- [ ] Chunk 16: Wire collectors into v2/main.py + task registration
- [ ] Chunk 17: E2e test: full V2 startup with collectors

E2e tests: not yet written
Docs updated: no

---

## Story 8: Phase 2 Validation
Status: pending

As the system operator, I want a comparison script and 48h parallel run so that
I can confirm V2 collectors produce identical data before soft cutover.

Acceptance criteria:
- [ ] Comparison script: per-collector row counts V1 vs V2 per hour
- [ ] Redis state matches SQLite latest values for all key types
- [ ] Fingerprint skip rate logged (should be >0, proving dedup works)
- [ ] Zero discrepancies over 48h → Phase 2 signed off
- [ ] Soft cutover: V2 primary + V1 backup for 48h, then V1 off

### Chunks:
- [ ] Chunk 18: Comparison script + validation harness
- [ ] Chunk 19: Run 48h parallel, analyze results, sign off

E2e tests: per-story validation
Docs updated: no

---

## Batch Plan

| Batch | Stories | Branch | Chunks |
|-------|---------|--------|--------|
| 1 | Story 1 (base class) | `feat/async-collector-base` | 1-3 |
| 2 | Story 2 + 3 (forecast + station) | `feat/async-forecast-station` | 4-8 |
| 3 | Story 4 + 5 (ensemble + market) | `feat/async-ensemble-market` | 9-12 |
| 4 | Story 6 (smart polling) | `feat/smart-polling` | 13-15 |
| 5 | Story 7 (integration) | `feat/v2-collector-wiring` | 16-17 |
| 6 | Story 8 (validation) | `chore/v2-collector-validation` | 18-19 |
