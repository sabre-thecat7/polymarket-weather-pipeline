# V3 Postgres Storage Approval

> Status: planning approval gate for V3
> Last updated: 2026-04-28
> Runtime impact: none. This document does not change SQLite, Postgres, routing, OMS, collectors, or live trading.

---

## Decision

Postgres is the approved long-run durable store for V3, but it is not the first milestone. The first milestone is the decision/replay kernel. Postgres follows proven objects and passes approval gates before live read cutover.

SQLite remains:

- V2 production durable store today.
- V3 replay/fallback source during early phases.
- Cutover fallback until parity is durable.

---

## Approval Gates

Postgres migration is approved only when all gates pass:

| Gate | Requirement |
|---|---|
| Schema proof | Schema reflects proven `MarketDecision`, `PayoffVector`, forecast distribution, market surface, order, fill, outcome, evaluation, and lineage objects |
| Migration proof | Alembic migrations pass on dev/staging Postgres |
| Idempotency | Natural unique keys and `ON CONFLICT` make replays/backfills safe |
| Concurrency | Order intent/event pattern survives crashes and duplicate retries |
| Transaction policy | No HTTP, CLOB, websocket, or external calls inside DB transactions |
| Retention | Hot retention, rollups, and archive policy are written before cutover |
| Backup | Nightly dump, off-machine copy, and daily/weekly/monthly retention exist |
| Restore drill | Restore produces a queryable DB and passes integrity/report checks |
| Rollback | SQLite fallback remains usable after failed cutover |
| Read parity | Row counts, checksums, reports, and replay output match SQLite/fallback source |

---

## Schema Source

Do not design Postgres around the current tangle. Design it around proven V3 contracts.

Core durable entities:

| Entity | Purpose |
|---|---|
| `market_decisions` | Central trade/pass record and reason codes |
| `payoff_vectors` | Outcome-dependent P&L by bucket |
| `forecast_distributions` | Model/cutoff-specific temperature belief |
| `market_surfaces` | Executable bid/ask/depth snapshot used for decision |
| `order_intents` | Local intended orders before CLOB side effects |
| `execution_events` | CLOB ack, reject, fill, cancel, reconcile events |
| `orders` and `fills` | Reconciled trading facts |
| `outcomes` | Resolved bucket and resolver metadata |
| `evaluation_runs` and `evaluation_slices` | Same-key model/policy scoring |
| `model_lineage_refs` | Links to MLflow/internal registry versions |

High-volume tables must be partitioned or aggressively retained:

- BBO history
- depth snapshots
- market snapshots
- raw API responses
- websocket raw event captures if kept

---

## Write And Transaction Policy

Rules:

- Use natural unique keys where available.
- Use idempotent upserts for collectors, BBO sinks, model predictions, and evaluation writes.
- Keep transactions narrow.
- Never call CLOB, HTTP APIs, MLflow, or filesystem artifact writes inside a DB transaction.
- Write `order_intent` before external CLOB submission.
- Write `execution_event` after each CLOB response or reconcile observation.
- Recovery reconciles incomplete local/external side effects by intent/event state.

Crash cases that must be handled:

| Crash Point | Required Recovery |
|---|---|
| After decision, before order intent | No order exists; replay can regenerate or pass |
| After order intent, before CLOB call | Intent remains pending; recovery can cancel/expire or submit if still valid |
| After CLOB call, before local ack write | Reconcile CLOB open orders/fills and attach event |
| After partial fill, before DB fill write | CLOB fills win; reconcile writes missing fill |
| During migration/backfill | Idempotent re-run produces same rows |

---

## Retention And Archive

Default shape:

| Data | Hot Retention | Long Retention |
|---|---|---|
| Decisions, orders, fills, outcomes, evaluations | Forever in Postgres | Parquet exports optional |
| Forecast distributions | Long enough for replay/model review | Parquet archive for older runs |
| Market surfaces used by decisions | Forever or long-lived | Required for audit |
| Raw BBO/depth | Short hot retention | Rollups plus Parquet archive |
| Raw API responses | Short debug retention | Archive only if needed for incident replay |
| ML artifacts | MLflow artifact store | Hashes/refs in internal registry |

Retention must be tested before production cutover. Disk filling is not a strategy.

---

## Backup And Restore

Minimum production posture:

- Nightly `pg_dump` or equivalent logical backup.
- Off-machine copy.
- Daily, weekly, and monthly retention.
- Backup integrity check.
- Restore drill into a separate DB.
- Restore drill runs representative replay/report queries.
- Backup failure alerts.

SQLite backups continue until Postgres is proven and old replay windows are safely archived.

---

## Cutover Policy

Cutover is evidence-gated:

1. Backfill Postgres from SQLite/current sources.
2. Compare row counts and checksums.
3. Run V3 replay from SQLite and Postgres.
4. Compare decisions, payoffs, and evaluation slices.
5. Run reports from both sources.
6. Keep SQLite fallback.
7. Switch analytics reads first.
8. Switch shadow V3 reads next.
9. Consider live reads only after repeated parity and restore drills.

If parity drifts, stop the cutover. Fix the mapping. Do not patch around mismatched truth.

---

## Acceptance Criteria

- Alembic migration smoke passes on dev/staging Postgres.
- Idempotent backfill can re-run without changing row counts/checksums.
- Partial order submission recovery is tested.
- Partition/retention policy exists for high-volume tables.
- Nightly backup and off-machine copy are documented.
- Restore drill succeeds.
- SQLite fallback remains usable.
- Read/replay/report parity is accepted before cutover.
