# Phase: NO Risk Tightening And Shadow Capture
Mode: tight
Started: 2026-05-05
Last updated: 2026-05-05
Status: Story NRT-1 implemented and focused tests pass. V2 remains production. Goal is to tighten weak live NO slices while preserving shadow/analyzable signal telemetry.

Plan: `/memories/session/plan.md`

Goal:
- Reduce live exposure to overconfident NO segments, especially `85c+` NO and D2 low-edge NO, without losing candidate data needed for replay and calibration analysis.

Non-goals:
- No D1/D2 capital reallocation.
- No hard D2 XGB-confirmation default until XGB lineage and resolved-signal auditability are clean.
- No permanent kill decision before each segment has enough resolved dates and closed positions.

## Story NRT-1: Add Reversible Live NO Policy Gates
Status: done

As the live trading operator, I want weak NO slices tightened behind explicit policy gates so that live capital stops entering the most overconfident NO segments while the system remains reversible.

Acceptance criteria:
- [x] D2 live NO minimum edge defaults to `10%`.
- [x] Live `85c+` NO is blocked by default with a stable reject reason.
- [x] Missing live NO price or edge fails closed with a stable reject reason.
- [x] Optional D2 OLS XGB-confirmation gate exists but defaults off.
- [x] D1 existing `70-85c` and XGB-confirmation behavior remains intact.
- [x] Focused tests pass.
- [x] Monitor/validator output shows the new policy config and violations.

Error handling:
- Missing lead, side, price, or edge rejects live placement with explicit policy reasons.
- Unsupported signal sources remain fail-closed for live BUYs.

### Chunks:
- [x] Chunk 1: Add NO-risk config flags, thresholds, and reject reason constants.
- [x] Chunk 2: Enforce OMS live policy gates after signal persistence and before placement.
- [x] Chunk 3: Update D1/D2 monitor classification for global `85c+` NO block.
- [x] Chunk 4: Run focused tests and static checks.

## Story NRT-2: Preserve Shadow Data For Blocked Candidates
Status: pending

As the research/backtest user, I want every blocked or non-live candidate persisted as shadow data so that later analysis can replay policy choices and avoid survivorship bias.

Acceptance criteria:
- [ ] Emitted candidates remain in `v2_signals` before OMS decisions.
- [ ] Pre-dispatch policy rejects are joinable through `v2_orders.signal_id` and stable reject reasons.
- [ ] Candidates blocked before normal signal emission have a shadow/block row with reason and guard metrics where available.

Error handling:
- Shadow persistence failures emit warning/error telemetry and do not place live orders based on unlogged candidates.

---

# Phase: V3 Phase 1 Package Skeleton And Core Types
Mode: tight
Started: 2026-04-30
Last updated: 2026-04-30
Status: planned; stories are ready for implementation. V2 remains production. V3 Phase 1 implementation has not started.

Plan: `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md`

Goal:
- Create the first import-safe `weather_quant/` package slice with core contracts and utilities so later V3 adapters and decision-kernel work have stable types.

Non-goals:
- No live trading behavior changes.
- No OMS, risk, exchange, CLOB, launchd, dashboard, or V2 runtime imports.
- No reads or writes to production SQLite DB files.
- No Redis/Valkey runtime dependency.
- No Postgres schemas or migrations.
- No model training, backtesting, or live signal routing.
- No V3 execution adapter.

## Story 1.1: Import-Safe `weather_quant/` Package Skeleton
Status: planned

As the V3 implementation developer, I want a minimal `weather_quant/` package that imports with no side effects so that Phase 1 can begin without touching V2 production.

Acceptance criteria:
- [ ] `weather_quant/` exists with package metadata and focused `core/` modules.
- [ ] Importing `weather_quant` does not import `v2.main`, `db_router`, `trading.redeem`, OMS, CLOB, Redis, or launchd paths.
- [ ] Package import smoke tests pass.
- [ ] V2 runtime modules do not import `weather_quant`.

Chunks:
- [ ] Chunk 1: Add package skeleton and no-side-effect import test.
- [ ] Chunk 2: Add V3 namespace constants and import-safety guard list.
- [ ] Chunk 3: Run focused import, lint, format, and grep checks.

## Story 1.2: Add V3 Boundary Contract Layer
Status: planned

As the V3 implementation developer, I want typed boundary contracts for forecast, surface, payoff, decision, and order intent payloads so that later V3 work validates trading objects before replay or persistence.

Acceptance criteria:
- [ ] `ForecastDistribution` validates model lineage, cutoff time, and bucket probabilities that sum to 1.0.
- [ ] `MarketSurface` and `BucketQuote` validate executable YES/NO bid/ask ranges and reject crossed books.
- [ ] `PayoffVector` validates finite outcome payoffs, expected value, worst case, cost, and max exposure.
- [ ] `MarketDecision` validates trade/pass invariants, selected orders, reason codes, and lineage IDs.
- [ ] `OrderIntent` serializes the V2 OMS vocabulary but stays shadow-only by default and does not place orders.

Chunks:
- [ ] Chunk 1: Add shared V3 literal types.
- [ ] Chunk 2: Add Pydantic contract models.
- [ ] Chunk 3: Add contract validation and JSON serialization tests.

## Story 1.3: Add Core Time And Temperature Utilities
Status: planned

As the V3 implementation developer, I want canonical time and temperature helpers so that market-day, cutoff, resolver, and bucket logic is not reimplemented differently across V3 modules.

Acceptance criteria:
- [ ] UTC helpers reject naive datetimes and normalize aware datetimes to UTC.
- [ ] Station-local market-day start helpers handle DST boundaries.
- [ ] Celsius/Fahrenheit conversions are explicit.
- [ ] WU-style rounding is centralized.
- [ ] Temperature bucket matching handles exact, range, greater-or-equal, and less-or-equal buckets.

Chunks:
- [ ] Chunk 1: Add UTC and local-market-day helpers with DST tests.
- [ ] Chunk 2: Add conversion and WU rounding helpers.
- [ ] Chunk 3: Add simple bucket matching helpers and boundary tests.

## Story 1.4: Add Stable V3 IDs And Serialization Primitives
Status: planned

As the V3 implementation developer, I want deterministic IDs for markets, forecasts, surfaces, decisions, and evaluation runs so that replay artifacts can be compared across runs.

Acceptance criteria:
- [ ] Stable IDs are deterministic for the same typed parts regardless of dict ordering.
- [ ] ID prefixes distinguish market, forecast, surface, decision, payoff, order intent, and evaluation objects.
- [ ] IDs are generated without reading runtime state or production databases.
- [ ] Serialization tests prove repeatability.

Chunks:
- [ ] Chunk 1: Add deterministic hash-based ID helper.
- [ ] Chunk 2: Add ID tests for ordering, prefix separation, and repeatability.
- [ ] Chunk 3: Wire IDs into contract fixtures where useful.

Validation:
- `uv run pytest tests/test_weather_quant_import.py tests/test_weather_quant_contracts.py tests/test_weather_quant_core.py -q --override-ini addopts=""`
- `uv run ruff check weather_quant tests/test_weather_quant_import.py tests/test_weather_quant_contracts.py tests/test_weather_quant_core.py`
- `uv run ruff format --check weather_quant tests/test_weather_quant_import.py tests/test_weather_quant_contracts.py tests/test_weather_quant_core.py`
- `rg -n "weather_quant" v2 trading scripts dashboard_v2_api.py`
- `git diff --check`
- `git diff --name-only -- '*.db' 'data/**'`

---

# Phase: V3 Phase 0 Contract Freeze
Mode: tight
Started: 2026-04-30
Last updated: 2026-04-30
Status: done; machine-readable snapshot, human-readable freeze document, docs links, and tracker setup are complete. V2 remains production. V3 runtime implementation has not started.

Goal:
- Freeze the current V2 production contract so V3 can read, replay, and explain it before any runtime replacement work starts.

Non-goals:
- No live trading behavior changes.
- No OMS behavior changes.
- No CLOB calls.
- No Redis/Valkey runtime dependency.
- No Postgres schemas.
- No MLflow.
- No model training.
- No writes to existing SQLite DB files.
- No `weather_quant/` package creation in Phase 0.

## Story 0.1: Machine-Readable V2 Contract Snapshot
Status: done

As the V3 implementation developer, I want a read-only V2 contract snapshot so that V3 adapters can target explicit current interfaces instead of guessing from scattered code.

Acceptance criteria:
- [x] `scripts/v3_contract_snapshot.py` exists.
- [x] Snapshot runs without Redis, CLOB, dashboard, or V2 service running.
- [x] Snapshot uses read-only SQLite URI connections for DB schema inspection.
- [x] Snapshot does not call `db_router.get_conn()`.
- [x] Snapshot JSON includes `git`, `live_product`, `durable_sqlite`, `hot_cache_redis`, `execution`, `models`, `lineage`, `evidence`, and `warnings`.
- [x] Redis URL and secret-shaped values are redacted.
- [x] Markdown output summarizes the same contract.
- [x] Focused tests pass.

Chunks:
- [x] Chunk 1: Create `scripts/v3_contract_snapshot.py` with static config extraction.
- [x] Chunk 2: Add secret-redaction helpers and tests.
- [x] Chunk 3: Add read-only SQLite schema inspection and tests.
- [x] Chunk 4: Add model registry and lineage extraction tests.
- [x] Chunk 5: Add Markdown renderer and smoke test.
- [x] Chunk 6: Generate one snapshot report under `reports/`.

Validation:
- `uv run pytest tests/test_v3_contract_snapshot.py -q --override-ini addopts=""`
- `uv run ruff check scripts/v3_contract_snapshot.py tests/test_v3_contract_snapshot.py`
- `uv run ruff format --check scripts/v3_contract_snapshot.py tests/test_v3_contract_snapshot.py`
- `git diff --check`

## Story 0.2: Human-Readable V2 Contract Freeze
Status: done

As the V3 implementation developer, I want a concise contract-freeze document so that V3 Phase 1 can be reviewed against a stable V2 interface.

Acceptance criteria:
- [x] `docs/V3_PHASE0_CONTRACT_FREEZE.md` exists.
- [x] The doc clearly says V2 currently uses SQLite + Redis.
- [x] The doc clearly says V3 targets Postgres + Valkey + MLflow/internal registry later.
- [x] The doc distinguishes canonical durable truth from hot cache.
- [x] The doc says WU is resolver/label only, not a live feature.
- [x] The doc says OLS remains champion and XGB remains shadow unless same-key economics prove otherwise.
- [x] The doc links to the V3 architecture and contract docs.

Chunks:
- [x] Chunk 7: Write `docs/V3_PHASE0_CONTRACT_FREEZE.md`.
- [x] Chunk 8: Link the freeze doc from `docs/README.md`, `docs/TODO.md`, and `docs/REFACTOR_GUIDE.md`.

Validation:
- `rg -n 'V3_PHASE0_CONTRACT_FREEZE.md' docs/README.md docs/TODO.md docs/REFACTOR_GUIDE.md`
- `rg -n 'V2 remains the live production path|SQLite split DBs|Postgres is an approval phase|WU daily labels|OLS is the primary|XGB is shadow|pm:v3' docs/V3_PHASE0_CONTRACT_FREEZE.md`

## Story 0.3: Implementation Tracker Setup
Status: done

As the operator, I want the V3 Phase 0 stories tracked in the workflow file so that progress, approvals, and test results survive across sessions.

Acceptance criteria:
- [x] V3 Phase 0 appears before older V2/PF phases.
- [x] Mode is recorded as `tight`.
- [x] Story completion rules include focused tests, docs update, and `git diff --check`.
- [x] V2 remains explicitly identified as production.

Chunks:
- [x] Chunk 9: Update `docs/STORIES.md` after verified Phase 0 work.

Validation:
- `rg -n 'Phase: V3 Phase 0 Contract Freeze|Story 0.1|Story 0.2|Story 0.3' docs/STORIES.md`
- `git diff --check`

---

# Phase: D1/D2 NO Live Roster Rollout
Mode: story
Started: 2026-04-30
Last updated: 2026-05-07
Status: deployed; first post-restart rollout watch passed with known Story 23 warning. May 1 follow-up restored D1/D2 routing for rolling live lead hours after a restart exposed exact-hour gating. May 7 follow-up rebalanced the default D1 and D2 sleeves from the post-May 5 tightened NO-only analytics, then expanded D1 to a live-ready top-15 to improve utilization while keeping D2 at top-10 because the same replay showed D2 expansion would reduce PF/P&L. This phase promotes the D2 NO sleeve live immediately, without a shadow-only phase, and replaces the prior single D1 roster with lead-specific D1 and D2 live rosters.

Strategy summary:
- New live BUYs remain NO-only.
- D1 live policy covers rolling `lead_hours` from `12..24`; D2 covers `25..48`; D0 remains blocked.
- D1 top-15 live cities: Karachi, Seattle, Paris, San Francisco, Miami, Shenzhen, Madrid, Toronto, Tokyo, Warsaw, Shanghai, Mexico City, NYC, Istanbul, Houston.
- D2 top-10 live cities: Istanbul, Warsaw, Hong Kong, Busan, Chengdu, Moscow, Austin, Helsinki, Wuhan, Buenos Aires.
- D2 live is enabled now through `V2_D2_LIVE_ENABLED=true` by default and `V2_LIVE_MAX_LEAD_HOURS=48`.
- D1/D2 NO live budget cap is `$2,200` total, split `$1,100` D1 and `$1,100` D2.
- Same city/date/bucket/side exposure is not blindly stacked; active duplicate same-key BUYs are blocked and reported as same-key cap hits when they cross D1/D2 leads.

Risk posture:
- Aggressive deployment is accepted by the operator, but it remains bounded by live bankroll, portfolio exposure, risk gate, lead-specific city rosters, and D1/D2 sleeve budgets.
- D1 sleeve budget target: 50% of the D1/D2 NO cap, `$1,100`.
- D2 sleeve budget target: 50% of the D1/D2 NO cap, `$1,100`.
- D1 top-15 expansion is live-ready and keeps probation cities out of the default roster; D2 expansion stays out because the May 7 replay showed top-15/top-20 D2 would add losing cities.
- Recurring city shuffle reviews use the May 5 tightened-gates replay window as the baseline until the next explicit NO-policy epoch.

---

## Story D12-1: Promote D2 NO Live With Lead-Specific Rosters
Status: deployed; first post-restart rollout watch passed

As the operator, I want D2 NO signals live immediately for the D2 top-10 cities while D1 runs its own reviewed roster so that live capital targets the strongest post-epoch NO sleeves instead of the old single D1 city set.

Acceptance criteria:
- [x] `v2/config.py` defines separate D1 and D2 reviewed NO live rosters and allocations.
- [x] D2 live is enabled by default for this rollout; no D2 shadow-only phase is required.
- [x] `V2_LIVE_CITIES` defaults to the union of the D1 and D2 rosters for defense-in-depth.
- [x] `V2_LIVE_MAX_LEAD_HOURS` defaults to 48 while D0 remains blocked by OMS policy.
- [x] D1/D2 NO live budget is capped at `$2,200`, split `$1,100` D1 and `$1,100` D2.
- [x] D1 live BUYs are accepted only for D1 reviewed NO policy, with the existing OLS/XGB confirmation and D1 `70-85c` NO block preserved.
- [x] D2 live BUYs are accepted only for D2 top-10 NO policy when D2 live is enabled.
- [x] YES BUYs, D0 BUYs, off-roster D1/D2 BUYs, unsupported sources, weak edges, and blocked bands produce auditable reject reasons.
- [x] Same-key D1/D2 duplicate exposure is blocked or reported as a same-key cap hit.
- [x] Recurring monitor script reports accepted/rejected D1/D2 orders, reject reasons, exposure, price bands, edge filters, city/lead scope, and same-key groups.
- [x] Success criteria script exits nonzero when policy violations, same-key over-cap groups, disabled D2 config, bad roster cardinality, or portfolio cap breaches appear.

### Chunks:
- [x] Chunk 1: Add lead-specific D1/D2 config, rosters, budgets, and reject reasons.
- [x] Chunk 2: Enable D2 dispatch in `v2/signal_engine.py` for approved D2 cities and keep non-approved D2 shadow-only.
- [x] Chunk 3: Replace D1-only OMS live BUY policy with lead-aware D1/D2 NO policy.
- [x] Chunk 4: Add recurring monitor and success criteria scripts.
- [x] Chunk 5: Add focused config, OMS, and signal-engine tests.
- [x] Chunk 6: Update architecture/TODO docs and run focused validation.

Validation:
- `python -m pytest tests/test_v2_config.py tests/test_oms.py tests/test_v2.py -q --no-cov`: passed.
- `python -m ruff check v2/config.py v2/oms.py v2/signal_engine.py scripts/monitor_d1_d2_no_live.py scripts/check_d1_d2_success_criteria.py tests/test_v2_config.py tests/test_oms.py tests/test_v2.py`: passed.
- `python -m scripts.monitor_d1_d2_no_live --hours 1 --json`: passed with 0 policy violations.
- `python -m scripts.monitor_d1_d2_no_live --hours 1 --fail-on-violation`: passed.
- `python -m scripts.check_d1_d2_success_criteria --hours 1`: passed.
- `python -m scripts.health_check --post-restart`: GO.
- `python -m scripts.validate_v2_execution --hours 24`: PASS.
- `python -m scripts.validate_v2_collectors --hours 48 --check`: passed.

## Story D12-2: Passive NO Empty-Book Pilot
Status: deployed; post-restart validation passed

As the operator, I want strong D1/D2 NO candidates that pass live policy but hit an empty CLOB book to place tiny passive maker orders so that the system can measure whether skipped empty-book opportunities fill cleanly without taking full-size stale-order risk.

Acceptance criteria:
- [x] The pilot is NO-only and applies only to live OLS D1/D2 candidates inside the current lead-specific rosters.
- [x] The pilot requires an empty live book (`bid <= 0` and `ask <= 0`) and a stricter minimum edge of `15%`.
- [x] Size is reduced to `25%` of normal, capped at `$25` per order.
- [x] Total open pilot exposure is capped at `$200` and 10 open orders.
- [x] Pilot orders are tagged as `passive_no_empty_book` in `v2_orders.execution_algo`.
- [x] Pilot orders use a short 120s revalidation TTL instead of the normal 6h live order TTL.
- [x] D1 blocked bands, D2 config gates, same-key exposure, risk gate, minimum shares, tiny-live caps, and CLOB readiness gates remain in force.
- [x] D1/D2 monitor and success criteria include pilot open orders/notional and cap checks.
- [x] Focused config, execution, OMS, monitor, and success-criteria validation pass.

### Chunks:
- [x] Chunk 1: Add pilot config defaults and import-time validation.
- [x] Chunk 2: Add OMS candidate qualification, reduced sizing, cap checks, execution tagging, and short TTL handling.
- [x] Chunk 3: Route tagged pilot orders through the existing single-order passive limit path.
- [x] Chunk 4: Add pilot telemetry to the D1/D2 monitor and success criteria.
- [x] Chunk 5: Add focused config, execution, and OMS tests.
- [x] Chunk 6: Run focused validation and update deployment notes.

Validation:
- `python -m pytest tests/test_v2_config.py tests/test_execution.py tests/test_execution_yes_lotto.py tests/test_oms.py -q --no-cov`: passed.
- `python -m ruff check v2/config.py v2/execution.py v2/oms.py scripts/monitor_d1_d2_no_live.py scripts/check_d1_d2_success_criteria.py tests/test_v2_config.py tests/test_execution.py tests/test_execution_yes_lotto.py tests/test_oms.py`: passed.
- `plutil -lint /Users/sabre/Library/LaunchAgents/com.polymarket.v2.plist`: OK.
- V2 LaunchAgent reloaded and restarted with explicit `V2_NO_EMPTY_BOOK_PASSIVE_*` env values; post-restart PID `89060`.
- `python -m scripts.health_check --post-restart`: GO.
- `python -m scripts.validate_v2_execution --hours 24`: PASS; existing max-latency warning reviewed, orphan/order checks passed.
- `python -m scripts.monitor_d1_d2_no_live --hours 1 --json`: passed with pilot enabled, 0 open pilot orders, `$0.00` open pilot notional, 0 policy violations, and 0 same-key over-cap groups.
- `python -m scripts.check_d1_d2_success_criteria --hours 1 --json --no-fail`: passed; `no_empty_book_passive_caps` is true.
- Trading DB migration verified: `v2_orders.execution_algo` exists.
- `git diff --check`: passed.

Monitoring and recurring analytics plan:
- No passive pilot order firing immediately after restart is expected until a strong live-scope OLS D1/D2 NO signal has an empty book and clears the stricter `15%` edge, roster, risk, and cap gates.
- Every signal cycle during the first pilot day, run the D1/D2 monitor and confirm the pilot is enabled, cap usage is clean, no stale-after-TTL pilot order exists, and any zero-fire state is explained by no qualifying candidate rather than routing failure.
- Daily for the first 7 pilot days, then weekly, publish `reports/no_empty_book_passive_YYYYMMDD.md` with candidate funnel, fill/cancel/timeout mix, realized plus unrealized P&L, adverse-selection slices by lead/city/bucket/edge band, and skipped `algo_skip: empty_book` counterfactuals.
- Keep the pilot capped until at least 20 fills produce clean operations and non-negative realized plus unrealized evidence; pause on policy violations, stale pilot orders beyond TTL, unexplained CLOB errors, or concentrated negative MtM.

---

## Story D12-3: Restore Rolling D1/D2 Live Lead Routing
Status: deployed; post-restart signal-cycle watch passed

As the operator, I want the D1/D2 NO live rollout to keep routing after city-local day rollover so that rolling leads like `22h` and `46h` still use the intended D1/D2 rosters, budgets, model registry entries, and OMS policy instead of being treated as unsupported zero-budget leads.

Acceptance criteria:
- [x] Live NO lead helpers bucket rolling `12..24h` leads as D1 and `25..48h` leads as D2 while keeping D0 blocked.
- [x] Model registry lookups map rolling lead hours to the canonical `0/24/48` model buckets.
- [x] Signal thresholds and D1 XGB confirmation use the bucketed lead while persisted `lead_hours` remains the rolling diagnostic value.
- [x] D1/D2 deployed-capital accounting, ops monitor lead labels, and policy-violation checks use the same rolling bucket split as live policy.
- [x] Focused config, registry, OMS policy, and signal-engine tests pass.
- [x] Post-restart monitor shows fresh non-D0 signal rows and accepted D2 live passive orders without policy violations.

Validation:
- `python -m pytest tests/test_d1_d2_ops_scripts.py tests/test_v2_config.py tests/test_model_registry.py tests/test_oms.py::TestDryModeSafety::test_live_buy_allows_d2_top10_no_policy tests/test_v2.py::TestSignalEngine::test_d2_live_dispatch_helper_uses_enabled_top10_roster -q --no-cov`: passed.
- `python -m ruff check v2/config.py v2/model_registry.py v2/signal_engine.py v2/ops_monitor.py scripts/monitor_d1_d2_no_live.py tests/test_v2_config.py tests/test_model_registry.py tests/test_v2.py tests/test_oms.py tests/test_d1_d2_ops_scripts.py`: passed.
- `git diff --check`: passed.
- `python -m scripts.monitor_d1_d2_no_live --hours 1 --json`: passed with `violation_count=0`, fresh rolling D1/D2 signals, and 2 accepted D2 `passive_no_empty_book` orders at leads `38` and `39`.
- `python -m scripts.check_d1_d2_success_criteria --hours 1 --json --no-fail`: passed all checks; passive caps were `2/10` open orders and `$7.96/$200.00` open notional.

Post-restart watch note:
- No new positions existed at validation time because the accepted orders were passive maker orders and had not filled; fill-to-position plumbing remained clean with no recent live fills missing positions.

---

## Story D12-4: Document Redis BBO Source and CLOB REST Fallback
Status: deployed; docs-only follow-up

As the operator, I want the D1/D2 NO rollout docs to state the executable price contract clearly so that future debugging distinguishes a missing Redis hot-cache price from a truly empty CLOB book.

Acceptance criteria:
- [x] Architecture docs explicitly say V2 canonically reads executable BBO from Redis `pm:prices:{token_id}`.
- [x] Architecture docs state CLOB REST `/book` can be used as a targeted fallback when Redis BBO is missing for routable live D1/D2 NO candidates.
- [x] Docs explain why this mismatch can happen: Redis is a short-lived WebSocket-fed hot cache, while CLOB REST returns the current book for one token.
- [x] Monitoring guidance remains centered on the existing D1/D2 monitor and success criteria, with extra attention to `algo_skip: empty_book`, `REST BBO fallback refreshed`, accepted live NO order counts, and CLOB REST errors/rate limits.

Recurring watch schedule:
- First 48h after deployment: check every signal cycle or at least hourly for new `algo_skip: empty_book`, `REST BBO fallback refreshed`, live NO accepted counts, CLOB REST errors, and CLOB REST rate-limit warnings.
- Days 1-7: run one daily fallback summary with fallback attempts/successes from logs, empty-book rejects, accepted live NO orders, fills/cancels, and any CLOB REST failures.
- Days 8-14: keep daily D1/D2 success criteria checks before any roster/capital expansion; fallback summary can be folded into the daily rollout report if empty-book rejects stay near zero.
- After day 14: monitor weekly unless empty-book rejects, REST errors, or fallback volume spikes.

Validation:
- Docs updated in `docs/ARCHITECTURE_V2.md` and this story tracker.
- Runtime validation from the deployed fix: post-final-restart query showed `0` new empty-book rejects, D1/D2 monitor had `0` policy violations, and success criteria passed.

---

# Phase: Wallet Intelligence Sidecar
Mode: story
Started: 2026-04-30
Last updated: 2026-05-02
Status: Story WI-1 and WI-1A are done; WI-2 has an initial recurring report/trace implementation in progress. This phase adds a read-only analytics/intelligence layer for public competitor wallet behavior in Polymarket temperature markets. It does not route orders, change OMS/risk behavior, mutate existing production SQLite databases, or connect to CLOB.

Scope:
- Track watched public wallets only for highest-temperature markets.
- Normalize BUY YES and BUY NO trades; ignore SELL behavior in v1 except raw snapshot retention.
- Analyze activity by wallet, city, market date, bucket, side, and lead (`D-0`, `D-1`, `D-2`, `D-3+`).
- Store intelligence data in a separate SQLite sidecar under `data/wallet_analytics/`.
- Compare wallet behavior to OLS/XGB only as research attribution, never as live routing input.

Safety posture:
- Analytics-only; no live routing, OMS, risk, CLOB, launchd, Redis, or existing split-DB mutation.
- Sidecar DB is explicitly separate from `trading`, `weather`, and `market` routed databases.
- Public API limitations must be surfaced in report notes and snapshots.

---

## Story WI-1: Add Highest-Temperature Wallet Intelligence Sidecar
Status: done

As the research operator, I want a sidecar intelligence ledger for high-EV public wallets so that we can study competitor BUY YES/BUY NO behavior by lead, city, bucket, and model alignment without changing operational trading behavior.

Acceptance criteria:
- [x] Three watched wallets are defined: original friend, `0xa49b6ea0a604c581f2a9569db42c192b1c487054`, and `0x594edb9112f526fa6a80b8f858a6379c8a2c1c11`.
- [x] A read-only snapshot/sync path fetches public wallet trades and writes only to `data/wallet_analytics/wallet_intel.sqlite` or reports.
- [x] Normalized trade rows include wallet, timestamp, city, market date, bucket, BUY action, YES/NO side, price, size, notional, lead hours, and lead label.
- [x] Highest-temperature filtering is enforced; non-weather or non-highest-temperature markets are excluded from normalized intelligence rows.
- [x] Lead summaries report D-0, D-1, D-2, D-3+, and Unknown activity by count and notional.
- [x] Side-aware OLS/XGB comparison treats BUY YES as YES edge and BUY NO as NO edge.
- [x] The implementation does not import `v2.main`, connect to CLOB, modify existing routed DBs, or alter OMS/risk/config behavior.
- [x] Focused tests, a relevant regression slice, and a smoke command pass.

### Chunks:
- [x] Chunk 1: Add sidecar DB schema and sync CLI for watched public wallets — verified by focused sidecar tests and smoke sync to `/tmp/wallet_intel_smoke.sqlite`.
- [x] Chunk 2: Add side-aware lead summaries and model-alignment report output — verified by side-aware BUY YES / BUY NO alignment tests.
- [x] Chunk 3: Add focused tests for filtering, lead labels, side-aware rows, DB isolation, and analytics-only safety — verified by `tests/test_wallet_intelligence.py`.
- [x] Chunk 4: Run focused, regression, and smoke validation and document results — verified by commands below.

E2e tests: smoke passing
Docs updated: yes

Validation:
- `uv run pytest tests/test_wallet_intelligence.py -q --override-ini addopts=""`: 7 passed.
- `uv run ruff check wallet_analytics/intelligence.py scripts/sync_wallet_intelligence.py tests/test_wallet_intelligence.py`: passed.
- `uv run pytest tests/test_wallet_analytics.py tests/test_wallet_intelligence.py -q --override-ini addopts=""`: 22 passed.
- `uv run pytest tests/test_v2_config.py tests/test_oms.py -q --override-ini addopts=""`: 70 passed.
- `uv run python -m scripts.sync_wallet_intelligence --db-path /tmp/wallet_intel_smoke.sqlite --max-trades 5 --skip-model-alignment --no-report`: passed; wrote 11 normalized rows to a temp sidecar DB only.
- `uv run pytest -q --override-ini addopts=""`: 1745 passed, 5 skipped, with 1 unrelated websocket deprecation warning.
- `uv run --with bandit bandit -q wallet_analytics/intelligence.py scripts/sync_wallet_intelligence.py`: passed.
- Editor diagnostics clean for `wallet_analytics/intelligence.py`, `scripts/sync_wallet_intelligence.py`, `tests/test_wallet_intelligence.py`, and `docs/STORIES.md`.
- Safety grep found `wallet_analytics.intelligence` imports only in the new CLI and tests, not in V2/trading operational paths.

---

## Story WI-1A: Ensure XGB D-0 Shadow Coverage
Status: done

As the research operator, I want XGB D-0 shadow rows to persist even when live D-0 trading is blocked so that wallet D-0 analysis can compare against actual XGB same-day context.

Acceptance criteria:
- [x] XGB remains registered as shadow for D-0, D-1, and D-2.
- [x] D-0 live/primary gates suppress OLS/live dispatch only; they do not suppress registered XGB shadow logging when forecast and market data are fresh.
- [x] XGB shadow logging is independent of whether OLS produced a tradeable primary signal.
- [x] D-0 live BUY routing remains blocked by OMS policy; this change only adds research rows.
- [x] Focused and V2 regression tests pass.

Validation:
- `python -m pytest tests/test_v2.py -q --no-cov -k "d0_xgb_shadow or d0_noon_gate"`: passed.
- `python -m ruff check v2/signal_engine.py tests/test_v2.py`: passed.
- `python -m pytest tests/test_v2.py -q --no-cov`: passed.

---

## Story WI-2: Add Recurring Wallet Intelligence Analytics
Status: in-progress

Note:
- Daily `wallet_intelligence_daily_YYYYMMDD.{md,json}` and `wallet_intelligence_watchlist_YYYYMMDD.json` files are routine generated artifacts. Story tracking should capture schema, interpretation, or decision changes, not each stamped daily run.

As the research operator, I want recurring wallet intelligence reports with scripts, interpretation notes, and actionable watchlists so that competitor wallet behavior becomes repeatable evidence about strategy patterns and model usefulness instead of one-off analysis.

Acceptance criteria:
- [x] Daily report script builds `reports/wallet_intelligence_daily_YYYYMMDD.md` and `.json` from the sidecar DB.
- [x] Report starts with concise tables using simple language: Quick findings, Simple takeaways, Wallet archetypes, Watchlist actions, and Model gaps.
- [x] Operator-facing docs explain what each section means, why it exists, how it is computed, and what action/research decision it supports.
- [x] Three wallet archetypes are summarized every run: `original_friend` cheap YES convexity, `wallet_594e` high-confidence bucket/threshold behavior, and `wallet_a49b` consensus/confirmation behavior.
- [x] Report includes a lead-day split table for D-0, D-1, and D-2 research lanes.
- [x] OLS/XGB coverage decomposition explains labels in plain language with simple examples.
- [x] Watchlist JSON ranks `late_d0_no_watch`, `high_conf_threshold_watch`, `cheap_yes_convex_watch`, `consensus_confirm_watch`, and `model_gap_watch` candidates.
- [x] Documentation explains that all intelligence output is research-only and must not change OMS, risk, CLOB, Redis, launchd, or live routing behavior.

### Chunks:
- [x] Chunk 1: Add initial daily wallet intelligence report CLI — `scripts/build_wallet_intelligence_report.py` emits markdown/json/watchlist artifacts from the sidecar DB.
- [x] Chunk 2: Add `wallet_594e` threshold-tail classification — the report separates D-0 NO bucket elimination from 95c+ `>=` / `<=` threshold certainty.
- [x] Chunk 3: Add focused raw market trace CLI — `scripts/analyze_wallet_market_trades.py` inspects arbitrary public market questions, including non-highest-temperature positions, from raw snapshots or refreshed public trades.
- [ ] Chunk 4: Add WU-resolved PF tables and richer OLS/XGB adjacent-bucket decomposition.
- [ ] Chunk 5: Add recurring weekly stability rollup and dashboard-ready watchlist promotion gates.

Validation:
- Focused coverage lives in `tests/test_wallet_intelligence_report.py`.
- Latest recurring artifacts on disk: `reports/wallet_intelligence_daily_20260506.{md,json}` and `reports/wallet_intelligence_watchlist_20260506.json`.
- Future validation notes should capture schema or interpretation changes, not each stamped daily report.

---

## D0N: D-0 Running-Max Nowcast Research

Research-only. D-0 BUYs remain blocked. The strategy is weather-first running-max / nowcast selection; `wallet_594e` is used only as external evidence, timing reference, and benchmark.

| Story | Status | Done When |
|---|---|---|
| D0N-1 WU intraday probe | Implemented in branch | Same-day WU probe reports local-date observations, staleness, running max, and sanitized failures |
| D0N-2 D-0 scoring primitives | Implemented in branch | Bucket parsing, settlement math, price bands, and candidate classification have unit coverage |
| D0N-3 D-0 replay loaders | Implemented in branch | Running max, WU final max, and market quote loaders are no-lookahead and read-only |
| D0N-4 Wallet report nowcast section | Implemented in branch | Daily wallet report can include D-0 running-max evidence without requiring wallet participation |
| D0N-5 Weather-first backtest | Implemented in branch | Backtest CLI reports PF, ROI, yield, max loss, and wallet participation slices |
| D0N-6 Dedicated shadow/paper ledger | Implemented in branch | Weather-first D-0 candidates and simulated fills persist only in `d0_shadow_*` tables, with no `v2_orders` dry bridge |
| D0N-7 Dashboard and ops monitor | Implemented in branch | Dashboard/API and `ops_metrics` expose 24h D-0 candidate count, paper fills, source-age p95, stale-source count, settled PF, and settled net P&L |
| D0N-8 Dry-OMS bridge review gate | Deferred | Existing `v2_orders mode='dry'` integration requires 10 active shadow/paper days, at least 20 paper candidates, PF/ROI gate pass, and explicit operator approval |

### D0N LIVE Readiness Ladder

No D-0 nowcast output can route live orders from this research plan. Movement toward LIVE must pass each gate in order.

| Gate | Required Evidence | Result |
|---|---|---|
| Research-only replay passed | No-lookahead replay covers at least 30 settled weather-first replay candidates or 20 market-days, whichever takes longer; PF >= 1.25 and ROI is positive after conservative fees/slippage assumptions; required slices include city, source tier, local hour band, bucket state, and price band; no single loser cluster by city/source tier/bucket state explains >35% of gross losses without documented mitigation; max modeled drawdown/loss is reviewed before promotion | Eligible for daily shadow reporting only |
| Daily shadow report with no routing | Daily shadow runs for at least 10 active market-days; produces dated artifacts under `reports/`; includes unresolved D-0 candidates, source age, coverage, executable quotes, and resolved follow-up without OMS/risk/CLOB writes; has no missing required D-0 fields and zero source-age threshold breaches for two consecutive runs | Eligible for paper-trade shadow design |
| Paper-trade shadow using executable book snapshots only | Paper-trade shadow runs for at least 10 active market-days and at least 20 candidates with explicit fill/no-fill outcomes; paper fills use contemporaneous executable BBO/depth snapshots only, never hindsight wallet fill prices or midpoint assumptions; produces dated artifacts under `reports/`; keeps PF >= 1.0 and ROI >= 0 after conservative fees/slippage; has no unmitigated loss cluster above 35% | Eligible for promotion review |
| Explicit human approval to draft LIVE canary | Operator approves the evidence package and confirms D-0 live BUYs remain blocked until a separate implementation plan exists | Eligible to write a tiny-canary plan |
| Separate tiny-canary implementation plan before any live routing | New plan defines scope, kill switches, sizing, OMS/risk checks, monitoring, rollback, and verification | Only then can live-routing code be considered |

### Observability

| Metric / Monitor | Why | Alert Threshold |
|---|---|---|
| `d0_shadow_source_age_p95_min` | Stale observations can make a dead bucket look safer than it is | Alert if p95 source age is >75 minutes for the latest 24h shadow window |
| Source coverage by city/source tier | Missing WU or fallback coverage can bias replay and shadow reports toward easy markets | Alert if any active city/source tier has coverage below 80% during market-local 14:00-20:00 |
| WU probe failure and sanitized error class counts | Repeated failures can hide source outages, quota issues, or station mapping problems | Alert if WU sanitized error class count is >3 per station/day or on any auth/quota error |
| `d0_shadow_candidates_24h` and `d0_shadow_paper_fills_24h` | Sudden drops or spikes may mean parser, market-loader, or source-quality regressions | Alert on daily operator review if candidate count changes >3x day over day or drops to zero during an active market window |
| Replay and shadow PF/ROI/miss/loss clusters | Promotion decisions need drift checks, not only headline winners | `d0_shadow_settled_pf` uses a settled-candidate window, not the 24h candidate window; alert if shadow/replay PF is below 1.0, ROI is below 0, or miss/loss cluster share >35% over the latest 20 settled candidates or 10 active market-days, whichever takes longer |

Regression:

```bash
uv run pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py tests/test_wallet_intelligence_report.py tests/test_d0_e2e.py tests/test_d0_shadow_store.py tests/test_d0_shadow_benchmark_cli.py tests/test_story18_diagnostics.py tests/test_ops_monitor.py -v --override-ini addopts=''
```

Expected: all D-0 nowcast research tests pass.

Smoke:

```bash
uv run python -m scripts.build_wallet_intelligence_report --lookback-days 7 --no-write
uv run python -m scripts.build_wallet_intelligence_report --lookback-days 7 --include-d0-nowcast --weather-db-path data/weather.db --market-db-path data/market_ts.db --no-write
uv run python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports
uv run python -m scripts.run_d0_shadow_benchmark --weather-db-path data/weather.db --market-db-path data/market_ts.db --trading-db-path data/trading.db
uv run python -m scripts.settle_d0_shadow_benchmark --weather-db-path data/weather.db --trading-db-path data/trading.db
```

Expected: report/backtest commands exit 0 and render report text or artifacts; shadow commands write only `d0_shadow_*`, ops monitor writes only `ops_metrics`, and neither path writes `v2_orders`. If local real DBs are unavailable in a worktree, run the temp-DB E2E test as the required functional proof and report the real-data smoke failure explicitly.

---

# Phase: NO-Only Live Roster + D-1 Routing Rebalance
Mode: tight
Started: 2026-04-29
Last updated: 2026-04-29
Status: Implementation in progress on branch `feat/no-only-roster-routing-plan`. NR-1 through NR-5 are implemented and focused tests pass; NR-6 replay and focused tests are complete, active live policy is OLS-confirmed D-1 NO plus capped additive XGB D-1 NO, and the Apr 29 approved restart/first-cycle policy watch is complete with no accepted or filled YES, non-D1, or NO `70-85c` live BUYs. Capped-XGB order observation and the 3-day watch remain active. This phase converts live BUY routing to NO-only D-1, disables new live YES BUYs while preserving YES shadow telemetry and existing YES exits, rebalances the live roster around post-epoch NO edge, and onboards Lagos, Guangzhou, and Kuala Lumpur as capped probation cities behind an explicit readiness env gate.

Analytics basis:
- Current live-city D-1 NO post-epoch target policy (`OLS confirmed + XGB all, drop 70-85c`) scored PF 1.70, ROI/$ 15.1%, daily Sharpe 0.88 across 415 rows / 21 dates.
- All-city broad NO routing diluted edge to PF 1.15, so expansion is selective, not all-city.
- Strong shadow additions: Beijing, Moscow, Tokyo, Chicago, Dallas.
- Thin probation additions: Lagos, Guangzhou, Kuala Lumpur.
- Keep Chengdu by operator decision despite being just below PF 1.5 in the latest target-policy city slice.

Target live roster and starting allocations:

| City | Allocation | Status |
|---|---:|---|
| Istanbul | 12% | keep / top NO performer |
| Chongqing | 11% | keep / top NO performer |
| Singapore | 10% | keep / top NO performer |
| Taipei | 8% | keep / target-policy pass |
| Beijing | 8% | add / shadow pass |
| Shenzhen | 7% | keep / target-policy pass |
| Moscow | 7% | add / shadow pass |
| Toronto | 6% | keep / target-policy pass |
| Shanghai | 6% | keep / target-policy pass |
| Tokyo | 6% | add / shadow pass |
| Chengdu | 5% | keep by operator decision |
| Chicago | 4% | add / shadow pass |
| Dallas | 4% | add / shadow pass |
| Lagos | 2% | add / probation, thin sample |
| Guangzhou | 2% | add / probation, thin sample |
| Kuala Lumpur | 2% | add / probation, thin sample |

Cities to remove from the default live roster: Ankara, Buenos Aires, Jakarta, Sao Paulo.

Routing target:
- New live BUYs are D-1 NO only.
- OLS D-1 NO routes live only when XGB confirms NO for the same city/date/bucket.
- XGB D-1 NO routes as a capped additive live sleeve by default.
- D-1 NO live BUY candidates may route only outside the NO `70-85c` price band.
- New live YES BUYs are blocked; YES signals remain shadow-logged for core/lotto review.
- Existing YES positions keep tracked SELL / TP exit eligibility.
- Overlapping OLS/XGB live candidates for the same city/date/bucket are deduped so the system cannot double-buy.

---

## Story NR-1: Rebalance Live NO Roster
Status: done

As the operator, I want the default live city roster and allocations updated to the NO-edge target set so that live capital is concentrated in cities that passed the post-epoch NO policy review.

Acceptance criteria:
- [x] `v2/config.py` default live allocations use the 16-city roster above.
- [x] Ankara, Buenos Aires, Jakarta, and Sao Paulo are removed from default live allocations.
- [x] Beijing, Moscow, Tokyo, Chicago, Dallas, Lagos, Guangzhou, and Kuala Lumpur are added to default live allocations.
- [x] Chengdu remains in the live roster.
- [x] Allocations sum exactly to 1.0 and fail fast if they drift.
- [x] Env override behavior for `V2_LIVE_CITIES` remains unchanged.
- [x] Roster comments document the Apr 29 NO-only evidence basis and probation status for Lagos, Guangzhou, and Kuala Lumpur.

Error handling:
- Allocation sum mismatch raises at import, as today.
- Unknown city names in the default roster are caught by an explicit validation test or startup sanity check before live routing.
- Probation cities with incomplete readiness checks are capped or disabled by policy until readiness passes; they must not silently route full-size live orders.

### Chunks:
- [x] Chunk 1: Update default live allocations and roster comments — verified by import/allocation sanity check.
- [x] Chunk 2: Add or extend config tests for allocation sum, roster membership, and env override behavior — verified by `tests/test_v2_config.py`.
- [x] Chunk 3: Add probation-city readiness guard or explicit TODO hook if readiness cannot be enforced in config alone — verified by probation cap config test.

E2e tests: not applicable for config-only roster change; focused config regression passed.
Docs updated: yes (`docs/STORIES.md`, `docs/TODO.md`, `docs/ARCHITECTURE_V2.md`)

Validation:
- `tests/test_v2_config.py -q --no-cov`: 8 passed.
- `tests/test_v2_config.py -q`: assertions passed, but repo-wide coverage gate failed because the focused slice covered 0.80% against the 25% threshold.
- Editor diagnostics clean for `v2/config.py` and `tests/test_v2_config.py`.
- Import sanity: allocation sum 1.0, 16 live cities, probation cities capped at 2%.
- `git diff --check`: passed.

---

## Story NR-2: Disable New Live YES BUYs, Preserve YES Shadow And Exits
Status: done

As the trading system, I want new live YES BUYs blocked while YES signals continue to be logged in shadow so that weak live YES execution stops without losing data for future YES core/lotto analysis.

Acceptance criteria:
- [x] New live YES BUY signals are rejected before CLOB posting.
- [x] YES signal rows continue to be written for shadow analysis, including core and lotto bands.
- [x] Existing YES positions retain tracked SELL / TP exit eligibility.
- [x] Rejection rows include `yes_live_buy_disabled`.
- [x] Dry mode can still emit YES telemetry for analysis without creating live BUYs.
- [x] Validator telemetry can distinguish YES disabled policy rejects from OMS or CLOB failures through order reject reasons.

Error handling:
- A YES BUY that reaches OMS in live mode is rejected fail-closed with a WARNING and persisted reject reason.
- YES SELL / TP exits must not inherit the BUY block; tests cover this explicitly.
- Missing side or malformed signal side is rejected with a clear reason instead of falling through to live placement.

### Chunks:
- [x] Chunk 1: Locate the correct live BUY gate in signal dispatch / OMS and add a side-specific YES BUY block.
- [x] Chunk 2: Preserve shadow signal logging and existing YES exit path behavior.
- [x] Chunk 3: Add focused tests for YES BUY reject and preserve existing tracked SELL coverage.

E2e tests: full live e2e deferred to NR-6 capped rollout; focused OMS regression passed.
Docs updated: yes (`docs/STORIES.md`, `docs/TODO.md`, `docs/ARCHITECTURE_V2.md`, `docs/CHANGELOG.md`)

Validation:
- `tests/test_oms.py`: live YES BUY reject covered by `yes_live_buy_disabled`; tracked SELL tests still pass.
- Focused impacted suite: 93 passed with `--no-cov`.

---

## Story NR-3: Enforce D-1 NO-Only Live Routing
Status: done

As the live signal router, I want live BUYs limited to D-1 NO candidates that satisfy the approved OLS/XGB rules so that the live book matches the PF >= 1.5 policy tested in the post-epoch replay.

Acceptance criteria:
- [x] Live BUY routing accepts only `lead_hours == 24`.
- [x] Live BUY routing accepts only `side == NO`.
- [x] OLS D-1 NO requires same-key XGB NO confirmation (`xgb_confirmed=1`, `xgb_disagree=0`, or equivalent resolved same-key lookup).
- [x] OLS D-1 NO with XGB missing fails closed for live BUYs.
- [x] D-1 NO can route live only if NO entry price is outside the `70-85c` band.
- [x] D-1 NO in `70-85c` is rejected with a specific reason.
- [x] OLS/XGB overlap for the same city/date/bucket is deduped before live order creation.
- [x] Dry/shadow ledgers still record rejected or non-routed candidates for ongoing analysis.

Error handling:
- Missing XGB confirmation data for OLS NO produces a policy reject, not a fail-open live BUY.
- Missing price for XGB band classification produces a policy reject with a diagnostic reason.
- Duplicate same-key OLS/XGB candidates produce exactly one live BUY candidate; duplicates are logged for audit.
- Unexpected lead/side/model values are rejected with clear reason codes.

### Chunks:
- [x] Chunk 1: Add explicit D-1 and NO-only live BUY gates.
- [x] Chunk 2: Implement OLS NO XGB-confirmation requirement with fail-closed behavior.
- [x] Chunk 3: Implement live NO `70-85c` exclusion and reason-code telemetry.
- [x] Chunk 4: Add same-key OLS/XGB live deduping before OMS order creation.
- [x] Chunk 5: Add focused tests for each accept/reject path.

E2e tests: full live e2e deferred to NR-6 capped rollout; focused OMS and signal-engine regressions passed.
Docs updated: yes (`docs/STORIES.md`, `docs/TODO.md`, `docs/ARCHITECTURE_V2.md`, `docs/CHANGELOG.md`)

Validation:
- OMS policy tests cover non-D1, YES, OLS missing confirmation, live NO `70-85c`, unsupported live source behavior, and probation readiness blocking.
- Signal-engine test covers pre-OMS same-key OLS/XGB dedup by city/date/bucket/side/lead while leaving dry/shadow paths untouched.
- Focused impacted suite: 93 passed with `--no-cov`.

---

## Story NR-4: Add XGB NO Pilot Controls And Sizing Cap
Status: done

As the risk manager, I want XGB-only D-1 NO live routing enabled with explicit rollback toggles and sizing caps so that XGB can add edge without inheriting oversized shadow notional or feature-lineage risk.

Acceptance criteria:
- [x] XGB live BUY routing is enabled by default for D-1 NO and can be disabled with an explicit config toggle.
- [x] XGB-only live size can be capped or multiplied independently of OLS sizing.
- [x] XGB logged shadow sizing remains available for analysis but does not automatically become live size.
- [x] XGB feature-lineage caveat is documented in routing comments and rollout docs.
- [x] Validator output can report XGB accepted/rejected counts by reason and band.

Error handling:
- If XGB pilot toggle is turned off for rollback, XGB live BUY candidates are rejected with `xgb_live_pilot_disabled`.
- If size cap config is invalid, startup fails or falls back to a safe zero-live-size state with ERROR logging.
- If XGB feature or lineage metadata is missing, live routing warns and follows the configured pilot policy rather than silently sizing full.

### Chunks:
- [x] Chunk 1: Add XGB pilot config and size cap/multiplier.
- [x] Chunk 2: Wire XGB sizing cap into live BUY sizing without changing shadow sizing.
- [x] Chunk 3: Add validator/reporting counters for XGB policy accept/reject reasons.
- [x] Chunk 4: Add tests for toggle off, cap applied, and invalid cap handling.

E2e tests: full live e2e deferred to NR-6 capped rollout; focused config/OMS/validator regressions passed.
Docs updated: yes (`docs/STORIES.md`, `docs/TODO.md`, `docs/ARCHITECTURE_V2.md`, `docs/CHANGELOG.md`)

Validation:
- `V2_XGB_LIVE_PILOT_ENABLED` defaults true for the capped additive D-1 NO sleeve.
- `V2_XGB_LIVE_SIZE_MULTIPLIER` and `V2_XGB_LIVE_MAX_SIZE_USD` are strict parsed and fail startup on invalid negative values.
- Validator section 9 reports XGB live policy activity by reason and price band.
- Focused impacted suite: 93 passed with `--no-cov`.

---

## Story NR-5: Onboard Lagos, Guangzhou, And Kuala Lumpur Safely
Status: done

As the data pipeline, I want Lagos, Guangzhou, and Kuala Lumpur onboarded through the full new-market readiness checklist so that probation live allocations cannot route on incomplete forecasts, WU labels, ERA5 climatology, or XGB atmospheric features.

Acceptance criteria:
- [x] Each city is confirmed in market snapshots and base config before live routing.
- [x] Each city has configured Open-Meteo NWP rows above the readiness threshold.
- [x] Each city has WU daily backfill sufficient for resolver-aligned evaluation.
- [x] Each city has ERA5 climatology coverage sufficient for model prediction.
- [x] Each city has atmospheric feature coverage sufficient for XGB pilot use.
- [x] Backfill verification reports NWP rows, ERA5 rows, atmospheric coverage, and WU days for each city.
- [x] If any readiness check fails, that city remains shadow-only or zero-capped live until fixed.

Error handling:
- Open-Meteo 429 or transient API failures retry according to the new-market runbook.
- Missing ERA5 or WU data blocks live enablement for the city with an explicit readiness reason.
- Missing XGB atmospheric coverage blocks XGB live routing for the city while allowing OLS/shadow evaluation if otherwise safe.
- Unknown station or WU mapping is logged and documented before any live allocation is enabled.

### Chunks:
- [x] Chunk 1: Verify city configs, coordinates, units, time zones, WU mappings, and NWP model availability.
- [x] Chunk 2: Run required NWP, ERA5, atmospheric, and WU backfills for each city.
- [x] Chunk 3: Add readiness verification artifact and gate probation live status on it.
- [x] Chunk 4: Update city onboarding documentation and changelog entries.

E2e tests: full live e2e deferred to NR-6 capped rollout; readiness checker and config/OMS regressions passed.
Docs updated: yes (`docs/STORIES.md`, `docs/TODO.md`, `docs/ARCHITECTURE_V2.md`, `docs/CHANGELOG.md`)

Readiness result, Apr 29:

| City | Station | NWP Rows | ERA5 Rows | Atmo % | WU Days | Status |
|---|---:|---:|---:|---:|---:|---|
| Guangzhou | ZGGG | 130621 | 23742 | 78.6 | 99 | READY |
| Kuala Lumpur | WMKK | 392399 | 23742 | 77.9 | 107 | READY |
| Lagos | DNMM | 130403 | 23742 | 78.8 | 89 | READY |

Market snapshot verification, Apr 29:

| City | Snapshot Rows | First Date | Last Date |
|---|---:|---|---|
| Lagos | 312323 | 2026-04-09 | 2026-05-01 |
| Guangzhou | 189992 | 2026-04-15 | 2026-05-01 |
| Kuala Lumpur | 512864 | 2026-04-03 | 2026-05-01 |

Operational posture: the three cities are READY by the checker, but live BUYs still fail closed until `V2_LIVE_PROBATION_READY_CITIES` explicitly includes the city names during rollout.

Validation:
- `scripts/check_probation_city_readiness.py` uses the actual `{primary_station}_ERA5` convention: `DNMM_ERA5`, `ZGGG_ERA5`, `WMKK_ERA5`.
- `/Users/sabre/polymarket/.venv/bin/python -m scripts.check_probation_city_readiness`: exit 0, all three READY.
- Focused impacted suite: 93 passed with `--no-cov`.

---

## Story NR-6: Validate And Roll Out The NO-Only Policy
Status: in progress; active capped-XGB replay/focused tests done, Apr 29 restart complete, first-cycle policy watch passed, capped-XGB order observation and 3-day monitoring still active

As the operator, I want the new roster and routing policy validated in dry, frozen-live, and capped-live stages so that we can reach PF >= 1.5 without accidental YES buys, D-0 buys, or oversized XGB exposure.

Acceptance criteria:
- [x] Post-epoch and post-fix replay reports are regenerated for the exact implemented policy.
- [x] Focused tests for Stories NR-1 through NR-5 pass.
- [x] `validate_v2_execution`, collector checks, post-restart health, and live reconcile checks pass before live enablement.
- [x] First live cycle runs under explicit cap or readiness gate with zero accepted/filled YES BUYs, zero accepted/filled D-0 BUYs, zero accepted/filled live NO `70-85c` BUYs, and no duplicate same-key active BUYs.
- [x] Rollback procedure is documented and executable via env/config toggles.
- [ ] Daily monitoring for the first 3 trading days reports live PF, reject reasons, capped XGB accepted/rejected counts, city exposure, and YES shadow accrual.

Error handling:
- Any policy violation freezes live placement and opens a rollback checklist.
- Failed CLOB/DB reconciliation freezes new live BUYs until resolved.
- New-city readiness drift disables the affected city live allocation before the next signal cycle.
- Replay PF below 1.5 blocks promotion unless the operator explicitly overrides and documents the override.

### Chunks:
- [x] Chunk 1: Build or run exact-policy dry replay and save a report artifact.
- [x] Chunk 2: Run focused unit/integration tests and validators — focused tests and ops validators completed with documented rollout warnings.
- [x] Chunk 3: Execute frozen-live observation cycle and confirm policy rejects/accepts — Apr 29 restart complete; first-cycle policy watch passed.
- [ ] Chunk 4: Execute capped-live rollout and reconcile orders/fills — live reconcile is clean; capped-XGB accepted/rejected observation remains pending because the first post-restart cycle had 0 XGB live candidates.
- [x] Chunk 5: Update runbooks, docs, and monitoring checklist for the 3-day watch.

E2e tests: first post-restart policy watch passing; capped-XGB order/fill observation and 3-day monitoring still active
Docs updated: yes (`docs/STORIES.md`, `docs/TODO.md`, `docs/ARCHITECTURE_V2.md`, `docs/CHANGELOG.md`)

Replay artifact:
- `reports/no_only_policy_replay_20260429_231127.md`
- `reports/no_only_policy_replay_20260429_231127.json`
- `reports/no_only_policy_replay_20260429_234246.md`
- `reports/no_only_policy_replay_20260429_234246.json`

Replay result:

| Policy | N | Dates | PF | P&L | ROI |
|---|---:|---:|---:|---:|---:|
| OLS-confirmed, no XGB additive | 169 | 11 | 1.58 | +$1,226.88 | 14.8% |
| XGB D-1 NO capped additive | 438 | 21 | 1.88 | +$787.19 | 18.1% |
| Active live: OLS-confirmed + capped XGB | 462 | 21 | 1.67 | +$1,761.78 | 15.7% |

Ops validation, Apr 29:
- Focused unit/integration: `208 passed` with `--no-cov` across `tests/test_v2.py`, `tests/test_v2_config.py`, `tests/test_oms.py`, and `tests/test_split_db_ops_scripts.py` after the replay/policy updates.
- `scripts.replay_no_only_policy --output-dir reports`: exit 0; OLS-confirmed rollback and active capped-XGB live gates passed.
- `scripts.validate_v2_execution --hours 24`: printed `VERDICT: PASS` but exited 1 because YES-watch remains WARN on historical live YES loss; this supports the YES disablement.
- `scripts.validate_v2_collectors --hours 48 --check`: OK, exit 0.
- `scripts.health_check --post-restart`: GO, exit 0.
- `scripts.post_restart_gate`: WARN, exit 1, only `story23_daily_validation` panel-gap warning (`max abs(panel_gap)=5.5C`).
- `scripts.reconcile_live --fills`: exit 0, 54 positions checked, 0 discrepancies; CLOB returned empty for consumed orders as expected.
- `scripts.reconcile_wallet_drift --json`: exit 0, committed live gap +$2.14, no off-book DB BUY rows; Cloudflare 403s were logged during some API calls.

Approved restart and first-cycle watch, Apr 29:
- Operator approved restart; `launchctl kickstart -k gui/$(id -u)/com.polymarket.v2` moved `com.polymarket.v2` from PID `10264` to PID `93289`.
- Post-restart gates: `scripts.health_check --post-restart` GO; `scripts.validate_v2_execution --hours 24` PASS; `scripts.validate_v2_collectors --hours 48 --check` PASS; `scripts.post_restart_gate` WARN only on known Story 23 panel-gap warning.
- First post-restart window (`>= 2026-04-29 23:50:52 UTC`) produced 257 signals and 26 live BUY audit rows: 8 YES rows all rejected with `yes_live_buy_disabled`; 5 NO `70-85c` rows with 0 accepted/filled; 0 non-D1 rows; 0 open/filled live BUYs; 0 duplicate active same-key BUY groups.
- XGB live BUY count was 0 in the first post-restart window, so capped-XGB behavior remains on the 3-day watch list rather than signed off from runtime fills.
- Post-restart reconcile: `scripts.reconcile_live --fills` exit 0, 54 positions checked, 0 discrepancies; `scripts.reconcile_wallet_drift --json` exit 0 with wallet USDC above expected by $394.64.

Pre-restart runtime observation, Apr 29:
- Last 24h live BUY table still shows old-runtime behavior: 53 YES BUYs and 31 NO `70-85c` BUYs.
- D-0 live BUY count is 0, XGB live BUY count is 0, and duplicate active same-key live BUY groups are 0. XGB count should become positive only after restart onto this branch.
- Conclusion: old-runtime violations are historical. The restarted runtime shows no accepted/filled policy violations; NR-6 remains open only for capped-XGB runtime observation and the 3-day watch.

Rollback controls:
- Freeze all live placement with `V2_LIVE_ORDER_PLACEMENT_ENABLED=false`.
- Disable additive XGB with `V2_XGB_LIVE_PILOT_ENABLED=false`.
- Keep probation cities fail-closed by omitting them from `V2_LIVE_PROBATION_READY_CITIES`.
- Revert roster scope with `V2_LIVE_CITIES=<comma-separated prior roster>` if needed during launchd restart.
- Keep tiny-live bounds available through `V2_TINY_LIVE_MAX_ORDERS` and `V2_TINY_LIVE_MAX_NOTIONAL_USD`.

3-day watch checklist after approved restart:
- Run `scripts.validate_v2_execution --hours 24` daily and inspect YES disabled rejects, live NO `70-85c` rejects, capped XGB accepted/rejected counts, and city exposure.
- Run `scripts.reconcile_live --fills` and `scripts.reconcile_wallet_drift --json` daily until committed gap and fill state are stable.
- Confirm zero live YES BUYs, zero D-0 BUYs, zero live NO `70-85c` BUYs, capped XGB D-1 NO only, and zero duplicate active same-key BUY groups after each signal cycle.
- Keep YES shadow accrual in the validator/dashboard for future YES core/lotto review.

---

# Phase: CLOB V2 Cutover Upgrade
Mode: tight
Started: 2026-04-28
Last updated: 2026-04-29
Status: CLOB V2 cutover is operationally proven. Chunks 1-5 are implemented; manual tiny BUY/cancel, scoped live BUYs, and tracked live SELL/TP path have all posted through the V2 SDK. Weather markets use CLOB V2 market metadata when available and 0.01 as the fallback. Remaining work is monitoring, reconcile cadence, and docs/ops hygiene.

---

## Story V2-1: Freeze Live Order Placement
Status: done; live order placement now runs under explicit production controls

As the operator, I want live order placement frozen while data collection and dry signal flow continue so that V1 CLOB SDK paths cannot post broken orders during the Apr 28 V2 migration.

Acceptance criteria:
- [x] Live BUY placement is blocked behind an explicit readiness gate that defaults off
- [x] Live SELL/TP exit placement is blocked by the same readiness gate
- [x] Direct `Exchange.place_order()` / `post_signed_order()` calls fail closed before loading the SDK client
- [x] Blocked live BUY attempts persist a rejected audit row with a specific reason
- [x] Blocked live SELL attempts log and do not create a CLOB order
- [x] Focused tests pass
- [x] Targeted regression check passes

Error handling:
- Closed readiness gate -> WARNING log plus `clob_v2_readiness_gate` reject reason for live BUY signals
- Closed readiness gate on live exit -> WARNING log and no order insert/post
- Direct exchange post attempt while gate is closed -> WARNING log and `None` response before SDK client load

### Chunks:
- [x] Chunk 1: Fail-closed live placement/readiness gate - operator signed off; verified (`49 passed`: `tests/test_oms.py`, `tests/test_exchange_safety.py`; `validate_v2_execution`, `validate_v2_collectors --check`, and `health_check --post-restart` passed)
- [x] Chunk 2: V2 SDK dependency/import/constructor smoke - implemented `v2.clob_client`, declared `py-clob-client-v2>=1.0.0`, updated `uv.lock`, and added SDK constructor/API smoke tests
- [x] Chunk 3: V2 order create/post/get/cancel normalization - `v2.exchange.Exchange` now uses `py_clob_client_v2`, V2 `create_or_derive_api_key`, V2 `OrderArgs`, `post_order`, `get_open_orders`, and `cancel_order(OrderPayload)` with OMS-compatible response normalization
- [x] Chunk 4: Market metadata cache with 0.01 weather tick fallback - cached `get_clob_market_info(condition_id)`, normalized `mts`, wired condition metadata into OMS/execution/MM order calls, and preserved 0.01 as the no-metadata weather fallback
- [x] Chunk 5: pUSD collateral sanity and tiny-live runbook update - centralized V2 pUSD collateral balance handling, pinned V2 pUSD/exchange addresses and 6-decimal balance parsing, and updated restart/tiny-live docs

Test evaluation:

| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| `OMS.on_signal()` live BUY gate | Immediate if tested, otherwise money-moving | Money | Rarely | UNIT TEST | Must fail closed before any SDK post |
| `OMS.submit_position_exit()` live SELL gate | Hours if a TP fires unattended | Money | Rarely | UNIT TEST | SELL exits are also live CLOB posts |
| `Exchange.place_order()` / `post_signed_order()` backstop | Immediate in focused test | Money | Rarely | UNIT TEST | Protects non-OMS callers such as MM/multi-step algos |
| Startup log | Immediate operator visibility | Low | Rarely | Manual/log check | Config visibility, not core logic |

E2e tests: passing for Chunk 1 sign-off (`validate_v2_execution`, `validate_v2_collectors --check`, `health_check --post-restart` on 2026-04-28). Chunk 2-5 regression passed: `pytest --no-cov tests/test_startup_reconcile.py tests/test_exchange_safety.py tests/test_exchange_v2_adapter.py tests/test_clob_client_v2.py tests/test_oms.py -q` (`69 passed`), `git diff --check`, `validate_v2_execution --hours 24`, `validate_v2_collectors --hours 48 --check`, `health_check --post-restart`, and `post_restart_gate`. Tiny-live cap regression later passed the focused OMS/exchange suite (`51 passed`).
Runtime check: V2 service loaded the full CLOB V2 adapter and startup reconciliation. The latest operator validation shows exactly one `v2.main` process, clean fill reconciliation, clean dashboard smoke, healthy signal volume, zero prediction failures, clean split-DB hygiene, fresh live obs, and a TP SELL chain with both order and fill evidence. `post_restart_gate` and `story23_daily_validation` currently WARN only because no resolved live-city accuracy rows are available yet for the newest window.
Docs updated: yes

Tiny-live approval follow-up (2026-04-28): added opt-in process caps `V2_TINY_LIVE_MAX_ORDERS` and `V2_TINY_LIVE_MAX_NOTIONAL_USD` so the first live V2 window can be bounded by count and notional while preserving default frozen behavior. Focused regression passed: `tests/test_oms.py tests/test_exchange_safety.py tests/test_exchange_v2_adapter.py tests/test_clob_client_v2.py`.

Capped tiny-live attempt (2026-04-28): launched an approved 25-minute window with `V2_LIVE_ORDER_PLACEMENT_ENABLED=true`, `V2_TINY_LIVE_MAX_ORDERS=1`, and `V2_TINY_LIVE_MAX_NOTIONAL_USD=35`, then re-froze in the monitor cleanup path. No postable live order appeared during the window; no cancel was needed.

Manual tiny live proof (2026-04-28): placed and cancelled a tiny GTC BUY through the CLOB V2 SDK. Order `0x1822f0bccd4b1f05834dce0307c30da2630208e7b8925efd54d9eac66b2c2222` posted live, appeared on CLOB as `LIVE`, and cancelled cleanly as `CANCELED`. This cleared SDK signing, GTC post, open-order visibility, and cancel semantics.

Scoped live BUY proof (2026-04-28): enabled a bounded four-city live run (`Jakarta`, `Singapore`, `Chongqing`, `Toronto`) with `V2_TINY_LIVE_MAX_ORDERS=3` and `V2_TINY_LIVE_MAX_NOTIONAL_USD=75`. Jakarta/Singapore live BUY rows posted/partially filled (`10499`, `10528`, `10529`) for about `$74.95` total, hitting the intended cap. After this proof, tiny caps were removed from the production launchd environment because they also block live SELL exits.

Tracked live SELL proof (2026-04-29): placed a manual tracked SELL for Toronto `13°C` Apr 29 against position `4259`, targeting 20% of the position. DB order `10562`, CLOB ID `0x6b1cf4ce5f1480caa348a3d3654725b15a7a8fa88a78d70b2169b637096879ca`, matched `21.1` shares; the position remained open with `84.43` shares. This clears the live SELL/TP order path from OMS to CLOB fill reconciliation.

Monitoring closeout (2026-04-29): operational proof is complete. Next three-day plan is read-only daily monitoring: `health_check --post-restart`, `post_restart_gate --json`, `validate_v2_execution --hours 24`, `validate_v2_collectors --hours 48 --check`, `reconcile_live --fills`, `reconcile_wallet_drift --json`, Story 23 validation, and YES TP/SELL audit. Escalate only if process count drifts, CLOB/DB fills mismatch, committed-cash gap reopens, prediction failures appear, signal volume collapses, or live SELL/TP evidence stops mapping cleanly to fills.

---

# Phase: PF 1.5 — Running Max Guard + Sizing + Risk (Pillars 1,3,4,7)
Mode: batch
Started: 2026-04-11
Last updated: 2026-04-26
Status: Stories 1-3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 21, 22, 23, 24, 25, 26 done. Story 4 blocked on shadow data. Story 15 closed as superseded by Story 21's constrained selector. Story 19 contingent. Apr 20 governance follow-up: P6a scorecard automation shipped and US D-1 NO now has a persisted shadow telemetry lane (`us_d1_no_shadow`) loaded in runtime without changing live routing. Apr 21 governance follow-up: the Apr 22 governance package and live-city roster review are shipped, Toronto replaced Milan at 5%, and the latest V2 restart rolled PID `51463` -> `14152`. Apr 22 Story 23 follow-up: Story 23 is formally signed off. Apr 22 roster follow-up: hold the current 15-city live roster unchanged; `Wellington` remains the first replacement candidate for `Seoul`, but the latest trainer-cycle artifact keeps `Wellington` `audit_failed` (`behavior_panel_gap_p95`) while `Seoul` remains `published`, so the swap stays gated pending audit clearance or an explicit override. Apr 22 observability follow-through: section 7 now includes per-segment reject reasons, section 8 now reports XGB shadow coverage by lead, and the dashboard System Health panel exposes `/api/ops-segment-gap` plus `/api/ops-xgb-shadow` for the daily sleeve-gap and XGB additive-value watch. Apr 23 XGB follow-through: section 8 now splits non-D1 `ScopeErr` anomalies from true D-1 live blocks, `docs/XGB_RECURRING_ANALYTICS.md` defines the recurring governance loop, the refreshed all-lead artifact (`reports/xgb_ols_post_epoch_20260423_043217.md`) adds explicit D-0/D-1/D-2 shadow monitoring to the comparison section, and the V2 service was restarted through launchd (PID `73033` -> `50366`) so fresh post-restart rows are back to D-1-only. `health_check --post-restart` is GO; Apr 23 live-integrity follow-through reduced `committed_live_gap_usdc` to `-0.55`, `post_restart_gate` now passes `ops_metrics_snapshot`, and the remaining WARN is Story 23 daily validation only. Apr 26 YES follow-through: section 9 now reports live/dry YES performance, live-city and segment slices, and matched live-vs-dry closed keys before any sizing/routing change.

Plan: ~/.claude/plans/gleaming-hugging-ripple.md
Previous phase (Limit Order Lifecycle) archived — all 3 stories done.
Branch: Story 15 started on `feat/story14-intl-no-guardrails`

Wave 10 overlay (2026-04-27): model-lineage registry work is running in story mode after user direction to continue autonomously until done. Stories 27-31 are complete through schema, OLS/Ridge baseline snapshot, same-key evaluation ledger, trainer metadata hook, and prediction lineage identifiers. Reference: `docs/WAVE10_DESIGN.md`.

WU baseline_v2 follow-up (2026-04-27): added report-only `scripts.evaluate_baseline_v2_gates` and focused tests to evaluate raw + calibrated WU OLS-vs-NWP CSV artifacts before any baseline_v2 promotion call. Latest generated review: `reports/baseline_v2_gate_review_20260427_224520.md` from evidence stem `ols_nwp_wu_benchmark_20260427_183409`; 2/2 candidate gates pass (D-2 shared OLS/NWP agreement, NWP-only NO incremental sleeve), while broad all-lead NWP, D-0, D-1, YES-only NWP, and OLS/NWP conflicts remain excluded. Scope stayed analytics/report-only: no model training, live routing, sizing, OMS, or publish changes.

PF 1.5 model-onboarding source of truth (2026-04-27): added `docs/PF_1_5_MODEL_ONBOARDING.md` as the concise working reference for the current OLS INTL D-1 product, D-2 OLS/NWP canary path, GBM shadow onboarding, same-key evaluation, and PF >= 1.5 promotion gates. No runtime behavior changed.

Approved planning assumptions (2026-04-15):
- XGB unavailable during NO confirmation -> fail open with WARNING
- Divergence guardrail uses the latest forecast snapshot at or before signal time with a minimum of 5 models
- RidgeCV retrain scope is all cities, but rollout remains staged and INTL-first in validation

Validated batch follow-through (2026-04-17):
- H20 shipped: sigma no longer reduces position size in `v2/signal_engine.py`; sigma remains in probability generation.
- H2 shipped: TP exits now persist tracked SELL metadata, apply incremental SELL fills back onto positions, and recover SELL fills during startup reconcile. 1 dry tracked SELL verified end-to-end before live enablement.
- H19 live: `TP_EXECUTE_SELLS=true` flipped Apr 17 for the initial `yes_lotto` rollout, then Apr 18 widened live INTL eligibility to `yes_lotto` (3x/15%/75%), `yes_edge_5_plus` (2x/15%/75%), and `no_mid` (1.05x/15%/75%). US TP remains shadow-only; `no_core` / `no_expensive` do not route live exits.
- Live city expansion: 10 cities (dropped Wuhan PF 1.10, added Jakarta PF 3.61, Chongqing PF 2.24, Chengdu PF 1.71). All rankings on post-epoch non-lotto data.
- Dashboard: TP column shows "ACTIVE" (yellow) for live mode, "SHADOW" for dry. KPI shows "TP Live: N".
- Focused regression passed: 83 tests. V2 + dashboard restarted, API reports PF 1.87, 47 open positions.
- Prior H19 numbers (59 lottos, 88% activation, +$1,723) were from a buggy simulation using pre-entry price data in `load_price_path()`. Corrected and documented in memory.

---

## Story 1: Exceedance Model
Status: done

As the trading system, I want a per-city empirical model of
`delta = WU_daily_max - running_max_at_hour` so that the running max guard
can compute `P(WU_max ∈ [bucket_lo, bucket_hi])` for any open NO position.

Acceptance criteria:
- [ ] Per-city, per-hour-bucket (3h intervals) delta distribution as sorted arrays
- [ ] `p_bucket_hit(rm, lo, hi, city, hour)` returns calibrated probability
- [ ] Per-city `guard_start_hour` derived from when delta std < 1 bucket width
- [ ] °F/°C regime fallback for cities with <20 city-dates
- [ ] Precompute on import, daily refresh mechanism
- [ ] Data: `station_obs_hourly` (temp_f/temp_c) + `wu_daily` from weather.db
- [ ] Unit tests: p_bucket_hit math, edge cases, °F/°C handling

Error handling:
- Missing station data → WARNING + skip city
- City not in CITIES config → skip with log
- <5 samples in cell → regime-level pooled distribution + WARNING

### Chunks:
- [x] Chunk 1: Data extraction — verified (0.5s build, 44 cities)
- [x] Chunk 2: `ExceedanceModel` class — v2/running_max_model.py — verified
- [x] Chunk 3: 20 unit tests — tests/test_running_max_model.py — all pass

E2e tests: not applicable (research/model component)
Docs updated: no (update after Story 3)

---

## Story 2: False Positive Backtest
Status: done
Note: Gate 3 at 67% (8/12 active dates) — below 70% threshold for live.
Deploying to SHADOW. Promotion bar unchanged: next OOS sample must clear 70%.
Frozen spec: entry>=60c, floor>=12h, EV margin=0.030, full exits only.

As a quant, I want to validate the running max guard on ALL resolved V2 NO
positions so that I know the guard's net dollar delta is positive before deploying.

Acceptance criteria:
- [ ] Replay running_max at each hour for every resolved NO position
- [ ] At each hour >= guard_start_hour: compute exit_ev vs hold_ev
- [ ] Liquidation value: bbo_history (YES best_bid for YES, 1-best_ask for NO) — primary
- [ ] Fallback: market_snapshots.yes_price with 2% slippage haircut, labeled approximate
- [ ] Report: net $ delta, benefit/cost, per-date stability (% dates positive)
- [ ] Breakdown: city, hour, entry price tier, region
- [ ] Gate check printed: PASS/FAIL with reasons
- [ ] If gate fails: print diagnostic, do NOT proceed to Story 3

Gate (ordered):
1. Net dollar delta positive
2. Benefit/cost > 2.0
3. Positive delta on >= 70% of resolved dates
4. FPR < 30% (secondary)

EV comparison (side-aware):
```
# NO position (holding NO token, YES book visible):
exit_ev = (1 - yes_best_ask) - exit_slippage    # sell NO at ~(1-ask)
hold_ev = (1 - p_hit) × (1 - entry_price) - p_hit × entry_price
```
Fire when: exit_ev > hold_ev

Error handling:
- Position with no station obs → skip + WARNING, report count
- Position with unparseable bucket → skip + WARNING
- No bbo_history → fallback market_snapshots + slippage + label as approximate

### Chunks:
- [x] Chunk 1: Replay engine — verified (1,401 positions, bbo_history primary)
- [x] Chunk 2: EV trigger + report — scripts/backtest_running_max.py — verified
      Results: +$330 delta, b/c 3.91, 67% active-date stability, 6.1% book FPR

E2e tests: not applicable (one-time validation script)
Docs updated: no

---

## Story 3: Wire Guard into ExitMonitor (shadow mode)
Status: done (shadow deployed, Chunk 3 deferred until OOS validation)
Note: S2 gate at 67% active-date — deploying to shadow per quant decision.

As the V2 execution system, I want ExitMonitor to check open NO positions
against the running max guard so that positions heading toward loss are
identified and logged (shadow) or exited (live).

Acceptance criteria:
- [ ] ExitMonitor reads `pm:obs:{city}` from Redis for max_so_far + latest_time
- [ ] For each open NO position: p_bucket_hit → exit_ev vs hold_ev
- [ ] Live EV: WebSocket best_bid/best_ask from ExitMonitor (primary). Side-aware:
      YES → yes_best_bid, NO → 1 - yes_best_ask. Redis fallback only if WS missing
      AND Redis ts < 5min.
- [ ] Guard fires → logs full context (city, bucket, rm, p_hit, exit_ev, hold_ev, hour)
- [ ] GUARD_SHADOW=True default — log only, no sells
- [ ] GUARD_SHADOW=False → dedicated guard exit path (NOT ad-hoc TP sell path)
- [ ] Guard only after city-specific guard_start_hour
- [ ] Does NOT affect YES positions or hold-strategy positions

Dedicated guard exit path (first-class order/fill accounting):
- New: `execute_guard_exit(position_id, reason_context)` in position_manager.py
- Creates v2_orders row: side='SELL', algo=LimitWithEscalation
- Records: exit_reason='guard_exit', guard context (p_hit, exit_ev, hold_ev)
- Full fill tracking via existing fill_monitor (not fire-and-forget)
- Does NOT reuse the TP-specific exit path; guard exits keep a dedicated tracked SELL/accounting lane

Config: GUARD_SHADOW, GUARD_START_HOURS (dict), GUARD_EXIT_SLIPPAGE

Error handling:
- Redis obs missing/stale (>2h) → WARNING + skip
- Bucket parse failure → WARNING + skip position
- Guard check crash → catch ERROR + continue other positions
- Exchange/sell failure → log ERROR + retry next cycle (don't mark DB closed on fail)

### Chunks:
- [x] Chunk 1: Config — v2/config.py: GUARD_SHADOW, GUARD_MIN_ENTRY_PRICE,
      GUARD_FLOOR_HOUR, GUARD_EV_MARGIN, GUARD_EXIT_SLIPPAGE, GUARD_OBS_MAX_AGE_S — verified
- [x] Chunk 2: Guard logic — check_running_max_guard() in position_manager.py.
      Reads Redis obs, calls exceedance model, computes exit_ev vs hold_ev,
      side-aware liquidation (1-yes_ask for NO). — verified
- [x] Chunk 2b: Guard slot in exit_monitor.py _exit_worker. Runs after price
      resolution for NO positions. ExceedanceModel loaded in main.py on startup. — verified
- [x] Chunk 2c: Stats logging — guard_checks/guard_fires/guard_exits in _stats_loop. — verified
- [ ] Chunk 3: Dedicated guard exit — execute_guard_exit() (DEFERRED: shadow mode first,
      build when OOS data clears 70% active-date gate)
- [x] Chunk 4: Tests — 3 guard tests + 111 V2 tests passing — verified

E2e tests: manual verify (logs after V2 restart with shadow mode)
Docs updated: yes (ARCHITECTURE_V2.md, TODO.md, archived STRATEGY_AND_GO_LIVE)

---

## Story 4: XGB as Fitted Guard Feature
Status: blocked (Story 2 gate PASS + Story 3 shadow validated for 5+ days)

Deferred — build only if exceedance-only guard passes gate and produces
positive $ delta in shadow mode for 5+ resolved dates.

---

## Story 5: H16 Minimum Order Size Enforcement
Status: done

As the V2 execution system, I want OMS to enforce Polymarket's limit-order
minimum size after all sizing adjustments so that undersized orders are
rejected locally instead of failing at the exchange.

Acceptance criteria:
- [x] OMS recomputes rounded price + shares after all risk-gate sizing
- [x] Orders below the market minimum are rejected before exchange placement
- [x] Fallback minimum is 5 shares, with optional signal-provided override
- [x] Rejected orders persist actual post-sizing shares in `v2_orders`
- [x] Unit tests cover below-minimum, exact-boundary, and override cases

Error handling:
- Invalid `min_order_size` override → WARNING + 5-share fallback
- Invalid rounded price → ERROR + local reject
- Below-minimum orders → INFO log with city/bucket/side and required notional

### Chunks:
- [x] Chunk 1: OMS minimum-size helper — verified
- [x] Chunk 2: Post-risk-gate local reject path — verified
- [x] Chunk 3: OMS boundary tests — verified (24 passed in `tests/test_oms.py`)

E2e tests: not run (unit validation only)
Docs updated: yes

---

## Story 6: U9 Canonical MtM Helper for Risk Gate
Status: done
Note: Scope is intentionally limited to the live MtM / loss-cap path in `v2/risk_gate.py`.
This story does NOT change `dashboard_v2_api.py`, `v2/position_manager.py`,
`v2/dry_resolver.py`, or `v2/exit_monitor.py`. Those market-snapshot access cleanups
move to a follow-up story after U9.

As the V2 system, I want a canonical MtM pricing helper with explicit market-tier access
so that live daily loss checks do not depend on fragile ATTACH-based cross-tier reads.

Acceptance criteria:
- [x] Add `v2/mtm.py` with `get_snapshot_price(condition_id, token_id, conn=None) -> float | None`
      using explicit `get_conn("market")` when no market connection is provided
- [x] Add `v2/mtm.py` `compute_unrealized(side, shares, cost_basis, yes_price) -> float`
      as the single YES/NO MtM formula
- [x] `v2/risk_gate.py` daily-loss path uses `mtm.get_snapshot_price()` and
      `mtm.compute_unrealized()` with an explicit market-tier connection
- [x] Existing stale snapshot warning behavior is preserved using explicit market-tier reads
- [x] No `market_snapshots` query in the daily-loss path relies on `get_conn("trading")`
      ATTACH behavior
- [x] New unit tests cover snapshot hit, missing snapshot, connection failure,
      YES math, and NO math
- [x] Risk-gate tests cover daily-loss handling when snapshot prices are present and absent
- [x] No changes in this story to `dashboard_v2_api.py`, `v2/position_manager.py`,
      `v2/dry_resolver.py`, or `v2/exit_monitor.py`

Error handling:
- `get_conn("market")` failure -> WARNING + return `None`
- No snapshot found -> return `None`; caller preserves existing skip / fail-open behavior
- Stale snapshot (>15 min) -> WARNING in risk gate, same as current behavior

### Chunks:
- [x] Chunk 1: Add `v2/mtm.py` helper + direct unit tests — verified (10 tests)
- [x] Chunk 2: Wire `v2/risk_gate.py` daily-loss path to explicit market-tier reads — verified
- [x] Chunk 3: Extend risk-gate tests for snapshot present/absent and YES/NO math — verified (5 tests)
- [x] Chunk 4: Verify targeted V2 tests (87 pass) + follow-up: resolver/pos_mgr/exit_monitor cleanup

Follow-up story (not started): Wire `v2/position_manager.py`, `v2/dry_resolver.py`,
`v2/exit_monitor.py` to use `v2/mtm.py` instead of inline ATTACH-dependent queries.

E2e tests: not required (unit + targeted integration)
Docs updated: yes (STORIES.md)

---

## Story 7: V2 Single-Instance + Durable DB Write Hotfix (CRITICAL)
Status: done
Priority: P0 — live orders ACK on CLOB but local persistence is blind
Deferred check: confirm DB writes resume (v2_orders/v2_positions past Apr 7) next morning
Found: 2026-04-13 audit

As the V2 system, I want single-instance startup and bounded SQLite
connection ownership on hot paths so that an order acknowledged by the
CLOB is durably recorded in SQLite and restart reconciliation runs from
one healthy process only.

### Problem

The incident has one production failure: orders reach the Polymarket
CLOB, but local SQLite writes stop, the process crash-loops, and startup
reconciliation cancels thin-market orders before they can fill.

**Bug A — Lock file race (`v2/main.py:_acquire_lock`)**:
`_acquire_lock()` opens the lock file with `O_TRUNC`, which erases the
incumbent PID before `flock()` is attempted. When flock fails, the stale
check reads an empty file, `int("")` raises `ValueError`, and the code
mistakes a live lock for a stale one. The new process deletes the file,
creates a fresh inode, and acquires flock on that while the original
process still holds flock on the old inode.

**Bug B — Unbounded SQLite connection churn on hot V2 paths**:
`db_router.get_conn()` opens a fresh `sqlite3.Connection` and ATTACHes
other tiers on every call. Under live runtime load, connection ownership
is not bounded tightly enough: production evidence shows dozens of open
SQLite handles and eventual `Errno 24` / `unable to open database file`
failures. Story scope is to audit and harden the hot runtime paths that
participate in startup reconcile, live order persistence, and periodic
V2 loops. This is not a repo-wide pooling refactor.

**Bug C — Low FD ceiling magnifies the incident**:
The deployed service appears to run with `maxfiles soft=256`. Once the
process leaks or churns enough FDs, unrelated opens (`ZoneInfo`, SQLite,
logs) start failing too. Raising the limit is defense in depth, not proof
that the underlying bug is fixed.

### Evidence snapshot

- Two V2 processes were observed concurrently (PID 9778 and PID 15175),
  consistent with the lockfile inode race.
- `lsof -p 9778 | grep trading.db | wc -l` -> 38 and `lsof -p 9778 | wc -l`
  -> 500 during the incident.
- `launchctl limit maxfiles` reported `256 unlimited`.
- [logs/v2_error.log](logs/v2_error.log) shows repeated `OSError: [Errno 24]
  Too many open files` failures around the 2026-04-13 00:39 exhaustion window.
- Last persisted `v2_orders` / `v2_positions` row is 2026-04-07T01:01:25 while
  live orders continued to ACK on the CLOB afterward.
- Apr 7-13 summary: 149 live orders reached the CLOB, 0 fills survived restart
  reconciliation, and every restart reported stale-order cleanup.

### Scope

In scope:
- Fix `_acquire_lock()` semantics in `v2/main.py`.
- Audit and harden the hot V2 paths involved in live order persistence and
  startup/reconcile behavior, starting with `v2/main.py`, `v2/oms.py`, and
  `v2/ops_monitor.py`, plus any directly implicated helper found during work.
- Add repo-owned FD-limit hardening (`resource.setrlimit()` at startup) or,
  if the real V2 launchd job is managed outside this repo, document the exact
  external launchd setting required for deployment in the historical go-live notes now archived at `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md`.
- Verify DB writes resume and single-instance behavior holds.

Out of scope:
- Repo-wide DB pooling migration.
- Manual operator actions (kill stale PID, restart choreography).
- Apr 7-13 orphan-order / fill reconciliation and historical recovery.

### Acceptance criteria

Single-instance guard:
- [ ] `_acquire_lock()` no longer truncates the lock file before contention
      is resolved.
- [ ] Starting a second `python -m v2.main` while one instance is running logs
      the incumbent PID and exits with code 1.
- [ ] Dead-PID stale lock recovery still works: same inode re-locked and PID
      overwritten in place (no unlink/recreate) after the new process owns the lock.

Durable live-write path:
- [ ] A targeted integration path proves an order that receives an exchange ACK
      is persisted to `v2_orders` in the same run.
- [ ] Persistence failures in this path log ERROR with order / reconcile context;
      the code does not silently treat the order as safely recorded.
- [ ] After a controlled restart, exactly one V2 process remains active and
      startup reconcile no longer spuriously cancels healthy in-flight orders
      created by the surviving instance.

Bounded connection ownership:
- [ ] Touched hot paths (`v2/main.py`, `v2/oms.py`, `v2/ops_monitor.py`, plus
      directly implicated helpers) have explicit connection ownership via
      context manager or `try/finally: close()`.
- [ ] A >=60 minute soak under normal live load shows FD count plateaus and
      stays below 50% of the active soft limit, with no `Errno 24` and no
      `sqlite3.OperationalError: unable to open database file`.

FD-limit hardening:
- [ ] If the deployed V2 launch config is repo-owned, update it to
      `NumberOfFiles >= 4096`.
- [ ] Otherwise add `resource.setrlimit(RLIMIT_NOFILE, ...)` at startup and
      record the required external launchd setting in the historical go-live notes now archived at `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md`.

### Error handling
- Live lock holder detected -> ERROR + `sys.exit(1)`
- Dead / stale lock holder -> WARNING + re-flock same inode + overwrite PID
- Order persistence or startup-reconcile DB failure -> ERROR with context;
  never silent success
- FD usage near limit (>=80%) -> WARNING if observability is added in this story

### Chunks
- [x] Chunk 1: Fix lock acquisition race in `v2/main.py` — verified (10 tests)
      Removed O_TRUNC, open with O_RDWR, flock before PID write, no unlink on release.
- [x] Chunk 2: Hot spot audit — 3 offenders fixed out of 33 call sites — verified
      v2/main.py WAL checkpoint loop, v2/oms.py _poll_live_fills + _cancel_order,
      v2/ops_monitor.py market probe (wrong tier "market_ts" → "market" + fail-silent → WARNING).
      position_manager.py (9 sites) already clean.
- [x] Chunk 3: FD-limit hardening + observability — verified
      resource.setrlimit(4096) at startup, _log_fd_count() every 60s in lifecycle loop,
      WARNING at 80% of soft limit. launchd plist is external — documented below.
- [x] Chunk 4: Operator validation — verified
      Killed stale PIDs (9778, 15175, 15172). Merged to main. launchd restarted
      single process (PID 74245). Lock file correct. FD: 59/4096 (1%) at startup,
      305 after 2 min, soft limit 4096. SQLite connections: 6 (was 38 leaked).
      No Errno 24 errors. Model training running clean. DB writes pending first
      signal cycle. 60-min FD soak deferred to next session check.

Hot spot audit targets for Chunk 2:
- `v2/main.py`: `_cleanup_stale_orders()`, `_reconcile_clob_on_startup()`,
  and the per-cycle WAL checkpoint block in the position lifecycle loop
- `v2/oms.py`: `_is_trade_enabled()`, `_is_duplicate()`, `_ensure_tables()`,
  `_insert_order()`, `_update_order_status()`, `_mark_order_cancelled()`,
  `_update_simulated_fill_price()`, `_update_order_acked()`, `_insert_fill()`,
  `_poll_live_fills()`, `get_live_order_ids()`, `_get_open_unfilled_orders()`,
  and `_cancel_order()`
- `v2/position_manager.py`: `create_position()`, `_update_position()`,
  `_close_position()`, `check_running_max_guard()` — on the direct
  order→fill→position persistence path; 1,700 position creates logged
  in memory but never persisted since Apr 7
- `v2/ops_monitor.py`: `ensure_ops_tables()`, `_collect_db_metrics()`, the
  market snapshot freshness probe, `_persist_metrics()`, `_cleanup_old_metrics()`,
  `_upsert_alerts()`, `_notify_new_alerts()`, and `daily_pnl_snapshot()`

Story boundary for Chunk 2:
- Stays inside Story 7 if the audit only hardens these hotspots or directly
  implicated helpers
- Becomes a follow-up story only if the audit proves Story 7 needs a repo-wide
  pooling layer, changes outside the hot paths above, or broader DB-router redesign

Follow-up story / runbook (separate from Story 7): stale-PID cleanup, clean
restart, Apr 7-13 orphan-order / fill reconciliation, and documentation of
unrecoverable gaps.

---

## Test Evaluation

| Function/Path          | Discovery | Cost   | Decision      | Reason                           |
| ---------------------- | --------- | ------ | ------------- | -------------------------------- |
| p_bucket_hit()         | Days      | Money  | UNIT TEST     | Core math, wrong = bad exits     |
| exit_ev vs hold_ev     | Days      | Money  | UNIT TEST     | Wrong EV = exits winners         |
| guard_start_hour       | Hours     | Medium | UNIT TEST     | Wrong hour = high FP rate        |
| execute_guard_exit()   | Hours     | Money  | UNIT TEST     | Wrong sell = lost money          |
| ExitMonitor guard slot | Immediate | Low    | Log + manual  | Crashes visibly, shadow safe     |
| Backtest replay        | Immediate | Low    | No test       | One-time script, output verified |
| Redis obs read         | Immediate | Low    | No test (log) | Missing obs logged, skips        |

---

## Story 9: Durable Pre-Post Order Identity for Restart Reconciliation
Status: done
Priority: P0 live ops
Mode: tight

Note:
- This story treats order_hash as the canonical first-post identity for one live v2_orders row.
- Multi-chunk, escalated, or replacement child order IDs remain on the existing execution path and are out of scope.
- If rollout validation shows order_hash does not equal the server order ID, stop rollout and replace with a nonce-based identity story instead of enabling hash-based recovery.
- Hash-based startup recovery is only trusted if the deployed CLOB API returns response["orderID"] == order_hash for validated live orders.
- Apr 14 live validation confirmed `order_hash != orderID`; Story 9 therefore closes as safety instrumentation plus a persisted kill-switch, and U12 replaces the recovery path.

As the live trading system, I want a durable pre-post order identity persisted to the DB
before the first CLOB post for each live order row so that startup reconciliation can
recover in-flight orders after a mid-flight crash instead of cancelling them blindly.

Acceptance criteria:
- [x] Idempotent live-schema migration ensures v2_orders.order_hash TEXT exists
- [x] Exchange adapter split: create_signed_order() + post_signed_order()
- [x] Compatibility wrapper: place_order() delegates to create + post (existing callers unchanged)
- [x] Live OMS computes order_hash = 0x + hash_struct().hex() before first CLOB post
- [x] Live OMS best-effort persists order_hash to v2_orders before post_signed_order()
- [x] clob_order_id persisted from server response as today on success
- [x] Startup reconciliation: null clob_order_id + present order_hash → get_order(order_hash) before cancel
- [x] Successful hash lookup backfills clob_order_id, then continues normal fill/cancel handling
- [x] Ghost sweep: CLOB order matches either clob_order_id or order_hash on active live row
- [x] Legacy null-hash rows: current cancel-as-stale behavior unchanged
- [x] Rollout validation: V2_HASH_VALIDATION_COUNT=5, hash recovery enabled while mismatch==0
- [x] First mismatch: log ERROR, disable hash-based recovery for running process, preserve clob_order_id path
- [x] Regression tests for hash, recovery, backfill, ghost sweep, mismatch disable, legacy null-hash
- [x] Manual verify: controlled launchd restart leaves exactly one V2 PID and post-restart gate GO
- [x] Live validation outcome captured: first validated live order proved `order_hash != orderID`, hash recovery was retired, and U12 was opened for replacement recovery

Error handling:
- hash_struct() failure → log ERROR, leave order_hash null, continue current flow
- order_hash DB write failure → log ERROR, continue placement
- post_signed_order() failure → preserve current sent/rejected handling
- order_hash != response orderID → log ERROR, store response clob_order_id, disable hash recovery
- get_order(order_hash) fails/empty → current stale-cancel path
- clob_order_id backfill fails after hash lookup → log ERROR, do not cancel, leave for next pass

### Chunks:
- [x] Chunk 1: Schema migration + exchange split + compatibility wrapper
- [x] Chunk 2: OMS first-post hash computation + best-effort persistence
- [x] Chunk 3: Rollout validation gate + mismatch metric + in-process disable switch
- [x] Chunk 4: Startup reconciliation + ghost sweep hash-aware recovery + backfill
- [x] Chunk 5: Targeted unit and regression tests
- [x] Chunk 6: Live verification + restart verification + docs update (restart-path verified; live mismatch confirmed; U12 opened)

Implementation notes (2026-04-14):
- Chunk 4 hardened startup reconcile durability: stale-cancel branches now commit with explicit error logging, hash backfill write failures log ERROR and leave rows retryable (`sent`), and stale CLOB cancel failures no longer mark DB rows `cancelled`.
- Chunk 4 ghost sweep now matches against both `clob_order_id` and `order_hash` while including `sent` status to protect hash-tracked in-flight rows.
- Chunk 5 added dedicated reconcile tests in `tests/test_startup_reconcile.py` covering hash-not-found cancel persistence, backfill-commit failure retryability, legacy null-hash behavior, and ghost sweep ID matching.
- Added cross-process runtime-state persistence in `v2/runtime_state.py`; mismatch disable now survives restart and startup reconcile honors the persisted flag before any hash lookup.
- Added live restart verification on Apr 14: `com.polymarket.v2` was restarted through launchd, the PID rolled cleanly, only one `v2.main` process remained, and the post-restart gate returned GO.
- Fixed a test isolation bug during verification: legacy hash-validation unit tests were writing the live `hash_recovery_disabled` flag; those tests now stub persistence, the contaminated live flag was reset, and V2 was restarted on the clean state.
- Regression command remains red with 7 pre-existing unrelated failures outside Story 9 scope (`tests/test_analytics.py`, `tests/test_bucket_calibrator.py`, `tests/test_e2e.py`, `tests/test_intraday.py`, `tests/test_wave1.py`). These are deferred to a separate stabilization pass.
- Story 9 closed on Apr 14 with a decisive negative result: a fresh live validation proved the CLOB server assigns its own order ID, so `order_hash` remains diagnostic-only and cannot back startup recovery.

### Test evaluation:
| Function/Path                         | Discovery | Cost  | Changes? | Decision      | Reason                                       |
| ------------------------------------- | --------- | ----- | -------- | ------------- | -------------------------------------------- |
| create_signed_order()                 | Immediate | Money | Rarely   | UNIT TEST     | Wrong order = wrong CLOB state               |
| order_hash computation                | Days      | Money | Never    | UNIT TEST     | Wrong hash = silent reconciliation failure   |
| startup reconciliation w/ hash        | Days      | Money | Rarely   | UNIT TEST     | Core bug fix path                            |
| hash recovery backfills clob_order_id | Days      | Money | Rarely   | UNIT TEST     | Incomplete recovery = re-cancel next restart |
| ghost sweep hash matching             | Days      | Money | Rarely   | UNIT TEST     | Second cancellation path                     |
| mismatch disables recovery            | Immediate | Low   | Never    | UNIT TEST     | Safety gate must work                        |
| schema migration                      | Immediate | None  | Never    | Manual verify | One-time                                     |
| live order hash persistence           | Days      | Money | Rarely   | Manual verify | End-to-end confirmation                      |

E2e tests: restart-path tests passing; live validation produced decisive mismatch evidence
Docs updated: yes

---

## Story 10: U12 Restart Recovery via Exact Posted-Order Fingerprint
Status: done
Priority: P0 live ops
Mode: tight

Note:
- Story 9 proved the safety rail, but not the recovery identity: `order_hash` is diagnostic-only because the CLOB server `orderID` is not the struct hash.
- U12 replaces hash lookup with an exact posted-order fingerprint built from fields we control locally and can compare against CLOB open orders on restart.
- `scripts/reconcile_live --fix` remains the backstop for positions that already filled during downtime; U12 is focused on recovering still-open in-flight orders before they are cancelled blindly.

As the live trading system, I want the exact posted order fingerprint persisted on the live OMS path so that startup reconciliation can uniquely recover missing `clob_order_id` values from open CLOB orders without relying on `order_hash == orderID`.

Acceptance criteria:
- [x] Idempotent live-schema migration adds exact posted-order recovery fields needed for restart matching
- [x] Live OMS persists the exact posted price and posted shares for single-order live placements before or with the first CLOB post
- [x] Startup reconcile: null `clob_order_id` + present recovery fingerprint scans `get_open_orders()` for a unique token/side/price/size match before any stale cancel
- [x] Unique match backfills `clob_order_id`, logs recovery source, and continues normal fill/cancel handling
- [x] Ambiguous or missing matches log WARNING/ERROR and do not blindly cancel the DB row
- [x] Ghost sweep excludes open orders reserved by recovery-fingerprint candidates so U12 does not create a second false-cancel path
- [x] Targeted regression tests cover fingerprint persistence, unique match, ambiguous match, no-match safe behavior, ghost-sweep protection, and NO-side BUY-token recovery semantics
- [x] Docs/TODO note that `reconcile_live --fix` remains the fallback for already-filled downtime gaps outside the open-order recovery scope

Error handling:
- Fingerprint persistence failure before first post -> log ERROR, reject locally, and do not place an unrecoverable live order
- `get_open_orders()` failure -> log ERROR, leave unresolved rows in `sent`, do not blind-cancel
- Multiple candidate matches for one row -> log ERROR, leave unresolved, do not backfill or cancel
- Backfill write failure after a unique match -> log ERROR, leave row retryable (`sent`)
- No candidate match -> log WARNING, leave row retryable and direct ops to `reconcile_live --fix` for post-fill repair

### Chunks:
- [x] Chunk 1: Schema migration + OMS persistence of exact posted price/shares for single-order live placements — verified (`tests/test_oms.py`, 34 passed with `--override-ini addopts=''`)
- [x] Chunk 2: Startup open-order fingerprint matcher + safe unresolved behavior + ghost-sweep reservation — verified (`tests/test_oms.py tests/test_startup_reconcile.py`, 45 passed with `--override-ini addopts=''`)
- [x] Chunk 3: Targeted reconcile/OMS tests + docs/TODO update + broader V2-adjacent regression/audit — verified (`tests/test_oms.py tests/test_startup_reconcile.py tests/test_execution.py tests/test_v2_lockfile.py tests/test_v2_collector_wiring.py`, 90 passed with `--override-ini addopts=''`)

Implementation notes (2026-04-14):
- Chunk 1 extends `v2_orders` with `posted_price` and `posted_shares`, adds matching migrations for existing DBs, and persists `order_hash` + exact posted values before the first single-order CLOB post.
- Chunk 2 adds startup fingerprint recovery by token/outcome-side compatibility/price/shares, reserves recovered and in-flight open-order IDs from ghost sweep, and leaves ambiguous/no-match/open-order-fetch-failure rows retryable instead of blindly cancelling.
- Chunk 3 hardened the single-order live path to fail closed if the pre-post identity write does not commit, preventing unrecoverable live orders that only exist in memory.
- Final audit reviewed the completed U12 diff; no remaining blocking findings were accepted after verifying CLOB BUY-side semantics for YES/NO token entry orders and adding explicit NO-side regression coverage.

### Test evaluation:
| Function/Path                        | Discovery | Cost  | Changes? | Decision      | Reason                                                       |
| ------------------------------------ | --------- | ----- | -------- | ------------- | ------------------------------------------------------------ |
| OMS fingerprint persistence          | Days      | Money | Rarely   | UNIT TEST     | Wrong fingerprint breaks restart recovery silently           |
| Startup open-order matcher           | Days      | Money | Rarely   | UNIT TEST     | Wrong match can cancel or mis-attach live orders             |
| Ambiguous/no-match handling          | Days      | Money | Rarely   | UNIT TEST     | Silent fallback here recreates the original blind-cancel bug |
| Ghost sweep reservation              | Days      | Money | Rarely   | UNIT TEST     | Second false-cancel path must stay closed                    |
| `reconcile_live --fix` fallback docs | Immediate | Low   | Rarely   | Manual verify | Documentation-only operational guidance                      |

E2e tests: not run (unit + targeted integration regression only)
Docs updated: yes

---

## Story 11: Live City Set + Post-Epoch Tier/Sizing Review
Status: done
Priority: P0 scale-up gate
Mode: tight

Note:
- This story is the first operational gate before scaling live bankroll from $1K to $2.5K.
- Use post-epoch evidence only (`market_date >= DRY_EPOCH_DATE`) so live-city and Dallas/NYC decisions are not distorted by the mixed 30-day auto-tier window already flagged in H18.
- This review must separate city edge from sizing/allocation effects; if deployment quality is the main problem, the output should say so directly instead of treating weak P&L as a city-selection failure.
- P6a region scorecard work feeds this review, but the scale-up decision cannot wait for the full Apr 22 research packet if the city-level evidence is already clear.

As the portfolio operator, I want a post-epoch review of the live city set, tier posture, and sizing behavior so that live scale-up decisions use current evidence instead of legacy-mixed performance windows or misleading P&L caused by bad sizing.

Acceptance criteria:
- [x] Current live cities are evaluated on post-epoch resolved trades only, with explicit date window and sample counts documented
- [x] Dallas and NYC receive explicit tier recommendations, but the review also states which cities should remain live, be added next, or be removed/deferred for the $2.5K stage
- [x] Review includes PF, win rate, trade count, realized P&L, side split, segment mix / entry-price tier mix, average deployed capital, and any concentration or outlier dependence notes for each city under consideration
- [x] Review explicitly diagnoses whether current underperformance is primarily an edge / win-rate problem or a sizing / allocation / segment-mix problem
- [x] Review includes region-side context from P6a where available, but city-level findings remain usable even if the full region scorecard is not yet finished
- [x] Output ends with a concrete recommended live-city set for the $2.5K stage plus any sizing guardrails or caps that should accompany the move
- [x] `docs/TODO.md` and any scale-up note are updated to reflect the actual live-city and sizing decision basis

Error handling:
- If post-epoch sample size is too small for a confident decision -> state that explicitly and mark the city as deferred rather than forcing it into or out of the live set
- If source data disagrees across report paths -> document the mismatch and do not produce a city-add / city-remove / tier recommendation until reconciled
- If sizing evidence and raw city P&L point in different directions -> default to the conservative interpretation and call out the ambiguity instead of overstating the city signal
- If P6a regional context is not ready -> proceed with city-level review and flag the missing regional overlay as a follow-up, not a blocker

### Chunks:
- [x] Chunk 1: Define the exact post-epoch review inputs, metrics, and decision thresholds for live-city selection, Dallas/NYC tier posture, and sizing diagnosis
- [x] Chunk 2: Produce the live-city review write-up, Dallas/NYC recommendation, and sizing diagnosis in docs
- [x] Chunk 3: Update TODO / scale-up gate text to reflect the recommended live-city set and sizing guardrails

Implementation notes (2026-04-15):
- Review added to the historical go-live notes now archived at `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md` using the post-epoch window 2026-04-07 through 2026-04-13 from `trading.db.v2_positions` plus `trading.db.pnl_daily`.
- Current live 10 dry cohort: 194 resolved trades, +$1,358.55, PF 1.84, but Taipei + Istanbul contribute 128% of that P&L; excluding them the other eight current live cities sum to -$374.58.
- Current live 10 actual live cohort: 60 resolved trades, -$44.22, PF 0.71. The current live book is therefore a city-set / sizing problem, not evidence that the whole post-epoch strategy is dead.
- Recommended next live set: Taipei, Istanbul, Shenzhen, Singapore, Wuhan, Sao Paulo, Ankara, Seoul with 15/15/15/12.5/12.5/10/10/10 sizing; Dallas and NYC move out of live and into shadow-only posture.
- Follow-through code is now on disk in `v2/config.py`, and focused validation passed in `tests/test_v2_config.py`.

Governance follow-up (2026-04-22):
- The executable live roster remains the current 15-city INTL book from the Apr 21 roster review; no Apr 22 city swap is approved.
- `Toronto` replacing `Milan` at 5% stands.
- `Wellington` is still the first replacement candidate for `Seoul` on roster economics, but the latest trainer-cycle report retains `Wellington` as `audit_failed` (`behavior_panel_gap_p95`) while `Seoul` remains `published`.
- Decision rule: keep `Seoul` live for now; flip `Seoul -> Wellington` only if Wellington clears the trainer-cycle audit or governance explicitly accepts an override plus runtime cutover.

E2e tests: not applicable (analysis / decision story)
Docs updated: yes

---

## Story 12: Trading/Weather Backup Scope + Restore Drill
Status: done
Priority: P0 scale-up gate
Mode: tight

Note:
- `market_ts.db` already has archive-oriented retention logic; this story is specifically about the critical non-market tiers that hold orders, positions, signals, calibration, forecasts, and station history.
- Existing docs describe per-tier backups at a high level, but the operator gate for scale-up needs a concrete scope, retention, and restore checklist for `trading.db` and `weather.db`.

As the system operator, I want an explicit backup scope and restore drill for `trading.db` and `weather.db` so that scale-up does not outrun recoverability of core trading and model data.

Acceptance criteria:
- [x] Backup scope states exactly what is covered for `trading.db` and `weather.db`, including cadence, retention, storage location, and integrity verification expectation
- [x] Restore drill checklist exists for both DBs, including service-stop requirements, restore order, validation steps, and rollback notes
- [x] The plan distinguishes what must be fresh (`trading.db`) from what can tolerate slight staleness (`weather.db`)
- [x] Any known gap, such as same-disk backups or missing off-host replication, is documented with severity and follow-up recommendation
- [x] `docs/TODO.md` reflects the backup gate as complete only after the scope and drill are written down

Error handling:
- If current backup behavior is uncertain -> document the unknown and do not represent the tier as protected until verified
- If restore steps would risk live corruption -> require explicit operator stop/backup-first steps in the checklist and mark the drill as manual-only
- If the existing scripts cover only part of the required scope -> keep the missing piece as an open risk in the write-up rather than silently assuming coverage

### Chunks:
- [x] Chunk 1: Document current backup scope and gaps for `trading.db` and `weather.db`
- [x] Chunk 2: Add a restore drill checklist with validation and rollback steps
- [x] Chunk 3: Update TODO / operational gate text to reflect the agreed backup standard

Implementation notes (2026-04-15):
- Backup scope and restore drill added to the historical go-live notes now archived at `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md`.
- Verified automation today is market-only: `com.polymarket.maintenance` runs `python -m scripts.db_maintenance --all` daily at 02:00 ET, and `scripts/db_maintenance.py` backs up `market_ts.db` to `data/backups` with 3 daily + 2 weekly retention plus `PRAGMA integrity_check`.
- `trading.db` (225 MB) and `weather.db` (7.5 GB) currently have no verified tier-specific backup path; `data/backups` is same-disk and only contains `market_ts_*` plus legacy `weather_trading_*` artifacts, which are not a split-tier restore standard.
- Follow-through code is now on disk in `scripts/db_maintenance.py`: backups cover `trading.db`, `weather.db`, and `market_ts.db`, with retention applied per tier family. Focused validation passed in `tests/test_db_maintenance.py`.
- Story 12 is documented complete, but backup readiness remains red until the next real maintenance cycle produces verified `trading_*.db(.gz)` and `weather_*.db(.gz)` artifacts.

E2e tests: not applicable (operational documentation story)
Docs updated: yes

---

## Story 13: L-1 Live Scale-Up Gate to $2.5K
Status: done
Priority: P0 live ops
Mode: tight

Note:
- This story does not authorize scaling by itself; it packages the gate so the decision is explicit and traceable after Stories 11 and 12 complete.
- The PF 1.5 research track still has Apr 19 and Apr 22 data gates; this story is only the near-term bankroll step from $1K to $2.5K if the operational and city-level evidence are good enough.

As the live operator, I want a formal $2.5K scale-up gate so that bankroll expansion happens only after Dallas/NYC review and backup readiness are explicitly signed off.

Acceptance criteria:
- [x] The gate lists the required prerequisites from Story 11 and Story 12 and does not mark scale-up ready until both are complete
- [x] The gate records the current live bankroll, target bankroll, and any city-set / allocation assumptions that must hold for the move
- [x] The gate distinguishes this near-term operational scale-up from the broader Apr 22 PF 1.5 research milestone
- [x] A concise go / no-go checklist is added to docs for the actual bankroll increase

Error handling:
- If Dallas/NYC review is inconclusive -> default the scale-up gate to NO-GO
- If backup scope or restore drill still has unresolved gaps -> default the scale-up gate to NO-GO
- If PF 1.5 research data later conflicts with the near-term scale-up decision -> document that the $2.5K move is reversible and subject to Apr 22 review

### Chunks:
- [x] Chunk 1: Define the $2.5K gate prerequisites and go / no-go checklist
- [x] Chunk 2: Update docs with the current gate status after Stories 11 and 12 finish

Current gate snapshot (2026-04-15):
- Previous live bankroll: $1K
- Current live bankroll: $2.5K (scaled Apr 15)
- Target live bankroll: reached ($2.5K)
- Required live set / allocations: Taipei 15%, Istanbul 15%, Shenzhen 15%, Singapore 12.5%, Wuhan 12.5%, Sao Paulo 10%, Ankara 10%, Seoul 10%
- Separate milestones: Apr 19 and Apr 22 PF 1.5 research checkpoints remain independent and can still reverse this near-term step

Go / no-go checklist:
- [x] Story 11 signed off: Dallas and NYC removed from the live step-up set; revised 8-city weighted book selected
- [x] Running process restarted through launchd onto the reviewed 8-city weighted set
- [x] Post-restart gate clean: one `v2.main` PID and `python -m scripts.health_check --post-restart` returned GO
- [x] Story 12 signed off: `python -m scripts.db_maintenance --backup` produced verified `trading_2026-04-15.db.gz`, `weather_2026-04-15.db.gz`, and `market_ts_2026-04-15.db.gz`
- [x] Gate remains explicitly separate from the Apr 19 / Apr 22 PF 1.5 research track

Current decision:
- Scale-up executed on Apr 15 from $1K to $2.5K under the same reviewed 8-city weighted set.
- This step is reversible. If live behavior or the Apr 19 / Apr 22 research checkpoints degrade, move back down and document the reversal.
- Same-disk-only backups remain a resilience gap, but they are no longer the blocking requirement for this story.

Implementation notes (2026-04-15):
- `com.polymarket.v2` was restarted through launchd; the PID rolled cleanly from 26185 to 37093 and exactly one `v2.main` process remained.
- `python -m scripts.health_check --post-restart` returned `Overall: GO`, and `lsof data/weather_trading.db` showed no open handles on the legacy monolith after restart.
- Manual `python -m scripts.db_maintenance --backup` generated and verified today's split-tier backup artifacts, and retention deleted one old market-family backup.
- `config.LIVE_BANKROLL_START` was raised from $1K to $2.5K because `v2/bankroll.py`, `v2/signal_engine.py`, `v2/risk_gate.py`, `v2/oms.py`, and `dashboard_v2_api.py` all read that shared live bankroll base.
- `com.polymarket.v2` and `com.polymarket.dashboard` were restarted through launchd again after the bankroll change; the PIDs rolled to 44554 and 44575 respectively.
- `/api/summary?mode=live` now reports `base_bankroll=2500.0` and `bankroll=2465.71`, confirming the live process and dashboard are both reading the new scale base.
- Audit follow-through after the scale change: `python -m scripts.agents.code_audit --verbose` returned CLEAN, `python -m scripts.agents.integration_test --verbose` returned WARN only (18 non-blocking stale-data gaps outside this change), and `pytest tests/test_oms.py tests/test_startup_reconcile.py tests/test_execution.py tests/test_v2_lockfile.py tests/test_v2_collector_wiring.py tests/test_v2_config.py --override-ini addopts=''` passed (92 passed).
- The elevated live rejection count on Apr 15 was driven by local minimum-order rejects (shares < 5) on small tickets, not by exchange post failures.
- Follow-up observability patch on disk: `v2/ops_monitor.py` now persists `wallet_usdc`, `deployed_live`, `committed_live`, `wallet_expected_usdc`, and `wallet_drift_usdc`, and `/api/ops-metrics` exposes those fields for post-scale wallet reconciliation. A warning now fires when wallet drift exceeds `$50`.
- Apr 16 operator reminder: re-check the scheduled 02:00 ET maintenance run and confirm the unattended split-tier backup flow stays green without manual pre-seeding.
- Taipei Apr 16 live sanity review: the current live OLS ladder is internally consistent with its own posterior (`27.4°C ± 3.6`), but that posterior is materially below the latest Taipei NWP panel (`~30.3°C` mean, `27.3°C` to `33.4°C`) and the market center (`31°C`). Treat the current Taipei NO ladder as a model-driven position under review, not as confirmed market mispricing.

E2e tests: not applicable (operational gate story)
Docs updated: yes

---

## Story 14: INTL OLS Runtime NO Guardrails
Status: done

As the V2 signal engine, I want runtime guardrails on the INTL OLS NO path so that pathological model divergence cannot place new NO trades live.

Acceptance criteria:
- [x] Block INTL OLS NO entries when `posterior_mean < panel_mean - 3°C`
- [x] Panel mean uses the latest forecast snapshot at or before signal time and requires at least 5 usable model forecasts
- [x] ~~Promote `xgb_disagree` from shadow-only to a real NO block~~ **DEMOTED back to shadow-only** (commit `83f0856`). XGB disagree is now `xgb_disagree_shadow` — logs and records but does not block. The -0.03 threshold was too permissive (184/730 blocks, only +$38 delta).
- [x] If XGB is unavailable or XGB inference fails, fail open with WARNING and continue evaluating the divergence guardrail
- [x] Guardrail blocks are observable via explicit logs and per-cycle counters or metrics
- [x] Unit tests cover: divergence block, divergence pass, <5 models fail-open, XGB unavailable fail-open, XGB disagree shadow telemetry, XGB agree pass

Error handling:
- Missing or stale forecast snapshot -> WARNING + fail open
- Fewer than 5 usable model values -> WARNING + fail open
- XGB prediction error or unavailable model -> WARNING + fail open
- Unparseable forecast values -> WARNING + exclude those models from panel mean

### Chunks:
- [x] Chunk 1: Add panel-mean helper + configurable divergence threshold in `v2/config.py` / signal path
- [x] Chunk 2: Add INTL OLS divergence block in `v2/signal_engine.py`
- [x] Chunk 3: ~~Promote `xgb_disagree`~~ → demoted back to shadow-only (`xgb_disagree_shadow`) in `v2/signal_engine.py`
- [x] Chunk 4: Add targeted tests for runtime NO guardrails

Implementation notes (2026-04-15):
- Added env-configurable Story 14 guardrail knobs in `v2/config.py` for divergence threshold, panel minimum model count, XGB confirmation edge, and fail-open behavior.
- Added `v2/signal_engine.py` panel snapshot stats helper, per-cycle guardrail counters, and cycle-summary logging of guardrail outcomes.
- Added runtime guardrail logic for INTL OLS NO: divergence block when `panel_mean - posterior_mean` exceeds threshold, plus active XGB confirmation blocking when XGB does not confirm NO.
- Added explicit fail-open warnings and counters for missing panel/XGB conditions, preserving the approved policy.
- Added targeted `tests/test_v2.py` Story 14 scenarios and `tests/test_v2_config.py` env override coverage for new guardrail settings.

E2e tests: targeted dry signal replay / manual live-safe verification
Docs updated: yes

---

## Story 15: RidgeCV Alpha Selection for All Cities
Status: done (superseded by Story 21)

As the model training system, I want data-driven ridge alpha selection for every city so that sign-flip pathologies are reduced before new coefficients are published.

Acceptance criteria:
- [x] Replace the heuristic alpha in `models/bayesian_temp.py` with walk-forward `RidgeCV` or an equivalent alpha-selection routine for both global and per-lead fits
- [x] Persist selected alpha values for auditability and before/after comparison
- [x] Retrain all cities offline and produce a comparison artifact showing alpha, worst negative weights, and panel-divergence changes
- [x] Validation is staged INTL-first even though retraining scope is all cities
- [ ] No live rollout happens in this story without a separate validation sign-off

Error handling:
- Alpha search failure -> WARNING + keep last good model state, do not publish partial retrain
- Missing training fold or insufficient data for CV -> WARNING + skip publish for that city
- Persistence failure for selected alpha -> ERROR + fail publish for that city

### Chunks:
- [x] Chunk 1: Implement alpha-selection path for global and per-lead ridge fits
- [x] Chunk 2: Persist selected alpha values and surface them in model state / diagnostics
- [x] Chunk 3: Build offline retrain + comparison artifact for all cities
- [x] Chunk 4: Review INTL-first validation criteria for rollout readiness

Implementation notes (2026-04-15):
- Replaced heuristic ridge alpha in `models/bayesian_temp.py` with a walk-forward alpha selector (RidgeCV-equivalent) for both global and per-lead fits.
- Added audit metadata in model state: `ridge_alpha_global`, `ridge_alpha_cv_mse_global`, `ridge_alpha_by_lead`, and `ridge_alpha_cv_mse_by_lead`.
- Propagated ridge alpha metadata through trainer/model-server serialization via `v2/model_trainer.py` and `v2/model_server.py`.
- Added targeted coverage for Story 15 start in `tests/test_wave2.py` and updated `tests/test_v2.py` model-trainer serialization assertions.
- Focused validation: `pytest tests/test_wave2.py -k RidgeAlphaSelection --override-ini addopts=''` and `pytest tests/test_v2.py::TestModelTrainer::test_fit_city_returns_redis_data --override-ini addopts=''` passed.

Comparison artifact + INTL-first review (2026-04-16):
- Generated offline all-city comparison artifact with `scripts/archive/historical_research/story15_alpha_comparison.py` using max eval rows 180:
      `reports/story15_alpha_comparison_20260415_234702.csv` and `reports/story15_alpha_comparison_20260415_234702.md`.
- Coverage: 44/44 cities succeeded, 0 failures, elapsed 1749s.
- Headline results: 13/44 improved worst negative weight, 17/44 improved p95(panel - posterior) divergence.
- INTL subset: 9/33 improved worst negative weight, 11/33 improved p95 divergence.
- INTL divergence-worsening watchlist from artifact deltas (`div_p95_delta > 0.20`): Shenzhen, Chongqing, Istanbul, Shanghai, Beijing, Amsterdam.
- INTL high-absolute-divergence watchlist (`div_p95_new > 1.50`): Kuala Lumpur, Taipei, Lucknow, Busan, Shenzhen, Chongqing.
- Rollout posture: no live rollout in Story 15; outputs are inputs to Story 16 publish-audit thresholds and final validation sign-off.
- Staged rollout sign-off package prepared: `reports/story15_18_rollout_signoff_20260416_051515.md` (fresh evidence includes 47/47 regression pass, single-instance V2 process check, live dashboard API 200 checks, and `scripts.health_check --post-restart` Overall GO).
- Follow-up validation review: `reports/post_epoch_edge_review_20260416_053215.md` confirms RidgeCV helped some cities but did not globally fix pathology risk. Fresh watchlist dry-run blocked 6/9 publish attempts (`Taipei`, `Shenzhen`, `Chongqing`, `Beijing`, `Kuala Lumpur`, `Lucknow`), so Story 16 remains the active safety layer rather than a temporary check.

E2e tests: not applicable; offline retrain/comparison complete, pending publish-audit gate + validation sign-off
Docs updated: yes

---

## Story 16: Model Publish Pathology Audit
Status: done

As the model publish pipeline, I want hard validation gates so that pathological models are rejected before deployment.

Acceptance criteria:
- [x] Add publish-time audit checks for extreme negative effective weights and behavioral divergence against panel sanity scenarios
- [x] Reject publish when effective weight thresholds or panel-divergence thresholds fail
- [x] Preserve the last good model when a publish audit fails
- [x] Emit a machine-readable audit result and explicit log summary for every city publish attempt
- [x] Unit tests cover coefficient-threshold failure, behavioral-divergence failure, and last-good-model preservation

Error handling:
- Audit failure -> WARNING/ERROR + block publish, keep previous model live
- Audit runner exception -> ERROR + block publish
- Missing audit inputs -> WARNING + block publish rather than silently passing

### Chunks:
- [x] Chunk 1: Define coefficient and behavioral audit thresholds
- [x] Chunk 2: Wire audit gate into the model publish path
- [x] Chunk 3: Add tests for reject / preserve-last-good behavior

Implementation notes (2026-04-16):
- Added `v2/model_publish_audit.py` with publish-time pathology checks for effective-weight thresholds and behavioral panel-gap checks on recent training rows.
- Added Story 16 threshold/config knobs and a machine-readable audit key in `v2/config.py` (`KEY_MODEL_AUDIT` + `MODEL_AUDIT_*`).
- Wired audit gating into `v2/model_trainer.py`: each city fit now emits an audit payload, blocks publish on failed checks, persists audit JSON to `pm:model_audit:{city}`, and keeps the previous model state live when blocked.
- Updated trainer tests in `tests/test_v2.py` for structured fit results, audit persistence, publish blocking, and last-good preservation behavior.
- Added focused audit tests in `tests/test_model_publish_audit.py` for coefficient-threshold failure and behavioral-divergence failure.
- Validation run: `pytest tests/test_model_publish_audit.py tests/test_v2.py::TestModelTrainer tests/test_v2_config.py --override-ini addopts=''` passed.

Trainer dry-run validation (2026-04-16):
- Ran reproducible trainer dry-run script: `python scripts/archive/historical_research/story16_trainer_dry_run.py --scope intl`.
- Validation artifacts: `reports/story16_trainer_dry_run_intl_20260416_012927.csv` and `reports/story16_trainer_dry_run_intl_20260416_012927.md`.
- Scope/result: 33 INTL cities evaluated, 13 publish-pass, 20 publish-block, 13 model_refit events emitted.
- Dominant block reasons in dry-run: `coef_negative_weight_count` (19), `coef_worst_weight` (4), `behavior_panel_gap_p95` (2).
- Outcome: publish gate behavior validated end-to-end with machine-readable per-city audit output; Story 16 implementation accepted complete.
- Focused watchlist rerun: `reports/story16_trainer_dry_run_intl_20260416_052524.md` rechecked the nine highest-risk cities and blocked 6/9. Fresh passes were `Istanbul`, `Amsterdam`, and `Busan`; the rest stayed blocked. This confirms the gate is still actively containing unresolved coefficient/divergence pathologies.

E2e tests: trainer dry-run publish validation complete (INTL scope)
Docs updated: yes

---

## Story 17: Morning Re-Evaluation for Carried INTL Positions
Status: done

As the execution system, I want forecast-driven morning checks on carried INTL positions so that stale D-1 positions are flagged before the noon running-max guard window.

Acceptance criteria:
- [x] Before local noon, identify carried INTL positions whose updated panel breaches the approved divergence rule
- [x] First implementation blocks new adds for affected city/date/bucket combinations and flags carried positions for operator visibility
- [x] First implementation does not auto-exit carried positions
- [x] Morning re-evaluation is explicitly separate from the running-max guard and uses forecast updates rather than running-max observations
- [x] Unit tests cover carried-position detection, divergence flagging, and block-new-adds behavior

Error handling:
- Missing latest panel data -> WARNING + no flag / no block change
- Missing original signal or thesis reference -> WARNING + skip position
- Stale forecast data -> WARNING + no action

### Chunks:
- [x] Chunk 1: Define carried-position eligibility and thesis reference inputs
- [x] Chunk 2: Add pre-noon forecast re-evaluation logic for INTL carried positions
- [x] Chunk 3: Block new adds and surface operator-visible flags for affected positions
- [x] Chunk 4: Add tests for morning re-evaluation behavior

Implementation notes (2026-04-16):
- Added Story 17 config/redis surface in `v2/config.py`: `KEY_MORNING_REEVAL`, `MORNING_REEVAL_*` knobs for enablement, local-hour cutoff, debounce, and forecast staleness.
- Added forecast-stream morning carry check in `v2/signal_engine.py` (`_re_evaluate_carried_intl_positions_morning`) with explicit carried-position eligibility:
      open INTL NO position, prior local-day entry, OLS source, and resolvable thesis signal reference.
- Added operator-visible morning status payload persistence in Redis (`pm:morning_reval:{city}:{date}`) plus warning logs on flagged positions.
- Added add-block enforcement in signal generation for flagged city/date/bucket/side combinations (log/block only, no auto-exit path).
- Added focused Story 17 tests in `tests/test_v2.py` for carried detection, divergence flagging, and blocked-add behavior.
- Validation run: `pytest tests/test_v2.py::TestSignalEngine::test_story17_carried_position_detection tests/test_v2.py::TestSignalEngine::test_story17_morning_divergence_flags_and_blocks tests/test_v2.py::TestSignalEngine::test_story17_blocked_combo_skips_new_add_signal tests/test_v2_config.py::test_story17_morning_reeval_config_defaults_and_overrides tests/test_v2.py::TestV2Config::test_key_format_strings --override-ini addopts=''` passed.
- Added reproducible targeted replay harness `scripts/archive/historical_research/story17_morning_replay.py` to run synthetic carried INTL NO scenarios through real morning re-eval + add-block paths without touching production DB/Redis.
- Replay validation artifacts: `reports/story17_morning_replay_intl_20260416_024826.csv` and `reports/story17_morning_replay_intl_20260416_024826.md`.
- Replay result: 33/33 INTL cities passed (`status=flagged`, `morning_reval_blocked_adds>=1`, and zero `story17_replay` signal rows for blocked combos).

E2e tests: targeted dry-run replay complete (INTL scope, 33/33 pass)
Docs updated: yes

---

## Story 18: Model Pathology Diagnostics and Dashboard Exposure
Status: done

As an operator, I want visibility into panel mean, likelihood, posterior, and disagreement diagnostics so that model failures are visible before they hit live P&L.

Acceptance criteria:
- [x] Expose `panel_mean`, `likelihood_mean`, `posterior_mean`, `panel_gap`, `xgb_disagree`/confirmation state, and negative-weight count through the relevant API or ops surface
- [x] Make blocked-trade reasons auditable from runtime metrics or dashboard views
- [x] Older rows or older DB state without the new fields degrade cleanly
- [x] Unit tests cover API compatibility and missing-field behavior

Error handling:
- Missing diagnostic inputs -> WARNING + return partial diagnostics
- Older DB rows without new fields -> graceful fallback, no crash
- Serialization failure -> ERROR + omit the problematic field instead of failing the whole response

### Chunks:
- [x] Chunk 1: Define diagnostic fields and data source wiring
- [x] Chunk 2: Expose pathology diagnostics through API / ops surface
- [x] Chunk 3: Add compatibility tests for older rows / missing fields

Implementation notes (2026-04-16):
- Added Story 18 diagnostics persistence fields in `v2/signal_engine.py` (`likelihood_mean`, `panel_mean`, `panel_gap`, `xgb_confirmed`, `xgb_disagree`, `negative_weight_count`) and wired schema migration for older DBs.
- Added blocked-trade audit persistence via `v2_signal_blocks` plus `_log_signal_blocks(...)` writes for divergence/XGB/morning blocks.
- Extended `/api/bucket_probs` in `dashboard_v2_api.py` to expose `diagnostics`, `blocked_reasons`, and `blocked_reasons_24h` with PRAGMA-based column/table fallback for older schemas.
- Added focused Story 18 coverage in `tests/test_story18_diagnostics.py` for diagnostics persistence, block-reason persistence, and older-schema API compatibility.
- Validation run: `pytest tests/test_story18_diagnostics.py --override-ini addopts=''` passed (4/4); targeted guardrail regression slice in `tests/test_v2.py::TestSignalEngine` for Story 14/17 scenarios passed (6/6).
- Broader regression run completed after stabilizing legacy SignalEngine tests for current `get_conn` + date-gating behavior: `pytest tests/test_v2.py::TestSignalEngine tests/test_ops_monitor.py tests/test_story18_diagnostics.py --override-ini addopts=''` passed (47/47).
- Code-workspace API smoke verified Story 18 payload shape directly via endpoint functions (`bucket_probs`, `ops_metrics`), including diagnostics fields and blocked-reason arrays.
- Live dashboard restart + smoke complete: `launchctl kickstart -k "gui/$(id -u)/com.polymarket.dashboard"` rolled the PID (84450 -> 10321), `/api/bucket_probs?city=Taipei&date=2026-04-17&lead=all&mode=dry` now returns 200 with `diagnostics` + `blocked_reasons` keys, and `/api/ops-metrics?hours=1` remains 200 with wallet reconciliation fields.

E2e tests: targeted API smoke complete in code workspace and live dashboard API smoke complete after restart
Docs updated: yes

---

## Story 19: Constrained INTL Model Fallback
Status: pending (contingent)
Note: This story is deferred unless Stories 14-18 show that RidgeCV + runtime guardrails still leave sign-flip failures.

Latest validation note (2026-04-16):
- The fresh post-epoch review in `reports/post_epoch_edge_review_20260416_053215.md` still supports keeping Story 19 contingent-but-valid. Story 15 improved some cities, but Story 16 is still required to block multiple watchlist publishes, so a constrained fallback remains a justified next option if more post-epoch data does not reduce those failures.

As the model training system, I want a constrained fallback model option so that the live INTL path has a monotonic alternative if ridge stabilization is insufficient.

Acceptance criteria:
- [ ] Evaluate non-negative or monotonic model alternatives against the same INTL validation set used for RidgeCV
- [ ] Compare constrained-model behavior against RidgeCV on coefficient stability, panel divergence, and trading outcomes
- [ ] Do not promote the constrained model without a separate validation sign-off

Error handling:
- Constrained-model fit failure -> WARNING + keep RidgeCV path as primary candidate
- Validation shortfall -> document and defer, do not partially switch cities

### Chunks:
- [ ] Chunk 1: Select constrained-model candidate(s) and evaluation protocol
- [ ] Chunk 2: Run comparison against RidgeCV outputs
- [ ] Chunk 3: Decide whether constrained fallback should become an active implementation story

E2e tests: not applicable until promoted from contingent backlog
Docs updated: no

---

## Story 20: Magnitude-Aware Publish Gate + Lead-Scoped Audit
Status: done
Priority: P1 model quality
Mode: batch

Note:
- Hard BLOCK applies to OMS-dispatched leads (D-0 + D-1, lead_hours <= 24). D-2+ is WARNING-only (shadow today).
- Threshold selection uses the candidate retrain book as primary dataset, not the persisted approved book.
- Taipei continues running on its current model even if publish is blocked — lotto engine is unaffected by coefficient quality. Blocking prevents a WORSE model from replacing it, not revoking the existing one.
- This story does not change OMS dispatch policy or Story 15 retraining logic.

As the model publish pipeline, I want a magnitude-aware, lead-scoped audit gate so that
healthy retrained city models can publish while truly pathological coefficient states are
still blocked before deployment.

Acceptance criteria:
- [x] Replace coef_negative_weight_count hard block with magnitude-aware metric (neg_ratio, sum_abs, or combined)
- [x] Keep worst_eff and behavior_panel_gap gates unchanged
- [x] Hard BLOCK applies only to OMS-dispatched leads (lead_hours <= 24)
- [x] Shadow-only leads (D-2+) emit persistent WARNING in audit output, not BLOCK
- [x] Threshold selected primarily on candidate retrain book, not persisted approved book
- [x] Comparison artifact: old gate vs new gate, city flips documented
- [x] Trainer dry-run confirms healthy overblocked cities now pass on dispatched leads
- [x] Known-bad candidates still fail on dispatched leads
- [x] Current live 8 not unintentionally gated (except Taipei if still warranted)
- [x] D-2+ pathology WARNING persisted in audit result and surfaced in ops_monitor
- [x] Tests cover metric computation, lead-scoped block, WARNING persistence
- [x] V2 restarted after deployment

Error handling:
- Candidate-book analysis inconclusive → do not change the gate, emit artifact and defer
- D-2/D-3 pathologies strongly predict D-0/D-1 failures → stop and revisit policy before shipping
- Audit metric computation fails for a city → BLOCK publish, persist failure reason
- WARNING persistence or ops-surface exposure fails → fail story validation, do not ship partial observability

### Chunks:
- [x] Chunk 1: Define lead-scope policy, confirm OMS-dispatched = D-0 + D-1, lock audit target surface
- [x] Chunk 2: Candidate-book analysis — per-city per-lead worst_eff, neg_ratio, sum_abs, panel_gap_p95
- [x] Chunk 3: Persisted-book overlay — same metrics on current calibration_state, cross-check live 8
- [x] Chunk 4: Select threshold with candidate-book evidence, document rationale
- [x] Chunk 5: Implement — config knobs, audit logic, lead-scope BLOCK/WARNING, ops_monitor surface
- [x] Chunk 6: Verify — dry-run comparison artifact, three-outcome validation
- [x] Chunk 7: Deploy — merge, restart V2, observe next trainer cycle

### Risks:
| Risk                                                  | Severity | Mitigation                                                                                     |
| ----------------------------------------------------- | -------- | ---------------------------------------------------------------------------------------------- |
| Threshold too loose — bad model publishes             | HIGH     | worst_eff + panel_gap unchanged; validate on candidate book; Story 14 is partial backstop only |
| Threshold too tight — still blocks healthy cities     | MEDIUM   | Comparison artifact required before deploy; thresholds config-driven                           |
| Shadow-lead pathology signals broader fit instability | MEDIUM   | WARNING persisted prominently in audit + ops, not log-only                                     |
| Audit scope mismatch with runtime dispatch            | MEDIUM   | Policy locked in Chunk 1; story does not change OMS dispatch                                   |
| RidgeCV retrain shifts coefficient distribution       | MEDIUM   | Revalidate thresholds after Story 15 sign-off                                                  |
| Restart omission                                      | MEDIUM   | Explicit restart in definition of done                                                         |

Implementation notes (2026-04-16):
- Reworked `v2/model_publish_audit.py` so the hard block now evaluates the D-0/D-1 dispatched scope only, keeps the existing worst-weight and panel-gap protections, replaces the old count gate with aggregate negative-ratio + negative-mass checks, and emits shadow-only D-2+ warnings instead of blocking publish.
- Added new Story 20 config knobs in `v2/config.py`: `MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT` (final default `50.0`), `MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS` (`3.0`), and `MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS` (`24`). The old count knob is still retained for comparison artifacts only.
- Updated `v2/model_trainer.py` logging so blocked publishes report dispatched-scope magnitude metrics and successful publishes report warning-only shadow pathologies when present.
- Updated `scripts/archive/historical_research/story16_trainer_dry_run.py` to emit Story 20 comparison artifacts with legacy-count comparisons, dispatched-scope metrics, shadow-warning summaries, and city flip lists.
- Added shadow-warning surfacing in `v2/ops_monitor.py` and `dashboard_v2_api.py`: `ops_metrics` now persists `model_audit_shadow_warning_cities` and `model_audit_shadow_warning_live_cities`, and `ops_alerts` raises a warning when live cities carry shadow-only audit warnings.
- Expanded focused tests in `tests/test_model_publish_audit.py`, `tests/test_v2_config.py`, and `tests/test_ops_monitor.py` for dispatched ratio/mass blocks, warning-only shadow pathologies, new config knobs, and ops-metric persistence.

Validation notes (2026-04-16):
- Focused regression: `pytest tests/test_model_publish_audit.py tests/test_v2_config.py tests/test_ops_monitor.py tests/test_v2.py::TestModelTrainer --override-ini addopts=''` passed (34/34).
- Diagnostics/API regression: `pytest tests/test_story18_diagnostics.py --override-ini addopts=''` passed (4/4).
- Watchlist sanity artifact: `reports/story20_gate_watchlist_intl_20260416_070724.md` evaluated 9 key cities and moved the set from 5 legacy count blocks to 3 hard blocks (`Taipei`, `Beijing`, `Kuala Lumpur`) while clearing `Shenzhen`, `Chongqing`, and `Istanbul`.
- Final INTL candidate-book artifact: `reports/story20_gate_intl_intl_20260416_073152.md` evaluated 33 INTL cities; 30 publish-pass, 3 hard-block (`Taipei`, `Beijing`, `Kuala Lumpur`), 19 cities that the legacy count gate would have blocked now pass, and the current live 8 all pass except `Taipei`.
- Shadow-warning live watchlist from the final INTL artifact is now explicit instead of hidden: `Shenzhen` and `Wuhan` pass on dispatched leads but still emit shadow negative-mass warnings; `Chongqing` passes with a shadow warning in the broader INTL artifact.
- Runtime rollout: `com.polymarket.v2` and `com.polymarket.dashboard` were restarted through launchd, `/api/ops-metrics?hours=1` and `/api/ops-alerts` returned 200, and `python -m scripts.health_check --post-restart` returned GO with one pre-existing `market_ts.db` WAL-size warning.

E2e tests: trainer dry-run comparison artifact complete; runtime restart + smoke complete
Docs updated: yes

---

## Story 21: Constrained Alpha Selector + Candidate-vs-Published Reporting
Status: done
Priority: P1 model quality
Mode: tight

Note:
- The current walk-forward CV selector minimizes MSE and picks alpha=0.1 for most cities.
  Story 20 contains the tail, but low-alpha candidates still create unnecessary retain-last-good
  publishes and coefficient-driven blocks.
- Final publish safety remains the full Story 20 audit. Story 21 only constrains the selector on
  coefficient stability; behavior-panel checks still run after fit and can still retain the prior
  published model state.
- The fix: bounded two-pass selection for both global and per-lead fits. For each alpha, compute
  walk-forward fold MSE stats, define an admissible MSE band around the best alpha, then pick the
  most regularized alpha inside that band that ALSO passes the dispatched-lead coefficient envelope
  (worst_eff, neg_ratio, sum_abs thresholds from Story 20 config).
- If no alpha inside the admissible band passes the coefficient envelope, choose the most
  regularized alpha still inside the band, emit WARNING, and let the full Story 20 audit decide
  whether to publish or retain.
- Candidate-vs-published reporting closes the observability gap that caused confusion between
  dry-run candidate artifacts and actual published model state. The report should cover all trained
  cities, with live cities highlighted and Istanbul/Taipei explicitly flagged as watch items.

As the model training system, I want a constrained alpha selector that jointly optimizes
prediction accuracy and coefficient stability, plus per-cycle candidate-vs-published
reporting, so that fewer coefficient-driven candidate retrains are blocked by the publish
audit and model state changes are transparent per retrain cycle.

Acceptance criteria:
- [x] Walk-forward selector records per-alpha mean fold MSE, MSE standard error, and fold count for both global and per-lead fits
- [x] Alpha selector finds the best walk-forward MSE region, then selects the most regularized alpha within a configurable admissible MSE band
- [x] Global and per-lead fits use the same selector logic but separate configurable admissible-band defaults because per-lead folds are noisier
- [x] Selected alpha must also pass the dispatched-lead coefficient envelope (worst_eff, neg_ratio, sum_abs from config)
- [x] If no alpha inside the admissible band passes the coefficient envelope, the selector falls back to the most regularized alpha still inside the admissible band and logs WARNING
- [x] If walk-forward selection is unavailable or insufficient for a city, the trainer retains the last good published model state for that cycle; it does not publish a heuristic-fallback candidate
- [x] Per-cycle report shows for each trained city: prior published metrics, candidate best-MSE metrics, candidate selected metrics, publish decision, retain reason if blocked, with live cities highlighted
- [x] Report is generated alongside the trainer cycle, not as a separate script
- [x] Istanbul and Taipei are explicitly tracked in the report as watch items
- [x] Full Story 20 audit still runs after constrained selection and remains the final publish gate
- [x] Tests cover: frontier-stat generation, admissible-band selection, audit-envelope constraint, band fallback behavior, selector-unavailable retain behavior, and report generation
- [x] No expansion or allocation changes in this story

Error handling:
- Walk-forward selection fails or has insufficient folds for a city → WARNING + retain last good published model state for that cycle, log failure reason
- No alpha inside the admissible band passes the coefficient envelope → WARNING + pick the most regularized alpha inside the band, document the tradeoff, then defer final publish to the full Story 20 audit
- Full Story 20 audit fails after constrained selection → INFO/WARNING + retain last good published model state
- Report generation fails → ERROR + do not block the retrain cycle itself
- Candidate metrics unavailable → report shows "unavailable" rather than omitting the city

### Chunks:
- [x] Chunk 1: Extend walk-forward selector outputs in bayesian_temp.py — per-alpha frontier stats, standard error, fold count
- [x] Chunk 2: Implement constrained admissible-band selection for global and per-lead fits, with separate defaults and retain-last-good failure semantics
- [x] Chunk 3: Wire selector into trainer flow and confirm full Story 20 audit remains the final publish gate
- [x] Chunk 4: Add candidate-vs-published per-cycle report for all trained cities with live highlights and Istanbul/Taipei watch flags
- [x] Chunk 5: Tests for selector, band fallback, retain behavior, and reporting
- [x] Chunk 6: Verify on 1-2 trainer cycles — fewer coefficient-driven blocks, stable live cities, Istanbul/Taipei tracked

Closeout summary (2026-04-17):
- Story 21 focused regression passed: `pytest tests/test_wave2.py::TestRidgeAlphaSelection tests/test_v2.py::TestModelTrainer tests/test_v2_config.py::test_story21_ridge_selector_config_defaults_and_overrides --override-ini addopts=''` -> **17 passed**.
- Operational checks passed: `python -m scripts.validate_v2_execution --hours 24` PASS, `python -m scripts.validate_v2_collectors --hours 48` PASS, `python -m scripts.agents.code_audit --verbose` CLEAN.
- Broader regression and direct e2e were executed per closeout request; remaining failures are outside Story 21 scope (`tests/test_analytics.py`, `tests/test_bucket_calibrator.py`, `tests/test_intraday.py`, `tests/test_wave1.py`, and `tests/test_e2e.py` fixture/schema path).
- Integration suite returned WARN-only (`74 pass, 18 warn, 0 fail`) with stale-data warnings.
- Candidate-vs-published reporting is now steady-state trainer output. Legacy artifacts live under `reports/archive/story21_candidate_vs_published/`; use the newest file there only for historical Story 21 review, and only add doc history when publish counts, live-city state, or retain reasons materially change.

E2e tests: trainer cycle observation complete (report artifacts on disk); direct e2e pytest executed with known unrelated fixture/schema failure in `tests/test_e2e.py`
Docs updated: yes

## Story 22: BUY Fill Tracking Fix + Calibration Degeneracy Guard

**Bug 1 — Fill Tracker (real money)**: BUY orders in `_poll_live_fills()` marked FILLED on first partial fill. Seoul 4/17: DB showed 5.56 shares, Polymarket filled 43.6. Root cause: BUY path at `oms.py:1820` treated any `size_matched > 0` as complete fill. SELL path (line 1810) had correct cumulative tracking.

**Fix**: Rewrote BUY path to mirror SELL path — uses `_get_recorded_cumulative_fill()` + delta tracking, proper ACKED→PARTIAL→FILLED transitions. Added `augment_position()` to PositionManager for incremental fill updates.

**Bug 2 — Calibration Degeneracy**: Isotonic bucket calibration intermittently produces flat outputs (all probs → 0.001-0.007), renormalization makes them ~1/N uniform. Affected Tokyo, Chengdu, Seoul. 32 flat calibrations across all cities.

**Fix**: Runtime degeneracy guard in `BucketCalibrator.apply()` — detects max/min ratio < 3.0, falls back to raw sigma-calibrated probs. Training-time guard rejects calibrations that worsen Brier score.

**Bug 3 — Dashboard masking**: `dashboard_v2_api.py` showed market price for buckets without signals, hiding the flat distribution problem. Fixed to return null.

**Key performance finding (V2 dry, 914 closed since epoch)**:
- YES lotto (<15¢): PF 2.28, +$1,702, ROI 113% — **entire alpha engine**
- YES core (≥15¢): PF 0.64, -$136
- NO total: PF 1.04, +$176 — break-even
- Without lotto: PF 1.01, +$61 — no edge
- Degenerate NO: PF 1.21 (accidentally profitable blanket sell)
- Healthy NO: PF 0.94 (model-driven, loses)

Tests: 3 BUY fill regression + 4 degeneracy guard + 3 E2E = 10 new tests. 99/100 pass (1 pre-existing).

**Post-fix analytics & monitoring:**
- `python -m scripts.reconcile_live --fills` — check live share counts vs CLOB actual fills
- `python -m scripts.reconcile_live --fix-fills` — correct mismatched positions (Seoul 4/17 at minimum)
- `calibration_flat_count` in ops_monitor — flags cities with degenerate flat probability distributions
- Segment PF report: track YES lotto (PF 2.28, the alpha), YES core (PF 0.64, losing), NO (PF 1.04, break-even) separately
- V2 restarted 14:37 UTC Apr 17 to activate guards; verify Tokyo/Chengdu/London/Madrid no longer flat

**Code review audits (2 agents):**
- Fill tracking: 2 critical fixes (atomic SQL for race condition, augment return value check), 3 important (state machine parity, dead code, delta_filled consistency). All applied.
- Calibration: 1 critical fix (calibrated flag identity check in model_server OLS + XGB paths), 4 important (Brier strict >, ratio false positive documentation, dual-guard necessity). All applied.

Docs updated: yes
Status: done

---

## Story 24: Calibration Persistence + Epoch Hardening (2026-04-21)

As the V2 calibration stack, I want bucket and sigma calibration state to respect the post-epoch governance window and preserve side-aware persistence so that live probabilities do not mix stale pre-epoch evidence or silently collapse per-side rows.

Acceptance criteria:
- [x] `bucket_calibration_state` migrates to PK `(city, lead_hours, signal_source, side)` when legacy schema is detected.
- [x] `BucketCalibrator.calibrate_from_db()` and `SigmaCalibrator.calibrate_from_db()` both enforce `DRY_EPOCH_DATE` as the lower bound.
- [x] Live `ModelServer` loads pooled `side='all'` bucket calibrations only until side-aware apply semantics are rebuilt.
- [x] Focused regression tests cover schema migration, pooled-safe load, and post-epoch filtering.

Error handling:
- Legacy bucket-calibration schema on load/save -> migrate table in place with a WARNING log and preserve surviving rows best-effort.
- No pooled bucket rows available after migration -> load zero bucket calibrations and fall back to raw sigma-calibrated probabilities.
- Calibration query failure -> log ERROR and keep the previous/no calibration state.

### Chunks:
- [x] Chunk 1: Legacy `bucket_calibration_state` migration + pooled-safe live load.
- [x] Chunk 2: `DRY_EPOCH_DATE` floor for bucket + sigma recalibration queries.
- [x] Chunk 3: Focused regression tests (`tests/test_bucket_calibrator.py`, `tests/test_sigma_calibrator.py`) — verified.

E2e tests: not run
Docs updated: yes
Status: done

---

## Story 23: model_biases Redis Fix + Panel-Gap Breaker (2026-04-17)

**Root cause**: `model_biases` (pre-regression per-model per-lead NWP debiasing) omitted from all 3 Redis code paths: trainer publish (`model_trainer.py:388`), startup hydration (`redis_client.py:96`), and Redis loader (`model_server.py:120`). When ModelServer loaded from Redis, `_debias_forecasts()` received empty dict → returned raw NWP forecasts. OLS (trained on debiased inputs) produced predictions up to 29°F off from NWP consensus. Systematic cold bias since ~Apr 12 as spring heat amplified NWP model biases.

**Fix — 4 components:**

1. **Redis round-trip repair (3 files)**: `model_biases` always present in Redis (uses `"{}"` when empty). Strict type validation on load: `{str: {int: float}}`, canonical leads only, finite values only.

2. **Per-city fail-closed validation**: SQLite parity check rejects Redis load when SQLite has non-empty biases but Redis doesn't. `load_all_from_redis()` falls back to SQLite (ERROR) or leaves city unloaded (CRITICAL). `on_model_refit()` preserves previous model on failed hot-reload.

3. **5 path-specific regression tests**: trainer publish, hydration, loader+structural, end-to-end parity (real `_fit_city()` path), hot-reload preservation.

4. **Independent panel-gap circuit breaker**: NOT coupled to `guardrail_mode`. A-Hard (>15°F / >8°C) blocks all signals for city-cycle. B-Shadow (>10°F / >5°C) logs WARNING only. Evaluated before shadow models and INTL guard.

**Live impact**: Net equity was -$1.56 (realized +$101, unrealized -$102). 8 dead positions Apr 17 = ~$126 cost from cold bias.

**Tests**: 21 focused tests (108 total pass). Engine-level integration test proves A-Hard suppresses dispatch and records blocked rows.

**Design spec**: `docs/superpowers/specs/2026-04-17-model-biases-redis-fix-design.md`
**Implementation plan**: `docs/superpowers/plans/2026-04-17-model-biases-redis-fix.md`

**Post-fix monitoring:**
- After V2 restart: verify `model_biases` non-empty in Redis for all cities (`redis-cli HGET pm:model:{city} model_biases`)
- Check logs for `PANEL GAP HARD BLOCK` or `PANEL GAP SHADOW` and confirm any non-zero counts are explainable expected containment rather than unexplained live-city regressions
- Compare `posterior_mean` vs `panel_mean` gap in `v2_signals` — should be <5° for all cities
- Monitor `model_validation_failures` counter on ModelServer — any increment = serialization regression
- Track daily P&L trend: cold bias should disappear, model accuracy should return to ±0.5° (Apr 7-11 levels)

**Apr 18 follow-up:**
- `uv run python -m scripts.health_check --post-restart` returned GO.
- `uv run python -m scripts.validate_v2_execution --hours 24` passed and `uv run python -m scripts.validate_v2_collectors --hours 48 --check` returned OK.
- `uv run python -m scripts.reconcile_live --fills` checked 25 positions with 0 discrepancies.
- Active split DB (`data/trading.db`) now holds `v2_signal_blocks` and `v2_signals.panel_gap`; the legacy monolith is not the measurement source.
- `measurement_integrity_check.py` now reads through `db_router.get_conn("trading")` and current V2 schemas. Apr 18 rerun showed 40 recent live-city signal rows, max live-city `panel_gap` 5.19, and no live SELL orders/fills in the last 48 hours.
- Added temporary automation for this monitoring window: `scripts.story23_daily_validation` plus `com.polymarket.story23-validation.plist`. The validator emits PASS/WARN/CRITICAL daily, includes TP live-exit validation, and is explicitly intended to be removed after Story 23 sign-off.
- First validator run on Apr 18 returned WARN: Redis model presence is 10/10 live cities, but there are 4 live hard blocks, 1 live-city signal row above the 5°C panel-gap warning threshold, and Singapore remains the 6.03°C outlier.
- Panel-gap hard blocks remain a watch item, but current concentration is mostly expected containment: 134 hard blocks since 2026-04-17 are 130 Los Angeles (non-live) and 4 live-city hard blocks. Latest live-book check still shows Seoul as the primary live panel-gap watch case.
- First post-fix live-city accuracy sample on resolved 2026-04-17 markets: MAE 1.72°C across the current live 10 using latest OLS signal vs `wu_daily`; Singapore is the clear outlier (6.03°C), while the other nine cities land between 0.31°C and 1.85°C.
- Early post-fix realized P&L is still too small to treat as stabilized evidence: `market_date >= 2026-04-17` closed positions are live +$76.47 on 36 trades (PF 1.49) and dry -$50.36 on 159 trades (PF 0.97). Keep using this as directional follow-up, not as a decision gate.
- Live-city roster decision on Apr 18: hold the current 10-city book through Apr 22 governance. Post-epoch dry evidence still supports the set, while live-only per-city data is still below decision-grade.
- TP live-exit plumbing is now a concrete warning item, not just a pending first-fire note: the validator sees 2 open live positions with `tp_activated=1`, but no live TP SELL orders/fills in the last 48 hours.

**Apr 20 follow-up:**
- Active live roster is now the 15-city INTL weighted set defined in `v2/config.py`: Chongqing, Sao Paulo, Singapore, Jakarta, Paris, Shanghai, Munich, Seoul, Tel Aviv, Taipei, Toronto, Ankara, Chengdu, Istanbul, Shenzhen.
- `PositionManager.refresh_open_tp_configs()` now clears stale `tp_activated` / `trail_peak` state whenever a sleeve is disabled, so the Apr 19 NO TP-off posture no longer leaves open positions falsely armed after restart/manual refresh.
- D-1 filter governance updated from the Apr 20 post-epoch review: `xgb_disagree` is promoted back to an active INTL OLS NO block, `edge_15pct` is promoted to an active D-1 block, `no_70_85c` stays dropped, and `cqr_caution` remains shadow-only pending more executed XGB-primary NO rows.
- `com.polymarket.v2` was restarted through launchd on Apr 20; the PID rolled cleanly from `20142` to `16100` and exactly one `v2.main` process remained.
- Apr 20 post-reset validation after the restart was green end-to-end: `health_check --post-restart` GO, `validate_v2_execution` PASS, `validate_v2_collectors --check` OK, `story23_daily_validation` PASS, and `scripts.reconcile_live --fills` PASS.
- `scripts.post_restart_gate` returned one non-blocking WARN: `ops_metrics_snapshot` still shows a `$53.70` committed-cash gap versus the CLOB view. Keep this as the first follow-up check on the next cycle.
- TP sell audit conclusion: the five Apr 19 live NO TP SELLs were legitimate pre-disable `no_mid` exits. The current source-position `tp_hold` / `tp_activation=NULL` state is expected after tracked SELL fills and is not itself a bug signal.
- Shenzhen `>=32°C` YES exposed the real TP issue: live batch fallback was still using Redis `pm:market` snapshot `yes_price`, while real-time live TP correctly uses executable YES `best_bid`. Snapshot prices crossed 4x activation; executable bid never did.
- Fix shipped Apr 20: `PositionManager.check_trailing_exits()` is now dry-only. Live TP arming/exits are owned by `ExitMonitor`'s bid-based path. V2 was restarted again and rolled cleanly from `16100` to `23470`; post-fix `health_check --post-restart` GO, `story23_daily_validation` PASS, `reconcile_live --fills` PASS, and `post_restart_gate` still showed only the pre-existing committed-cash WARN.
- Apr 20 TP audit follow-through: `v2_tp_events` now feeds both `scripts.story23_daily_validation` and `scripts.post_restart_gate`. The daily validator writes a compact markdown artifact to `reports/story23_tp_audit_YYYYMMDD.md`, and the restart gate now surfaces the same YES TP audit counts/details directly instead of relying only on coarse SELL-chain counts.
- Apr 21 filter-governance follow-up: refreshed `reports/shadow_filter_review_20260421_211916.md` supersedes the Apr 20 checkpoint note. Current review read: `xgb_disagree` -> `PROMOTE`, `edge_15pct` -> `DROP`, `no_70_85c` -> `KEEP_SHADOW`, `cqr_caution` -> `INSUFFICIENT_DATA`.
- Apr 21 runtime filter follow-through: `v2/signal_engine.py` now matches that refreshed review. `xgb_disagree` stays active, while `edge_15pct` has been removed from live runtime gating.
- Apr 22 cleanup follow-through: the temporary `com.polymarket.story23-validation.plist` launchd job has been removed. `scripts.story23_daily_validation` stays available for ad-hoc post-reset and spot-check use.
- Apr 21 governance package follow-up: `scripts/build_apr22_governance_package.py` generated `reports/apr22_governance_package_20260421_211939.md` / `.json`. Joint replay still needs work (`PF 1.16`, without-top-10 `-$1360.46`) and alpha decay stays `KEEP_HOLD_BASELINE`.
- Apr 21 live-city review follow-up: `scripts/build_live_city_roster_review.py` generated `reports/live_city_roster_review_20260421_212001.md` / `.json` and recommends `Seoul -> Wellington` at 6% from the latest dry/live composite evidence.
- Apr 22 governance follow-up: that `Seoul -> Wellington` recommendation is tracked as pending, not auto-applied. Runtime remains the on-disk `v2/config.py` roster until an explicit live-roster governance cutover is approved.
- Apr 21 runtime follow-through: V2 restarted again after the filter/runtime alignment; launchd rolled PID `14152` -> `27980`, exactly one `v2.main` process remained, the first immediate health check warmed from WARN to GO on the next pass, the execution / collector / Story 23 validators stayed green, and `post_restart_gate` passed after the matched-window signal-volume and weather-DB-backed obs-freshness fixes removed the prior false WARNs.

---

## Story 25: Live-Scope Funnel Instrumentation
Status: done

As the live execution team, I want the execution validator to classify live-scope signal events into pre-OMS and post-OMS funnel buckets so that profit leaks can be traced before changing routing policy.

Acceptance criteria:
- [x] `scripts.validate_v2_execution` reports live-scope emitted signals, outside-live-scope emissions, and pre-OMS blocked live events
- [x] Live-scope emitted signals are classified into mutually exclusive post-OMS buckets: silent no-order, rejected, cancelled, active, filled-without-position, position-opened
- [x] Regression tests cover baseline classification and precedence when one signal produces multiple orders
- [x] Daily operating workflow uses the new funnel section for profit-leak triage

Error handling:
- Missing live city whitelist data → fall back to lead-only filter rather than crash
- Mixed ISO timestamp formats (`T`, `Z`, `+00:00`) → normalize before SQLite comparisons
- Signals with fills but no positions → report explicitly as `filled_no_position`, not as success

### Chunks:
- [x] Chunk 1: Add live-scope funnel helper + validator section in `scripts/validate_v2_execution.py` — verified
- [x] Chunk 2: Add focused regression coverage in `tests/test_split_db_ops_scripts.py` — verified
- [x] Chunk 3: Use live DB output to decide whether the next work item is gating telemetry or routing policy — live output chose gating telemetry first; validator now prints reject-reason breakdowns and the post-restart runbook uses the funnel for daily triage

E2e tests: focused validator pytest passing; live DB smoke run completed; follow-up OMS reject attribution tests passing
Docs updated: yes

**Write-order invariant**: Trainer persists SQLite first, then Redis, then emits `model_refit` event. This ordering is required for the parity check to work correctly during hot-reload.

Docs updated: yes
Status: done

---

## Story 26: Live YES Watch Report
Status: done

As the live execution team, I want a read-only YES watch in the daily execution validator so that YES-side risk can be measured before changing live sizing or routing.

Acceptance criteria:
- [x] `scripts.validate_v2_execution` reports current-live-city YES performance for live and dry positions since the dry epoch
- [x] The report breaks live YES down by city and by lead x tier x source
- [x] Matched live/dry closed keys show whether live underperformance is execution-specific or shared with dry selection quality
- [x] Focused regression coverage protects aggregation, live-city filtering, segment summaries, and matched-key deltas

Error handling:
- Missing V2 position/order tables -> skip the YES watch section without breaking the validator
- Empty live/dry samples -> render `n/a` metrics rather than throwing or implying a zero rate
- Live-city config drift -> scope to `V2_LIVE_CITIES` at runtime

### Chunks:
- [x] Chunk 1: Add YES aggregation helper + validator section in `scripts/validate_v2_execution.py` - verified
- [x] Chunk 2: Add focused regression coverage in `tests/test_split_db_ops_scripts.py` - verified
- [x] Chunk 3: Run live DB smoke check - verified `validate_v2_execution --hours 48` PASS with Section 9 output

E2e tests: focused pytest passing with coverage disabled for the single-file run; live DB validator smoke run passed
Docs updated: yes
