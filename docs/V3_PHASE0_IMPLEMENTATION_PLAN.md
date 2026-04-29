# V3 Phase 0 Implementation Plan

> Status: proposed developer handoff
> Last updated: 2026-04-28
> Scope: V3 contract freeze before runtime implementation
> Runtime impact: none until approved and implemented. This plan does not change V2 behavior, routing, sizing, Redis/Valkey, DBs, CLOB, or launchd services.

---

## Operating Rule

Use the local `dev-workflow` process for this phase.

Recommended mode: `tight`.

Reason: this is the bridge between working V2 production and V3 implementation. If this phase is sloppy, V3 inherits undocumented V2 assumptions and we get a cleaner mess. Delightful, but still a mess.

Before coding:

1. Start from a clean, current branch.
2. Use branch `chore/v3-contract-freeze`.
3. Do not include unrelated dirty files.
4. Confirm this plan and the stories below with the operator.
5. Only then update `docs/STORIES.md` and start chunk 1.

Current repository warning: `main` has uncommitted docs plus unrelated code/report changes. The implementation developer should not build on top of a dirty mixed worktree.

---

## Phase Goal

Freeze the V2 contract that V3 must read, replay, and eventually explain.

This phase does not build the V3 trading kernel. It produces a machine-readable contract snapshot, a human-readable contract document, and tests proving the snapshot tool is read-only, deterministic, and safe around secrets.

Done means a developer can start Phase 1 and know exactly:

- What live product V2 is trading.
- What SQLite tiers and tables V2 depends on.
- What Redis keys and streams V2 owns today.
- Where the OMS/exchange live-order boundary is.
- What model registry and lineage posture V2 currently uses.
- Which artifacts are evidence versus stale archaeology.

---

## Non-Goals

- Do not create `weather_quant/` yet.
- Do not change live trading behavior.
- Do not change OMS behavior.
- Do not connect to CLOB.
- Do not require Redis or Valkey to be running.
- Do not create Postgres schemas.
- Do not add MLflow.
- Do not train models.
- Do not write to any existing SQLite DB.

---

## Story 0.1: Machine-Readable V2 Contract Snapshot

As the V3 implementation developer, I want a read-only V2 contract snapshot so that V3 adapters can target explicit current interfaces instead of guessing from scattered code.

### Files

Add:

- `scripts/v3_contract_snapshot.py`
- `tests/test_v3_contract_snapshot.py`

No existing runtime module should need behavior changes.

### Command Interface

Implement:

```bash
uv run python scripts/v3_contract_snapshot.py --format json
uv run python scripts/v3_contract_snapshot.py --format md
uv run python scripts/v3_contract_snapshot.py --write reports/v3_contract_snapshot_YYYYMMDD_HHMMSS.json
uv run python scripts/v3_contract_snapshot.py --strict
```

Expected behavior:

- Default output goes to stdout.
- `--write` writes JSON only unless `--format md` is explicitly passed.
- `--strict` exits non-zero if required V2 contract pieces cannot be inspected.
- Without `--strict`, unavailable local DB files become warnings, not hard failures.

### Snapshot Shape

Top-level JSON keys:

```json
{
  "generated_at_utc": "...",
  "git": {},
  "live_product": {},
  "durable_sqlite": {},
  "hot_cache_redis": {},
  "execution": {},
  "models": {},
  "lineage": {},
  "evidence": {},
  "warnings": []
}
```

Required fields:

| Section | Required Content |
|---|---|
| `git` | current branch, commit SHA, dirty flag |
| `live_product` | market key, resolver role, `DRY_EPOCH_DATE`, `V2_TRADE_MODE`, `V2_LIVE_CITIES`, `V2_LIVE_ALLOCATIONS`, `V2_LIVE_MAX_LEAD_HOURS`, `V2_LIVE_ORDER_PLACEMENT_ENABLED` |
| `durable_sqlite` | `db_router.DB_PATHS`, required/optional tier tables, file existence, file size, readonly schema summary when DB exists |
| `hot_cache_redis` | Redis URL redacted, V2 `KEY_*` patterns, `STREAM_*` patterns, `TTL_*` constants, `STREAM_MAXLEN` |
| `execution` | `v2.oms.OrderState` values, transition map, OMS public boundary names, exchange post/place/cancel boundary names, live gate envs |
| `models` | `v2.model_registry.ModelRegistry` entries by role/model/region/lead/exchange |
| `lineage` | `MARKET_KEY_HIGHEST_TEMPERATURE`, `MODEL_LINEAGE_TABLES` |
| `evidence` | canonical current docs and reports directories used by V3 planning |

### Implementation Notes

- Use `importlib` and `inspect` only where imports are safe.
- Do not import `v2.main`.
- Do not call `db_router.get_conn()` for DB introspection because it mutates connection PRAGMAs.
- For SQLite schema inspection, use read-only URI connections:

```python
sqlite3.connect(f"file:{path}?mode=ro", uri=True)
```

- Use `PRAGMA table_info(table_name)` and `SELECT COUNT(*) FROM sqlite_master...` for schema presence.
- Table row counts are optional. If implemented, use them only in non-strict mode with timeouts and warnings, because large market/weather tables can be slow.
- Redact secrets from URLs and env-derived values. At minimum redact password, private key, API key, and token-like query params.
- Keep output deterministic where practical: sorted keys, stable list ordering, no unordered set serialization.

### Error Handling

- DB file missing: warning with tier/path.
- DB readonly open failure: warning unless `--strict`.
- Module import failure: warning unless the section is required under `--strict`.
- Secret redaction failure: hard error. No accidental private key leaks in reports.
- Unknown DB tier: hard error.

### Acceptance Criteria

- Snapshot runs without Redis, CLOB, dashboard, or V2 service running.
- Snapshot does not write to SQLite.
- JSON contains all required sections.
- Redis URL and env secrets are redacted.
- Missing local DB files produce warnings, not tracebacks, outside `--strict`.
- Markdown output summarizes the same contract and warning list.
- Focused tests pass.

### Test Evaluation

| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---:|---:|---:|---|---|
| Secret redaction | Days | High | Rarely | UNIT TEST | A leaked credential in a report is unacceptable |
| Read-only SQLite inspection | Immediate if tested | Medium | Rarely | UNIT TEST | Contract tool must not mutate production DBs |
| Redis key extraction from config | Immediate | Low | Sometimes | UNIT TEST | Prevents V3 hot-cache contract drift |
| Model registry extraction | Hours | Medium | Sometimes | UNIT TEST | V3 must know champion/shadow posture |
| Markdown formatting | Immediate | Low | Rarely | SMOKE TEST | Human handoff needs readable output |

---

## Story 0.2: Human-Readable V2 Contract Freeze

As the V3 implementation developer, I want a concise contract-freeze document so that V3 Phase 1 can be reviewed against a stable V2 interface.

### Files

Add:

- `docs/V3_PHASE0_CONTRACT_FREEZE.md`

Update:

- `docs/README.md`
- `docs/TODO.md`
- `docs/REFACTOR_GUIDE.md`

### Required Sections

`docs/V3_PHASE0_CONTRACT_FREEZE.md` must include:

- Live product contract.
- Source roles and prohibited uses.
- Current SQLite tier contract.
- Current Redis hot-cache contract.
- V2 OMS/exchange boundary.
- Current model registry stance.
- Existing lineage tables.
- Evidence artifacts and current source-of-truth docs.
- Open questions for Phase 1.
- Explicit non-goals.

### Source Inputs

Use:

- `docs/ARCHITECTURE_V3.md`
- `docs/REFACTOR_GUIDE.md`
- `docs/V3_HOT_CACHE_CONTRACT.md`
- `docs/V3_POSTGRES_APPROVAL.md`
- `docs/V3_RESILIENCE_RUNBOOK.md`
- `docs/V3_MODEL_GOVERNANCE.md`
- `docs/V3_TRAINING_BACKTEST_PLAN.md`
- Snapshot output from Story 0.1

### Acceptance Criteria

- The doc clearly says V2 currently uses SQLite + Redis.
- The doc clearly says V3 targets Postgres + Valkey + MLflow/internal registry later.
- The doc distinguishes canonical durable truth from hot cache.
- The doc says WU is resolver/label only, not live feature.
- The doc says OLS remains champion and XGB remains shadow unless same-key economics prove otherwise.
- The doc links to the V3 architecture and contract docs.

### Test Evaluation

| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---:|---:|---:|---|---|
| Markdown doc accuracy | Review | Medium | Sometimes | MANUAL REVIEW | Judgment-heavy source-of-truth doc |
| Links to source docs | Immediate | Low | Sometimes | SMOKE TEST | Broken handoff links waste time |
| Stale claims | Days | Medium | Often | MANUAL REVIEW | Needs principal-engineer review, not automation theatre |

---

## Story 0.3: Implementation Tracker Setup

As the operator, I want the V3 Phase 0 stories tracked in the workflow file so that progress, approvals, and test results survive across sessions.

### Files

Update after operator approval:

- `docs/STORIES.md`

### Required Update

Add a top section:

```markdown
# Phase: V3 Phase 0 Contract Freeze
Mode: tight
Started: 2026-04-28
Last updated: 2026-04-28
Status: pending approval
```

Include Story 0.1 and Story 0.2 with chunks and acceptance criteria from this plan.

### Acceptance Criteria

- V3 Phase 0 appears before older V2/PF phases.
- Mode is recorded as `tight` unless the operator chooses another mode.
- Chunks are unchecked before implementation.
- Story completion rules include focused tests, docs update, and `git diff --check`.

### Test Evaluation

| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---:|---:|---:|---|---|
| Tracker formatting | Immediate | Low | Rarely | MANUAL REVIEW | Documentation state, not runtime logic |

---

## Chunk Order

1. Create `scripts/v3_contract_snapshot.py` with static config extraction only.
2. Add secret-redaction helpers and tests.
3. Add read-only SQLite schema inspection and tests with temp DBs.
4. Add model registry and lineage extraction tests.
5. Add markdown renderer and smoke test.
6. Generate one snapshot report under `reports/`.
7. Write `docs/V3_PHASE0_CONTRACT_FREEZE.md`.
8. Link the new freeze doc from `docs/README.md`, `docs/TODO.md`, and `docs/REFACTOR_GUIDE.md`.
9. Update `docs/STORIES.md` chunk statuses only after each verified chunk.

---

## Verification Commands

Run focused checks first:

```bash
uv run pytest tests/test_v3_contract_snapshot.py -q --override-ini addopts=""
uv run ruff check scripts/v3_contract_snapshot.py tests/test_v3_contract_snapshot.py
uv run python scripts/v3_contract_snapshot.py --format json >/tmp/v3_contract_snapshot.json
uv run python scripts/v3_contract_snapshot.py --format md >/tmp/v3_contract_snapshot.md
git diff --check
```

Then run a reasonable regression check:

```bash
uv run pytest tests/test_model_lineage.py tests/test_model_lineage_baseline.py tests/test_split_db_ops_scripts.py -q --override-ini addopts=""
```

Do not run full V2 live services for this phase. This is a read-only contract freeze, not an operational restart.

---

## Phase 1 Preview

Phase 1 starts only after Phase 0 is accepted.

Expected first Phase 1 branch: `feat/v3-core-skeleton`.

Current pre-work already started the Pydantic boundary contract layer in:

- `weather_quant/contracts.py`
- `tests/test_weather_quant_contracts.py`

Expected remaining files:

- `weather_quant/__init__.py`
- `weather_quant/py.typed`
- `weather_quant/core/__init__.py`
- `weather_quant/core/temperature.py`
- `weather_quant/core/time.py`
- `weather_quant/core/identity.py`
- `weather_quant/core/types.py`
- `tests/weather_quant/test_temperature.py`
- `tests/weather_quant/test_time.py`
- `tests/weather_quant/test_identity.py`
- `tests/weather_quant/test_imports.py`

Expected rules:

- No import side effects.
- No Redis/DB/CLOB dependency in core modules.
- Use Pydantic for human-scale boundary contracts: forecast distributions, decision-time market surfaces, payoff vectors, market decisions, registry/evaluation records, and order intents.
- Do not use Pydantic for per-tick websocket BBO handling, model-training rows, dataframe internals, or live V2 OMS internals.
- Use stdlib `dataclasses`, `datetime`, `zoneinfo`, and `decimal` for lighter internal objects where validation has already happened.
- Do not add Postgres/Valkey/MLflow dependencies yet.
- If adding package coverage, update `pyproject.toml` deliberately to include `weather_quant`.

Expected Phase 1 core objects:

- `Temperature`
- `TemperatureUnit`
- `Bucket`
- `MarketIdentity`
- `ForecastDistribution`
- `MarketSurface`
- `PayoffVector`
- `MarketDecision`

Phase 1 is where V3 begins to exist as code. Phase 0 is where we stop pretending the current production contract is obvious.
