# Phase: Wave 6 — V2 Async Collectors & Smart Polling
Mode: batch
Started: 2026-03-20
Last updated: 2026-03-20 (All code complete. 48h validation running, target Mar 22 15:00 UTC)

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
Status: done

As the V2 signal engine, I want NWP forecasts collected asynchronously and
dual-written so that I can react to new forecast data via Redis Streams events.

Acceptance criteria:
- [x] httpx async client fetches all 25 cities x 11-16 models in parallel - extensible via config.CITIES
- [x] Write path: SQLite (durable) → Redis (pm:forecasts:{city}:{date}) → event publish
- [x] Parsed-field fingerprint (city+model+valid_date+lead_hours+high_f+high_c)
- [x] Produces identical rows to V1 forecast_collector.py for same API responses
- [x] Unit tests: mock API responses, verify dual-write, verify fingerprint dedup

### Chunks:
- [x] Chunk 4: Forecast collector extending base class + API integration — 13 tests passing
- [x] Chunk 5: Unit tests for forecast collector — merged into Chunk 4

E2e tests: deferred to Story 7 (integration)
Docs updated: yes (STORIES.md)

---

## Story 3: Async Station Collector
Status: done

As the V2 signal engine, I want station observations collected asynchronously
with dual-write so that intraday narrowing triggers from Redis events.

Acceptance criteria:
- [x] Async fetch from IEM, NWS, Open-Meteo sources (METAR deferred to integration)
- [x] Dual-write: SQLite + Redis (pm:obs:{city}) + event publish
- [x] obs_rollup delegated to V1 (DB-only, called post-collection)
- [x] Produces identical rows to V1 station_collector.py
- [x] Unit tests: cover F/C dual-write, Redis max tracking, dedup

### Chunks:
- [x] Chunk 6: Station collector with IEM/NWS/Open-Meteo sources — 9 tests passing
- [x] Chunk 7: obs_rollup delegated to V1 rollup_daily() (DB-only, no async needed)
- [x] Chunk 8: Unit tests — merged into Chunk 6

Note: METAR batch call (all cities in one request) will be wired in Story 7 integration.
Rollup is a DB-only operation — delegates to existing V1 logic, no async port needed.

E2e tests: deferred to Story 7 (integration)
Docs updated: yes (STORIES.md)

---

## Story 4: Async Ensemble Collector
Status: done

As the V2 risk gate, I want ensemble spread data collected asynchronously so
that regime-aware sizing has fresh spread data in Redis.

Acceptance criteria:
- [x] Async fetch from Open-Meteo ensemble API (GFS, ECMWF, ICON)
- [x] Dual-write: SQLite + Redis (pm:ensemble:{city}:{date}) + event publish
- [x] Spread/std computed from ensemble members, stored in native units
- [x] Produces identical rows to V1 ensemble_collector.py
- [x] Unit tests: spread calculation, dual-write, dedup

### Chunks:
- [x] Chunk 9: Ensemble collector extending base class + member stats computation — tests passing
- [x] Chunk 10: Unit tests — merged into Chunk 9

E2e tests: covered by Story 7
Docs updated: yes (ARCHITECTURE_V2.md Layer 1 + ensemble spread pipeline)
PR: #4 (merged)

---

## Story 5: Async Market Collector
Status: done

As the V2 signal engine, I want market snapshots collected asynchronously so
that edge computation uses fresh prices from Redis.

Acceptance criteria:
- [x] Async fetch from Gamma REST API for all active markets
- [x] Dual-write: SQLite + Redis (pm:market:{city}:{date}) + event publish
- [x] Full-response fingerprint (all fields matter for market data)
- [x] Token discovery via Weather tag pagination
- [x] Produces identical rows to V1 market_collector.py
- [x] Unit tests: token parsing, dual-write, event meta parsing

### Chunks:
- [x] Chunk 11: Market collector with Gamma API + bulk event fetch — tests passing
- [x] Chunk 12: Unit tests — merged into Chunk 11

E2e tests: covered by Story 7
Docs updated: yes (STORIES.md)
PR: #4 (merged)

---

## Story 6: Smart Polling Scheduler
Status: done

As the V2 system, I want NWP model polling rates tied to each model's update
schedule so that we reduce API calls without missing fresh data.

Acceptance criteria:
- [x] Tiered polling: RAPID 5min (HRRR, NBM), STANDARD 15min (GFS, ECMWF, ICON, UKMO), SLOW 30min (GEM), BACKGROUND 60min (GraphCast)
- [x] Availability windows per model (e.g., GFS at 00/06/12/18Z + ~4h processing)
- [x] Backoff when model hasn't updated (exponential, up to 4x interval)
- [x] Schedule registry in v2/collectors/smart_poller.py
- [x] Unit tests: tier assignment, schedule logic, backoff, availability windows

### Chunks:
- [x] Chunk 13: Smart polling scheduler with tier config + availability windows — 22 tests passing
- [x] Chunk 14: Backoff logic — included in Chunk 13
- [x] Chunk 15: Unit tests — included in Chunk 13

E2e tests: covered by Story 7
Docs updated: yes (STORIES.md)
PR: #5 (merged)

---

## Story 7: V2 Collector Integration & Wiring
Status: done

As the V2 system, I want all async collectors wired into v2/main.py as managed
async tasks so that they run alongside the existing signal engine and model server.

Acceptance criteria:
- [x] All collectors registered as async tasks in v2/main.py
- [x] Task supervisor auto-restarts crashed collectors with backoff
- [x] Sync bridge disabled when V2 collectors are active (mutually exclusive)
- [x] CLI flags: --no-collectors (disable V2 collectors, keep sync bridge)
- [x] E2e tests: imports, intervals, inheritance, unique names, smart poller coverage

### Chunks:
- [x] Chunk 16: collector_runner.py + v2/main.py wiring — 7 tests passing
- [x] Chunk 17: E2e tests — included in Chunk 16

E2e tests: passing (7 tests)
Docs updated: yes (STORIES.md)
PR: #6 (merged)

---

## Story 8: Phase 2 Validation
Status: in-progress

As the system operator, I want a comparison script and 48h parallel run so that
I can confirm V2 collectors produce identical data before soft cutover.

Acceptance criteria:
- [x] Comparison script: per-collector row counts V1 vs V2 per hour
- [x] Redis state matches SQLite latest values for all key types
- [ ] Fingerprint skip rate logged (should be >0, proving dedup works)
- [ ] Zero discrepancies over 48h → Phase 2 signed off
- [ ] Soft cutover: V2 primary + V1 backup for 48h, then V1 off

### Chunks:
- [x] Chunk 18: Comparison script + validation harness — PR #7 merged
- [ ] Chunk 19: 48h parallel run — **STARTED 2026-03-20 14:45 UTC**

Hotfix applied: station collector routed London/Seoul to IEM/NWS (wrong path).
Fixed to route by temperature_unit (°F=US, °C=INTL). Commit 1a3914a.

First cycle output (all clean):
- Forecast: 666 rows, 21/21 cities
- Station: 107 rows, 21/21 cities (was 1 before fix)
- Ensemble: 189 rows, 21/21 cities
- Market: 1,628 rows, 148 events

Validation target: 2026-03-22 ~15:00 UTC
Command: `python -m scripts.validate_v2_collectors --hours 48`

E2e tests: per-story validation (script-based)
Docs updated: yes

---

## Batch Plan

| Batch | Stories                          | Branch                          | Chunks |
| ----- | -------------------------------- | ------------------------------- | ------ |
| 1     | Story 1 (base class)             | `feat/async-collector-base`     | 1-3    |
| 2     | Story 2 + 3 (forecast + station) | `feat/async-forecast-station`   | 4-8    |
| 3     | Story 4 + 5 (ensemble + market)  | `feat/async-ensemble-market`    | 9-12   |
| 4     | Story 6 (smart polling)          | `feat/smart-polling`            | 13-15  |
| 5     | Story 7 (integration)            | `feat/v2-collector-wiring`      | 16-17  |
| 6     | Story 8 (validation)             | `chore/v2-collector-validation` | 18-19  |
