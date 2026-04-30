# Weather Quant Refactor Guide

> Status: planning source of truth for the V3 shadow rebuild
> Last updated: 2026-04-28
> Scope: Polymarket weather highest-temperature system, model strategy, decision architecture, and refactor sequence
> Runtime impact: none. This document does not change routing, sizing, OMS, collectors, launchd services, or live trading.

---

## Executive Decision

Build V3 as a parallel `weather_quant/` package while V2 keeps trading.

The first milestone is not Postgres, Prefect, Valkey, CatBoost, or a new execution layer. The first milestone is a decision-first shadow kernel over the data we already have.

The refactor succeeds only if V3 can answer this question better than V2:

> Given the forecast distribution, the resolved-bucket rules, executable CLOB prices, fees, liquidity, and current exposure, is there a trade or portfolio of trades with positive expected value and acceptable risk?

That means the core object is not only a model prediction or signal. The core object is a market-level decision with a payoff vector.

Long-run target stack:

| Layer | V2 Today | V3 Target | Rule |
|---|---|---|---|
| Durable operational store | SQLite split DBs | Postgres after approval gates | Schema follows proven V3 objects, not speculation |
| Hot state / event layer | Redis via `redis-py` | Valkey-compatible hot cache via `redis-py` | Rehydratable state only; never canonical truth |
| Research archive | SQLite exports / reports | Parquet plus DuckDB | Fast repeated backtests and training scans |
| Model experiment tracking | Scripts and reports | MLflow for artifacts, params, metrics | Lightweight tracking, not live serving truth |
| Domain model registry | `calibration_state`, reports, Wave 10 registry | Internal lineage registry | Owns market keys, resolver, cutoff, bucket schema, policy, payoff, and evaluation lineage |
| Execution | V2 CLOB-first OMS | V2 OMS adapter first | No OMS rewrite until shadow and canary evidence exist |

The uncomfortable but useful distinction: Postgres, Valkey, and MLflow are not the product. They are tools around the product. The product is a reproducible, executable market decision with a measured payoff distribution.

---

## What This Guide Adds

| Addition | Why It Matters |
|---|---|
| A decision-first refactor thesis | Keeps the rebuild focused on profitable market decisions, not just cleaner infrastructure |
| The nested question stack | Separates weather prediction, contract mapping, market pricing, trade selection, and governance |
| Current model stance | Keeps OLS as champion, XGB shadow-only, and CatBoost/LightGBM as future challengers until same-key evidence exists |
| Principal-engineer pushback | Moves Postgres, execution rewrite, Kelly sizing, and broad GBM promotion later in the sequence |
| A V2/V3 parallel architecture diagram | Makes clear that V2 keeps trading while V3 learns in shadow |
| Canonical V3 objects | Defines `ForecastDistribution`, `MarketSurface`, `PayoffVector`, `MarketDecision`, `ShadowDecision`, and `EvaluationRun` |
| A phased refactor sequence | Converts the broad guide into ordered work with gates and validation checks |
| A first implementation sprint | Starts with package skeleton, read adapters, market identity, payoff vectors, replay, and parity reporting |
| Validation and cutover gates | Prevents infrastructure migration or live canary work from outrunning evidence |
| Valkey-compatible hot-cache contract | Turns the current working-but-messy Redis layer into typed, owned, recoverable hot state |
| Postgres storage approval phase | Makes Postgres the approved long-run target without pretending migration is free |
| Resilience and recovery gates | Blocks new live orders after reboot, stale data, CLOB trouble, DB trouble, or model/source failures |
| First-class model backtest and training plan | Prevents model claims from being based on leaked, slow, mismatched, or non-repeatable experiments |
| Model observatory plan | Captures the future visual dashboard for model performance, calibration, residuals, feature health, market edge, and regimes |
| MLflow plus internal registry split | Uses MLflow for experiment artifacts while keeping market-specific lineage in our own registry |
| CI/CD posture | Keeps production deploys tied to merged, tested code even on a local Mac Mini runtime |

---

## Why We Are Refactoring

| Problem | Current State | Refactor Response |
|---|---|---|
| The system mixes weather prediction, signal generation, execution, and analytics | V2 works, but many decisions are reconstructed after the fact from signals, orders, positions, and reports | Put explicit contracts between forecast, market surface, decision, execution, and evaluation |
| Model comparisons can be misleading | Different samples, lead horizons, sides, and market keys can make a challenger look better than it is | Require same-key evaluation for every model and policy claim |
| XGB exists but is not proven live edge | Recent evidence keeps OLS as champion; XGB D-1 and additive value trail OLS | Keep XGB shadow-only until it beats OLS on identical keys and clears economics gates |
| Weather prediction is necessary but not sufficient | A better temperature estimate does not automatically create profitable trades | Convert distributions into bucket payoff vectors against executable market prices |
| Current profitable pockets are narrow | OLS INTL D-1 is the live anchor; D-2 OLS/NWP agreement is candidate evidence | Preserve the narrow live book while V3 broadens analysis safely in shadow |
| Infrastructure cleanup is useful but can distract from edge | A cleaner database will not fix an unclear trading question | Build the decision kernel first, then migrate storage around proven objects |

---

## The Question Stack

The system must answer five nested questions. Skipping a layer creates false confidence.

| Layer | Question | Output | Pass Condition |
|---|---|---|---|
| Weather | What is the probability distribution of WU-resolved daily max temperature? | `ForecastDistribution` | Calibrated, no lookahead, beats simple baselines |
| Contract | How does that distribution map into Polymarket bucket outcomes? | bucket probability vector | Probabilities sum to 1.0 and match market rules |
| Market | What probabilities are implied by executable CLOB bid/ask prices? | `MarketSurface` | Uses executable prices, not terminal prices or stale midpoint |
| Decision | Which YES/NO orders, if any, have positive expected value after fees, spread, liquidity, and exposure? | `MarketDecision` and `PayoffVector` | Positive EV with bounded downside and clear pass/trade reason |
| Governance | Does this model or policy repeatedly beat the incumbent on same keys? | `EvaluationRun` | Segment-grade sample, positive P&L, `PF >= 1.5`, same-key proof |

The missing question in the older architecture was not simply "which model predicts temperature best?" It was:

> Which executable market position has a better payoff distribution than doing nothing, and is that edge robust enough to allocate capital?

---

## Current Production Posture

| Area | Current Read |
|---|---|
| Live core | OLS INTL D-1 remains the production anchor |
| Live sleeves | Selected INTL sleeves only |
| XGB | Shadow-only; useful for monitoring and possible future challenger work, not live replacement |
| CatBoost / LightGBM | Not implemented; should enter as shadow challengers after the decision/evaluation spine exists |
| NWP | Confirmation and benchmark input, not broad live primary |
| D-2 | Candidate canary only where OLS and NWP agree on the same bucket/side |
| US routing | Excluded from live directional expansion until governance clears it |
| Resolver | WU daily max is the label/resolution source only, never a live feature |
| Evaluation epoch | Current performance claims should use `market_date >= 2026-04-07` unless labeled legacy |

Reference docs: `docs/ARCHITECTURE_V2.md`, `docs/PF_1_5_MODEL_ONBOARDING.md`, and `docs/WAVE10_DESIGN.md`.

---

## Model Stance

Models should be promoted by role, not by family reputation.

| Model / Source | Role In V3 | Promotion Rule |
|---|---|---|
| Climatology | Baseline 0 | Must be beaten by every useful weather model |
| NWP raw / consensus | Baseline 1 and agreement gate | Used as weather baseline and confirmation, not automatic trading signal |
| OLS-MOS / Ridge | Champion baseline and live anchor | Stays champion until a challenger beats it same-key by slice |
| XGB quantile | Existing shadow challenger | Needs lead-aware feature validation and same-key economics before any canary |
| CatBoost quantile | Future shadow challenger | Useful for categorical city/lead/regime interactions; no broad promotion without evidence |
| LightGBM quantile | Future shadow benchmark | Fast challenger and sanity check against CatBoost/XGB |
| Ensemble / CDF blend | Later-stage candidate | Only after individual models and calibration are reproducible |
| Isotonic / calibration layers | Probability repair and governance | Report raw and calibrated metrics separately |

Minimum model-governance rules:

| Gate | Requirement |
|---|---|
| Same-key comparison | Same city, market date, bucket, side, lead, market key, and resolver |
| Segment-grade sample | 6+ resolved dates and 30+ rows before candidate claims |
| Candidate live gate | Positive P&L and `PF >= 1.5` on the target slice |
| Kill/disable gate | 10+ resolved dates and statistical support, normally `p < 0.05` |
| No-lookahead gate | Feature cutoff at or before decision time |
| Resolver gate | WU is a label/resolver, not a live model input |
| Challenger gate | Beat OLS on matched keys before receiving capital |

---

## Principal Engineering Reasoning

### What Is Good In The Original Refactor Guide

| Choice | Why It Is Good |
|---|---|
| Parallel rebuild | Preserves live trading while V3 proves itself |
| Protocol boundaries | Makes ingestion, modeling, strategy, execution, and analytics testable in isolation |
| Source-role clarity | Prevents WU, METAR, Open-Meteo, and market data from being misused |
| Provenance and idempotency | Essential for replay, audit, and reproducible model claims |
| Baseline ladder | Keeps GBMs honest against simpler models |
| Drift detection | Helps distinguish data-source drift, model drift, and strategy decay |
| Shadow mode | Lets V3 learn without putting capital at risk |

### Pushback

| Pushback | Reason |
|---|---|
| Do not migrate storage first | Postgres is useful, but it does not answer the trading question by itself |
| Do not rewrite execution early | Current CLOB-first OMS safety is hard-won; wrap or mirror it first |
| Do not assume CatBoost is champion | It is a candidate, not an incumbent, until same-key results prove it |
| Do not use Kelly before payoff vectors | Sizing against noisy edge estimates can amplify error |
| Do not delete SQLite after a short dual-write window | Existing SQLite data is the replay/fallback source until V3 parity is proven |
| Do not promote model-only signals | A model can predict weather better and still lose money at market prices |
| Do not use midpoint as market truth | Decisions need executable bid/ask, spread, depth, and liquidity |
| Do not rename Redis to Valkey and call it done | The win is typed contracts, clear ownership, hydration, durability boundaries, and failure isolation |
| Do not let Valkey become canonical storage | Hot state must be recoverable from Postgres, SQLite, CLOB, or source systems |
| Do not auto-resume live after reboot without gates | A restarted machine is not a healthy trading system until CLOB, DB, Valkey, model, and risk checks pass |
| Do not treat a 4-day XGB run as normal | Profile data loading, feature building, and training before trusting the result or runtime |

---

## Target Architecture

```mermaid
flowchart TB
    subgraph Sources[External Sources]
        WU[Wunderground daily max\nresolver and labels]
        METAR[METAR / ASOS\nreal-time observations]
        OM[Open-Meteo forecasts\nand historical forecasts]
        PM[Polymarket Gamma + CLOB\nmarkets, books, fills]
    end

    subgraph V2[V2 Live System]
        V2Collect[Existing collectors]
        V2Model[OLS live model server\nXGB shadow]
        V2Signal[Signal engine]
        V2OMS[CLOB-first OMS]
        V2Ledger[Current SQLite / Redis state]
    end

    subgraph V3[V3 weather_quant Shadow Kernel]
        Adapters[Read-only adapters\ncurrent SQLite + market data]
        Features[Feature assembly\nwith cutoff policy]
        Forecast[ForecastDistribution\nmodel + calibration lineage]
        Surface[MarketSurface\nexecutable bid/ask/depth]
        Decision[MarketDecision\ntrade/pass reason]
        Payoff[PayoffVector\nresolved-bucket outcomes]
        Shadow[ShadowDecisionLedger\nno live orders]
        Eval[EvaluationLedger\nsame-key metrics]
    end

    subgraph Governance[Governance And Operations]
        Registry[Model lineage registry]
        Gates[Promotion gates\nPF, Brier, CRPS, BSS]
        Drift[Drift detection]
        Reports[Daily and weekly reports]
    end

    WU --> V2Collect
    METAR --> V2Collect
    OM --> V2Collect
    PM --> V2Collect
    V2Collect --> V2Ledger
    V2Ledger --> V2Model --> V2Signal --> V2OMS
    PM --> V2OMS

    V2Ledger --> Adapters
    PM --> Surface
    Adapters --> Features --> Forecast --> Decision
    Surface --> Decision --> Payoff --> Shadow --> Eval
    Registry --> Forecast
    Eval --> Gates --> Reports
    Forecast --> Drift
    Shadow --> Reports
```

The architecture intentionally has two spines:

| Spine | Purpose | Rule |
|---|---|---|
| V2 live spine | Continue safe trading through the existing CLOB-first execution path | Only small, governed changes |
| V3 shadow spine | Build new decision and evaluation architecture | No live routing until replay and shadow gates pass |

---

## Long-Run Storage And Hot-State Architecture

```mermaid
flowchart LR
  Sources[WU / METAR / NWP / Polymarket] --> Durable[Postgres future canonical DB]
  Sources --> Hot[Valkey hot cache for BBO, freshness, streams]
  Durable --> Hot
  Durable --> V3[V3 typed adapters]
  SQLite[Current SQLite fallback and replay source] --> V3
  Hot --> V3
  V3 --> Kernel[ForecastDistribution + MarketSurface + PayoffVector + MarketDecision]
  Kernel --> Eval[Same-key replay / backtest / governance]
  Eval --> Registry[MLflow + internal registry]
  Kernel --> Intent[OrderIntent adapter]
  Intent --> Gate[Risk + recovery gate]
  Gate --> OMS[V2 OMS]
```

The write path must be explicit:

| Data Class | Preferred V3 Flow | Why |
|---|---|---|
| Weather forecasts, obs, resolver labels | source -> validate -> durable DB -> Valkey projection -> typed adapter | Durable facts first; hot cache is a projection |
| CLOB BBO and depth | websocket -> validate -> Valkey immediately -> async durable sink -> typed adapter | BBO needs hot latency plus durable replay evidence |
| Orders and fills | decision -> order intent in DB -> OMS -> CLOB -> reconcile -> DB plus Valkey mirror | Crashes between local intent and external side effect must be recoverable |
| Model artifacts and evaluations | trainer -> MLflow artifacts/metrics -> internal lineage registry -> evaluation reports | MLflow helps tracking; registry owns domain truth |

Valkey does not "add to the DB" by magic. Either the original source writes durable facts first and projects to Valkey, or the ultra-hot websocket path writes Valkey first and a separate durable sink persists what matters.

---

## Redis Audit And Valkey Contract

Current Redis is working and small, but too implicit. The live keyspace is not the scaling problem. The contract is.

| Finding | V3 Response |
|---|---|
| Redis mixes hot cache, streams, runtime mirrors, and quasi-durable facts | Classify each key family as hot cache, event stream, runtime mirror, or legacy |
| Some key comments do not match actual payloads | Define typed codecs and schema versions for every V3 key family |
| City display names appear in keys, including spaces | Use canonical ids/slugs in keys; keep display names in payloads |
| Hash writes and TTL writes are separate | Use pipelines for hot writes that require TTLs |
| Some durable-ish keys are not hydrated or owned clearly | Move canonical resolution, decisions, fills, evaluations, and audit facts into durable storage |
| Event handlers can ACK after handler errors | Add explicit retry/dead-letter policy for critical streams |
| A Valkey write failure can suppress downstream CLOB price handling in some paths | Decouple hot-cache write, durable BBO sink, exit monitor, and metrics so one sink failure does not hide the event |

Target Valkey rules:

| Rule | Requirement |
|---|---|
| Namespace | V3 keys use `pm:v3:*`; V2 keys stay `pm:*` until retired |
| Compatibility | Use Valkey-compatible semantics; Python client may remain `redis-py` |
| Ownership | Every key family declares writer, readers, TTL, durable owner, and recovery source |
| Validation | Reads and writes pass through typed codecs, not ad hoc string parsing |
| Freshness | BBO, obs, forecasts, models, heartbeats, and streams expose age/lag metrics |
| Recovery | Startup hydrates required hot keys before live orders can resume |
| Durability | Valkey is rehydratable; canonical truth lives in CLOB, Postgres, SQLite fallback, or archives |

---

## Resilience And Recovery Gate

Auto-resume after reboot is allowed only after critical gates are green.

```mermaid
flowchart TD
  Power[Power Returns / Mac Boots] --> Launchd[launchd Starts Services]
  Launchd --> Recovery[Recovery Gate]
  Recovery --> Checks{All Critical Checks Green?}
  Checks -- No --> Safe[Safe Mode: no new orders\ncollect + reconcile + alert]
  Checks -- Yes --> Live[Auto Resume Live Trading]
  Live --> Monitor[Health / Drift / PF / Risk Monitoring]
  Monitor --> Kill{Critical Failure?}
  Kill -- Yes --> Safe
  Kill -- No --> Live
```

Required boot checks:

| Gate | Checks |
|---|---|
| Machine | auto-restart enabled, disk writable, free space healthy, clock synced, network/DNS healthy |
| Services | exactly one V2 process, dashboard reachable, Valkey reachable, watchdog active, no crash loop |
| DB | schema/integrity checks, latest backup exists, no half-applied migration, WAL/checkpoint sane |
| Valkey | hydrated, key counts sane, BBO fresh, no stale critical hot keys |
| CLOB | REST reachable, websocket fresh, wallet readable, open orders reconciled, fills reconciled |
| Weather/model | forecast fresh, obs fresh, model loads, no critical feature validation failure |
| Risk | daily loss cap, exposure cap, bankroll sanity, duplicate-order prevention, kill switch clear |

If any critical gate fails, the system may collect data, reconcile state, and alert. It may not submit new live orders.

---

## Layer Stack Visual

This is the operational view of the refactor. V3 starts by reading existing state and producing decisions/evaluations. Durable storage migration and live execution come after the decision kernel proves itself.

```mermaid
flowchart LR
  L1["L1 Source Contracts\nWU / METAR / Open-Meteo / Polymarket"] --> L2["L2 Read Adapters\ncurrent SQLite + Redis first"]
  L2 --> L3["L3 Features And Cutoffs\nno-lookahead assembly"]
  L3 --> L4["L4 Forecast Engine\nbaselines, OLS-MOS, challengers"]
  L4 --> L5["L5 Market Surface\nexecutable bid/ask/depth"]
  L5 --> L6["L6 Decision Kernel\npayoff vectors and trade/pass"]
  L6 --> L7["L7 Evaluation And Governance\nsame-key metrics, PF gates"]
  L7 --> L8["L8 Shadow To Canary\nexecution adapter after proof"]

  V2["V2 Live Trading\nexisting OMS and CLOB-first reconcile"] -. reference .-> L2
  V2 -. compare .-> L7
  L8 -. only after gates .-> V2
```

---

## Decision Flow Visual

This is the smallest loop that must work before storage or orchestration migration matters.

```mermaid
sequenceDiagram
  participant Data as Existing data adapters
  participant Model as ForecastDistribution
  participant Market as MarketSurface
  participant Decision as MarketDecision
  participant Payoff as PayoffVector
  participant Eval as EvaluationLedger
  participant Gov as Promotion gates

  Data->>Model: features available at cutoff
  Data->>Market: executable book snapshot
  Model->>Decision: bucket probability vector
  Market->>Decision: bid/ask, spread, depth, fees
  Decision->>Payoff: candidate YES/NO portfolio
  Payoff-->>Decision: EV, downside, payoff by bucket
  Decision->>Eval: trade or pass with reason codes
  Eval->>Gov: same-key P&L, PF, Brier, CRPS, BSS
  Gov-->>Decision: stay shadow, canary candidate, or reject
```

---

## Layer-By-Layer Review

| Layer | Purpose | What V2 Has Today | V3 Shape | First Deliverable | Principal Pushback |
|---|---|---|---|---|---|
| L1 Source Contracts | Define what each external source is allowed to mean | WU, forecasts, station obs, and market data are usable, but source roles can blur in ad hoc analysis | Declare WU as resolver, METAR as D0 obs, Open-Meteo/NWP as forecasts, CLOB as executable market truth | Source-role registry and tests that reject WU as live feature | Do not add more sources until role boundaries are enforced |
| L2 Storage / Adapters | Provide reproducible access to current facts | Split SQLite plus Redis works, but replay queries are scattered | Start with read-only typed adapters over current SQLite/Redis; migrate to Postgres only after kernel proof | Row-count and sample-key parity report | Do not lead with Postgres; schema should follow proven objects |
| L3 Features / Cutoffs | Build model inputs without lookahead | Existing features are useful but lineage and cutoff policy are uneven across models | Feature assemblies carry cutoff timestamps, source versions, and missing-data reason codes | No-lookahead feature fixture for one city/date/lead | Do not compare models unless feature availability is identical |
| L4 Forecast Engine | Produce calibrated temperature and bucket distributions | OLS is live champion; XGB is shadow; CatBoost/LightGBM are not implemented | Baseline ladder: climatology, NWP raw, OLS-MOS, NGR/EMOS, GBM challengers, calibrated CDF | Baseline ladder report with CRPS/Brier/BSS | Do not assume a GBM is better until it beats OLS same-key |
| L5 Market Surface | Convert books into executable prices and implied probabilities | V2 has CLOB-first execution and market snapshots, but analysis can mix stale/terminal prices | Canonical `MarketSurface` with YES/NO bid/ask/depth, timestamp, token ids, tick size, and staleness | Market-surface builder with stale/crossed-book rejection | Do not use midpoint or resolved prices for EV claims |
| L6 Decision Kernel | Choose trade/pass using payoff and constraints | Current system emits signals and reconstructs decisions later | `MarketDecision` is the central record: forecast, market surface, selected orders, payoff vector, reason codes | Replay current OLS-like policy and explain divergences from V2 | Do not add Kelly sizing until payoff vectors and uncertainty are stable |
| L7 Evaluation / Governance | Decide whether a model or policy earns capital | Reports exist, but claims can depend on sample, side, lead, and epoch choices | `EvaluationRun` stores same-key metrics by city/date/bucket/side/lead/model/policy | Same-key evaluator and V2 parity report | Empty or thin samples must say `INSUFFICIENT DATA`, not imply zero or success |
| L8 Execution / Canary | Route proven decisions to live markets | V2 OMS and reconciliation are the safest live path | V3 first describes intended orders in the V2 OMS vocabulary, then canaries one city/sleeve behind caps | Shadow execution adapter with no live order capability | Do not rewrite OMS before shadow decisions show durable edge |
| Cross-Cutting Observability | Make failures visible and reviewable | Health checks and operational reports exist, but V3 needs its own trace chain | Every V3 decision links source state, model lineage, market surface, payoff, and evaluation result | Daily shadow report with source lag, divergence, and reason-code counts | Do not let warning-only telemetry become ignored noise |
| Model Observatory | Make model quality visually inspectable | Prototype skeleton exists outside runtime code; current docs capture required views | Dashboard over persisted evaluation artifacts: baseline ladder, calibration, residuals, feature stability, bucket edge, regime performance | `docs/V3_MODEL_OBSERVATORY.md` | Do not let frontend mock data become promotion evidence |

---

## Canonical V3 Objects

| Object | Responsibility | Must Include |
|---|---|---|
| `ForecastDistribution` | Weather belief for one city/date/horizon | model version, calibration version, cutoff time, CDF/quantiles, bucket probabilities |
| `MarketSurface` | Executable market state | YES/NO bid/ask, spread, depth, token IDs, tick size, timestamp, source sequence |
| `PayoffVector` | Outcome-dependent P&L for candidate portfolio | payoff by resolved bucket, worst case, expected value, cost, max exposure |
| `MarketDecision` | Final trade/pass decision | forecast, market surface, selected orders, reason codes, constraints, model lineage |
| `ShadowDecision` | Non-live decision record | simulated fill price, V2 actual decision, outcome, evaluation status |
| `EvaluationRun` | Reproducible scoring batch | same-key policy, score window, resolver, model versions, metrics by slice |

Minimal `MarketDecision` shape:

```python
@dataclass(frozen=True)
class MarketDecision:
    market_id: str
    market_key: str
    city: str
    market_date: date
    horizon_hours: int
    decided_at: datetime
    data_cutoff_at: datetime
    forecast_distribution_id: str
    market_surface_id: str
    bucket_probabilities: dict[str, float]
    candidate_orders: tuple[CandidateOrder, ...]
    selected_orders: tuple[CandidateOrder, ...]
    payoff_vector: PayoffVector
    decision: Literal["trade", "pass"]
    reason_codes: tuple[str, ...]
    model_version_ids: tuple[str, ...]
    calibration_version_ids: tuple[str, ...]
```

---

## Target Package Shape

The V3 package should begin narrow. Add infrastructure only when the preceding layer is proven.

```text
weather_quant/
  contracts.py
  core/
    time.py
    temperature.py
    config.py
    ids.py
    logging.py
    types.py
  data/
    base.py
    sqlite_readers.py
    market_identity.py
    resolution_sources.py
  features/
    cutoff.py
    assembly.py
    weather.py
  models/
    base.py
    climatology.py
    nwp_raw.py
    ols_mos.py
    xgb_shadow.py
    calibration.py
    registry.py
  markets/
    polymarket.py
    surface.py
    buckets.py
  decision/
    payoff.py
    policy.py
    decision.py
    replay.py
  evaluation/
    same_key.py
    metrics.py
    reports.py
  execution/
    adapter.py
    clob_shadow.py
  obs/
    audit.py
    drift.py
```

Initial package rules:

| Rule | Reason |
|---|---|
| V3 starts read-only against current data | Avoid migration risk while proving design |
| V3 writes only shadow/evaluation artifacts at first | No live routing or sizing impact |
| V3 uses current V2 CLOB/OMS as reference, not replacement | Execution safety remains with the proven path |
| Pydantic validates human-scale boundary payloads | Describe data shape for decisions, replays, reports, registry rows, and handoffs without taxing hot loops |
| Use lighter dataclasses/plain structures inside math-heavy internals | Avoid validation overhead where inputs are already trusted |
| Do not import `weather_quant` from V2 runtime modules yet | Keeps V3 contracts isolated from live trading until an adapter phase is approved |
| Every boundary has typed inputs and explicit failure modes | Prevent silent drift and reconstruction bugs |
| Every model output carries lineage | Makes future comparisons reproducible |

---

## Refactor Phases

### Phase 0 - Freeze The Current Contract

Developer handoff: `docs/V3_PHASE0_IMPLEMENTATION_PLAN.md`.

Frozen contract output: `docs/V3_PHASE0_CONTRACT_FREEZE.md`.

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 0.1 | Current data inventory | SQLite tables, row counts, key columns, and current source roles documented | Row-count script or report exists |
| 0.2 | Current live product manifest | OLS INTL D-1 sleeves and exclusions are explicit | No ambiguity between live, dry, shadow, and legacy |
| 0.3 | Current evidence map | Latest PF, XGB, D-2, and NWP candidate artifacts listed | Report links and dates are captured |
| 0.4 | V3 non-goals | No live routing, no OMS rewrite, no storage deletion in early phase | Review gate accepted |

### Phase 1 - Package Skeleton And Core Types

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 1.1 | `weather_quant/` package skeleton | Imports cleanly without side effects | `pytest` focused package smoke |
| 1.1a | Pydantic contract layer | Human-scale forecast, surface, payoff, decision, and order-intent payloads validate invariants | Contract unit tests pass and V2 imports remain untouched |
| 1.2 | Core time utilities | UTC and station-local day boundaries are explicit | DST tests for spring/fall transitions |
| 1.3 | Temperature and bucket utilities | C/F conversion, WU rounding, and bucket mapping are canonical | Boundary tests for bucket edges |
| 1.4 | Shared IDs and types | Market, station, model, and decision IDs are stable | Serialization round-trip tests |

### Phase 2 - Read-Only Adapters Over Existing Data

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 2.1 | Weather data readers | Current WU, NWP, station, and forecast rows are accessible via typed interfaces | Row-count parity vs current DB |
| 2.2 | Market data readers | Markets, token IDs, books, snapshots, and resolved buckets are readable | Sample-key parity vs V2 queries |
| 2.3 | Signal/order/position readers | V2 actual decisions can be replayed and compared | Signal-to-order-to-position trace sample passes |
| 2.4 | Source-role validation | WU cannot be requested as a live feature | Tests reject invalid source role |

### Phase 3 - MarketDecision And Payoff Kernel

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 3.1 | `MarketSurface` | Executable YES/NO bid/ask/depth is represented per bucket | Reject stale/missing/inverted books |
| 3.2 | `PayoffVector` | Candidate portfolios produce P&L by resolved bucket | Unit tests for YES, NO, multi-bucket portfolios |
| 3.3 | `MarketDecision` | Trade/pass records include reason codes and lineage | Serialization and invariants pass |
| 3.4 | Decision policy v0 | Replays current OLS threshold behavior as a baseline policy | V2 parity report generated |

### Phase 4 - Historical Replay And Same-Key Evaluation

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 4.1 | Replay engine | Can replay historical markets without placing orders | Deterministic replay from fixed date window |
| 4.2 | Same-key matcher | Model/policy comparisons require identical keys | Empty matches report insufficient data, not zero performance |
| 4.3 | V2 parity report | V3 can explain V2 decisions and divergences | Divergence categories are actionable |
| 4.4 | Evaluation ledger | PF, P&L, Brier, CRPS, BSS, coverage, and win rate are persisted by slice | Segment-grade gating enforced |

### Phase 4.5 - Model Backtest And Training Process

This is first-class work, not a side report. A cleaner system that cannot tell whether a model is good, lucky, leaked, or trading into bad prices is still a bad system.

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 4.5.1 | Frozen feature dataset builder | Feature matrices, labels, market keys, cutoff timestamps, and availability flags are written to immutable Parquet/DuckDB artifacts | Rebuild produces identical hashes for unchanged inputs |
| 4.5.2 | Walk-forward model backtest | Rolling-origin train/eval windows score models only on future dates | Fixture proves no random-split or future-label leakage |
| 4.5.3 | Model-only scoring | MAE, RMSE, bias, CRPS, Brier, log loss, and ECE are reported by city, lead, bucket, region, and regime | Same input set used for every model in a comparison |
| 4.5.4 | Market-aware strategy replay | Model probabilities flow through `MarketSurface`, `PayoffVector`, and `MarketDecision` using conservative executable prices | No terminal/resolved price contamination |
| 4.5.5 | Training speed profile | XGB data prep, feature build, and fit time are measured separately | Any multi-day XGB run is treated as a bug until the bottleneck is isolated |
| 4.5.6 | Backtest registry | Each run records model version, feature spec hash, train/eval windows, cutoff policy, code version, metrics, and artifacts | MLflow and internal registry references are present |

### Phase 5 - Weather Engine Baseline Ladder

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 5.1 | Climatology baseline | Seasonal historical baseline per city/date | Beats naive global mean |
| 5.2 | NWP raw baseline | Raw/consensus forecast distribution per lead | Cutoff policy enforced |
| 5.3 | OLS-MOS baseline | OLS/Ridge trained as model output statistics correction | Same-key comparison against current OLS |
| 5.4 | Calibration layer | Raw and calibrated bucket probabilities are separated | Calibration reduces ECE without lookahead |
| 5.5 | Baseline ladder report | Each model must beat simpler baselines before promotion | CRPS/Brier/BSS table generated |

### Phase 6 - Shadow Challengers

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 6.1 | XGB shadow adapter | Current XGB predictions and feature lineage can be scored | Lead-aware drift caveat is tested or explicitly blocked |
| 6.2 | CatBoost shadow model | Produces quantile/bucket predictions without live routing | Same feature cutoff contract as OLS/XGB |
| 6.3 | LightGBM shadow model | Produces benchmark challenger predictions | Same-key evaluator includes it |
| 6.4 | Challenger report | OLS vs XGB vs CatBoost vs LightGBM by city/lead/side | Promotion table refuses insufficient data |

### Phase 7 - Shadow Decision Loop

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 7.1 | Scheduled shadow decisions | V3 emits decisions for live markets without orders | No CLOB order method is callable from shadow path |
| 7.2 | V2 comparison | Each shadow decision records the V2 actual decision if present | Divergence report is generated daily |
| 7.3 | Shadow P&L | Simulated fills use explicit conservative assumptions | No terminal/resolved price contamination |
| 7.4 | Governance report | Candidate sleeves are ranked by same-key economics | PF gate and sample gate applied |

### Phase 8 - Valkey Hot Cache And Resilience Contract

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 8.1 | Valkey key contract | Every V3 hot key has namespace, owner, readers, TTL, durable source, schema version, and codec | Codec round-trip and stale-key tests pass |
| 8.2 | Current Redis classification | Existing `pm:*` keys are classified as keep, rename/retype, replace with durable storage, or legacy V2 only | No unowned live key families remain |
| 8.3 | Hot-to-durable BBO sink | Websocket BBO writes Valkey immediately and persists selected/sampled history asynchronously | Sink lag and dropped-event metrics exist |
| 8.4 | Stream failure policy | Critical streams have retry/dead-letter counters; noncritical ACK-on-error is explicit | Handler failure fixture does not silently lose critical events |
| 8.5 | Recovery gate | Boot blocks live orders until machine, service, DB, Valkey, CLOB, model, source, and risk checks pass | Stale Valkey, stale BBO, duplicate process, and CLOB-down simulations block live |

### Phase 9 - Postgres Storage Approval Phase

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 9.1 | Schema from proven objects | Tables reflect `MarketDecision`, `PayoffVector`, forecast distributions, market surfaces, orders, fills, outcomes, evaluations, and lineage | Alembic migration smoke passes |
| 9.2 | Idempotent writes | Natural unique keys and `ON CONFLICT` make backfills and retries safe | Idempotent re-run leaves row counts/checksums stable |
| 9.3 | Transaction policy | No HTTP/CLOB calls occur inside DB transactions | Code review checklist and tests enforce separation |
| 9.4 | Concurrency policy | Order intent/event pattern survives crashes between DB write and CLOB API call | Partial-submit recovery fixture passes |
| 9.5 | Retention and partitioning | BBO, depth, raw snapshots, and raw responses are partitioned or archived; long-lived decisions/fills/outcomes/evals remain queryable | Hot retention, rollup, and Parquet archive tests pass |
| 9.6 | Backup and restore | Nightly dump, off-machine copy, daily/weekly/monthly retention, and restore drill are documented and tested | Restore drill produces queryable DB |
| 9.7 | Cutover parity | SQLite remains fallback until row-count, checksum, report, and replay parity are durable | Read-cutover report is accepted |

### Phase 10 - Orchestration And Observability

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 10.1 | Scheduled flows | Ingestion, replay, training, evaluation, and reporting have explicit cadence | Manual run and scheduled run both pass |
| 10.2 | Drift reports | Source, feature, prediction, resolved performance, baseline-gap, execution, market, and system drift are visible | Drift thresholds emit warnings, not silent failures |
| 10.3 | Model observatory | Model-only and market-aware metrics are visually inspectable by city, lead, model, bucket, side, and regime | Dashboard reads persisted evaluation artifacts and displays sample-size warnings |
| 10.4 | Ops dashboard/API | V3 shadow state is inspectable without touching V2 live state | Health endpoint reports source lag and last shadow run |
| 10.5 | CI/CD guardrails | PR CI is green before merge; production deploys only merged code; no prod secrets in PR jobs | Protected main and Docker service smoke pass |

### Phase 11 - Execution Adapter And Canary Cutover

| Step | Deliverable | Done When | Tests / Checks |
|---|---|---|---|
| 11.1 | Execution adapter wrapper | V3 can describe intended orders in the current OMS vocabulary | No live order is placed in dry/shadow mode |
| 11.2 | Preflight and reconcile parity | CLOB-first rules remain source of truth | Startup reconcile and order preflight pass |
| 11.3 | One-city canary | A single low-risk city/sleeve can route only after evidence gate | Kill switch and cap verified |
| 11.4 | Expansion gate | Additional cities only after canary evidence | Same-key PF and live-integrity checks pass |

---

## First Implementation Sprint

The first sprint should be small and boring. It should prove the new abstraction can replay the current system before adding new infrastructure.

| Order | Story | Acceptance Criteria | Error Handling |
|---|---|---|---|
| 1 | Package skeleton | `weather_quant/` imports cleanly; core config/time/temp/type modules exist; no side effects at import | Bad config raises clear validation error |
| 2 | Existing-data read adapters | Can read current market, weather, model, signal, and position rows through typed interfaces | Missing table or malformed row reports source/table/key |
| 3 | Market identity and bucket contract | City/date/bucket/token mapping is canonical for Polymarket highest-temperature markets | Unknown bucket or token mismatch blocks replay row |
| 4 | Market surface | Build executable bid/ask/depth snapshot for a market/bucket/side | Stale, crossed, or missing book produces pass reason, not fake edge |
| 5 | Payoff vector | Compute outcome P&L for candidate YES/NO portfolios across all buckets | Probabilities that do not sum to 1.0 raise or reject decision |
| 6 | MarketDecision replay v0 | Replays current OLS-like policy and records trade/pass reason | No lookahead or terminal price fields allowed in replay input |
| 7 | V2 parity report | Shows where V3 agrees/diverges from V2 decisions | Empty matched sample is `INSUFFICIENT DATA` |

Stop after this sprint and review the output. If V3 cannot explain the current system, do not proceed to Postgres, Prefect, or new GBMs.

---

## Validation Gates

| Gate | Required Before |
|---|---|
| Core type tests pass | Any replay work |
| Row-count parity for read adapters | Any evaluation claim |
| Forecast cutoff proof | Any model comparison |
| Frozen feature dataset hash | Any repeated model backtest claim |
| Walk-forward backtest fixtures pass | Any challenger model claim |
| Bucket probabilities sum to 1.0 | Any decision record |
| Executable price source is documented | Any P&L or EV claim |
| Same-key evaluator passes fixtures | Any challenger model claim |
| Segment-grade sample is met | Any candidate sleeve recommendation |
| V2 parity report exists | Any shadow trading loop |
| Valkey hot-cache contract and hydration checks pass | Any V3 hot-path dependency |
| Recovery gate passes | Any auto-live after reboot |
| Postgres approval gates pass | Any live read cutover to Postgres |
| 14+ days shadow evidence | Any live canary |
| CLOB preflight and reconcile pass | Any live order path |

---

## Metrics To Report

Report model quality and trading quality separately.

| Metric Family | Metrics | Use |
|---|---|---|
| Weather accuracy | MAE, RMSE, bias, CRPS, PIT | Does the weather engine understand the target? |
| Probability quality | Brier, log loss, ECE, calibration curve | Are bucket probabilities reliable? |
| Market-relative quality | BSS vs market, edge calibration, coverage | Does the model beat market-implied probabilities? |
| Trading economics | P&L, PF, WR, ROI, expectancy, max drawdown | Does the strategy make money? |
| Execution quality | fill rate, slippage, rejection rate, adverse selection | Is theoretical edge executable? |
| Governance | sample count, resolved dates, same-key coverage | Is the conclusion mature enough to act on? |

---

## What Not To Do Yet

| Do Not | Until |
|---|---|
| Replace OLS broadly with XGB/CatBoost/LightGBM | A challenger repeatedly beats OLS on same keys and clears PF gates |
| Migrate live reads to Postgres | V3 decision/replay objects are proven and schema is stable |
| Delete SQLite files or split DB helpers | Restore drills and replay parity are durable |
| Rewrite OMS | V3 decision layer has live canary evidence and an adapter contract |
| Use Kelly sizing live | Payoff vectors, uncertainty, and caps are stable under shadow evidence |
| Treat Valkey as canonical storage | Never. It is hot, fast, and rehydratable |
| Run production from unmerged code | Never. Production deploys only merged, tested code |
| Trust a slow XGB training result | Training/data-prep profile explains runtime and same-key backtests pass |
| Trade conflict rows | Conflict evidence turns positive with segment-grade support |
| Use WU as live feature | Never. WU is resolver/label only |
| Use terminal prices as entry prices | Never for model-vs-market or strategy replay |

---

## Cutover Policy

V3 cutover is evidence-gated, not calendar-gated.

| Stage | Requirement |
|---|---|
| Shadow only | V3 can replay V2 and explain divergences |
| Canary candidate | Same-key positive P&L and `PF >= 1.5` with segment-grade sample |
| One-city live canary | Live-integrity validators pass; cap, dedup, and kill switch are verified |
| Expand city count | Canary remains positive and no execution regressions appear |
| Retire V2 path | V3 has durable live evidence, replay parity, restore drills, and complete docs |

---

## Working Cadence

| Cadence | Work |
|---|---|
| Daily | Source lag, live integrity, shadow decision coverage, V2/V3 divergence, active risk |
| Weekly | Same-key model comparison, model backtest review, D-2 canary evidence, challenger trend rollup |
| Monthly | Root-file cleanup, dead-code scan, schema drift, model promotion review |
| Incident-driven | Reconcile CLOB state, classify root cause, add test or guard, update docs |

---

## Source Of Truth Links

| Document / Artifact | Role |
|---|---|
| `docs/ARCHITECTURE_V3.md` | Standalone V3 architecture across storage, Valkey, model governance, decision kernel, execution adapter, and resilience |
| `docs/ARCHITECTURE_V2.md` | Current live architecture and CLOB-first execution constraints |
| `docs/V3_HOT_CACHE_CONTRACT.md` | Valkey-compatible hot-cache ownership, TTL, codec, hydration, and stream contract |
| `docs/V3_POSTGRES_APPROVAL.md` | Postgres migration, retention, backup, restore, rollback, and cutover gates |
| `docs/V3_RESILIENCE_RUNBOOK.md` | Boot/recovery gate and safe-mode contract |
| `docs/V3_MODEL_GOVERNANCE.md` | MLflow/internal registry split, drift taxonomy, and promotion gates |
| `docs/V3_MODEL_OBSERVATORY.md` | Future visual dashboard for model performance, calibration, residuals, feature stability, market edge, and regimes |
| `docs/V3_TRAINING_BACKTEST_PLAN.md` | Frozen datasets, walk-forward model backtests, strategy replay, and training-speed plan |
| `docs/PF_1_5_MODEL_ONBOARDING.md` | Current model onboarding and PF gate posture |
| `docs/WAVE10_DESIGN.md` | Model lineage and same-key evaluation registry design |
| `docs/STORIES.md` | Active implementation history and governance context |
| `reports/baseline_v2_gate_review_20260427_224520.md` | Current D-2 OLS/NWP and NWP-only NO candidate evidence |
| `reports/xgb_ols_post_epoch_20260423_043217.md` | Latest checked-in XGB vs OLS post-epoch comparison evidence |

---

## Bottom Line

The refactor should not be a prettier rewrite of the same signal-threshold machine.

V3 should make the trading question explicit: forecast distribution, executable market prices, payoff vector, decision reason, and same-key evaluation. Once that kernel works against existing data, infrastructure migration and additional models become much safer and much more useful.
