# Weather Quant Architecture V3

> Status: planning source of truth for the V3 architecture
> Last updated: 2026-04-28
> Scope: Polymarket weather highest-temperature trading system, V3 shadow kernel, storage, hot cache, model governance, execution adapter, and resilience architecture.
> Runtime impact: none. This document does not change routing, sizing, OMS, collectors, launchd services, Redis/Valkey, Postgres, or live trading.

---

## Executive Decision

V3 is a parallel, decision-first shadow system. V2 keeps trading through the current CLOB-first OMS while V3 learns, replays, backtests, and proves whether it can make better market decisions.

The V3 architecture is not "rewrite V2 with nicer folders." The center of the system is a reproducible `MarketDecision`:

```text
ForecastDistribution
  + MarketSurface
  + PayoffVector
  + constraints/risk
  -> trade/pass decision with reason codes and lineage
```

Long-run target:

| Layer | V2 Today | V3 Target |
|---|---|---|
| Durable store | SQLite split DBs | Postgres after approval gates |
| Hot cache/event layer | Redis | Valkey-compatible hot cache via `redis-py` |
| Research archive | SQLite/reports | Parquet plus DuckDB |
| Experiment tracking | scripts/reports | MLflow for params, metrics, artifacts |
| Domain lineage | serving tables/reports | Internal registry for market/model/eval truth |
| Execution | V2 CLOB-first OMS | V3 order-intent adapter into V2 OMS first |

---

## System Topology

```mermaid
flowchart LR
  subgraph Sources
    WU[WU Resolver\nlabels only]
    METAR[METAR / Stations\nobservations]
    NWP[Open-Meteo / NWP\nforecasts]
    PM[Polymarket CLOB\nmarkets, books, fills]
  end

  subgraph Hot["Valkey-Compatible Hot Layer"]
    BBO[BBO / Depth]
    Fresh[Freshness / Heartbeats]
    Streams[Streams / Events]
    Mirrors[Runtime Mirrors]
  end

  subgraph Durable["Durable Layer"]
    PG[(Postgres\nfuture canonical DB)]
    SQLite[(Current SQLite\nfallback + replay)]
    PQ[(Parquet / DuckDB\narchive + research)]
  end

  subgraph V3["V3 weather_quant"]
    Adapters[Typed Adapters]
    Features[Feature + Cutoff Builder]
    Forecast[ForecastDistribution]
    Surface[MarketSurface]
    Decision[MarketDecision]
    Payoff[PayoffVector]
    Eval[Same-Key Evaluation]
    Backtest[Training + Backtest Engine]
    Drift[Drift Reports]
    Observatory[Model Observatory]
    Registry[MLflow + Internal Registry]
  end

  subgraph Execution
    Gate[Recovery / Risk Gate]
    Intent[OrderIntent Adapter]
    OMS[V2 OMS]
  end

  WU --> PG
  METAR --> PG
  NWP --> PG
  PM --> BBO
  PM --> Streams
  PM --> PG

  PG --> Hot
  SQLite --> Adapters
  PG --> Adapters
  Hot --> Adapters
  PG --> PQ

  Adapters --> Features --> Forecast --> Decision
  Hot --> Surface --> Decision
  Surface --> Decision
  Decision --> Payoff --> Eval
  Backtest --> Eval
  Eval --> Drift
  Eval --> Observatory
  Eval --> Registry
  Registry --> Forecast
  Registry --> Observatory

  Decision --> Intent --> Gate --> OMS --> PM
```

---

## Relationship To V2

| Area | Rule |
|---|---|
| Live trading | V2 remains the live path until V3 passes replay, shadow, recovery, and canary gates |
| OMS | V3 does not rewrite OMS early; it emits typed order intents in the V2 OMS vocabulary |
| Storage | V3 starts read-only over current SQLite/Redis state; Postgres follows only after approval |
| Redis/Valkey | V2 continues using Redis keys; V3 gets a versioned `pm:v3:*` hot-cache contract |
| Models | OLS remains champion; XGB stays shadow; CatBoost/LightGBM enter as challengers only |
| Evaluation | V3 must explain V2 decisions before it claims improvement |

V2 is the production spine. V3 is the proof spine.

---

## Layer Stack

```mermaid
flowchart LR
  L1["L1 Source Contracts\nWU / METAR / NWP / CLOB"] --> L2["L2 Storage + Typed Adapters\nSQLite fallback / Postgres target / Valkey hot"]
  L2 --> L3["L3 Feature + Cutoff Builder\nno lookahead"]
  L3 --> L4["L4 Forecast Engine\nbaselines + challengers"]
  L4 --> L5["L5 Market Surface\nexecutable bid/ask/depth"]
  L5 --> L6["L6 Decision Kernel\npayoff + trade/pass"]
  L6 --> L7["L7 Replay + Backtest\nsame-key evaluation"]
  L7 --> L8["L8 Governance + Drift\nPF, calibration, execution"]
  L8 --> L9["L9 Execution Adapter\ncanary only after gates"]
```

| Layer | Responsibility | First Gate |
|---|---|---|
| Source contracts | Define what each source is allowed to mean | WU cannot be used as live feature |
| Storage/adapters | Typed reads over current facts | Row-count and sample-key parity |
| Feature/cutoff | Build no-lookahead inputs | Fixture proves cutoff behavior |
| Forecast engine | Produce calibrated distributions | Beats baseline on same keys |
| Market surface | Represent executable market prices | Reject stale/missing/crossed books |
| Decision kernel | Select trade/pass using payoff | Probabilities sum to 1.0 and payoff vector is valid |
| Replay/backtest | Compare policies/models fairly | Same-key matcher refuses mismatches |
| Governance/drift | Decide what earns capital | PF/sample/drift gates pass |
| Model observatory | Visualize model quality, calibration, residuals, feature stability, market edge, and regime performance | Same-key evaluation outputs are persisted and sample sizes are explicit |
| Execution adapter | Route proven intent to OMS | Recovery/risk gate green |

---

## Source Roles

| Source | V3 Role | Prohibited Use |
|---|---|---|
| WU daily max | Resolver/label for final outcome | Live feature |
| METAR/stations | D0 observation and nowcast context | Substitute for final resolver without label policy |
| Open-Meteo/NWP | Forecast inputs and baselines | Post-cutoff leakage |
| Polymarket Gamma/CLOB | Market identity, books, executable prices, orders/fills | Terminal price as entry price |

Skipping source roles is how a model cheats while looking productive.

---

## Data Ownership

| Data | Canonical Owner | Hot Projection | Archive |
|---|---|---|---|
| Forecasts and obs | Postgres future, SQLite today | Valkey forecast/obs projections | Parquet |
| Resolver labels/outcomes | Postgres future, SQLite today | Valkey mirror only if useful | Parquet |
| BBO/depth | CLOB source plus durable BBO sink | Valkey BBO/depth | Parquet rollups |
| Orders/fills/positions | CLOB is external truth; DB is reconciled ledger | Valkey runtime mirror | Postgres/Parquet |
| Model artifacts | MLflow artifact store | Published model mirror if needed | Artifact store |
| Market/model/eval lineage | Internal registry | None or readonly projection | Postgres/Parquet |
| Decisions/evaluations | Postgres future, shadow ledger initially | Optional summary | Parquet |

Valkey is never canonical. If flushing Valkey loses truth, the truth is in the wrong place.

---

## Write Paths

Weather and slower facts:

```text
source -> validate -> durable DB -> Valkey projection -> typed V3 adapter
```

CLOB BBO and depth:

```text
websocket -> validate -> Valkey immediately -> async durable sink -> typed V3 adapter
```

Orders and fills:

```text
MarketDecision -> OrderIntent in DB -> Recovery/Risk Gate -> V2 OMS -> CLOB
  -> CLOB ack/fill/cancel/reject -> ExecutionEvent -> DB + Valkey mirror
```

Model artifacts and evaluations:

```text
training run -> MLflow metrics/artifacts -> internal registry -> evaluation reports
```

---

## Validation Strategy

V3 uses Pydantic to describe and validate data shape at human-scale boundaries: decisions, reports, registry records, replay fixtures, durable/event payloads, and operator-reviewed handoffs.

It is not for every websocket tick, every dataframe row, every model-training sample, or the live V2 OMS hot path. If validation would run at machine scale, validate once at ingress/egress, then use lighter typed Python objects, numpy/pandas structures, or plain dicts internally.

| Boundary | Pydantic Role | Current Starting Point |
|---|---|---|
| Forecast output | Validate model/cutoff lineage and bucket probabilities | `weather_quant.contracts.ForecastDistribution` |
| Decision-time CLOB market state | Reject missing/crossed/out-of-range bid/ask payloads when forming a decision/replay surface, not on every BBO tick | `weather_quant.contracts.MarketSurface` and `BucketQuote` |
| Decision record | Enforce trade/pass invariants before persistence or replay | `weather_quant.contracts.MarketDecision` |
| Payoff vector | Reject non-finite payoff values and preserve outcome P&L | `weather_quant.contracts.PayoffVector` |
| Execution handoff | Validate recoverable order-intent payloads before OMS adapter work | `weather_quant.contracts.OrderIntent` |

Do not push Pydantic into tight numerical loops, model-fit internals, Valkey per-tick stream handling, or the live V2 OMS path. The useful pattern is:

```text
external/stringly payload -> Pydantic boundary model -> typed internal logic -> Pydantic persisted/event payload
```

Current isolation rule: `weather_quant` must not be imported by V2 runtime modules until an explicit V3 adapter phase is approved.

---

## Durable Storage Architecture

Postgres is the V3 target, but the migration is an approval phase, not a warm feeling.

Core future tables are driven by proven V3 objects:

| Object | Durable Purpose |
|---|---|
| `ForecastDistribution` | Reconstruct model belief at decision time |
| `MarketSurface` | Reconstruct executable prices used for EV |
| `PayoffVector` | Audit payoff by resolved bucket |
| `MarketDecision` | Central trade/pass record |
| `OrderIntent` | Recoverable local intent before CLOB side effect |
| `ExecutionEvent` | CLOB ack/fill/cancel/reject/reconcile ledger |
| `EvaluationRun` | Reproducible same-key scoring |

Postgres cutover requires:

- Alembic migrations
- idempotent writes with natural unique keys and `ON CONFLICT`
- no HTTP/CLOB calls inside DB transactions
- partitioning/retention for BBO, depth, raw snapshots, and raw responses
- nightly backup, off-machine copy, retention, and restore drill
- row-count, checksum, report, and replay parity against SQLite/fallback source

See `docs/V3_POSTGRES_APPROVAL.md`.

---

## Hot Cache Architecture

Valkey-compatible hot cache uses versioned `pm:v3:*` keys.

| Key Family | Purpose |
|---|---|
| `pm:v3:bbo:{token_id}` | latest executable BBO |
| `pm:v3:depth:{token_id}` | latest depth snapshot/projection |
| `pm:v3:forecast:{entity_id}:{date}:{cutoff_id}` | forecast projection |
| `pm:v3:obs:{entity_id}` | latest observation projection |
| `pm:v3:model:{model_version_id}` | published model mirror if needed |
| `pm:v3:heartbeat:{service}` | liveness/freshness |
| `pm:v3:recovery:gate` | latest recovery gate state |
| `pm:v3:stream:{event_family}` | event stream |

Every key family declares:

- writer
- readers
- TTL
- schema version
- typed codec
- durable owner
- recovery source

Critical streams need retry/dead-letter behavior. Noncritical ACK-on-error is allowed only if explicitly documented.

See `docs/V3_HOT_CACHE_CONTRACT.md`.

---

## Decision Kernel

```mermaid
sequenceDiagram
  participant A as Typed Adapters
  participant F as ForecastDistribution
  participant M as MarketSurface
  participant D as MarketDecision
  participant P as PayoffVector
  participant E as EvaluationRun

  A->>F: features available at cutoff
  A->>M: executable book snapshot
  F->>D: bucket probability vector
  M->>D: bid/ask, spread, depth, fees
  D->>P: candidate YES/NO portfolio
  P-->>D: EV, downside, payoff by bucket
  D->>E: trade/pass, reason codes, lineage
```

Rules:

- Bucket probabilities must sum to 1.0.
- Stale/missing/crossed market surfaces produce pass reasons, not fake edge.
- Terminal prices are never entry prices.
- Every decision carries model, calibration, feature, market, and cutoff lineage.
- Pass reasons are as important as trade reasons.

---

## Model And Backtest Architecture

V3 separates model quality from strategy quality.

```mermaid
flowchart LR
  Raw[Raw historical facts] --> Frozen[Frozen feature datasets]
  Frozen --> ModelOnly[Model-only scoring\nMAE RMSE CRPS Brier ECE]
  Frozen --> Train[Walk-forward training]
  Train --> Probs[ForecastDistribution]
  Probs --> Replay[Market-aware replay]
  Replay --> Eval[Same-key evaluation]
  Train --> MLflow[MLflow artifacts/metrics]
  Eval --> Registry[Internal registry]
```

Backtest rules:

- Use frozen Parquet/DuckDB datasets.
- Use walk-forward splits as primary evidence.
- Score model-only and market-aware results separately.
- Compare only identical market keys.
- Treat any multi-day XGB run as a bug until profiled.
- Use LightGBM as a speed benchmark before broad expensive GBM sweeps.

See `docs/V3_TRAINING_BACKTEST_PLAN.md` and `docs/V3_MODEL_GOVERNANCE.md`.

---

## Model Governance

| Tool | Role |
|---|---|
| MLflow | Params, metrics, artifacts, run comparison |
| Internal registry | Market key, resolver, entity profile, bucket schema, cutoff policy, model version, decision policy, payoff, evaluation |
| Runtime serving state | Current V2 tables/Redis until deliberately migrated |

Promotion gates:

- same-key comparison
- segment-grade sample
- positive P&L
- `PF >= 1.5`
- no lookahead
- resolver policy respected
- execution quality acceptable
- drift review clean enough for the target sleeve

Drift categories:

- source drift
- feature drift
- prediction drift
- resolved performance drift
- baseline-gap drift
- execution drift
- market drift
- system drift

The future visual workbench for model governance is the Model Observatory. It should expose the baseline ladder, calibration diagnostics, residuals, feature stability, per-bucket model-vs-market edge, and weather-regime performance without touching live V2 execution.

See `docs/V3_MODEL_OBSERVATORY.md`.

---

## Execution Architecture

V3 does not place live orders directly in early phases.

```mermaid
flowchart LR
  Decision[MarketDecision] --> Intent[OrderIntent]
  Intent --> Preflight[Risk + Recovery Gate]
  Preflight --> Adapter[V2 OMS Adapter]
  Adapter --> OMS[V2 OMS]
  OMS --> CLOB[Polymarket CLOB]
  CLOB --> Reconcile[ExecutionEvent + Reconcile]
  Reconcile --> Ledger[(Durable Ledger)]
```

Order-intent rules:

- Intent is immutable after creation.
- Intent records decision id, market surface id, selected orders, max price, size, cap, and expiry.
- Recovery can reconcile pending intents after crash.
- No live canary until replay, shadow, recovery, and CLOB preflight gates pass.

---

## Resilience Architecture

```mermaid
flowchart TD
  Power[Power Returns / Mac Boots] --> Launchd[launchd Starts Services]
  Launchd --> Recovery[Recovery Gate]
  Recovery --> Checks{All Critical Checks Green?}
  Checks -- No --> Safe[Safe Mode\nCollect + Reconcile + Alert\nNo New Orders]
  Checks -- Yes --> Live[Resume Live Trading]
  Live --> Monitor[Health / Drift / PF / Risk Monitoring]
  Monitor --> Fail{Critical Failure?}
  Fail -- Yes --> Safe
  Fail -- No --> Live
```

Critical gates:

- machine/disk/clock/network
- exactly one V2 process
- DB integrity and backup freshness
- Valkey reachability and hydration
- CLOB REST/websocket/wallet/open-order/fill reconciliation
- forecast/obs/model freshness
- daily loss, exposure, bankroll, dedup, and kill switch

Safe mode can collect, reconcile, report, and alert. It cannot submit new live orders.

See `docs/V3_RESILIENCE_RUNBOOK.md`.

---

## CI/CD And Deployment

V3 uses Docker for CI/dev services first:

- Postgres service for migration tests
- Valkey service for hot-cache contract tests
- optional MLflow service for experiment tracking smoke

Production Mac Mini can remain launchd-supervised until container ops are proven.

Rules:

- protected `main`
- PR CI green before merge
- no production credentials in PR jobs
- production deploys only merged code
- preflight gate before live service restart
- rollback path documented before runtime migration

---

## Package Shape

Initial V3 package:

```text
weather_quant/
  core/
  data/
  features/
  models/
  markets/
  decision/
  evaluation/
  execution/
  obs/
```

Ownership:

| Package | Responsibility |
|---|---|
| `core` | time, ids, temperature, config, shared types |
| `data` | typed adapters over SQLite/Postgres/Valkey |
| `features` | cutoff-safe feature assembly |
| `models` | baselines, OLS, challengers, calibration, registry refs |
| `markets` | bucket parsing, market identity, market surfaces |
| `decision` | payoff vectors, policies, decisions, replay |
| `evaluation` | same-key matching, metrics, reports |
| `execution` | order-intent adapter and shadow execution |
| `obs` | audits, drift, health, model observatory, recovery reports |

---

## Cutover Gates

| Stage | Requirement |
|---|---|
| V3 skeleton | Imports cleanly, no side effects |
| Read adapters | Row-count and sample-key parity |
| Decision kernel | Payoff vectors and reason codes pass fixtures |
| Replay | V3 explains V2 decisions and divergences |
| Model backtest | Frozen datasets, walk-forward scoring, same-key comparisons |
| Shadow loop | Daily decisions without live order capability |
| Valkey contract | Hydration, TTL, codec, and stale-block tests pass |
| Postgres approval | Migration, idempotency, restore, rollback, and parity pass |
| Canary | 14+ days shadow evidence, PF/sample gates, recovery gate green |
| Expansion | Canary remains positive with no execution regressions |

---

## Source Documents

| Document | Role |
|---|---|
| `docs/REFACTOR_GUIDE.md` | Refactor sequence and implementation phases |
| `docs/ARCHITECTURE_V2.md` | Current live V2 architecture |
| `docs/V3_HOT_CACHE_CONTRACT.md` | Valkey-compatible hot-cache contract |
| `docs/V3_POSTGRES_APPROVAL.md` | Postgres approval and cutover gates |
| `docs/V3_RESILIENCE_RUNBOOK.md` | Recovery/safe-mode contract |
| `docs/V3_MODEL_GOVERNANCE.md` | MLflow/internal registry and promotion gates |
| `docs/V3_TRAINING_BACKTEST_PLAN.md` | Frozen datasets, walk-forward tests, strategy replay |

---

## Bottom Line

V3 should be boring where money is involved and sharp where claims are made. It reads current truth, builds explicit decisions, proves them same-key, survives restarts, and only then earns the right to touch live execution.
