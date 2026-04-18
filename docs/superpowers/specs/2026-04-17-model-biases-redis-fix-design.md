# Model Biases Redis Fix + Panel-Gap Breaker

**Date**: 2026-04-17
**Status**: Approved
**Scope**: Fix the `model_biases` Redis serialization gap, add per-city fail-closed validation, add path-specific regression tests, add an independent panel-gap circuit breaker.

## Background

Starting around April 12, 2026, the OLS temperature model developed a systematic cold bias of +2-3° across all cities. A confirmed defect — `model_biases` (pre-regression per-model per-lead debiasing corrections) omitted from the Redis data dict in three code paths — causes real prediction drift. When ModelServer loads from Redis, `_debias_forecasts()` receives an empty dict and returns raw NWP forecasts. The OLS, trained on debiased inputs, produces incorrect predictions whose magnitude depends on the city's NWP bias profile.

## Section 1: Redis Correctness Repair

### Problem

`model_biases` is computed during `fit()` at `bayesian_temp.py:807-840` but never persisted to Redis. Three code paths build Redis data dicts and all three omit it.

### Fix — 3 locations

| File | Line | Path | Change |
|------|------|------|--------|
| `model_trainer.py` | ~385 | After-retrain publish | Serialize `model.model_biases` into `data["model_biases"]` |
| `redis_client.py` | ~118 | Startup hydration (SQLite→Redis) | Read `row["model_biases"]` into `data["model_biases"]` |
| `model_server.py` | ~198 | Redis→model deserialization | Parse `data["model_biases"]` into `model.model_biases` |

### Contracts

- **Always-present field**: Both producers always write `model_biases`. Use `"{}"` when empty, never omit the key. This makes "key absent" unambiguously a bug, not a legitimate empty state.
- **Serialization format**: Same JSON structure used in `bayesian_temp.py:1541-1547` for SQLite — `{model_name_str: {lead_hours_str: bias_float}}`.
- **Strict type normalization on load**: The Redis loader in `model_server.py` deserializes to `{str: {int: float}}` with explicit `int()` on lead keys and `float()` on bias values. Malformed payload rejects the city load.
- **No clipping**: No magnitude caps on `model_biases` values in this phase. A cap in `_debias_forecasts()` would create train/serve mismatch with the fit-time debiasing at `bayesian_temp.py:869-870` unless symmetrically applied there. Out of scope.
- **Schema migration**: The `model_biases` column is added to `calibration_state` via `ALTER TABLE` in `bayesian_temp.py:1560-1561` on the first `save_state()` call. The hydrator in `redis_client.py:120` must read `model_biases` defensively (treat missing column as `NULL` → `"{}"`), because startup hydration may run before any save cycle has added the column. This matches the existing pattern for optional columns in the hydrator.

## Section 2: Per-City Fail-Closed Validation with SQLite Fallback

### Problem

If `model_biases` or any critical field is missing or corrupt after Redis load, the city model silently degrades — trading on broken predictions with no signal that anything is wrong.

### Architecture

One shared `_validate_and_install(city, model, source)` method in `model_server.py` used by all load paths:

- `load_from_redis_data()` (line 118)
- `load_from_sqlite()` (line 55)
- `load_all_from_redis()` (line 254)
- `on_model_refit()` (line 531)

### Validation — asymmetric by source

**Redis-sourced loads** — parity check + structural check + existing checks:

| Check | What | Fail action |
|-------|------|-------------|
| SQLite parity | SQLite has non-empty `model_biases` for this city but loaded model has empty `model_biases` | Reject Redis source |
| Structural | `model_biases` keys are strings, leads are in `{0, 24, 48, 72}`, values are finite floats | Reject Redis source |
| Existing | `residual_std > 0`, `n_samples > 0`, valid per-lead stds | Reject (unchanged) |

**SQLite-sourced loads** — structural check + existing checks only. SQLite is the source of truth; parity checking SQLite against itself adds cost but no signal.

### What is NOT checked

- `model_biases` keys do not need membership in `models_used`. Biases are computed for `all_models_seen` at `bayesian_temp.py:827` before coverage filtering narrows `models_used` at line 881.
- No `n_samples` threshold for requiring non-empty `model_biases`. Debias eligibility is per model/lead at `MIN_DEBIAS_SAMPLES=10` (line 810), not city-level.
- No magnitude caps on bias values.

### Fallback cascade

```
Redis load → validate
  valid → install model
  invalid → log ERROR, try SQLite fallback
    SQLite load → validate
      valid → install model (log ERROR: degraded redundancy)
      invalid → city stays unloaded, log CRITICAL
```

### Hot-reload behavior

If `on_model_refit()` delivers a model that fails validation, keep the previous model in place. Log ERROR. Never replace a working model with a broken one.

### Write-order invariant

The trainer persists SQLite first (`model_trainer.py:305`), then writes the Redis hash (`model_trainer.py:467`), then emits the `model_refit` event (`model_trainer.py:471`). The reload loop consumes that event at `main.py:795`. This ordering ensures SQLite is always up-to-date when the Redis parity check runs during hot-reload. This ordering is a design invariant — reordering publish before SQLite persistence would cause the parity check to race stale SQLite and produce false failures.

### Severity

- Redis fails but SQLite succeeds → **ERROR** (degraded redundancy)
- Both fail, city unloaded → **CRITICAL** (city cannot trade)
- Hot-reload rejected, previous model kept → **ERROR**

### Metrics

Internal counter on `ModelServer`: `model_validation_failures` dict keyed by `{city: {source: count}}`. This is an in-process counter for diagnostics and testing, not an operator-visible alert. Surfacing it to monitoring or alerting is out of scope for this phase.

## Section 3: Path-Specific Regression Tests

### Problem

`model_biases` was silently dropped from two independent Redis producer paths and one consumer path. No test caught it.

### Test structure — 5 tests

**Test 1: Trainer publish path** — Extend the existing `_fit_city` test seam at `test_v2.py:379`.

- Assert `model_biases` key is present in the Redis data dict output
- Assert deserialized value matches the model's `model_biases`
- Assert key is present as `"{}"` when `model_biases` is empty (always-present contract)

**Test 2: Startup hydration path** — New test for `redis_client._hydrate_models()` (currently untested).

- Insert a `calibration_state` row with known `model_biases` JSON
- Call `_hydrate_models()` with a mock Redis
- Assert `hset` call includes `model_biases` with correct value
- Test with `model_biases = NULL` in SQLite → should emit `"{}"`

**Test 3: Loader reconstruction + structural validation** — Extend `_make_redis_data()` helper at `test_v2.py:57` and add tests in `TestModelServer`.

- Load via `load_from_redis_data()` with valid `model_biases`
- Assert `model.model_biases == {"gfs_seamless": {0: -1.5, 24: -2.3}}`
- Assert types: outer keys `str`, inner keys `int`, values `float`
- Reject cases: malformed JSON → city load fails; invalid lead hours (e.g., `{17: -1.5}`) → fails; non-finite values (`NaN`, `inf`) → fails

**Test 4: End-to-end parity** — New `TestModelBiasesEndToEnd` class.

- Save a fitted model to SQLite via `save_state()`
- Serialize the same model through the real trainer producer path (not a hand-built dict)
- Load from SQLite, load from Redis
- Assert `model_biases` are equal
- Given the same forecast fixture, assert both produce the same `posterior_mean` within float tolerance

**Test 5: Hot-reload preservation** — Extend `on_model_refit` tests at `test_v2.py:2148`.

- Install a valid model via `load_from_redis_data()`
- Trigger `on_model_refit` with broken Redis state (missing or corrupt `model_biases`)
- Assert the previously installed model remains in place
- Assert the city is still tradeable

### Helper update

`_make_redis_data()` at `test_v2.py:57` should include a `model_biases` field with a representative value so all existing tests also exercise the new field.

## Section 4: Independent Panel-Gap Breaker

### Problem

The OLS produced a 29°F gap from NWP consensus and the system traded on it. The existing divergence guard at `signal_engine.py:1168` only covers INTL NO signals and is coupled to XGB confirmation logic via `guardrail_mode`. A universal catastrophic breaker is needed, independent of that machinery.

### Thresholds

| Level | °F | °C | Behavior |
|-------|----|----|----------|
| **A-Hard** | >15 | >8 | Block all signals for this city-cycle |
| **B-Shadow** | >10 | >5 | Log WARNING, increment metric, signals proceed |

These are sanity gates, not weather filters. 15°F / 8°C is the model predicting January weather for an April day. Normal US volatility is 3-7°F model error.

### Independence from `guardrail_mode`

This check does NOT read, set, or depend on `guardrail_mode`. It does not interact with the XGB confirmation logic at `signal_engine.py:1423` or the INTL divergence check at line 1200. It is a separate code block.

### Placement

In `_generate_signals()`, evaluated once per city/date prediction cycle:
- **After** primary prediction and unit determination (need both `panel_mean` and `posterior_mean`)
- **Before** shadow-model work and before the existing INTL NO guard
- If the city is catastrophically broken, shadow predictions and the INTL guard are wasted work

### Gap calculation

- Store: `panel_gap = panel_mean - posterior_mean` (signed, preserves existing diagnostic contract and dashboard compatibility)
- Compare: `abs(panel_gap)` against thresholds
- Unit selection: `is_intl` determines °C vs °F thresholds

### Fail-open on missing data

If `panel_mean` is `None` or `posterior_mean` is `None`, the breaker does not fire. It cannot evaluate a gap without both values.

### A-Hard control flow

When A-Hard fires:
1. Mark the city-cycle as hard-blocked
2. Iterate buckets, identify signals that would otherwise qualify
3. Record all qualifying signals in `v2_signal_blocks` with reason `panel_gap_hard_block`
4. Skip OMS dispatch
5. Log ERROR with gap magnitude

This preserves diagnostic data about what *would* have traded, unlike an early `continue` which would lose that information.

### Config

New constants in `v2/config.py`, env-overridable:

```python
PANEL_GAP_HARD_BLOCK_F = _env_float("V2_PANEL_GAP_HARD_BLOCK_F", 15.0)
PANEL_GAP_HARD_BLOCK_C = _env_float("V2_PANEL_GAP_HARD_BLOCK_C", 8.0)
PANEL_GAP_SHADOW_WARN_F = _env_float("V2_PANEL_GAP_SHADOW_WARN_F", 10.0)
PANEL_GAP_SHADOW_WARN_C = _env_float("V2_PANEL_GAP_SHADOW_WARN_C", 5.0)
```

### Metrics

Two new counters in `_cycle_metrics` (separate from `no_edge`):
- `panel_gap_hard_block` — count of city-cycles blocked
- `panel_gap_shadow_warning` — count of city-cycles warned

## Success Criteria

1. Redis-published and hydrated models preserve `model_biases`
2. Redis-loaded and SQLite-loaded models produce matching predictions on the same forecast fixture
3. Invalid Redis model state does not trade silently — fails closed to SQLite fallback or unloaded
4. A-Hard breaker blocks catastrophic gaps (>15°F / >8°C) and records blocked signals
5. B-Shadow emits metrics and logs but does not block
6. Hot-reload with broken state keeps the previous working model in place

## Rollout Order

1. Deploy Section 1 (Redis fix) + Section 3 (tests) together
2. Restart the V2 service to trigger `trainer_loop()` which runs an OLS training cycle for all cities on startup. This will call `_fit_city()` → `save_state()` + Redis publish for each city, propagating `model_biases` through Redis. Alternatively, wait for the next scheduled 6h training cycle.
3. Verify predictions match SQLite-loaded baseline
4. Deploy Section 2 (validation) — safe to deploy independently, adds reject/fallback behavior
5. Deploy Section 4 (breaker) — safe to deploy independently, adds new check with no interaction with existing guards
