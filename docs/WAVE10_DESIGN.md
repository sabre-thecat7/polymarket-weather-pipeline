# Wave 10 Design: Market-Aware Model Lineage Registry

> **Status**: Implementation - Story 31 Chunk 1 complete; Wave 10 implementation verification active
> **Created**: 2026-04-26
> **Scope**: Metadata-only model lineage registry for reproducible model comparison. No live routing, sizing, or trading behavior changes.

---

## Problem Statement

Current model state is good enough to serve predictions, but not good enough to answer historical model-governance questions cleanly.

V3 keeps the internal registry as the market-lineage source of truth and adds MLflow as the lightweight experiment/artifact tracker where useful. MLflow should not become the live serving source or the domain authority for market keys, bucket schema, resolver, cutoff policy, payoff vectors, or promotion gates. See `docs/V3_MODEL_GOVERNANCE.md`.

| What | Why | How |
|---|---|---|
| `calibration_state` stores current ordinary least squares / Ridge serving state | It is overwritten per city, so it does not preserve the exact model, features, calibration, code, or data window that produced older signals | Keep `calibration_state` as serving state and add a separate lineage registry that records immutable metadata for each model version |
| `xgb_calibration_state` stores current XGBoost shadow model state | It supports loading XGBoost, but it is not enough for same-key challenger comparisons over time | Register XGBoost model versions and evaluations without changing its shadow-only role |
| `v2/model_registry.py` handles runtime model routing | Runtime routing answers "which model should signal now," not "which artifact and feature set produced this forecast" | Leave runtime routing intact and create a separate lineage registry for artifact, feature, calibration, and evaluation history |
| Reports compare models after the fact | Without versioned feature specifications and entity profiles, comparisons can mix model changes, city mapping changes, target definitions, and market contract changes | Require every evaluation run to carry market key, entity profile version, feature specification version, model version, calibration version, and same-key scoring definition |
| Current work is for Polymarket Weather Highest Temperature | Future markets may have different targets, resolvers, entity keys, contracts, units, and scoring keys | Put market-specific assumptions in adapters; keep the registry core generic |

---

## Current Market Scope

The first adapter is intentionally specific:

| Field | Current Value | Registry Meaning |
|---|---|---|
| Platform | `polymarket` | Trading venue and market data source |
| Domain | `weather` | Domain family for adapters and target extraction |
| Market type | `highest_temperature` | Contract type and resolution semantics |
| Market key | `polymarket.weather.highest_temperature` | Stable namespace for registry rows |
| Resolver | Weather Underground | Source used for final actual temperature |
| Target variable | Daily maximum temperature | Forecast target being learned |
| Entity | City plus station plus timezone plus unit | Versioned profile; not just city name |
| Contract schema | Temperature bucket contracts | Bucket parsing and probability target |
| Current champion | Ordinary least squares / Ridge | Production baseline for comparison |
| Current challengers | XGBoost, future CatBoost, future LightGBM | Shadow/research unless promoted by governance |

---

## Goals And Non-Goals

### Goals

| What | Why | How |
|---|---|---|
| Preserve model lineage | We need to know which model existed at each point in time | Store immutable model-version metadata with artifact hashes, feature-spec hashes, training window, code version, and publish status |
| Preserve feature lineage | Ordinary least squares, XGBoost, CatBoost, and LightGBM will use different feature sets | Store feature specification versions separately from model versions |
| Preserve market/entity lineage | City station changes, timezone changes, unit changes, and bucket schema changes can alter model results | Store market spec and entity profile versions, then reference them from every model version and evaluation |
| Enable same-key comparisons | Challenger models are useful only if compared on identical city/date/bucket/side/lead keys | Store evaluation runs with explicit same-key rules and per-slice metrics |
| Keep live system safe | Registry should not change trading while being introduced | Phase 1 writes metadata only; no signal routing, sizing, or OMS path reads the registry |

### Non-Goals For Phase 1

| What | Why | How |
|---|---|---|
| Replacing `calibration_state` | Serving state already works and is wired through Redis | Keep serving state unchanged; registry references snapshots but does not serve predictions |
| Promoting XGBoost, CatBoost, or LightGBM | Model promotion requires evidence, not schema | Registry records challenger evidence; governance decides promotion later |
| Adding new model algorithms | The immediate missing layer is lineage, not another estimator | Register current ordinary least squares / Ridge first, then attach challengers |
| Reworking live signal routing | This is high-risk and not required for lineage | Runtime `v2/model_registry.py` remains the active routing source |
| Storing large binary artifacts in SQLite | It will bloat the trading DB and slow maintenance | Store metadata, paths, and hashes in SQLite; keep artifacts in files or existing state stores |

---

## Architecture

### Boundary

```
Market adapters        -> market/entity/contract/target metadata
Feature specs          -> stable feature definitions and hashes
Model versions         -> trained artifact metadata and publish state
Calibration versions   -> post-model probability and bias calibration metadata
Evaluation runs        -> same-key metrics and model-vs-model evidence

Runtime serving state   remains calibration_state, xgb_calibration_state, Redis, and v2/model_registry.py
Live execution          remains signal_engine -> OMS -> CLOB
```

### Registry Tables

| Table | What | Why | How |
|---|---|---|---|
| `model_market_specs` | Versioned market definitions | Separates generic registry from Polymarket Weather assumptions | Store `market_key`, platform, domain, market type, resolver, target variable, contract schema, spec JSON, and spec hash |
| `model_entity_profiles` | Versioned city/station/timezone/unit profiles | City names alone are not stable enough for modeling | Store `market_key`, `entity_key`, station id, timezone, unit, bucket schema, active dates, profile JSON, and profile hash |
| `model_feature_specs` | Versioned feature definitions | A model version is not reproducible without knowing exact inputs and transformations | Store model family, market key, feature list, transformations, forecast-model inclusion/exclusion rules, data cutoff policy, spec JSON, and spec hash |
| `model_training_runs` | Training attempt metadata | Candidate, retained, and failed runs need audit trail, not only published winners | Store run id, model family, market key, entity key, training window, code version, data snapshot signature, status, and diagnostics JSON |
| `model_versions` | Immutable trained model metadata | This is the central artifact identity used in comparisons | Store model version id, training run id, feature spec hash, entity profile hash, artifact URI, artifact hash, created time, publish status, and serving row reference |
| `model_calibration_versions` | Calibration layer metadata | Probability quality depends on sigma, isotonic, bias, residual, and bucket calibration layers | Store calibration kind, model version id, scope, parameters JSON, parameter hash, training window, and status |
| `model_evaluation_runs` | Evaluation batch metadata | We need to know exactly what was scored, when, and under what same-key policy | Store evaluation run id, market key, score window, resolution source, same-key policy hash, created time, and notes |
| `model_evaluation_slices` | Aggregated metrics by model and segment | Comparisons need city, lead, side, tier, and source slices, not only global averages | Store run id, model version id, segment keys, counts, MAE, bias, RMSE, Brier, log loss, P&L, profit factor, win rate, and coverage |
| `model_prediction_lineage` | Optional later signal-level lineage | Exact signal-to-model traceability is useful but touches runtime writes | Defer until after metadata registry is stable; add prediction ids and references from `v2_signals` only in a later story |

### Naming Principles

| What | Why | How |
|---|---|---|
| Use `model_*` table prefix | Avoid collisions with existing serving tables | New lineage tables live in `trading.db` beside current model state |
| Use stable natural keys plus hashes | Human-readable names are useful, but hashes detect silent drift | Store both names like `ols_ridge_v1` and content hashes of JSON specs |
| Keep market keys explicit | Future markets should not inherit weather assumptions accidentally | Every model, feature, calibration, and evaluation row references `market_key` |
| Treat entity profiles as versioned | City/station corrections can invalidate old comparisons | Model versions reference profile hashes, not only city strings |

---

## Market Adapter Design

Adapters translate market-specific facts into generic registry records.

| Adapter Responsibility | Current Weather Highest Temperature Implementation | Future-Market Reason |
|---|---|---|
| Market identity | Emits `polymarket.weather.highest_temperature` | New market types get their own keys without schema changes |
| Target definition | Daily maximum temperature from Weather Underground | Other markets may resolve by rainfall, snowfall, wind, sports outcome, election result, or binary event |
| Entity profile | City, station id, timezone, local calendar date, temperature unit | Other markets may use teams, candidates, assets, countries, venues, or instruments |
| Contract parser | Temperature bucket labels and YES/NO token structure | Other markets may use ranges, thresholds, binary outcomes, spreads, or categorical winners |
| Feature cutoff policy | Forecasts available before signal time by model run and lead | Other markets need different information-availability rules |
| Scoring key | City, market date, bucket, side, lead, market key | Same-key scoring must adapt to each market's contract identity |

The registry core should never know what Weather Underground is. It only stores the adapter's declared resolver, target, entity profile, contract schema, and hashes.

---

## Same-Key Evaluation Contract

Same-key evaluation is the rule that prevents fake model improvement.

| What | Why | How |
|---|---|---|
| Market key must match | Highest temperature and future market types are different prediction problems | Compare only rows with the same `market_key` unless a report explicitly says it is cross-market |
| Entity profile version must match | A city station or timezone change can move the target | Compare only rows with the same entity profile hash |
| Resolution source must match | Weather Underground and another weather source may disagree | Store resolver in market spec and evaluation run |
| Target date and contract key must match | P&L and hit rate depend on the exact bucket and side | Score on city, market date, bucket, side, lead, and market key for current market |
| Feature cutoff must be declared | A challenger can cheat if it sees later forecasts or actuals | Store feature cutoff policy hash in feature spec and evaluation run |
| Calibration version must be explicit | Raw model and calibrated probabilities answer different questions | Report model-only metrics and calibrated-probability metrics separately when needed |

---

## Phase Plan

| Phase | What | Why | How |
|---|---|---|---|
| 0 | Approve this design | Schema shape affects future model governance | Review scope, table set, adapter boundary, and first market key |
| 1 | Add metadata-only schema | Create the registry without touching live serving | Add idempotent schema creation for `model_*` tables in `trading.db`; unit-test table creation and unique constraints |
| 2 | Register current ordinary least squares / Ridge baseline | Freeze the champion baseline before tuning | Create a script or trainer hook that snapshots current `calibration_state` metadata into model versions and calibration versions |
| 3 | Register feature specs | Make ordinary least squares, XGBoost, CatBoost, and LightGBM comparable by declared inputs | Store `ols_ridge_baseline_v1` first; add XGBoost feature spec next; CatBoost/LightGBM specs remain pending until implementation |
| 4 | Add same-key evaluation ledger | Make model-vs-model claims reproducible | Persist evaluation run metadata and aggregate slices for OLS vs challenger reports |
| 5 | Add trainer/publish hooks | Avoid manual registry drift | On candidate report generation, record training run and model version metadata without changing publish decisions |
| 6 | Add optional signal-level lineage | Trace live signals to exact model and calibration versions | Add prediction lineage identifiers only after phases 1-5 are stable |

---

## Proposed Stories

### Story 27: Registry Schema Foundation

As the model governance owner, I want a metadata-only lineage schema so that model, feature, calibration, market, and evaluation records can be stored without affecting live trading.

Acceptance criteria:
- Idempotent schema creation for `model_*` tables in `trading.db`
- Unique constraints prevent duplicate specs with the same natural key and hash
- Existing serving tables keep working unchanged
- No runtime signal routing, OMS, sizing, or Redis path reads from the new registry

Error handling:
- Existing partial schema should migrate forward safely or fail loudly before writes
- Invalid JSON metadata should be rejected before insert
- Duplicate insert of the same spec should be idempotent

### Story 28: Ordinary Least Squares / Ridge Baseline Snapshot

As the model governance owner, I want the current production ordinary least squares / Ridge baseline registered as `baseline_v1` so that future tuning and challengers compare against a stable incumbent.

Acceptance criteria:
- Every current city model in `calibration_state` gets a model-version record
- Associated feature spec, market spec, entity profile, and calibration records are created or reused
- Snapshot is repeatable without creating duplicate versions for unchanged content
- Snapshot does not alter `calibration_state` or Redis serving state

Error handling:
- Missing or malformed serving rows are reported per city and do not silently create incomplete versions
- Missing city metadata blocks that city's registry entry with a clear reason

### Story 29: Same-Key Evaluation Ledger

As a model evaluator, I want same-key evaluation runs persisted so that ordinary least squares / Ridge, XGBoost, CatBoost, and LightGBM can be compared on identical market keys.

Acceptance criteria:
- Evaluation runs store market key, date window, same-key policy, and resolver
- Evaluation slices store metrics by city, lead, side, tier, signal source, and model family
- Reports can identify whether a metric is model-only, calibrated-probability, or trading-P&L based
- Challenger rows can be present without promotion to primary routing

Error handling:
- Empty matched-key sets render as insufficient data, not zero performance
- Mixed market keys or mixed entity profile hashes are rejected unless explicitly declared as a cross-market report

### Story 30: Trainer And Publish Metadata Hook

As the model trainer owner, I want each candidate and publish decision to write lineage metadata so that retained, failed, and published models all have an audit trail.

Acceptance criteria:
- Candidate training runs record training window, feature spec, code version, selector decision, audit result, and retain reason
- Published versions link to serving state references
- Audit failures are represented as retained/failed metadata, not lost
- Current publish decisions remain unchanged

Error handling:
- Registry write failure should not silently publish without a warning
- A safe mode can skip registry writes if the registry is unavailable while preserving existing training behavior

### Story 31: Prediction Lineage Identifiers

As a live-signal auditor, I want signals to reference the model and calibration versions that generated them so that later P&L and accuracy reviews can trace exact prediction provenance.

Acceptance criteria:
- `v2_signals` or a sidecar ledger records model version and calibration version identifiers
- Existing historical signals remain readable without lineage ids
- Signal generation remains backward-compatible if lineage lookup is unavailable
- Daily validators can group performance by model version once data accumulates

Error handling:
- Missing lineage id on a live signal is a warning, not an execution halt, during rollout
- Unknown model version ids are flagged in validators

---

## Test Evaluation

| Function/Path | Discovery | Cost | Decision | Reason |
|---|---|---|---|---|
| Schema creation | Immediate | Low | UNIT TEST | Wrong schema blocks all registry use |
| Unique constraints and idempotent upsert | Immediate | Low | UNIT TEST | Duplicate versions would corrupt comparisons |
| JSON hash stability | Days | Medium | UNIT TEST | Hash drift breaks reproducibility and duplicate detection |
| Market adapter output for current market | Immediate | Medium | UNIT TEST | Wrong market/entity metadata poisons every model version |
| Ordinary least squares baseline snapshot | Immediate | Medium | UNIT TEST plus dry-run smoke | First production baseline must be repeatable and non-invasive |
| Same-key evaluation matching | Days | Money | UNIT TEST plus fixture integration | Wrong matching creates false model-performance claims |
| Trainer hook write path | Hours | Medium | UNIT TEST | Publish metadata should be captured without changing publish decisions |
| Live routing unchanged | Immediate | Money | Manual smoke plus focused tests | Registry must not affect trading behavior in early phases |
| Prediction lineage rollout | Days | Money | Staged integration | Touches signal path and should come after metadata phases stabilize |

---

## Risks

| Risk | Severity | Why | Mitigation |
|---|---|---|---|
| Registry becomes weather-only | High | Future markets would inherit city/station assumptions | Keep weather-specific fields inside adapter JSON and entity profiles |
| Registry becomes a second serving source | High | Conflicting serving state can create live-trading risk | Phase 1-4 are read-only metadata; serving remains `calibration_state`, Redis, and runtime registry |
| Same-key rules are too loose | High | Challenger models could look better due to different samples | Require explicit same-key policy hash and reject mixed market/entity profiles |
| Artifact hashes are incomplete | Medium | Model versions may not be reproducible | Hash specs, metadata, and artifact files where available; record gaps as warnings |
| Table count adds complexity | Medium | Governance schema can become hard to maintain | Keep phase 1 schema minimal and add prediction-level lineage later |
| Existing docs have stale model-routing language | Medium | Architecture docs may imply XGBoost is primary internationally | Correct architecture wording in a separate docs update after this design is approved |

---

## Decisions Needed

| Decision | Recommended Answer | Why |
|---|---|---|
| First market key | `polymarket.weather.highest_temperature` | Specific enough for current contracts and generic enough for future adapter families |
| Registry phase mode | Tight mode | Schema and model-governance work should be reviewed in small chunks |
| Phase 1 behavior | Metadata-only and read-only | Prevents accidental live-routing or sizing impact |
| Baseline name | `ordinary_least_squares_ridge.baseline_v1` | Honest about Ridge regularization while preserving the ordinary least squares baseline role |
| Storage tier | `trading.db` | Model state, signals, and evaluations are trading/governance metadata |
| Architecture doc correction | Separate docs chunk | Existing docs have dirty local edits; avoid mixing unrelated changes into this design doc |

---

## Approval Gate

Proceed to implementation only after approving:

1. The market key and adapter boundary.
2. Metadata-only phase 1 scope.
3. The `model_*` table set.
4. Tight mode for the first implementation chunk.
5. Baseline naming as `ordinary_least_squares_ridge.baseline_v1`.

No code, migration, routing, sizing, or trainer behavior should change before this gate is approved.

---

## Implementation Notes

### Story 27 Chunk 1 - Schema Foundation (2026-04-26)

Status: approved; Story 27 Chunk 2 followed after user approval.

| What | Why | How |
|---|---|---|
| Added metadata-only lineage schema module | Create the approved registry foundation without touching live routing or serving | Added `v2/model_lineage.py` with idempotent `model_*` table creation, canonical JSON hashing, JSON validation, and idempotent market/feature spec upserts |
| Added focused tests | Protect the silent-failure paths for schema creation, duplicate specs, and invalid JSON | Added `tests/test_model_lineage.py`; focused run passed with `--no-cov` |
| Deferred prediction lineage table | Signal-level lineage is a later story and should not touch runtime writes in Story 27 | The schema creates market, entity, feature, training, model, calibration, evaluation-run, and evaluation-slice tables only |

Verification:
- `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py -q --no-cov` -> passed (`8 passed`).

### Story 27 Chunk 2 - Current Market Adapter Spec (2026-04-27)

Status: approved; Story 27 Chunk 3 followed after user approval.

| What | Why | How |
|---|---|---|
| Added current market adapter metadata | Make the approved `polymarket.weather.highest_temperature` boundary executable before snapshotting model versions | Added `v2/model_lineage_markets.py` with the Highest Temperature market spec, same-key policy, feature-cutoff policy, and idempotent market-spec registration helper |
| Added focused adapter tests | Protect the market identity, resolver, target, contract schema, same-key fields, and canonical JSON behavior | Added `tests/test_model_lineage_markets.py` with direct spec assertions and idempotent registration coverage |
| Kept runtime isolated | The adapter is metadata-only and should not affect live trading | No imports or calls were added to signal routing, model serving, trainer, OMS, sizing, Redis, or runtime model registry paths |

Verification:
- `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py tests/test_model_lineage_markets.py -q --no-cov` -> passed (`11 passed`).

### Story 27 Chunk 3 - Entity Profile Registration (2026-04-27)

Status: approved; Story 27 Chunk 4 followed after user approval.

| What | Why | How |
|---|---|---|
| Added generic entity profile upsert | Baseline snapshots need stable city/station/timezone/unit profile ids before model versions can reference them | Added `upsert_entity_profile` to `v2/model_lineage.py` with JSON validation, canonical hashing, duplicate reuse, and database error logging |
| Added current market entity profile adapter | Keep Weather Underground city metadata out of the generic registry core while making current city configs registrable | Added Highest Temperature entity profile helpers in `v2/model_lineage_markets.py` for single-city and bulk registration from config-compatible mappings |
| Added validation for unsafe metadata | Missing city fields or unsupported temperature units should fail before incomplete profiles reach the registry | Adapter raises `ValueError` for missing `lat`, `lon`, `tz`, `temperature_unit`, `primary_station`, or unsupported temperature units |
| Kept runtime isolated | Entity profiles are still metadata-only and must not alter live trading | No imports or calls were added to signal routing, model serving, trainer, OMS, sizing, Redis, or runtime model registry paths |

Verification:
- `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py tests/test_model_lineage_markets.py -q --no-cov` -> passed (`18 passed`).
- Regression: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_registry.py -q --no-cov` -> passed (`130 passed`).
- Smoke: in-memory registration of all current `config.CITIES` through `register_highest_temperature_entity_profiles` -> passed (`50` profiles, `50` rows).
- E2E: skipped for this chunk because it only adds metadata helper functions and no runtime path, CLI, trainer hook, or serving integration exists yet. Story 28 should add a snapshot dry-run smoke once these helpers are first wired into a registry-writing workflow.

### Story 27 Chunk 4 - Artifact Metadata Upserts (2026-04-27)

Status: approved; Story 28 Chunk 1 followed after user approval.

| What | Why | How |
|---|---|---|
| Added training-run metadata upsert | Baseline snapshots need a repeatable way to record training attempts before model versions reference them | Added `upsert_training_run` with diagnostics JSON validation, canonical storage, duplicate reuse, and conflict rejection for reused run ids |
| Added model-version metadata upsert | The registry needs immutable model-version rows with artifact and serving-state references before OLS/Ridge can be snapshotted | Added `upsert_model_version` with metadata hashing and explicit conflict rejection for reused version ids |
| Added calibration-version metadata upsert | Published model evidence needs calibration layer identity separate from raw model identity | Added `upsert_calibration_version` with canonical parameter hashing and duplicate-content reuse across equivalent calibration ids |
| Preserved runtime isolation | Artifact metadata helpers should prepare Story 28 without changing model serving | No imports or calls were added to signal routing, model serving, trainer, OMS, sizing, Redis, or runtime model registry paths |

Verification:
- `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py tests/test_model_lineage_markets.py -q --no-cov` -> passed (`24 passed`).
- Regression: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_registry.py -q --no-cov` -> passed (`130 passed`).
- E2E: skipped for this chunk because it only adds metadata helper functions and no runtime path, CLI, trainer hook, or serving integration exists yet. Story 28 should add a snapshot dry-run smoke when these helpers are first used against current serving rows.

### Story 28 Chunk 1 - OLS/Ridge Baseline Snapshot Dry Run (2026-04-27)

Status: approved; Story 28 Chunk 2 followed after user approval.

| What | Why | How |
|---|---|---|
| Added baseline feature spec | Story 28 needs a stable feature-spec record before model versions can reference the production incumbent | Added `ols_ridge_baseline_feature_spec` for the current Ridge serving contract, including forecast features, lead interactions, seasonal terms, model-bias debiasing, per-lead overrides, and serving-state fields |
| Added snapshot helper | Current `calibration_state` rows need deterministic lineage IDs, artifact hashes, and metadata records | Added `snapshot_ols_ridge_baseline`, which reads current serving rows, validates JSON state, computes artifact hashes, and can either dry-run or write market/entity/feature/training/model/calibration metadata |
| Added dry-run CLI | Operators need a non-invasive way to preview the baseline registry before writing metadata | Added `python -m scripts.snapshot_ols_baseline`, defaulting to dry-run; `--apply` is required for registry writes |
| Preserved serving isolation | Story 28 must not alter `calibration_state`, Redis, signal routing, OMS, sizing, or runtime model selection | The dry-run path performs no registry writes, and the apply path only writes `model_*` lineage tables through existing metadata helpers |

Verification:
- `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py tests/test_model_lineage_markets.py tests/test_model_lineage_baseline.py -q --no-cov` -> passed (`29 passed`).
- Dry-run smoke: `/Users/sabre/polymarket/.venv/bin/python -m scripts.snapshot_ols_baseline` -> passed (`50` serving rows, `50` planned, `0` registered, `0` skipped, `0` errors).
- Regression: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_registry.py -q --no-cov` -> passed (`130 passed`).
- Apply-to-live-DB: skipped in this chunk because the new CLI is write-capable but tight-mode review should approve the dry-run output before writing `baseline_v1` rows into the live `trading.db` lineage tables.

### Story 28 Chunk 2 - Apply OLS/Ridge Baseline Snapshot (2026-04-27)

Status: approved; Story 29 followed after user switched from tight mode to story-mode continuation.

| What | Why | How |
|---|---|---|
| Applied the baseline registry snapshot | Future challenger work needs the current production OLS/Ridge incumbent frozen in the lineage registry | Ran `python -m scripts.snapshot_ols_baseline --apply` against live `trading.db`; it registered all 50 current serving rows with no skips or errors |
| Verified idempotency | The snapshot must be safe to rerun without duplicate model or calibration rows | Re-ran the apply command; the second run again reported 50 registered, 0 skipped, and 0 errors while row counts stayed stable |
| Verified serving isolation | Metadata registration must not alter production serving state | Compared a full sorted `calibration_state` fingerprint before and after apply; the hash stayed unchanged (`a4855eb8f48ef1c7556a6a5673fb5c8d3f8dbe8d35a6b3a002eb9e0bc8e6e29e`) |
| Confirmed lineage table counts | The registry needs one shared market/feature spec and per-city model/calibration records | Live DB contains 1 market spec, 1 feature spec, 50 entity profiles, 50 training runs, 50 model versions, and 50 calibration versions |

Verification:
- Apply: `/Users/sabre/polymarket/.venv/bin/python -m scripts.snapshot_ols_baseline --apply` -> passed (`50` serving rows, `50` registered, `0` skipped, `0` errors).
- Idempotency apply: `/Users/sabre/polymarket/.venv/bin/python -m scripts.snapshot_ols_baseline --apply` -> passed (`50` serving rows, `50` registered, `0` skipped, `0` errors; row counts unchanged).
- Live DB smoke: `calibration_state` remained `50` rows with unchanged fingerprint; lineage counts are `1/50/1/50/50/50` for market/entity/feature/training/model/calibration tables.
- Focused lineage tests: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py tests/test_model_lineage_markets.py tests/test_model_lineage_baseline.py -q --no-cov` -> passed (`29 passed`).
- Regression: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_registry.py -q --no-cov` -> passed (`130 passed`).
- E2E: satisfied by the live DB apply + idempotency smoke for this metadata-only chunk; no runtime serving, OMS, sizing, Redis, trainer, or signal routing path was changed.

### Story 29 Chunk 1 - OLS Same-Key Evaluation Ledger (2026-04-27)

Status: complete; Story 30 followed in story-mode continuation.

| What | Why | How |
|---|---|---|
| Added evaluation-run and evaluation-slice upserts | Same-key model evidence needs a durable ledger, not only markdown reports | Added `upsert_evaluation_run` and `upsert_evaluation_slice` to `v2/model_lineage.py` with canonical JSON, hash stability, idempotent reuse, and conflict detection for metric drift |
| Added OLS baseline signal evaluator | The registered OLS/Ridge baseline needs scored evidence tied to concrete per-city model versions | Added `v2/model_lineage_evaluation.py`, which dedupes latest OLS signals by city/date/bucket/side/lead/source, joins WU actuals, computes BBO-adjusted P&L and Brier metrics, and writes per-city/lead/side/tier slices |
| Added operator CLI | Operators need a repeatable dry-run/apply path for the evaluation ledger | Added `python -m scripts.register_ols_evaluation`, defaulting to dry-run and requiring `--apply` for DB writes |
| Preserved serving isolation | Evaluation metadata should not change live model routing or execution | The new path reads `v2_signals`, `wu_daily`, and lineage tables, then writes only `model_evaluation_*` rows |

Verification:
- Focused tests: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage.py tests/test_model_lineage_markets.py tests/test_model_lineage_baseline.py tests/test_model_lineage_evaluation.py -q --no-cov` -> passed (`35 passed`).
- Dry-run smoke: `/Users/sabre/polymarket/.venv/bin/python -m scripts.register_ols_evaluation` -> passed (`37,514` signal rows, `8,754` deduped keys, `6,331` scored keys, `2,423` missing actual keys, `0` missing model keys, `356` planned slices).
- Apply smoke: `/Users/sabre/polymarket/.venv/bin/python -m scripts.register_ols_evaluation --apply` -> passed (`1` evaluation run, `356` registered slices).
- Idempotency smoke: second apply reused the same run id (`ols_baseline_signal_eval.2026-04-07.2026-04-24.0dcf893a2471`) and did not add duplicate rows.
- Live DB shape: `model_evaluation_runs=1`, `model_evaluation_slices=356`, `null_model_links=0`; slice keys by lead are D-0 `1,968`, D-1 `1,905`, D-2 `2,458`.
- E2E: satisfied by live DB dry-run/apply/idempotency smoke for the metadata-only ledger; no runtime serving, OMS, sizing, Redis, trainer, or signal routing path was changed.

### Story 30 Chunk 1 - OLS Trainer Metadata Hook (2026-04-27)

Status: complete; Story 31 followed in story-mode continuation.

| What | Why | How |
|---|---|---|
| Added a trainer lineage hook | Candidate, retained, failed, and published OLS/Ridge trainer outcomes need an audit trail beyond cycle reports | Added `v2/model_lineage_trainer.py`, which records trainer diagnostics into `model_training_runs` and, for published candidates, creates linked `model_versions` plus `model_calibration_versions` |
| Wired the hook into `_fit_city` | The trainer is the real publish decision point for current OLS/Ridge models | `v2/model_trainer.py` now calls the hook after audit failure, selector failure, fit failure, and successful publish; publish decisions and Redis/event behavior remain unchanged |
| Added best-effort safe mode | Registry problems should be visible but must not silently alter trainer behavior | Hook failures log a warning and preserve existing publish behavior; `MODEL_LINEAGE_TRAINER_HOOK=0` skips registry writes explicitly |
| Avoided runtime routing changes | Story 30 is metadata capture, not model promotion or serving migration | The hook writes only `model_*` lineage rows and keeps `calibration_state`, Redis model payloads, event bus publishing, and runtime model selection semantics unchanged |

Verification:
- Focused tests: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_lineage_trainer.py tests/test_v2.py::TestModelTrainer -q --no-cov` -> passed (`13 passed`).
- Diagnostics: new trainer-lineage module and focused tests report no editor diagnostics; `v2/model_trainer.py` still carries pre-existing broad-exception/protected-member diagnostics outside this Story 30 hook.
- E2E: not run against a live trainer cycle because that would retrain/publish models; focused tests cover the registry write path and existing trainer publish behavior. The next scheduled trainer cycle will write metadata best-effort unless `MODEL_LINEAGE_TRAINER_HOOK=0` is set.

### Story 31 Chunk 1 - Prediction Lineage Identifiers (2026-04-27)

Status: complete; Wave 10 final verification active.

| What | Why | How |
|---|---|---|
| Added nullable lineage columns to `v2_signals` | Future P&L and accuracy reviews need signal-to-model provenance without breaking historical reads | Added `model_version_id`, `calibration_version_id`, and `lineage_lookup_status` to the create/migration path |
| Added prediction lineage lookup | Signal writes should attach the current published model/calibration IDs when available | Added `v2/model_prediction_lineage.py`, resolving current OLS/Ridge lineage by city from published `model_versions` and active calibration rows |
| Wired signal inserts | New signals should carry provenance, but signal generation must remain backward-compatible | `_log_signals` now resolves lineage once per prediction and writes identifiers/status per row; lookup failures log a warning and continue inserting the signal |
| Fixed a signal test isolation bug | A focused regression touched the live DB because it mocked `sqlite3.connect` instead of the repo's connection helper | Updated the test to mock `v2.signal_engine.get_conn`; removed two exact test-shaped live rows created during verification |

Verification:
- Focused tests: `/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_model_prediction_lineage.py tests/test_v2.py::TestSignalEngine::test_log_signals_writes_to_db tests/test_v2.py::TestSignalEngine::test_log_signals_handles_db_connect_failure -q --no-cov` -> passed (`6 passed`).
- Live migration smoke: `v2_signals` has all three nullable lineage columns; current Singapore OLS lookup resolves to `ordinary_least_squares_ridge.singapore.baseline_v1` and its active baseline calibration.
- Live cleanup: removed two exact test-shaped rows (`NYC`, `2026-03-12`, bucket `54-55`, trigger `test`) created by the pre-existing DB-failure test mismatch; `existing_rows_with_lineage=0` afterward, so no historical signals were backfilled or altered beyond adding nullable columns.
- E2E: satisfied by focused signal-insert tests plus live nullable-column migration/lookup smoke; no OMS, sizing, Redis, model-routing, or execution behavior changed.
