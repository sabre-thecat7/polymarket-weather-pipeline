# V3 Hot Cache Contract

> Status: planning contract for V3
> Last updated: 2026-04-28
> Runtime impact: none. This document does not change Redis, Valkey, routing, OMS, collectors, or live trading.

---

## Decision

V3 targets a Valkey-compatible hot cache. The Python client may remain `redis-py` because the useful migration is not a client rewrite. The useful migration is a stricter contract.

Valkey is for:

| Role | Examples | Canonical? |
|---|---|---|
| Hot BBO/depth | best bid, best ask, spread, depth, book timestamp | No |
| Freshness state | heartbeats, source age, stream lag, model age | No |
| Runtime mirrors | active tokens, open-position snapshots, risk summary | No |
| Event streams | forecast updates, book updates, model refits, recovery events | No |

Valkey is not for canonical orders, fills, outcomes, evaluations, model lineage, or long-term BBO history.

---

## Current Redis Audit

The current Redis layer works, but it is too implicit.

| Finding | Risk | V3 Fix |
|---|---|---|
| Redis mixes cache, streams, runtime state, and quasi-durable facts | Hard to know what must survive restart | Classify every key family by role and durable owner |
| Some key comments do not match payloads | Readers can silently misinterpret fields | Typed codecs and schema versions |
| Raw city names appear in keys, including spaces | Tooling and parsing are brittle | Canonical ids/slugs in keys, display name in payload |
| `HSET` and `EXPIRE` are separate | Process death can leave stale permanent keys | Pipeline writes that require TTLs |
| Some durable-ish state is not clearly hydrated | Restart can erase operational facts | Move canonical facts to durable storage, mirror only in Valkey |
| Critical event failures can be ACKed away | Lost failure replay | Retry/dead-letter policy for critical streams |
| Valkey write failure can suppress downstream CLOB handling in some paths | A cache outage can hide BBO logging or exit-monitor work | Isolate hot cache, durable sink, metrics, and in-process handlers |

The current keyspace is small and healthy. This is not a scale panic. It is a contract cleanup.

---

## Namespace

V3 keys use `pm:v3:*`. V2 keys remain `pm:*` until the V3 adapter is proven and the V2 path is retired.

Recommended shape:

| Family | Key Pattern | Type | TTL | Durable Owner |
|---|---|---|---|---|
| BBO | `pm:v3:bbo:{token_id}` | hash | 2 min | CLOB plus BBO sink |
| Depth | `pm:v3:depth:{token_id}` | hash/json | 2 min | CLOB plus BBO sink |
| Market surface | `pm:v3:market_surface:{market_key}:{date}:{bucket_id}` | hash/json | 5 min | Postgres / SQLite fallback |
| Forecast projection | `pm:v3:forecast:{entity_id}:{date}:{cutoff_id}` | hash/json | 8 hr | Postgres / SQLite fallback |
| Obs projection | `pm:v3:obs:{entity_id}` | hash/json | 2 hr | Postgres / SQLite fallback |
| Model serving mirror | `pm:v3:model:{model_version_id}` | hash/json | none or explicit publish TTL | Model registry / serving table |
| Heartbeat | `pm:v3:heartbeat:{service}` | string/json | 2 min | Service itself |
| Recovery state | `pm:v3:recovery:gate` | hash/json | explicit | Recovery gate report |
| Streams | `pm:v3:stream:{event_family}` | stream | trimmed | Durable sink or event consumer |

Keys should use canonical `entity_id`, `market_key`, `bucket_id`, and `token_id`. Human display names belong inside payloads.

---

## Payload Contract

Every V3 hot payload must include:

| Field | Meaning |
|---|---|
| `schema_version` | Versioned codec contract |
| `source` | Writer/source system |
| `source_ts` | Event timestamp from the source where available |
| `written_ts` | Local write timestamp |
| `market_key` or `entity_id` | Stable identity |
| `payload_hash` where useful | Cheap drift/parity check |

Rules:

- Reads and writes go through typed codecs.
- Missing required fields fail closed for trading decisions.
- Non-finite numeric values are rejected.
- Timestamps are normalized before staleness checks.
- V3 does not parse semantic identity from display names.

---

## BBO Hot-To-Durable Flow

```mermaid
flowchart LR
  WS[Polymarket Websocket] --> Parse[Parse + Validate]
  Parse --> Hot[Valkey BBO/Depth]
  Parse --> Sink[Durable BBO Sink]
  Parse --> Metrics[Metrics + Lag Counters]
  Parse --> Local[Exit Monitor / In-Process Handlers]
  Sink --> PG[(Postgres future)]
  Sink --> PQ[(Parquet archive)]
```

Important rule: one sink failing must not suppress the others. A Valkey write failure should not hide durable BBO logging, exit-monitor updates, or metrics.

The durable sink does not need to persist every tick forever. It needs a policy:

| Tier | Example Retention |
|---|---|
| Raw hot BBO | Short retention for recent replay and debugging |
| Sampled/changed BBO | Longer retention for backtest and execution-quality analysis |
| Rollups | Long retention for spread, liquidity, slippage, and adverse-selection studies |
| Parquet archive | Cold research and compressed replay source |

---

## Streams

Critical streams need explicit failure handling.

| Stream Class | Examples | Policy |
|---|---|---|
| Critical | order intent, execution event, recovery gate, model publish | Retry or dead-letter; do not silently ACK handler failure |
| Important | BBO sink event, market-surface update, model-refit notice | Count failures and expose lag |
| Informational | dashboard refresh, noncritical telemetry | ACK-on-error is acceptable if documented |

Every consumer group should expose:

- last read id
- pending count
- failure count
- lag/age
- dead-letter count where applicable

---

## Hydration And Recovery

Startup sequence:

1. Verify durable DB or SQLite fallback integrity.
2. Verify Valkey reachable.
3. Hydrate required projections: models, forecasts, obs, active tokens, market surfaces, risk mirrors.
4. Connect CLOB websocket and wait for fresh BBO for required active tokens.
5. Run recovery gate.
6. Allow live orders only if critical gates are green.

If hydration fails, the system may collect and reconcile, but it must block new live orders.

---

## Acceptance Criteria

- Every V3 key family has owner, readers, TTL, codec, schema version, and durable owner.
- Current Redis keys are classified as keep, rename/retype, replace, or V2 legacy.
- Valkey can be flushed and rehydrated without losing canonical facts.
- Stale BBO, stale model, stale forecast, or stale obs can block decisions.
- BBO sink lag and dropped events are visible.
- Critical stream failures are retryable or dead-lettered.
- Tests cover codec round trips, TTL policy, stale-key blocking, and hydration.
