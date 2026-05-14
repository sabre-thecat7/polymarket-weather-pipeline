# Changelog

All notable changes to the Polymarket Weather Trading system.

---

## [2026-05-14] — D0 XGB Ghost Order Live Unblock

### Fixed
- Classified deterministic CLOB post rejects so region/auth/invalid 4xx failures no longer leave hash-only `sent` rows.
- Added shared D0 XGB ghost proof helpers and a guarded reconciler path that refreshes open orders before any manual apply.
- Added runtime D0 XGB ghost auto-reconciliation: hash-only rows are terminalized only after two CLOB absence proofs, a successful open-order/fingerprint preflight, an eligible age window, and a scoped DB guard.
- Added D0 XGB dashboard order-health metrics for hash-only working, sent-without-CLOB, confirmed working, ghost-blocked duplicate/opposing rejects, ghost rate, and confirmed working rate.
- Hardened review findings: manual apply rechecks `get_order()` before mutation, runtime proof counts are hash-guarded and consecutive, recovered CLOB id attachment is scoped to the same live D0 XGB row, and ghost-block metrics count old active hash-only blockers.

### Operations
- Restart V2 and dashboard after deployment.
- Run `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20` before any `--apply --limit 20`.
- During rollout, review `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2` every 30 minutes. Treat persistent `sent_without_clob_id_count > 0`, any ghost-blocked rejects, or `db_clob_id_working_count == 0` during active D0 XGB firing as red.

## [2026-05-14] — D0 XGB Caveat Hardening

### Live gate and observability
- D0 XGB live eligibility is now exact `lead_hours == 0`, not the legacy `<12h` or broad same-day bucket.
- D0 XGB metrics now track exact-D0 violations, replacement lineage quality, and model variant coverage.
- Added the D0 XGB ghost-order reconciler as the repeatable dry-run/apply path for hash-only working rows.
- Restart and monitoring expectation: this live trading change requires restarting V2 and dashboard. After restart, verify exactly one V2 process, run post-restart health, review D0 XGB metrics, confirm exact-D0 violations stay at `0`, inspect lineage gaps, and dry-run ghost reconciliation before interpreting live PF.

## [2026-05-07] — D1/D2 NO Sleeve Roster Rebalance

### Live roster update
- `v2/config.py`: default D1 NO live allocations now use the post-May 5 tightened NO-only top-10 sleeve: Karachi, Seattle, Paris, San Francisco, Miami, Shenzhen, Madrid, Toronto, Tokyo, and Warsaw. The sleeve keeps the existing descending weight shape but rotates the city keys to the tighter-window ranking.
- `v2/config.py`: default D2 NO live allocations now use Istanbul, Warsaw, Hong Kong, Busan, Chengdu, Moscow, Austin, Helsinki, Wuhan, and Buenos Aires. This keeps the existing D2 weight shape while replacing Madrid and Taipei with Hong Kong and Austin.
- Follow-up utilization expansion: the same post-May 5 replay showed D1 top-15 still strong, while D2 top-15/top-20 would add losing cities and drop PF/P&L. D1 was expanded to the top-15 live-ready set: Karachi, Seattle, Paris, San Francisco, Miami, Shenzhen, Madrid, Toronto, Tokyo, Warsaw, Shanghai, Mexico City, NYC, Istanbul, and Houston. D2 remains top-10.
- `docs/STORIES.md` and `docs/ARCHITECTURE_V2.md`: updated the active D1/D2 roster summary so the operational docs match the runtime config.

### Verification
- `tests/test_v2_config.py`: updated the exact default allocation expectations for the new D1/D2 sleeves.
- `tests/test_oms.py`: updated live OMS fixtures that relied on old accepted sleeve cities so the policy-path tests continue exercising accepted on-roster D1/D2 candidates.

## [2026-05-02] — Wallet Intelligence Recurring Analytics

### Intelligence reporting
- Added `scripts/build_wallet_intelligence_report.py`, a report-only daily wallet intelligence CLI that reads the sidecar DB and emits `reports/wallet_intelligence_daily_YYYYMMDD.md`, `.json`, and `reports/wallet_intelligence_watchlist_YYYYMMDD.json`.
- Added `high_conf_threshold_watch` for `wallet_594e` to separate D-0 exact/range bucket NO elimination from 95c+ upper/lower tail threshold certainty, especially BUY YES on `>=` contracts.
- Updated the wallet intelligence plan so `wallet_594e` now has two explicit sleeves: D-0 NO bucket elimination and D-1/D-2 threshold-tail certainty; `original_friend` remains the cheap YES convex scout, and `wallet_a49b` remains confirmation-only.

### Focused market tracing
- Added `scripts/analyze_wallet_market_trades.py` to inspect raw public wallet trades for arbitrary market questions, including markets outside the normalized highest-temperature sidecar scope such as lowest-temperature markets.
- The trace script reports first/last trade time, side/outcome, size, notional, cost-weighted price, and a trade timeline to help identify opens, hedges, and dust.

### Production safety
- Both scripts are analytics/report-only. They do not import `v2.main`, route orders, call CLOB, mutate OMS/risk behavior, write production routed DBs, touch Redis, or manage launchd.

## [2026-04-30] — V3 Phase 1 Story Planning

### Planning
- Added V3 Phase 1 stories for the import-safe `weather_quant/` package skeleton, Pydantic boundary contracts, core time/temperature utilities, and stable V3 IDs.
- Added the Phase 1 implementation handoff plan at `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md`.
- Updated the current TODO tracker to point to the Phase 1 plan.

### Production safety
- Planning only; no V2 runtime, OMS, risk, CLOB, Redis/Valkey, DB, model-training, or launchd behavior changed.

## [2026-04-30] — Wallet Intelligence Sidecar

### Intelligence layer
- Added `wallet_analytics/intelligence.py`, a sidecar-only wallet intelligence ledger for approved public wallets in highest-temperature Polymarket markets.
- Added `scripts/sync_wallet_intelligence.py` to sync BUY YES / BUY NO public wallet activity into `data/wallet_analytics/wallet_intel.sqlite` or an explicit `--db-path`.
- Added `tests/test_wallet_intelligence.py` for side-aware normalization, model-alignment attribution, read-only signal alignment, schema creation, and analytics-only safety.
- Added missing FastAPI/Uvicorn project dependencies required by the existing `dashboard_v2_api.py` import path.
- Added the wallet intelligence story, TODO source-of-truth link, architecture safety note, and the first generated sidecar report.

### Production safety
- The sidecar does not import `v2.main`, CLOB clients, OMS, risk, Redis, launchd paths, or `db_router.get_conn()`.
- OLS/XGB alignment reads `v2_signals` through a read-only SQLite URI (`mode=ro`) and remains research attribution only.
- No database files, schema migrations, launchd config, OMS/risk logic, or V2 runtime paths were modified.

### Verification
- Focused sidecar tests: `7 passed`.
- Wallet analytics regression slice: `22 passed`.
- V2 config/OMS regression slice: `70 passed`.
- Full no-coverage suite: `1745 passed, 5 skipped`, with one unrelated websocket deprecation warning.
- `ruff check`, `ruff format --check`, `git diff --check`, Bandit sidecar scan, DB-file safety checks, and a temp sidecar smoke sync passed during the audit.

## [2026-04-30] — V3 Phase 0 Contract Freeze

### Contract snapshot and freeze
- Added `scripts/v3_contract_snapshot.py`, a read-only V2 contract snapshot CLI for V3 Phase 0. It avoids `v2.main`, avoids `db_router.get_conn()`, inspects SQLite schemas through read-only URI connections, redacts secret-shaped values, and emits JSON or Markdown.
- Added focused snapshot tests in `tests/test_v3_contract_snapshot.py`.
- Captured machine-readable evidence in `reports/v3_contract_snapshot_20260430_055713.json`.
- Added `docs/V3_PHASE0_CONTRACT_FREEZE.md` and linked it from the docs index, TODO, refactor guide, and story tracker.

### Verification
- Focused snapshot tests: `11 passed`.
- Regression slice: `48 passed`.
- `ruff check`, `ruff format --check`, and `git diff --check` passed.
- `scripts.validate_v2_execution --hours 24` returned `VERDICT: PASS`.
- `scripts.health_check` exited non-zero with pre-existing operational warnings; V3 Phase 0 did not modify DB/data files or runtime paths.

## [2026-04-29] — Production Audit, DB-Isolation Hardening, Wallet Edge Review

### NO-only live roster and routing rebalance
- `v2/config.py`: default live allocations now use the 16-city Apr 29 NO-only roster: Istanbul, Chongqing, Singapore, Taipei, Beijing, Shenzhen, Moscow, Toronto, Shanghai, Tokyo, Chengdu, Chicago, Dallas, Lagos, Guangzhou, and Kuala Lumpur. Ankara, Buenos Aires, Jakarta, and Sao Paulo are removed from the default live roster. Capped XGB D-1 NO additive live routing now defaults on, with env rollback through `V2_XGB_LIVE_PILOT_ENABLED=false`.
- `v2/oms.py`: live BUY policy now rejects YES BUYs, non-D1 BUYs, all live NO BUYs in the `70-85c` entry band, OLS NO without XGB confirmation, XGB NO while the pilot is disabled, unsupported sources, and probation-city BUYs whose readiness env is not explicitly enabled. Existing SELL/TP exits are outside the BUY-only policy gate.
- `v2/signal_engine.py`: OMS dispatch now carries `xgb_confirmed` / `xgb_disagree` into live and dry order paths and dedupes same-key live OMS candidates before order creation while preserving dry/shadow signal logging.
- `scripts/validate_v2_execution.py`: added XGB live policy telemetry by reject reason and price band.
- `scripts/check_probation_city_readiness.py`: added a split-DB readiness checker for Lagos, Guangzhou, and Kuala Lumpur using the actual `{primary_station}_ERA5` station convention.
- `scripts/replay_no_only_policy.py`: added the NR-6 exact-policy replay artifact generator for the NO-only D-1 policy.

### NO-only verification
- Focused impacted suite: `208 passed` with `--no-cov` across V2 SignalEngine, config, OMS, and split-DB ops script tests.
- Probation readiness checker returned READY for Guangzhou (`ZGGG`), Kuala Lumpur (`WMKK`), and Lagos (`DNMM`); the env gate remains fail-closed until rollout explicitly sets `V2_LIVE_PROBATION_READY_CITIES`.
- NR-6 replay artifact `reports/no_only_policy_replay_20260429_234246.md`: active live OLS-confirmed plus capped-XGB policy passed (`PF 1.67`, +$1,761.78, 21 dates); the standalone capped XGB D-1 NO sleeve was stronger on PF (`PF 1.88`, +$787.19, 21 dates), while OLS-confirmed fallback remained above gate (`PF 1.58`, +$1,226.88, 11 dates).
- Runtime rollout caveat: the running live process had not yet picked up the branch policy during local validation; the last-24h DB still showed 53 live YES BUYs and 31 live NO `70-85c` BUYs from old-runtime behavior.

### Production audit follow-up
- `v2/config.py`: live allocation sum now raises `ValueError` instead of relying on `assert`, so optimized Python cannot skip the live-capital invariant. `V2_LIVE_CITIES` env overrides now fail fast when they parse to an empty set or contain unknown city names.
- `v2/signal_engine.py`: live OMS same-key dedupe now prefers OLS over additive XGB when both candidates exist, matching the NR-6 replay policy and avoiding accidental XGB-first under-sizing.
- `scripts/replay_no_only_policy.py`: live-city scoping now binds the city list as JSON through SQLite `json_each(?)`, removing dynamic SQL text while preserving the same replay result.
- `scripts/story23_daily_validation.py` and `scripts/post_restart_gate.py`: TP SELL-chain validation is now aware of `V2_LIVE_ORDER_PLACEMENT_ENABLED=false`; frozen placement is reported as intentional while suspicious TP SELL audit evidence still warns.
- Verification after the audit: full suite `1725 passed, 5 skipped`; regression slice passed; e2e slice `11 passed`; `ruff check`, `git diff --check`, Bandit high-severity repo scan, and Bandit medium scan for the new scripts passed.
- Health/validation after the audit: `scripts.health_check --post-restart` returned `GO`; `scripts.validate_v2_execution --hours 24` returned `VERDICT: PASS`; collector validation returned OK for forecast/station/ensemble/market; `scripts.post_restart_gate` returned `PASS`.
- DB safety: no database files, schemas, or data migrations were modified by this audit.

### Audit fixes
- `models/bayesian_temp.py` and `models/xgboost_temp.py`: explicit `db_path=` now uses that exact SQLite file for model reads and state persistence instead of silently routing through split production DB connections. This keeps tests, backtests, and local model checks isolated from live database state.
- `models/xgboost_temp.py`: `predict_from_db()` now fails cleanly when no forecasts exist before optional atmospheric-column queries, and older/minimal `nwp_forecasts` schemas are handled by treating missing optional feature columns as `NULL`.
- `trading/equity.py` and `trading/redeem.py`: explicit DB path helpers now honor caller-provided temp databases for equity and redemption paths.
- `wallet_analytics/service.py` and `wallet_analytics/edge_lab.py`: wallet analytics URL handling is restricted to absolute HTTPS API bases and dynamic signal queries were rewritten to avoid SQL string assembly.
- Test suite updates: refreshed stale production expectations for the Apr 26 live-city allocation set, US D-1 NO shadow telemetry, V2 scheduler ownership, redemption calldata shape, snapshot availability, and XGBoost feature/state behavior.

### Verification
- Full test suite: `1703 passed, 5 skipped` with one known websocket deprecation warning.
- Regression slice: CLOB V2, exchange safety/adapters, OMS, startup reconcile, wallet analytics, weather quant contracts, and pipeline tests passed.
- E2E slice: calibration, exit-monitor fallback, and YES-lotto passive e2e tests passed.
- Static checks: `ruff check .`, `git diff --check`, Bandit high-severity scan, and wallet analytics medium-severity scan passed.
- Ops validation: `health_check --post-restart` returned `GO`, `validate_v2_execution --hours 24` returned `PASS`, `validate_v2_collectors --hours 48 --check` returned `OK`, and `post_restart_gate` returned `PASS`.
- No database files, schema migrations, or production DB data were modified by the audit fixes.

## [2026-04-23] — XGB Scope Guardrail Follow-Through + Recurring Analytics

### XGB scope hardening and observability
- `v2/signal_engine.py`: `_log_signal_blocks()` now normalizes non-D1 `xgb_disagree` rows to `xgb_disagree_shadow` before persistence, so mis-scoped active-block telemetry cannot masquerade as the intended D-1 live rule after restart.
- `scripts/validate_v2_execution.py`: section 8 now splits true D-1 `active_block_keys` from non-D1 `mis_scoped_active_block_keys` (`ScopeErr`) so stale-runtime drift is visible immediately in the CLI report.
- `static/dashboard.html`: the System Health XGB Shadow Coverage table now shows `ScopeErr` and includes the count in the panel meta summary.
- Validation finding: the running `v2.main` process was started before the latest `v2/signal_engine.py` edit, which explains the fresh 48h `xgb_disagree` rows seen in `v2_signal_blocks`. Restart remains required for the live process to pick up the repo fix.
- Restart follow-through completed Apr 23: `com.polymarket.v2` was restarted through launchd and rolled PID `73033` -> `50366`. `health_check --post-restart` returned GO, `validate_v2_execution --hours 24` returned PASS, `validate_v2_collectors --hours 48 --check` stayed OK, and `post_restart_gate` WARNed only on the live committed-cash gap monitor (`$110.89`). A fresh 20-minute post-restart query showed only D-1 `xgb_disagree` rows and no new D-2 scope errors; the remaining `ScopeErr` visible in longer lookbacks is historical residue from pre-restart rows.

### Recurring XGB analytics
- `scripts/analyze_xgb_ols_definitive.py`: extended the post-epoch analysis to all configured leads, added lead-by-lead matched-key vs additive comparisons, added a recent D-0/D-1/D-2 XGB shadow-monitoring snapshot at the top of section F, and added optional stamped markdown artifact output via `--output-dir`.
- New runbook: `docs/XGB_RECURRING_ANALYTICS.md` defines the recurring ops check, report command, governance gates, and interpretation order.
- First recurring artifact: `reports/xgb_ols_post_epoch_20260423_021254.md`.
- Refreshed artifact: `reports/xgb_ols_post_epoch_20260423_043217.md`.
- Current read from the refreshed artifact: OLS D-2 remains positive (PF 1.42, +$90.4), OLS D-0/D-1 are flat-negative, resolved XGB sample is still D-1 only, D-1 matched-key XGB slightly trails OLS, D-1 XGB additive-only keys are negative, and the 168h shadow snapshot shows D-0 coverage 0%, D-1 coverage 86%, D-2 coverage 7% with D-2 `ScopeErr=46` attributable to pre-restart historical rows.

### Live integrity follow-through
- `v2/oms.py`: the live BUY fill monitor now leaves a first fill retryable until `create_position()` succeeds, so a transient position-create failure can no longer advance a live order to `partial`/`filled` with no `v2_positions` row.
- `scripts/reconcile_live.py`: `--fix` now distinguishes true missing positions from holdings that are already tracked as closed local rows, and it prefers fill-backed orders over newer rejected attempts when it does need to backfill a position.
- Added regressions in `tests/test_oms.py` and `tests/test_reconcile_live.py` for both failure modes.
- Apr 23 wallet/ops follow-through: `scripts.reconcile_wallet_drift --json` now shows `committed_live_gap_usdc=-0.55` with no off-book DB BUY orders, `scripts.reconcile_live --fills` still reports 0 share mismatches, and `post_restart_gate` now passes `ops_metrics_snapshot`; the remaining WARN is Story 23 daily validation only.

## [2026-04-22] — Story 23 Sign-Off, Live Funnel, OMS Reject Attribution, Registry Unification

### Story 23 signed off
- 5 resolved market dates (Apr 17–21), D-1 live-city MAE 1.65–2.15°C, 0 model_validation_failures, 0 live hard blocks in last 5 days.
- Live P&L post-fix: +$77 cumulative (89 trades, PF 1.49). Dry: +$169 (557 trades, PF 1.36).
- Removed the temp `com.polymarket.story23-validation.plist` launchd job; `scripts.story23_daily_validation` stays for ad-hoc use.

### Live funnel instrumentation (Story 25)
- `scripts/validate_v2_execution.py`: live-scope funnel (section 5) classifies signals into pre-OMS blocks vs post-OMS outcomes (no-order/rejected/cancelled/active/filled/position) with reject-reason breakdowns.
- Section 6 — Lotto Dry-vs-Live Fire Gap: tracks lotto signal counts by source, fire/open ratios by mode, and top dry-only keys.
- Section 7 — Dry-vs-Live Segment Gap: pivots the same live-scope signal set by lead x side x price tier so dry/live order-open ratios, live rejects/cancels, dry-only sleeves, and top reject reasons per segment can be compared directly before expanding alpha.
- Section 8 — XGB Shadow Coverage: dedupes exact `(city, market_date, bucket, side, lead)` keys to show OLS vs XGB shadow coverage by lead, recent `xgb_confirmed` / `xgb_disagree` state counts, active `xgb_disagree` block keys, and shadow-only disagreement candidates.
- `dashboard_v2_api.py` + `static/dashboard.html`: added `/api/ops-segment-gap` and a System Health panel table so the same sleeve-gap view is visible daily without running the validator script.
- `dashboard_v2_api.py` + `static/dashboard.html`: added `/api/ops-xgb-shadow` and a System Health panel table so XGB shadow lead coverage is visible daily when evaluating additive value, not just during ad hoc DB audits.
- Both sections wrapped in `try/except sqlite3.OperationalError` for graceful degradation.

### OMS reject attribution
- `v2/oms.py`: new `reject_reason` column + `_build_rejected_order()` helper. Trade-disabled and dedup paths now persist rejected audit rows instead of silently returning None.
- `_is_trade_enabled()` refactored to return `(bool, reason)` tuple — eliminates shared-state concurrency hazard.
- Reject-reason query uses `COUNT(*)` (orders) not `COUNT(DISTINCT signal_id)` to avoid overcounting.
- Live rejection audit: 103 total — 87 below_min_shares (structural), 16 duplicate_order_exists (correct dedup), 0 unexpected.

### Model registry unification
- `v2/model_registry.py`: simplified from Strategy G split (XGB primary INTL D-0) to OLS-primary + XGB-shadow across US/INTL for D-0/D-1/D-2.
- `v2/signal_engine.py`: `guardrail_mode` scoped to `lead_hours == 24` (D-1 only) — prevents unvalidated XGB disagreement block from firing at D-0 after the OLS-primary switch.

### P6b segment governance assessment
- INTL NO clears all gates: dry 1,144 trades / 17 dates / WR 75.1%, live 226 trades / 13 dates / PF 1.34.
- YES lotto PF 1.74 (dry) but Wilson gate structurally wrong for lotto bets (breakeven is ~10%, not 50%).
- US NO at 90/100 trades — decision-grade ~Apr 28.

### Report assessment and docs cleanup
- Assessed Apr 22 governance artifacts; runtime roster unchanged pending Seoul→Wellington governance call.
- `reports/apr22_governance_package_20260421_211939.{md,json}`: joint replay still `NEEDS_WORK`, alpha decay `KEEP_HOLD_BASELINE`.
- `reports/live_city_roster_review_20260421_212001.{md,json}`: recommends Seoul→Wellington at 6%, not auto-applied.

---

## [2026-04-21] — Apr 22 Governance Package + Live-City Roster Review

### Runtime alignment follow-through
- `v2/signal_engine.py`: removed the stale `edge_15pct` D-1 runtime gate so live routing now matches the refreshed Apr 21 shadow-filter review. `xgb_disagree` remains the only promoted active INTL OLS NO block from that artifact.
- `scripts/post_restart_gate.py`: reduced two restart-noise sources by comparing signal volume against the matched elapsed window from yesterday rather than the full prior day, and by checking live-city obs freshness against the weather DB fallback at the same 120-minute standard used by `health_check`.
- Restarted `com.polymarket.v2` through launchd after the runtime alignment; PID rolled `14152` -> `27980`. After the warm-up cycle, `health_check --post-restart` returned GO, `validate_v2_execution --hours 24` PASS, `validate_v2_collectors --hours 48 --check` OK, `story23_daily_validation` PASS, and `post_restart_gate` PASS.
- `tests/test_v2.py` and `tests/test_post_restart_gate.py`: added focused regression coverage for the dropped `edge_15pct` runtime block and the matched-window / weather-DB-backed restart checks.

### Governance package
- `scripts/joint_replay.py`: exposed structured replay helpers so joint replay results can feed other governance tooling without scraping CLI output.
- `scripts/build_apr22_governance_package.py`: new reproducible builder that composes P6a, the refreshed shadow-filter review, joint replay, alpha-decay summary, and segment kill/scale guidance into markdown + JSON artifacts.
- Generated `reports/apr22_governance_package_20260421_211939.md` and `reports/apr22_governance_package_20260421_211939.json`. Current governance read: joint replay still `NEEDS_WORK` (`PF 1.16`, without-top-10 `-$1360.46`) and alpha decay remains `KEEP_HOLD_BASELINE`.
- `tests/test_apr22_governance_package.py`: added focused regression coverage for the governance action helpers.

### Live-city roster review
- `scripts/build_live_city_roster_review.py`: new reproducible city-review artifact builder that joins post-epoch dry/live metrics with `city_tier_state` and the governance package, then applies conservative replacement rules.
- Generated `reports/live_city_roster_review_20260421_212001.md` and `reports/live_city_roster_review_20260421_212001.json`. Latest review outcome recommends `Seoul -> Wellington` at 6%, with no broader churn.
- `v2/config.py`: runtime roster remains the approved Toronto-for-Milan cutover until a separate governance decision applies any new swap recommendation.
- `tests/test_live_city_roster_review.py` and `tests/test_v2_config.py`: added coverage for the conservative swap logic and the updated runtime config.

### Runtime rollout
- Restarted `com.polymarket.v2` through launchd after the roster change; PID rolled `51463` -> `14152` and exactly one `v2.main` process remained.
- Post-restart validation remained green on the core stack: `health_check --post-restart` GO, `validate_v2_execution --hours 24` PASS, `validate_v2_collectors --hours 48 --check` PASS, and `story23_daily_validation` PASS.
- `post_restart_gate` remains WARN on the same monitor classes as before the swap: ops-metrics drift (latest committed-cash gap `$135.75`), low signal volume (`148` vs `4307`, 3%), and stale Redis live-obs keys (15 live cities). No new swap-specific regression surfaced.

---

## [2026-04-20b] — P6a Scorecard Automation + US D-1 Shadow Telemetry

### Governance artifacts
- `scripts/build_p6a_scorecard.py`: new reproducible P6a generator. It builds a post-epoch and legacy region x lead x side scorecard from deduped OLS `v2_signals` joined to `wu_daily`, then adds a routed D-1 dry execution reference from `v2_positions` + `v2_orders`.
- Generated today's Apr 22 governance artifacts: `reports/p6a_region_lead_side_scorecard_20260420.md` and `reports/p6a_region_lead_side_scorecard_20260420.csv`.
- Added `reports/us_d1_suppression_spec_20260420.md` to formalize the current posture: US D-1 NO stays shadow-only, remains the primary suppression candidate, and still does not justify a broad D-1 cut.

### Runtime telemetry
- `v2/signal_engine.py`: added a persisted shadow telemetry lane for US D-1 OLS NO signals. Eligible signals now carry `v2_signal_blocks.reason='us_d1_no_shadow'` while still flowing through the normal live/dry dispatch path.
- `v2/signal_engine.py`: added a per-cycle `us_d1_no_shadow` counter to the signal-cycle summary log so daily monitoring can see how often the candidate sleeve fires.
- No active routing block was introduced. This is observability only.

### Runtime rollout
- Restarted `com.polymarket.v2` through launchd after the P6a / `us_d1_no_shadow` rollout so the new telemetry lane is live in the running process. The PID rolled from `33280` to `51463`, exactly one `v2.main` process remained, and `health_check --post-restart`, `validate_v2_execution --hours 24`, `validate_v2_collectors --hours 48 --check`, `post_restart_gate`, and `story23_daily_validation` all passed.

### Tests and docs
- `tests/test_v2.py`: added coverage that US D-1 NO signals still emit normally while the new `us_d1_no_shadow` telemetry row is persisted.
- `docs/TODO.md` and `docs/STORIES.md`: marked P6a automation and the US D-1 suppression spec/telemetry lane as shipped, while keeping the broader INTL-only / no-US-reentry constraint unchanged.

---

## [2026-04-20] — TP Runtime Cleanup + D-1 Filter Promotion

### TP runtime / state cleanup
- `v2/position_manager.py`: `refresh_open_tp_configs()` now clears stale `tp_activated` and `trail_peak` state whenever the current segment resolves to `tp_activation=None`. This closes the Apr 20 drift where disabled NO sleeves could stay visually armed after the Apr 19 NO TP disable.
- `v2/position_manager.py`: newly created disabled NO TP sleeves now start with `trail_peak=NULL` instead of carrying a synthetic trailing state.
- `v2/position_manager.py`: live batch `check_trailing_exits()` is now disabled. Live TP arming/exits must come from `v2/exit_monitor.py`'s executable `best_bid` path rather than the Redis `pm:market` snapshot feed. This closes the Apr 20 Shenzhen YES case where snapshot `yes_price` reached 4x activation while executable bid never did.

### D-1 signal governance
- `v2/signal_engine.py`: promoted `xgb_disagree` back to an active INTL OLS NO block for the D-1 baseline book at the existing `INTL_OLS_NO_XGB_CONFIRM_EDGE=-0.03` threshold.
- `v2/signal_engine.py`: promoted `edge_15pct` to an active D-1 block. Signals with `abs(edge) > 15%` are now blocked before OMS dispatch; panel-gap hard block still takes precedence when both would apply.
- `v2/signal_engine.py`: restored explicit fail-open accounting when XGB confirmation is configured but unavailable for a D-1 NO decision.
- `no_70_85c` remains dropped and `cqr_caution` remains shadow-only pending more data.

### Ops / docs alignment
- `docs/TODO.md` and `docs/STORIES.md`: active posture notes now reflect the current 15-city INTL weighted live roster from `v2/config.py`, rather than the older 10-city hold note.
- Restarted `com.polymarket.v2` through launchd on Apr 20 so the TP runtime cleanup and D-1 filter promotions are live on the running process. The PID rolled from `20142` to `16100` and exactly one `v2.main` process remained.
- Post-restart validation was green: `uv run python -m scripts.health_check --post-restart` -> GO, `uv run python -m scripts.validate_v2_execution --hours 24` -> PASS, `uv run python -m scripts.validate_v2_collectors --hours 48 --check` -> OK, `uv run python -m scripts.story23_daily_validation` -> PASS, and `/Users/sabre/polymarket/.venv/bin/python -m scripts.reconcile_live --fills` -> PASS.
- `uv run python -m scripts.post_restart_gate` returned one non-blocking WARN in `ops_metrics_snapshot`: DB committed cash still differs from the CLOB view by `$53.70`. This remains a monitor item for the next cycle.
- TP sell audit follow-through: the five Apr 19 live NO TP SELLs were legitimate pre-disable `no_mid` exits. The Shenzhen YES audit showed the actual bug was the live batch fallback using snapshot `yes_price`, not missing TP parameters on the position row after fill.
- Restarted `com.polymarket.v2` again after the live TP fallback fix; the PID rolled from `16100` to `23470`. Post-fix validation stayed green: `health_check --post-restart` GO, `story23_daily_validation` PASS, `reconcile_live --fills` PASS, and `post_restart_gate` still showed only the pre-existing `$53.70` committed-cash WARN.

### Tests
- Focused regression: `tests/test_position_manager.py` and `tests/test_v2.py` updated and passing (147 tests).
- TP fallback regression: `tests/test_position_manager.py`, `tests/test_oms.py`, and `tests/test_v2.py` passed after the live batch fallback change (189 tests total).

---

## [2026-04-19] — Onboard 6 New International Cities

### New cities added (all °C, 11 buckets, 1°C resolution)
- **Cape Town** (FACT, ZA) — Southern hemisphere, 20-bucket range, ICAO FACT
- **Guangzhou** (ZGGG, CN) — China °C, 11 buckets, subtropical
- **Jeddah** (OEJN, SA) — Saudi Arabia, hot desert, 15 buckets, highly predictable
- **Karachi** (OPKC, PK) — Pakistan, 7 buckets, hot/arid
- **Lagos** (DNMM, NG) — Nigeria, tropical, 5 buckets, highest avg volume ($1,684)
- **Manila** (RPLL, PH) — Philippines, tropical, 5 buckets

### Config changes
- `config.py`: Added 6 city entries to CITIES (9 global NWP models each)
- `config.py`: Added to CITY_ALLOCATIONS at T4 (0.01 each), rebalanced from kill candidates (London 0.04→0.02, Paris 0.04→0.02, Miami 0.02→0.01, Chicago 0.02→0.01)
- `config.py`: Added WU_COUNTRY_CODES for all 6 stations
- `config.py`: Added to HEMISPHERE (Cape Town → SH, rest → NH)
- Total cities: 44 → 50, allocations sum = 1.0000

### Backfills triggered
- ERA5 climatology (65 years, 1960-2024)
- NWP forecasts (90-day Previous Runs API)
- WU daily temps (90 days)
- Atmospheric features (shortwave, sunshine, precip, gusts, ET0)

### WU resolution verified
- All 6 ICAO stations return valid WU historical observations
- Cape Town 17°C, Guangzhou 30°C, Jeddah 41°C, Karachi 33°C, Lagos 34°C, Manila 35°C (Apr 18)

---

## [2026-04-18b] — TP Activation Sweep + yes_edge_5_plus + no_mid Live

### TP activation sweep (all segments)
- `scripts/analyze_tp_optimization.py`: BBO+snapshot price path replay on 1,045 positions × 12 activation multipliers. Reports hold P&L vs TP P&L with PF and Sharpe for every segment (side × tier, region × lead, edge bucket, city).

### TP config changes (LIVE)
- `v2/position_manager.py`: `yes_edge_5_plus` activation 3.0x → **2.0x** (sweep: PF 1.04→1.24, +$108 delta on 47 positions)
- `v2/position_manager.py`: New segment `no_mid` for NO 50-70¢ positions at **1.05x** activation (sweep: PF 0.94→1.17, +$346 delta on 287 positions). Previously lumped into `no_expensive`.
- `v2/position_manager.py`: `classify_exit_segment()` now splits NO at 70¢ boundary (was 50¢): 50-70¢ → `no_mid`, 70¢+ → `no_expensive`
- `v2/config.py`: `TP_SHADOW_EXECUTE_SEGMENTS` now includes `yes_edge_5_plus` and `no_mid`
- `v2/position_manager.py`: Live TP execution is now explicitly INTL-only; US TP remains shadow-only even if a segment is otherwise eligible.
- `v2/position_manager.py` + `v2/main.py`: Startup now refreshes open live TP configs so stale positions pick up the current sleeves and activations on restart (for example `no_expensive` 50-70¢ → `no_mid`, `yes_edge_5_plus` 3.0x → 2.0x).
- `no_expensive` (NO 70-85¢ sleeve) and the analytical 85¢+ NO bucket were not enabled for live TP (zero benefit in sweep)
- V2 restarted to activate changes

### Analysis reports
- `reports/tp_sweep_by_segment.md` — side × tier activation matrix with hold vs TP, PF, Sharpe
- `reports/tp_sweep_by_region_lead.md` — region × lead × side matrix
- `reports/tp_optimal_summary.md` — optimal activation per segment with recommendation

---

## [2026-04-18] — Post-S23 Integrity Validation + Live-Roster Hold

### Running max guard shadow recalibration
- Re-ran the running-max guard review on the full post-epoch NO population and replaced the earlier tiny-sample read with walk-forward replay. Current shadow params remained positive on both train and test; the best held-out combo was `floor_hour=13`, `p_hit=0.25`, `margin=0.03`.
- XGB comparison / alpha sweep did not make a strong case for blending XGB into the guard. Exceedance-only remains the preferred path.
- Found a runtime-vs-disk caveat while reconciling shadow evidence: one persisted Apr 15 shadow fire was recorded at local hour 14 with `p_hit=0.1818`, which cannot occur under the current on-disk `floor=15` / `p_hit=0.30` defaults. Treat old shadow counts as mixed-config evidence until the process is restarted and replay/runtime alignment is rechecked.
- Updated the on-disk running-max shadow defaults to `floor_hour=13` and `GUARD_MIN_P_HIT=0.25`, while keeping `GUARD_MIN_ENTRY_PRICE=0.60` and `GUARD_SHADOW=true`.
- Restarted `com.polymarket.v2` through launchd so the new shadow guard defaults are live on the running process. Post-restart `python -m scripts.health_check --post-restart` returned **GO**.

### Operational validation
- `uv run python -m scripts.health_check --post-restart` -> GO.
- `uv run python -m scripts.validate_v2_execution --hours 24` -> PASS.
- `uv run python -m scripts.validate_v2_collectors --hours 48 --check` -> OK.
- `uv run python -m scripts.reconcile_live --fills` checked 25 positions with 0 discrepancies.
- Fixed V2 order-lifecycle cleanup for off-book partial orders: when a live `acked/partial` order disappears from `get_order()` and is also absent from the CLOB open-order snapshot, OMS/startup reconcile now terminalize it instead of leaving it indefinitely active in DB. This prevents stale `partial` BUY rows from inflating committed cash after the remaining quantity was already cancelled on CLOB.

### Measurement-source correction
- Verified `db_router.DB_PATHS['trading']` points to `data/trading.db`, which is the authoritative V2 measurement source.
- Confirmed `data/trading.db` contains `v2_signal_blocks` and the `v2_signals.panel_gap` column, while `data/weather_trading.db` does not. Ad hoc reads against the legacy monolith can therefore produce false-zero integrity results.
- `measurement_integrity_check.py` now reads through `db_router.get_conn('trading')` and current V2 schemas instead of direct stale-path assumptions.
- Added a temporary daily Story 23 validator: `scripts.story23_daily_validation` plus `com.polymarket.story23-validation.plist`. It checks Redis model presence, panel-gap impact, post-fix accuracy, and TP live-exit validation, and is intended to be removed after Story 23 closes.

### Panel-gap, accuracy, and P&L follow-up
- Log review plus the corrected integrity script showed repeated non-live Los Angeles `PANEL GAP HARD BLOCK` events and live Seoul `PANEL GAP SHADOW` warnings, with no model-bias parity failures observed.
- First resolved post-fix live-city accuracy sample (2026-04-17 markets) showed MAE 1.72°C across the live 10. Singapore was the only major outlier at 6.03°C.
- Corrected Apr 18 integrity rerun showed 40 recent live-city signal rows, max live-city `panel_gap` 5.19, 134 hard blocks total (4 live / 130 non-live), and no live TP SELL orders/fills in the last 48h.
- First temporary Story 23 daily validator run returned WARN: Redis model presence was 10/10 live cities, but the validator still saw 4 live hard blocks, 1 live-city row above the 5°C panel-gap warning threshold, Singapore as the 6.03°C outlier, and 2 `tp_activated` live positions with no TP SELL orders/fills in the last 48h.
- Early post-fix realized P&L remains directional only: live +$76.47 with PF 1.49 on 36 closed trades; dry -$50.36 with PF 0.97 on 159 closed trades.

### Live-city and TP validation decisions
- Held the current 10-city live roster unchanged on Apr 18. The post-epoch dry scorecard still supports it, while live-only per-city samples are still too thin for a defensible re-rank.
- Live TP SELL plumbing remains open as a monitor item: there are no `mode='live'` SELL orders in `v2_orders` yet, so the first real tracked SELL lifecycle is still pending.

## [2026-04-17g] — model_biases Redis Fix + Panel-Gap Breaker (Story 23)

### Critical bug fix — model_biases Redis serialization gap
- `v2/model_trainer.py`: `model_biases` now serialized into Redis data dict on trainer publish. Was omitted, causing `_debias_forecasts()` to skip pre-regression correction when models loaded from Redis. Always-present contract: emits `"{}"` when empty.
- `v2/redis_client.py`: `_hydrate_models()` now carries `model_biases` from SQLite into Redis at startup. Defensive read for missing column (→ `"{}"`).
- `v2/model_server.py`: `load_from_redis_data()` now deserializes `model_biases` with strict type validation (`{str: {int: float}}`). Rejects non-canonical leads, non-finite values, malformed JSON.

### Per-city fail-closed validation
- `v2/model_server.py`: SQLite parity check — rejects Redis load when SQLite has non-empty `model_biases` but Redis-loaded model has empty. Falls back to SQLite with ERROR log. Both fail → CRITICAL.
- `v2/model_server.py`: `on_model_refit()` preserves previous model on failed hot-reload. Never replaces a working model with a broken one.
- `v2/model_server.py`: Internal `model_validation_failures` counter for diagnostics.

### Panel-gap circuit breaker
- `v2/signal_engine.py`: Independent panel-gap breaker (NOT coupled to `guardrail_mode`). Evaluated once per city/date cycle, before shadow models and INTL guard.
- A-Hard (>15°F / >8°C): blocks all signals for city-cycle, records in `v2_signal_blocks`.
- B-Shadow (>10°F / >5°C): logs WARNING, increments metric, no block.
- `v2/config.py`: `PANEL_GAP_HARD_BLOCK_F/C`, `PANEL_GAP_SHADOW_WARN_F/C` (env-overridable).

### Tests
- 21 focused tests: trainer publish (2), hydration (2), loader+structural validation (6), hot-reload preservation (1), end-to-end parity via real `_fit_city()` path (1), engine-level A-Hard integration (1), SQLite parity check (3), panel-gap threshold (5).
- 108 total tests pass.

### Root cause
- OLS model had systematic cold bias (+2-3°) since ~Apr 12 because `model_biases` (pre-regression NWP debiasing) was omitted from all 3 Redis code paths. Worst case: Austin 29°F divergence from NWP consensus. Live impact: ~$126 in dead positions Apr 17.

---

## [2026-04-17f] — Fill Tracking Fix + Calibration Degeneracy Guard (Story 22)

### BUY fill tracking fix (real money — critical)
- `v2/oms.py`: BUY fill path in `_poll_live_fills()` now uses cumulative delta tracking matching the SELL path. Previously, any `size_matched > 0` immediately marked order FILLED and created a position with only the first partial fill amount (Seoul: DB showed 5.56 shares, Polymarket filled 43.6).
- `v2/oms.py`: Added `_get_position_for_order()` helper for augment lookups.
- `v2/position_manager.py`: Added `augment_position()` — adds shares/cost from incremental BUY fills to existing open position.
- Proper ACKED → PARTIAL → FILLED state transitions for BUY orders.

### Calibration degeneracy guard
- `v2/bucket_calibrator.py`: `apply()` detects flat isotonic output (max/min ratio < 3.0) and falls back to raw sigma-calibrated probs instead of returning near-uniform 1/N values.
- `v2/bucket_calibrator.py`: `calibrate()` rejects calibrations where Brier score worsens.
- Fixes intermittent flat probability distributions for Tokyo, Chengdu, Seoul, and others.

### Dashboard transparency
- `dashboard_v2_api.py`: Bucket probability chart no longer masks missing model signals with market prices. Returns null when no signal exists.

### Tests
- 3 BUY fill tracking regression tests (partial→filled, single full, no-duplicate)
- 4 calibration degeneracy guard tests
- 3 E2E calibration pipeline tests

### Key finding
- YES lotto is the entire alpha engine: PF 2.28, +$1,702 (104 trades)
- NO side is structural break-even: PF 1.04
- Without lotto, system is PF 1.01

### Post-fix analytics & monitoring
- `python -m scripts.reconcile_live --fills` — check live position share counts vs CLOB
- `python -m scripts.reconcile_live --fix-fills` — correct mismatched share counts
- `calibration_flat_count` metric in ops_monitor — flags degenerate calibrations each cycle
- Segment PF tracking: YES lotto PF 2.28 is the alpha engine, NO PF 1.04 break-even
- V2 restarted at 14:37 UTC to load new code; verify flat cities (Tokyo, Chengdu, London, Madrid) produce healthy distributions on next signal cycle

## [2026-04-17e] — Reconcile SELL Fix + Stale Docs Cleanup

### Startup reconcile SELL fill handling hardened (real money path)
- `v2/main.py`: Fixed v2_fills INSERT using wrong column names (`shares`→`shares_filled`, `price`→`fill_price`, `cumulative_shares`→`cumulative_filled`, `ts`→`fill_ts`). Would have crashed on every fill recovery.
- `v2/main.py`: Fill row + order status now committed ONLY after position update succeeds. On failure, nothing is committed — order stays retryable on next restart. Eliminates orphaned fill rows and half-state commits.
- `v2/main.py`: Delta query uses `MAX(cumulative_filled)` instead of `SUM(shares_filled)` to match OMS fill_monitor pattern.
- `v2/main.py`: When delta=0 (fill already recorded), order status is updated to correct value without re-calling apply_exit_fill. Eliminates over-deduction risk on retry.
- `v2/main.py`: Partial fill support — `size_matched < order_shares` → status `'partial'`.
- `v2/main.py`: Fixed error log messages printing `row[7]` (size_usd) instead of `row[14]` (status).
- `v2/main.py`: Non-live stale cleanup now includes `'partial'` status.
- `static/dashboard.html`: `refreshAll()` now calls `loadHealth()` and `loadOpsMetrics()` on mode switch.
- `tests/test_startup_reconcile.py`: v2_fills fixture schema matches real OMS schema.

### Stale documentation cleaned up
- `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md`: 6 updates — 10-city set, TP live, sigma removed from sizing, known limitations.
- `docs/STORIES.md`: Story 15 marked "done (superseded by Story 21)".
- `docs/TODO.md`: Historical snapshot notes on stale sections.

### Verification
- Regression: 110 passed, 0 failed. V2 restarted, no errors.

## [2026-04-17d] — 10-Agent Audit Fixes

### Critical fixes from 10-agent code audit
- `v2/position_manager.py`: `check_trailing_exits()` was missing `return exits` — batch TP exit events were always `None`. Fixed.
- `v2/position_manager.py`: `_should_execute_trailing_exit()` now checks `TP_EXECUTE_SELLS` as master kill switch for BOTH live and dry modes (dry was ignoring it).
- `v2/main.py`: `position_lifecycle_dry` task now has a `task_factories` entry — prevents crash-to-shutdown when dry lifecycle encounters an exception.
- `v2/oms.py`: BUY dedup index `idx_v2_orders_dedup` now excludes SELL orders via `COALESCE(order_action, 'BUY') != 'SELL'` — prevents active SELL from blocking new BUY entries.
- `dashboard_v2_api.py`: `tp_trigger` no longer hardcodes 0.85 pullback — uses actual `pos["tp_pullback"]` from DB.

### Non-blocking items identified (deferred)
- `v2/main.py`: startup reconcile commits SELL fill status before confirming `apply_exit_fill` success — should rollback on failure.
- `v2/main.py`: `_cleanup_stale_orders` missing `partial` from stale statuses for non-live orders.
- `static/dashboard.html`: `loadHealth()` not called in `refreshAll()` — health banner stale for up to 30s after mode switch.
- `v2/oms.py`: dry-mode exit skips `transition()` state validation (NEW → FILLED directly) — cosmetic inconsistency.

### Verification
- Core regression: 115 passed, 0 failed.
- V2 + dashboard restarted with all fixes. Dedup index recreated on live DB.

## [2026-04-17c] — Story 21 Constrained Selector + Cycle Reporting Closeout

### Story 21 constrained ridge selector is complete
- `models/bayesian_temp.py` now records per-alpha walk-forward frontier stats (mean MSE, stderr, fold count, eval rows) and applies an admissible-band selector for both global and per-lead fits.
- Selector logic now enforces the dispatched-lead coefficient envelope during alpha selection and logs `WARNING` when no admissible alpha passes envelope checks (`admissible_band_fallback`).
- If walk-forward selection is unavailable (for example, insufficient folds), trainer behavior is retain-last-good for that city (`selector_unavailable`) instead of publishing a heuristic fallback candidate.

### Candidate-vs-published trainer-cycle reporting is complete
- `v2/model_trainer.py` now emits per-cycle candidate-vs-published artifacts during the trainer run, including prior metrics, candidate best-vs-selected metrics, publish/retain status, retain reasons, live-city highlights, and Istanbul/Taipei watch rows.
- Markdown report generation was corrected to write real newlines and explicitly render missing candidate values as `unavailable`.
- Refreshed artifact example: `reports/story21_candidate_vs_published_20260417_045351.md`.

### Validation and operational safety
- Focused Story 21 regression passed: `tests/test_wave2.py::TestRidgeAlphaSelection tests/test_v2.py::TestModelTrainer tests/test_v2_config.py::test_story21_ridge_selector_config_defaults_and_overrides --override-ini addopts=''` -> **17 passed**.
- Operational checks passed: `python -m scripts.validate_v2_execution --hours 24` PASS, `python -m scripts.validate_v2_collectors --hours 48` PASS, `python -m scripts.agents.code_audit --verbose` CLEAN.
- Integration runner returned WARN-only (`74 pass, 18 warn, 0 fail`) from stale-data warnings.
- Requested broad regression and direct e2e were executed; remaining failures were outside Story 21 scope (`tests/test_analytics.py`, `tests/test_bucket_calibrator.py`, `tests/test_intraday.py`, `tests/test_wave1.py`, and `tests/test_e2e.py` fixture/schema path).

## [2026-04-17b] — Live City Expansion (10 cities) + H19 TP Live Enablement + Dashboard TP Visibility

### Live city set expanded from 8 to 10
- Dropped Wuhan (PF 1.10, marginal non-lotto performance, YES lottos were the drag).
- Added Jakarta (PF 3.61, Sharpe 9.5), Chongqing (PF 2.24, Sharpe 7.0), Chengdu (PF 1.71, Sharpe 6.3).
- Allocations reweighted by non-lotto PF/Sharpe: Singapore 14%, Jakarta 12%, Taipei 12%, Sao Paulo 11%, Chongqing 10%, Seoul 10%, Chengdu 9%, Shenzhen 8%, Ankara 7%, Istanbul 7%. Sum = 1.00.
- All rankings based on post-epoch non-lotto data (entry >= 10c) to avoid lotto-inflated city selection.

### H19 live TP sells enabled
- `TP_EXECUTE_SELLS` flipped to `true` (default). YES lotto positions (3x activation, 15% pullback, 75% take) now submit tracked SELL orders through OMS on TP trigger.
- H2 plumbing verified: 1 dry tracked SELL order created and filled end-to-end before enablement.
- Shadow evidence: 82 YES lottos, 17 activations (21%), hold $1,515 PF 2.56 → TP $2,286 PF 3.78 (+$771 delta). 75% take is essential — 25% holdback preserves $1.00 binary upside.
- NO positions remain excluded from TP (shadow showed -$862 damage on NO).
- Sell orders are GTC limit orders at best_bid price — no market sweeping.
- Prior H19 numbers (59 lottos, 88% activation, +$1,723) were from a buggy simulation that used pre-entry price data in `load_price_path()`.

### Dashboard TP visibility for live mode
- TP column now shows "ACTIVE" (yellow) for live mode instead of "SHADOW" for all modes.
- KPI line shows "TP Live: N" when viewing live mode.
- Exit strategy / closed positions view uses same mode-aware labels.

### Operational
- V2 restarted through launchd: 1 process, no errors, schema migration for H2 columns verified.
- Dashboard restarted: live API reports $2,500 base bankroll, 47 open positions, PF 1.87.
- Hourly cron monitoring for first live TP SELL fire.

## [2026-04-17a] — H20 Sizing Fix + H2 Tracked TP Exit Plumbing + H19 Shadow Rollout

### H20 remove-sigma-from-sizing is complete
- `v2/signal_engine.py` no longer applies sigma as a second size penalty inside `_sizing_multiplier()`.
- Sigma remains in model probability generation, so the probability-calibration gains stay intact while position sizing no longer double-counts uncertainty.
- Added focused regression coverage in `tests/test_running_max_model.py` to lock the new sizing behavior.

### H2 tracked TP exits are now wired end-to-end
- `v2/oms.py` now persists tracked SELL exit metadata in `v2_orders` via `order_action`, `source_position_id`, and `exit_reason`, plus active-exit dedup and cumulative SELL-fill handling.
- `v2/position_manager.py` no longer mutates positions at TP trigger time. It now submits tracked exit orders and only realizes P&L when SELL fills arrive.
- `v2/main.py` startup reconcile now distinguishes BUY entry fills from SELL exit fills, routing recovered SELL fills back through `apply_exit_fill()` instead of creating new positions.
- Added focused coverage in `tests/test_oms.py`, `tests/test_position_manager.py`, and `tests/test_startup_reconcile.py` for tracked exit creation, incremental SELL fills, and restart-aware SELL fill recovery.

### H19 yes-lotto shadow rollout is now live on the dry tracked-exit path
- `v2/config.py` now separates live TP execution from dry shadow execution, defaulting the shadow tracked-exit rollout to `yes_lotto` / `yes_lotto_tail` only while leaving `TP_EXECUTE_SELLS` as the live kill-switch.
- `v2/position_manager.py` now gates tracked TP submissions by mode and segment so the dry sleeve exercises H19 without turning on live TP sells.
- Partial TP fills now leave the remaining 25% on binary hold instead of re-arming another TP, matching the H19 thesis that the holdback preserves resolution upside.
- `v2/exit_monitor.py` now skips any position with no active TP config, including post-TP holdbacks.
- Added focused regression coverage in `tests/test_position_manager.py` and `tests/test_v2_config.py` for dry yes-lotto shadow exits, non-H19 segments staying shadow-only, post-TP holdback state, and H19 config parsing.

### Verification and planning follow-through
- Focused regression bundle passed: `tests/test_position_manager.py tests/test_v2_config.py tests/test_oms.py tests/test_startup_reconcile.py --no-cov` -> **83 passed**.
- Execution smoke passed: `python -m scripts.validate_v2_execution --hours 24` reported no schema mismatches, no order/position orphans, and no TP lifecycle anomalies.
- `docs/TODO.md` and `docs/STORIES.md` were refreshed to reflect that H19 shadow is now enabled while live TP sells remain gated behind the existing evidence checkpoints.

## [2026-04-15] — U12 Restart Recovery Complete + Scale-Up Gate Refresh

### U12 exact posted-order fingerprint recovery is complete
- Replaced dead hash-based restart recovery with exact posted-order fingerprint matching for still-open in-flight orders.
- `v2/oms.py` now persists `order_hash`, `posted_price`, and `posted_shares` before the first single-order live post and rejects locally if that identity write does not commit.
- `v2/main.py` now scans startup open orders and matches by token, outcome-side compatibility, exact posted price, and exact posted shares before any stale cancel.
- Unique startup matches backfill `clob_order_id`; ambiguous matches, missing matches, and open-order fetch failures leave rows retryable in `sent` instead of blindly cancelling.
- Ghost sweep now reserves recovered and already-processed open-order IDs so restart recovery does not create a second false-cancel path.
- `python -m scripts.reconcile_live --fix` remains the fallback for already-filled downtime gaps outside the open-order recovery scope.

### Tests and verification
- Added U12 coverage in `tests/test_oms.py` for pre-post identity persistence and the fail-closed path when identity persistence fails before post.
- Expanded `tests/test_startup_reconcile.py` for unique-match, ambiguous-match, no-match, open-order-fetch-failure, ghost-sweep protection, and NO-side BUY-token recovery semantics.
- Final targeted/broader regression bundle passed: `tests/test_oms.py tests/test_startup_reconcile.py tests/test_execution.py tests/test_v2_lockfile.py tests/test_v2_collector_wiring.py` -> **90 passed**.
- Live restart verified Apr 15 00:15 UTC: clean PID roll, single process, post-restart
  health gate GO. 2 stale orders cancelled (existing acked, unfilled). Fingerprint recovery
  not exercised (no eligible rows — both had clob_order_id already).
- Identity persistence path not yet observed live: 89% of live orders route to
  `limit_escalation`, not `passive_limit`. Awaiting a wide-spread order to trigger the
  single-order path. Code-covered by 90 tests including fail-closed case.

### Planning docs refreshed
- `docs/TODO.md` now marks U12 done and promotes the Apr 15 operator queue: Dallas/NYC tier review, `trading.db` + `weather.db` backup scope, then the $2.5K live scale-up gate.

### Story 11 / 12 follow-through is now on disk
- `v2/config.py` default live set moved from the old equal-weight 10-city book to the reviewed 8-city weighted set: Taipei, Istanbul, Shenzhen, Singapore, Wuhan, Sao Paulo, Ankara, Seoul with 15/15/15/12.5/12.5/10/10/10 weights.
- `scripts/db_maintenance.py` now backs up `trading.db`, `weather.db`, and `market_ts.db` in one run, with retention applied per tier family so same-date trading/weather snapshots are not deleted as market duplicates.
- Added focused follow-through coverage: `tests/test_v2_config.py` and expanded `tests/test_db_maintenance.py`.
- Focused regression passed: `tests/test_db_maintenance.py tests/test_v2_config.py` -> **8 passed**.
- Operational follow-through completed Apr 15: `com.polymarket.v2` was restarted through launchd, the PID rolled cleanly from `26185` to `37093`, exactly one `v2.main` process remained, `python -m scripts.health_check --post-restart` returned **GO**, and the legacy monolith had no open handles after restart.
- Manual tiered backup verification completed Apr 15: `python -m scripts.db_maintenance --backup` produced verified `trading_2026-04-15.db.gz`, `weather_2026-04-15.db.gz`, and `market_ts_2026-04-15.db.gz`; retention pruned one old market-family backup.
- Story 13 docs now mark the near-term $2.5K scale-up gate **GO** under the same reviewed 8-city weighted set. The Apr 19 / Apr 22 PF 1.5 research gates remain separate.

### Story 13 scale-up executed
- Raised `config.LIVE_BANKROLL_START` from `$1K` to `$2.5K`. Despite the old comment, V2 live sizing actually reads this shared base through `v2/bankroll.py`.
- Restarted `com.polymarket.v2` and `com.polymarket.dashboard` through launchd after the bankroll change; live PIDs rolled to `44554` and `44575`.
- Post-restart verification remained green: `python -m scripts.health_check --post-restart` returned **GO**, `lsof data/weather_trading.db` showed no legacy monolith handles, and `/api/summary?mode=live` now reports `base_bankroll=2500.0` and `bankroll=2465.71`.
- Added post-scale wallet reconciliation metrics: `v2/ops_monitor.py` now persists `wallet_usdc`, `deployed_live`, `committed_live`, `wallet_expected_usdc`, and `wallet_drift_usdc`, `/api/ops-metrics` exposes them, and ops alerting now warns when the wallet gap exceeds `$50`.
- Added the Apr 16 operator follow-up to docs: re-check the scheduled 02:00 ET maintenance run for an unattended green split-tier backup cycle without manual pre-seeding.
- Taipei Apr 16 review flagged a model-vs-forecast mismatch: the live OLS posterior is centered around `27.4°C`, while the latest NWP panel averages about `30.3°C` and the market is centered at `31°C`. The current Taipei NO ladder follows the live model, but it should be treated as under review rather than obvious market edge.
- Audit follow-through after the scale change:
  `python -m scripts.agents.code_audit --verbose` -> **CLEAN**
  `python -m scripts.agents.integration_test --verbose` -> **WARN only** (`74 pass, 18 warn, 0 fail`), driven by stale-data gaps outside this change
  `pytest tests/test_oms.py tests/test_startup_reconcile.py tests/test_execution.py tests/test_v2_lockfile.py tests/test_v2_collector_wiring.py tests/test_v2_config.py --override-ini addopts=''` -> **92 passed**
- Runtime notes after scale-up: Apr 15 live rejects were local minimum-order rejects on sub-5-share tickets rather than exchange post failures, and the `market_ts.db` WAL warning was non-blocking (`PRAGMA wal_checkpoint(PASSIVE)` returned `busy=0`).

## [2026-04-14d] — U11 + P1c-a + H17 Operational Hardening

### CRITICAL: hash_struct() != CLOB orderID (confirmed Apr 14)
- First live order with hash validation (order 3577, Istanbul YES) showed mismatch:
  `order_hash=0xbddc...ca488` vs `clob_order_id=0xa56e...6a188`
- The CLOB server assigns its own order ID, not the EIP-712 struct hash.
- Validation gate triggered correctly: hash recovery disabled for process, persisted to DB.
- **Hash-based restart recovery is dead.** Fill-loss-on-restart gap remains open.
- Workaround: `reconcile_live --fix` after restart. Next: U12 (fuzzy match or sync ACK).

### Story 9 persisted kill-switch + live restart verification
- Added `v2/runtime_state.py` to persist restart-safe runtime flags in `v2_runtime_state`.
- `v2/oms.py` now persists `hash_recovery_disabled` on hash mismatch and reloads that flag on startup.
- `v2/main.py` now checks the persisted kill-switch during startup reconcile and fails closed by stale-cancelling hash-only rows with reason `hash_recovery_disabled` instead of attempting hash recovery.
- Verified the live launchd restart path on Apr 14: `com.polymarket.v2` was restarted cleanly, the PID rolled, exactly one `v2.main` process remained, and `python -m scripts.health_check --post-restart` returned GO.
- Fixed a verification-side test isolation bug: legacy hash-validation unit tests were writing the live runtime-state flag. The tests now stub persistence, the contaminated live flag was reset, and V2 was restarted on the clean state.

### H17 passive-limit slippage routing
- `v2/execution.py` now routes wide-spread orders to `PassiveLimit` instead of rejecting them for `book_slippage > 10%`.
- `v2/oms.py` now handles passive skip reasons as explicit local rejections and never calls `create_signed_order()` when the passive algo intentionally skips.

### P1c-a guard shadow evidence integrity
- Added `v2/guard_shadow.py` with persistent `guard_shadow_events` and `guard_shadow_counters` tables.
- `v2/exit_monitor.py` now reloads frozen shadow positions on startup, persists only the first shadow fire per position, and checkpoints guard counters periodically for restart-safe totals.
- Added `scripts/export_guard_shadow_data.py` to export replayable guard shadow evidence rows.

### Validation
- `pytest tests/test_execution.py tests/test_oms.py tests/test_startup_reconcile.py tests/test_guard_shadow.py tests/test_position_manager.py -q --no-cov` -> **passing**
- Regression command (`pytest tests/ -q --no-cov --ignore=...`) -> **fails with 7 pre-existing unrelated tests; deferred from this change**:
  - `tests/test_analytics.py`
  - `tests/test_bucket_calibrator.py`
  - `tests/test_e2e.py`
  - `tests/test_intraday.py` (3 assertions)
  - `tests/test_wave1.py`

## [2026-04-14c] — Story 9 Chunk 4/5/6 Progress (Restart Reconcile Hardening)

### Chunk 4: Startup reconcile hardening (`v2/main.py`)
- Added explicit stale-cancel persistence helper so restart stale-cancel branches now commit and log failures instead of relying on implicit connection close behavior.
- Separated hash lookup handling from backfill-write handling:
  - hash not found -> stale cancel path (persisted + logged)
  - hash found + backfill write failure -> ERROR log and leave row retryable (`sent`), no stale cancel.
- Reused prefetched hash lookup status for the first post-recovery poll step (avoids redundant immediate second CLOB lookup).
- Tightened stale unfilled cancel behavior: if CLOB cancel fails, DB row is no longer marked `cancelled`.
- Removed duplicate summary ambiguity; startup reconcile now keeps a single summary line that includes `hash_recovered`.

### Chunk 5: Targeted reconcile tests
- Added `tests/test_startup_reconcile.py` with dedicated coverage for:
  - hash-not-found cancel persistence
  - backfill commit failure leaves row retryable
  - legacy null-hash stale-cancel behavior
  - ghost sweep matching against both `clob_order_id` and `order_hash`

### Chunk 6: Verification + docs
- Updated Story 9 tracking in `docs/STORIES.md` for completed chunks and implementation notes.
- Documented current limitation: hash-trust disable (`_hash_recovery_enabled`) remains process-local and is not persisted across restarts.
- Updated `docs/TODO.md` to replace the stale pre-Story-9 restart note with the current restart-recovery status and remaining follow-ups.

### Validation and audit run (2026-04-14)
- `pytest tests/test_startup_reconcile.py -q --no-cov` -> **4 passed**
- `pytest tests/test_oms.py -q --no-cov` -> **30 passed**
- `python -m scripts.agents.code_audit --verbose` -> **CLEAN**
- `python -m scripts.agents.integration_test --verbose` -> **WARN only** (`72 pass, 20 warn, 0 fail`); warnings were data freshness / availability issues outside Story 9 logic
- `python scripts/health_check.py` -> **V2 running and heartbeat fresh**; collectors healthy, no active live orders, but pre-existing ops warnings remain (budget violations, unresolved dry-run orders, missing auto-tier/NWS init)
- Regression command (`pytest tests/ -q --no-cov --ignore=...`) -> **fails with 8 pre-existing non-Story-9 tests; deferred from Story 9**:
  - `tests/test_analytics.py` (rebate expectation)
  - `tests/test_bucket_calibrator.py` (load count mismatch)
  - `tests/test_e2e.py` (market bucket seed expectation)
  - `tests/test_intraday.py` (3 dry-run exit assertions)
  - `tests/test_sigma_calibrator.py` (sigma widening expectation)
  - `tests/test_wave1.py` (timezone lead-date expectation)

## [2026-04-14] — Obs Timestamp Normalization + Health Gate Hardening

### market_ts.db WAL: retained growth, not blocked checkpoint
- Investigated `data/market_ts.db-wal` at ~25GB. `PRAGMA wal_checkpoint(PASSIVE)` and
  `RESTART` both succeeded, so this was retained historical growth, not an active
  long-lived reader blocking checkpoint.
- Added `PRAGMA journal_size_limit=1073741824` in `db_router.get_conn()` so new
  connections cap retained WAL at 1GB after checkpoint.
- Ran one-time `wal_checkpoint(TRUNCATE)` on `market_ts.db`; WAL dropped to 0 and
  post-restart gate now reports market WAL back in the low-MB range.

### Redis obs freshness semantics fixed
- **Root cause**: `v2/collectors/station.py:store_redis()` wrote `latest_time` and
  `latest_temp` from the record that set `max_so_far`, not from the freshest obs.
  Cities with fresh METAR could still look stale if the daily max happened hours earlier.
- **Fix**: `max_so_far` still tracks the daily max, but `latest_time` / `latest_temp`
  now track the freshest observation independently.
- Added regression coverage in `tests/test_async_station_collector.py` for mixed
  max-vs-freshest records.

### Open-Meteo/current timestamps normalized to UTC
- **Root cause**: `source in ('current', 'open_meteo')` rows were historically stored as
  city-local naive strings (for example `2026-04-15T03:00`), which broke freshness checks
  by making some cities appear to have future or stale observations depending on timezone.
- **Fix**: `v2/collectors/station.py` now normalizes Open-Meteo hourly and current obs to
  UTC `...Z` strings before writing SQLite/Redis.
- Added one-time maintenance script `scripts/normalize_station_obs_timestamps.py` and used
  it to rewrite historical rows in `weather.db`:
  - 61,002 candidate rows
  - 60,995 normalized
  - 7 duplicate collisions deleted on unique-key conflict
  - 0 naive local-time rows remaining after alias-station second pass (`EGLL`, `RKSS`)
- Restarted `com.polymarket.v2` to load the live collector fix.

### Health check obs freshness hardened
- `scripts/health_check.py` now cross-checks Redis `pm:obs:{city}.latest_time` against
  `weather.db.station_obs_hourly` so Redis lag-only cases do not produce false stale-city
  warnings.
- Added `_latest_station_obs_time()` helper to choose the true latest obs across mixed text
  formats and skip implausible future rows caused by pre-fix local-time history.
- Post-fix gate result: `Obs freshness: 44 fresh, 0 stale, 0 missing` and top-level
  `Latest station obs` now reports a sane UTC timestamp instead of `+11h ahead`.
- Added regressions in `tests/test_health_check.py` for mixed-format ordering, future-row
  filtering, and Redis-stale / SQLite-fresh fallback behavior.

### City-local trading gate regressions
- Added signal-engine tests proving order timing still keys off each city's configured
  timezone, not ET:
  - `_on_event()` target-date selection is city-local for NYC, London, and Tokyo.
  - The D-0 noon gate uses the city's local hour, not New York time.
- This change set does **not** alter `local_hour`, `hours_to_peak`, or ET avoid-hours
  trading policy; it only fixes obs timestamp interpretation and freshness logic.

### Validation
- Focused regression bundle passed:
  - `tests/test_async_station_collector.py`
  - `tests/test_health_check.py`
  - `tests/test_v2.py` (timezone gate regressions)
- `python -m scripts.health_check --post-restart -v` returned `Overall: GO` after the
  V2 restart.

## [2026-04-13b] — V2 Lock Race + FD Exhaustion Hotfix (Story 7, U10)

### Lock File Race (v2/main.py)
- **Root cause**: `_acquire_lock()` opened with `O_TRUNC`, erasing incumbent PID before
  `flock()` attempt. Stale check read empty file → `int("")` → `ValueError` → treated
  as stale → new process acquired lock on fresh inode. Two V2 processes running simultaneously.
- **Fix**: Open with `O_RDWR` (no truncate). flock before PID write. `_write_pid()` uses
  `ftruncate` + `lseek` only after lock held. Release no longer unlinks file (prevents
  release-side inode race). 10 regression tests in `tests/test_v2_lockfile.py`.

### SQLite Connection Leak on Hot Paths
- **Root cause**: `get_conn()` opens fresh connection + 2 ATTACHes per call, no pooling.
  Exception paths in 3 hot-path call sites skipped `conn.close()`. Two competing processes
  doubled leak rate → 38 leaked connection sets on PID 9778 (500 FDs total).
- **Fix**: `conn = None; try: conn = get_conn(); ... finally: if conn: conn.close()` on:
  - `v2/main.py` WAL checkpoint loop
  - `v2/oms.py` `_poll_live_fills()`
  - `v2/oms.py` `_cancel_order()`
- **Bonus**: Fixed `ops_monitor.py` market probe — wrong tier `"market_ts"` → `"market"`,
  and fail-silent `except: pass` → logs WARNING with traceback.

### FD Limit Hardening
- `resource.setrlimit(RLIMIT_NOFILE, 4096)` at V2 startup (was launchd default 256).
- `_log_fd_count()` every 60s at INFO level (WARNING at ≥80%). Post-fix: 40-48 / 4096 (1%).
- Deployment note added to `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md` for launchd plist `NumberOfFiles`.

### Impact
- Apr 7–13: 149 live orders ACKED on CLOB ($1,776), 0 fills (crash-loop cancelled before fill).
  32 restarts, ~30 min mean time between crashes. Zero money lost, but 6 days of live
  trading opportunity wasted.
- Post-fix: single process, FDs stable at 1%, zero errors. DB writes expected to resume
  next D-1 signal cycle.

---

## [2026-04-13] — Data Retention, KMA Fix, Sync Bridge, Health Checks

### H10: Tier-Aware Market Maintenance
- **Root cause**: `db_maintenance.py` targeted legacy monolith (`config.DB_PATH`), not active
  `market_ts.db` via `db_router`. Market DB grew to 45GB unchecked.
- **Fix**: Tier-aware routing via `db_router.get_path("market")`. Retention: raw_responses 3d,
  market_snapshots hybrid 30d (keep newest per market_date/city/bucket_label forever),
  bbo_history 30d, collector_log 30d.
- Backup naming: `market_ts_*` (was `weather_trading_*`). Dedup prefers new naming over legacy.
- `--dry-run` is now truly non-mutating (skips backup + retention cleanup).
- Retry with backoff on DB lock during archive/delete. VACUUM failure non-fatal.
- 4 unit tests for hybrid compaction rule. First prune archived 15.9M raw_responses rows.

### KMA Upstream Null Temps
- KMA API went from 100% valid data (Apr 8) to 0% (Apr 13) — all `high_f` values NULL.
- Blocked OLS predictions for 38/44 cities. Signals dropped 5,592 → 1,520/day over 5 days.
- Fix: Added `kma_seamless` to `_OPTIONAL_MODELS` in `bayesian_temp.py`. Predictions proceed
  with remaining 10-11 models when KMA is absent.

### Sync Bridge Redis Pool Exhaustion
- **Bug**: Sync bridge shared the default redis-py connection pool with async Redis clients.
  Under contention, `pool.get_connection()` hit `pop from empty list`.
- **Symptom**: Positions not updating, market_snapshots 30min stale, `pm:positions:open` empty.
- **Fix**: Dedicated `ConnectionPool` per sync cycle with explicit `disconnect()` in finally.

### /health Skill: Signal Rate + Prediction Failure + Zombie Process
- **6b**: Signal volume vs yesterday — warns if <30 cities or <70% of yesterday's count.
- **6c**: Prediction failure rate — warns if >20/hour, identifies the failing model.
- **6d**: Zombie process check — catches duplicate V2 PIDs after `launchctl stop`.

---

## [2026-04-12b] — Reprice Race Condition Fix (H11) + Min Order Size (H16)

### H11: Reprice Race Condition
- **Bug**: DB marked old order `cancelled` before CLOB cancel succeeded. If cancel failed,
  new replacement order was placed anyway → dual live orders on CLOB.
- **Fix**: CLOB cancel must succeed before any DB mutation or new order insertion.
  Cancel failure/exception aborts reprice; next signal cycle retries implicitly.
- Sent orders without `clob_order_id` (pre-ack window) blocked by dedup until ack arrives.
- New `_mark_order_cancelled()` helper reports success/failure (unlike fire-and-forget `_update_order_status`).
- DB update failure after confirmed CLOB cancel still allows replacement (exposure already gone).

### H16: Minimum Order Size
- OMS now checks share count against 5-share minimum **after** risk-gate sizing.
- Previously, orders starting above 5 shares could be downsized below minimum by risk-gate
  multipliers and silently fail at the exchange.
- Rejected orders logged with full context and persisted to `v2_orders` for audit trail.

---

## [2026-04-09f] — Parallel Dry OMS + Position Dedup

### Parallel Dry OMS
- When V2_TRADE_MODE=live, a second OMS (mode=dry) now runs alongside live
- Same signal filters, same risk gate, same strategy — but simulated fills for all 44 cities
- Previously dry run stopped when live mode was enabled, making dry positions stale
- Fixes dry-vs-live comparison: dashboard now shows real-time dry alongside live

### Position Dedup Fix
- `create_position()` now checks for existing position with same order_id + mode before INSERT
- Root cause: fill_monitor and placement path both detected same CLOB fill → duplicate positions
- Istanbul 8°C had 2 positions (26.9sh + 10.2sh) from order 2733 — merged into 1 (37.1sh)
- Live positions: 7 → 6 (correct)

---

## [2026-04-09e] — OPS Observability System + Audit Fixes

### OPS Observability (Option B — full metrics + alerting)
- New `v2/ops_monitor.py` (~700 lines): metrics collection, alerting, P&L snapshots
- `ops_metrics` table: ~20 KPIs collected every 15min (process, signals, orders, positions, P&L, data freshness, execution quality, money)
- `ops_alerts` table: threshold-based alerting with auto-resolve lifecycle (10 checks: heartbeat, redis, loss cap, fill rate, forecast/station/market staleness, CLOB errors, cumulative P&L)
- `pnl_daily` table: daily P&L attribution by city/side/lead for equity curve
- Notifications: macOS osascript + Telegram bot (optional, env-configured via TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID)
- 30-day retention with auto-cleanup
- Wired as 17th V2 task (ops_monitor) with auto-restart
- Daily P&L snapshot in trainer cycle (post-WU)
- Dashboard: System Health panel with 8 sparklines + alert banner
- 3 new API endpoints: /api/ops-metrics, /api/ops-alerts, /api/pnl-daily
- 13 tests, 95 total V2 tests pass

### 4-Agent Audit (code quality + security + efficiency + test coverage)
- **F1 HIGH**: `is_post_wu` NameError crashes trainer when XGB disabled — fixed
- **F3 MEDIUM**: `_is_trade_enabled` fail-open → fail-closed on DB error
- **F4 MEDIUM**: pnl_daily NULL UNIQUE duplicates → sentinel '_ALL_'
- **F5 MEDIUM**: heartbeat tz-naive subtraction → .replace(tzinfo=utc) guard
- **F6 MEDIUM**: unbounded hours/days API params → clamped (1h-7d, 1d-1yr)
- **F7 MEDIUM**: osascript injection → escaped quotes
- **F8 LOW**: dead no_fills_4h placeholder → removed
- **F9 LOW**: Telegram HTML parse_mode → plain text

### Performance Fixes (from efficiency audit)
- Added 4 missing indexes: v2_signals(ts), v2_orders(created_at), v2_orders(mode, created_at), v2_positions(mode, status)
- Moved DB metrics collection to asyncio.to_thread (was blocking event loop)
- Collapsed N+1 order status queries into single GROUP BY
- Replaced DATE(col)=? with range comparisons (enables index use)

### Bug Fixes
- **H5**: Non-live cities leaking to OMS — defense-in-depth filter in signal_engine.py
- **H6**: HRRR "Missing forecasts" ValueError → graceful degradation (HRRR/GraphCast optional)
- **H7**: XGB warm-start stale since Apr 5 — `_has_new_wu_data()` was checking weather.db but wu_daily lives in trading.db (since 3-tier split)

---

## [2026-04-09d] — Live Audit Round 3 + Position Sync

### Critical Fixes (from 2-agent live audit)
- **Cancel-and-replace race**: was ensure_future(cancel) racing with new order → both on CLOB. Fixed: await cancel in on_signal before placing new order.
- **Fill_monitor mode='live'**: positions created by fill_monitor defaulted to mode='dry' → invisible to lifecycle loop. Fixed: explicit mode='live' in order_dict.
- **Partial fill threshold**: was 0.9 (missed 50-89% fills). Fixed: any fill (size_matched > 0) creates position.
- **V2_LIVE_CITIES**: empty env var produced {""} blocking all orders. Fixed: filter empty strings.
- **V2_LIVE_ALLOCATIONS**: was hardcoded to default set. Fixed: computed from actual V2_LIVE_CITIES.
- **reconcile_live**: added duplicate position check, moved commit after position creation.
- **Startup reconcile**: per-order commit instead of batch (prevents partial failure corruption).

### Live Positions (3 confirmed fills)
- Taipei 31°C NO — 6.8 shares @ $0.74
- Taipei 32°C NO — 7.3 shares @ $0.74
- Istanbul 8°C NO — 26.9 shares @ $0.75
- 2 of 3 recovered via `reconcile_live --fix` (fills lost during restart)

---

## [2026-04-09c] — LIVE LAUNCH ($500, 5 grind cities)

### Live Configuration
- V2_TRADE_MODE=live in launchd plist
- $500 bankroll, compounding enabled
- 5 cities: NYC (PF 3.50), Dallas (PF 7.07), Warsaw (PF 1.97), Taipei (PF 1.46), Istanbul (PF 13.84)
- Selected by NO-side grind edge (V1+V2 combined, n>=20, PF>=1.5)
- Equal-weight allocation: 20% per city ($100/city, $12.50/signal)
- D-1 only (max 36h to peak), GTC limit orders only
- Dry-run continues in parallel (44 cities, $5K)

### First Live Fill
- Taipei 31°C NO, 6.84 shares at $0.74 avg — D-1 order
- Position reconciled manually (fill_monitor missed due to restart)

### Fixes During Launch
- PassiveLimit timeout: 5min → 30min (weather markets are thin)
- LimitWithEscalation timeout: 60s → 300s
- Equal-weight live allocations (was using 2-5% from 44-city config → orders too small)
- Redemption fixed: NegRiskAdapter.redeemPositions(conditionId, [1,2]) instead of CTF direct
- $736.22 V1 winners claimed via UI
- Live health check endpoint: /api/live-health (6 layers, 21 checks)
- Dashboard: wallet_usdc, portfolio_value, correct base_bankroll for live mode

### Known Issues (in TODO as URGENT)
- Restart loses ACKED order tracking (U1-U3)
- Need startup CLOB reconciliation
- Need manual reconciliation script

---

## [2026-04-09b] — Low/Cosmetic Sweep (final 6 items)

- walk_book tolerance: absolute 0.001 → relative 1e-6 (correct for sub-$1 orders)
- DAILY_LOSS_CAP_PCT: clarified comment (fraction of bankroll, not percentage)
- Lockfile: /tmp → ~/.polymarket_v2.lock (persistent across OS /tmp cleanup)
- Redis hydration: sys.exit(1) → raise RuntimeError (cleaner for launchd)
- Risk gate circuit breaker: tracks consecutive fail-opens, CRITICAL log after 5
- `if conn:` checks in OMS: confirmed correct (needed when get_conn() can fail)

---

## [2026-04-09] — Pre-Live Hardening (3 rounds, 47 findings, 0 deferred)

### Critical Execution Bugs (C1-C7) — ALL RESOLVED
- **C1** Fill monitor: async loop polls ACKED orders, creates positions on fill
- **C2** Pipeline unblocking: fire-and-forget with done_callback error logging
- **C3-C5** MM disabled entirely (standalone spread capture not viable)
- **C6** Shutdown cancels all live CLOB orders (awaits completion)
- **C7** Forecast age check before predict() (was QF3)

### High Severity (H1-H14) — ALL RESOLVED
- **H1** Startup cancels stale CLOB orders (ghost prevention)
- **H2** LimitWithEscalation tracks all order IDs (clob_responses list)
- **H4** Fee accounting: Polymarket taker fee deducted from P&L
- **H5** CLOB API retry (1 retry, 2s backoff) on place + cancel
- **H7** Bulk cancel_all() via asyncio.gather
- **H10** TP sell routes through Exchange SELL in live mode
- **H11** check_staleness() cached with 5-min TTL per city
- **H14** HRRR watcher updates main forecast Redis cache

### 3-Agent Audit — Round 1 (7 critical fixed)
- fill_monitor added to task_factories (auto-restart on crash)
- Shutdown awaits cancel, double-fire prevention
- ExitMonitor queue 1000→5000 with overflow logging
- ExitMonitor gather with return_exceptions=True
- XGB NaN guard on quantile predictions
- Fill monitor price=0 guard + create_position None check

### 3-Agent Audit — Round 2 (5 high fixed)
- clob_token_id column in v2_positions (blocks live TP sells)
- IcebergOrder only tracks successful chunks
- Fire-and-forget done_callback logs errors
- OrderState safe parse in fill monitor

### Medium Severity Sweep (14 items, zero deferrals)
- **M1** Redis.keys() → scan() in position lifecycle
- **M2** TTL_FORECASTS 4h → 8h (race with 6h trainer)
- **M3** Consecutive failure counter (10 → restart)
- **M4** Lead hours snapped in _dynamic_sigma
- **M6** ExitMonitor DB hold eliminated (fetch-close-build)
- **M7** Prediction failure metric added
- **M8** IcebergOrder partial success detection
- **M9** LimitWithEscalation mid=0 early return
- **M10** risk_gate stale snapshot warning (>15min)
- **M11** Per-position try/except in trailing exits
- **M12** Unparseable bucket labels logged
- **M13** XGB train_cities thread safety (cities_override)
- **M14** bayesian_temp KeyError guard on missing model

### Limit-Only Enforcement
- AggressiveTaker removed from select_algo
- All orders GTC limit (hardcoded OrderType.GTC)
- MM disabled (MM_ENABLED=false default)

### Pre-Live Status
- 47 findings across 3 audit rounds. All fixed. Zero deferred.
- 5 pre-existing test failures (unchanged). Zero regressions introduced.
- Ready for small-scale live ($500, 5 cities, D-1 only)

---

## [2026-04-08c] — Calibration Monitoring Dashboard (BC-7, BC-8a)

### Dashboard Endpoints
- `/api/calibration` — sigma multipliers per (city, lead, source), Brier by side, multiplier distribution
- `/api/calibration/tiers` — PF per price tier with Wilson 95% CI, breakeven, EDGE/NO_EDGE/UNCERTAIN flags

### Dashboard UI
- New "Calibration — Sigma & Tier PF" section with two side-by-side tables
- Sigma table: city, lead, source, multiplier (color-coded narrow/wide), Brier 1x vs optimal, improvement %
- Tier PF table: 10 tiers, n, WR, PF, P&L, breakeven, CI range, edge flag (green/red/yellow)
- Auto-refreshes with main 30s cycle

### Deployment Status
- Sigma fix deployed 2026-04-08 19:28 UTC. 551 signals generated, 62 with calibrated sigma (D-1 leads)
- 25/44 cities calibrated. Remaining need 2-3 more resolved dates (~3-5 days, auto via 6h trainer loop)
- Brier backtest gate passed: OLS -6.8%, XGB -10.6% improvement across all sides and regions

---

## [2026-04-08b] — Brier-Optimal Sigma Calibration (BC-1 through BC-4)

### Root Cause Fix: Bucket Probability Calibration
- **Problem**: Both OLS and XGB calibrate sigma to temperature RMSE, not bucket outcomes. `norm.cdf` conversion produces 15% systematic NO overconfidence (p<0.0001, n=2,234 V1+V2).
- **Fix**: `SigmaCalibrator` — scans multipliers [0.7–2.0] per (city, lead, source), picks the one minimizing Brier score on actual bucket hits. Per-city, not a flat haircut.
- **Results**: OLS 24/25 city-leads need correction, avg 10.9% Brier improvement. XGB 17/18 need correction, avg 17.0% Brier improvement. Some cities need narrower sigma (0.7x), others wider (2.0x).

### New: SigmaCalibrator (`v2/bucket_calibrator.py`)
- `SigmaCalibrator` class: `calibrate_from_db()`, `save_to_db()`, `load_from_db()`, `backtest_report()`
- `sigma_calibration_state` table: PK (city, lead_hours, signal_source)
- Wired into 6h trainer loop (runs before isotonic calibration)
- `ModelServer` loads multipliers at startup, passes to `predict()` automatically

### Modified: OLS + XGB predict()
- New `sigma_multiplier` param on `BayesianTempModel.predict()` and `XGBoostTempModel.predict()`
- Applied after Bayesian update, before `norm.cdf` — scales `post_std` to match bucket hit rates
- Returns `raw_posterior_std` and `sigma_multiplier` in prediction dict for A/B tracking
- Clamped to [0.5, 3.0] safety range

### New: Per-Side Isotonic Calibration
- `BucketCalibrator.calibrate_from_db()` now accepts `side` param ("NO", "YES", or None for pooled)
- `bucket_calibration_state` table: added `side` column to PK (migration: backward-compatible)
- Trainer loop runs 3 calibrations per source: pooled (fallback), NO-only, YES-only
- NO side is monotone (isotonic fits well). YES side non-monotone below 10% (use pooled fallback).

### Signal Logging
- `v2_signals.sigma_multiplier` column added (DEFAULT 1.0). Marks transition point for live PF tracking.

### Tests
- 7 new tests in `tests/test_sigma_calibrator.py`: Brier scan accuracy (narrow + wide), multiplier clamping, fallback, predict integration

---

## [2026-04-08] — Edge Filters, Dashboard Fixes, Signal Quality

### Edge Rejection Filters (data-driven)
- **MAX_EDGE raised 0.10 → 0.15**: PF-optimal cap (1.47 PF, 3x P&L vs 0.10). 10-15% bucket is most profitable segment (PF 1.48).
- **HARD_REJECT_EDGE = 0.50**: Hard rejection for both sides. 50%+ edge = model malfunction (V1: 17% WR, PF 0.11). Catches errors like NYC ≤45°F 93.7% edge from OLS regression artifact.
- **MAX_EDGE_YES = 0.20**: YES-specific cap. YES >20% edge is -EV (82 trades, 17% WR, -$225). Model overconfident on tail buckets priced 3-9c.
- New cycle metrics: `hard_reject`, `yes_edge_cap` counters in signal engine.
- Applied to both OLS and XGB signal paths (main + intraday).

### Dashboard Fixes
- **DRY_EPOCH_DATE dynamic**: Was cached at module import — config changes required restart. Now reads via `_epoch()` function at request time.
- **KPIs populated**: WR, PF, Sharpe, MDD now show correctly (143 closed, 71.3% WR, PF 3.1).
- **City drill-down API**: `/api/city_date/{city}/{date}` — all positions with realized + mark-to-market P&L, rejected orders. `/api/city_dates?lookback=7` — index of available combos.
- **City drill-down UI**: Dropdown selectors, summary card, color-coded position table, rejected orders section. Dark theme matching existing dashboard.

### Quick Fixes (from 5-agent audit)
- **QF1**: WAL mode in `db_router.get_conn()` — concurrent reads + single writer for 16 async tasks.
- **QF2**: MM dashboard bound to 127.0.0.1 (was 0.0.0.0).
- **QF3**: Forecast age check in signal engine — rejects forecasts >4h old.
- **QF4**: XGB feature count assertion — pads/truncates on mismatch instead of crashing.

### Findings
- NYC ≤45°F signal: OLS posterior dropped 5.2°F (51.1→45.9) when HRRR came online at lead=24h. Raw NWP mean was 48.8°F — OLS regression overweighted cold models. Spread gate caught it (2.5c lotto = wide spread), but would have traded on liquid buckets without HARD_REJECT.
- MM dry-run: 140 fills in 6h, 2 round trips but $0 spread captured (both legs at same tick). $3.85 rebate income. 136 open positions await binary resolution.
- TP is shadow-only (`TP_EXECUTE_SELLS=False`). All positions hold to resolution. Exit prices of 0.97-1.0 are dry resolver price resolution, not TP sells.
- XGB backtest: 19/38 cities (50%), ~38h remaining.

---

## [2026-04-07d] — MM Post-Build: Audit Fixes, Risk Gate, Doc Sync

### 4-Agent Audit (18 fixes)
- **CRITICAL**: Tick-improvement logic was a no-op (inverted min/max) — rewritten
- **CRITICAL**: Rebate formula corrected: `p*(1-p)` → `min(p, 1-p)` per Polymarket fee spec
- **CRITICAL**: Partial RT match skips unequal shares (was orphaning positions)
- **CRITICAL**: Portfolio gross cap added to `can_quote()` — checks total vs bankroll
- **HIGH**: `pull_all` now async + cancels CLOB orders in live mode
- **HIGH**: All state transitions use atomic `WHERE status=?` guards
- **HIGH**: `_rebuild_active()` restores quote dict from DB on process restart
- **HIGH**: `on_fill` validates order status='sent' before transitioning
- **HIGH**: `dir_edge=0.0` / `model_edge=0.0` no longer treated as falsy (Python truthiness bug)
- **MEDIUM**: TOD spread widening applied AFTER market cap (was negated by min)
- **MEDIUM**: `_dir_signals` 6h expiry prevents stale lean accumulation
- **MEDIUM**: Circuit breaker fail-closed on DB error (was fail-open)
- **MEDIUM**: 4 connection leaks fixed (try/finally on _log_quote, pull_all, dry_sim helpers)
- **MEDIUM**: `lean_vs_symmetric` SQL SELECT matches GROUP BY CASE
- **LOW**: `dry_resolver` table name allowlist, exit_type for MM, pnl replace (not accumulate)

### MM Risk Gate Fix
- Shared directional `RiskGate` was blocking ALL MM quotes (`spread_wide: 23% > 10%`)
- Wide spreads are exactly what MM wants to quote — set `risk_gate=None` for MMOrderManager
- MM has its own inventory limits ($25/bucket, $100/city, portfolio=bankroll)

### MM Operational Status
- MM loop running: 16 tasks, 44 cities, 30s cycle
- Only 4/44 cities have D+1 BBO data (most weather books empty until closer to market)
- APAC/Europe D-0 expected to have active books overnight
- MM dashboard live at port 8071 (launchd plist installed)

### Doc Sync (deep audit)
- `MARKET_MAKING_DESIGN.md`: 17 edits — isotonic FV, 3 quote modes, correct rebate formula, separate mm_* tables, actual class signatures, fee structure
- `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md`: updated stats (44 cities, 15 dates, PF 1.21), flagged expensive NO risk
- `STORIES.md`: all 83 acceptance criteria checked
- `ARCHITECTURE_V2.md`: clarified pull vs cancel state
- All docs now match actual implementation

### Edge Analysis — Apr 7 Post-Fix
- Apr 7 resolved: 41/41 wins, +$620 (100% WR — all easy NOs)
- Apr 7 unresolved: 36 confirmed losers (-$434), 14 unknown (-$219 if dead)
- **Apr 7 net: -$32 worst case, +$187 excl still-open**
- Expensive NO: 38/56 WR (68%), -$81 net — below 75% breakeven threshold
- Istanbul lotto: +$444 (single trade carried the day)
- **Expensive NO structural issue**: 3.2% ROI, PF 1.14, lose 3.1x more per loss than win. Need 73%+ WR to break even. MM is better approach for this tier.

---

## [2026-04-07c] — MM Engine v1 Build (Hybrid Informed Market Making)

### MM Engine (7 stories, 71 tests, 10 new files, ~5,000 lines)
- Full build of hybrid informed market-making engine, wired into V2 as 16th async task
- 4-agent audit (health_ops, code_audit, edge_analysis, integration_test) with 18 fixes applied
- Key components:
  - `v2/mm_schema.py` — 5 tables (mm_orders, mm_positions, mm_fill_log, mm_quote_log, mm_pnl_daily) + 11 indexes
  - `v2/mm_config.py` — all MM constants, inventory limits, spread params, fee structure, TOD schedule
  - `v2/mm_bankroll.py` — effective_mm_bankroll(), compounding, $200 floor, separate from directional
  - `v2/analytics.py` — reusable P&L decomposition, adverse selection, fill quality, sliceable by city/tier/hour/mode
  - `v2/mm_oms.py` — MMOrderManager, state machine (quoting/sent/filled/cancelled/resolved), inventory tracker
  - `v2/mm_engine.py` — QuoteEngine, isotonic-calibrated bucket_probs as fair value, lean/symmetric modes, TOD sizing
  - `v2/mm_loop.py` — 30s requote cycle, METAR surprise pull, price spike widening, circuit breaker
  - `v2/mm_dry_sim.py` — BBO fill simulation, FIFO round-trip matching, rebate estimation
  - `mm_dashboard_api.py` — FastAPI on port 8071, 9 endpoints, kill metrics, P&L decomposition, inventory grid
- Wired into `v2/main.py` as peer task alongside signal_engine
- EOD jobs: resolve dry positions + compute_daily_rollup("mm") at 00:15 UTC
- All 44 cities active from day 1 in dry-run mode

---

## [2026-04-07b] — 6 New Cities Onboarded + Trainer Bug Fix + Data Audit

### 6 New Cities Onboarded (44 total)
- Amsterdam (EHAM, NL), Busan (RKPK, KR), Helsinki (EFHK, FI), Jakarta (WIII, ID), Kuala Lumpur (WMKK, MY), Panama City (MPTO, PA)
- All international, °C, 9 NWP models each, T4 allocation (0.01)
- ERA5: 142K rows (23.7K per city, 65 years), NWP: ~4.5K rows (90 days), WU: 87-90 days
- Atmospheric: 87-98% coverage after full backfill
- All 6 generating signals and placing dry orders within minutes of onboarding
- Config allocations rebalanced to 1.000 (trimmed London, Paris, Chicago, Munich, Miami, Singapore, Atlanta)

### Bug Fixes
- **Trainer crash loop**: `is_retrain_day` referenced outside its `if XGB_TRAINING_ENABLED` block — moved assignment before the branch. Was crashing every ~55 min since process start.
- **WU backfill writing to monolithic DB**: `scripts/backfill_wu.py` used `sqlite3.connect(config.DB_PATH)` instead of `get_conn("weather")`. Fixed + migrated 537 rows to weather.db.
- **ERA5 station name aliases**: Dallas (KDAL vs KDFW), London (EGLC vs EGLL), Seoul (RKSI vs RKSS) — ERA5 stored under different ICAO than config `primary_station`. Created alias rows.
- **Milan atmospheric**: backfilled to 62% (structural ceiling — 6/16 models don't provide atmospheric vars)

### Data Audit (all 44 cities verified)
- 44/44 ERA5 (23.7K+ rows), NWP (4.5K-611K), WU (87-367 days)
- Atmospheric: 87-98% (new INTL), 71-73% (US — HRRR/NBM ceiling), 78-94% (established INTL)
- Collectors: 44/44 forecast, ensemble, station, market
- Trainer: 44/44 fitted, zero crashes post-fix
- XGB backtest batch: `--cities` flag added for targeted runs

---

## [2026-04-07a] — Kalshi Data Pipeline + Forecast Collector Fix

### Kalshi Data Collection (no trading — data only)
- NWS CLI collector: fetches official daily max/min from api.weather.gov (Kalshi resolution source)
  - 18/20 cities on first run (Apr 6 data), runs every 6h in V2 trainer
  - Stores in `nws_cli_daily` table (weather.db)
- METAR: 13 Kalshi stations added to batch fetch (KNYC, KMDW, KHOU + 9 Kalshi-only)
- ERA5: 214K rows backfilled for 9 Kalshi-only cities (65 years each)
- NCEI GHCND dropped from daily collection (5-7 day lag, replaced by NWS CLI)
- Historical NCEI retained (92 days, 20 stations) for training

### Forecast Collector Fix (38 errors → 0)
- Root cause: init_db() created shadow tables in trading.db that masked weather.db tables
- nwp_forecasts FK to raw_responses couldn't resolve across split tiers
- Fix: PRAGMA foreign_keys=OFF for split DBs, drop wrong-tier shadow tables
- collectors/db.py FK=ON override removed (contradicted router setting)
- Result: 38/38 cities, 1239 rows, 0 errors per cycle

---

## [2026-04-06d] — Dashboard Redesign + XGB Training Disabled + Doc Cleanup

### Dashboard Redesign
- KPI cards: 14 → 10 (2 rows of 5). Removed: Best/Pessimistic P&L, Expectancy, Latency, Slippage Range, Limit Fills. Added: Positions (open/closed), Deployed Capital ($/%).
- Trade book: 16 → 8 columns (City, Date, Side, Lead, Entry, Cost, MTM, P&L). Removed: Bucket, Source, Current, Shares, Value, Edge, Slip%, ROI%, Exit, Status.
- Recent Orders: "aggressive" badge → "Dry Fill" mode indicator. Added segment summary (NO exp, YES lotto counts). Added D-2 filter button.
- P&L by City: default sort by P&L (was alphabetical). Added sort buttons: P&L | City | Source.
- Removed stale metrics: Partial TP, avg slippage, ROI% (meaningless on lottos).

### XGB Training Disabled
- `XGB_TRAINING_ENABLED = False` (env: `V2_XGB_TRAINING`). No weekly retrain, no daily warm-start.
- OLS is primary model; XGB shadow uses existing weights.
- Isotonic calibration (OLS=73, XGB=53) still runs every 6h (<1s per cycle).
- XGB walk-forward backtest running overnight (1/38 cities done, batch job separate from trainer).

### Doc Cleanup
- Archived 9 docs (70KB): WAVE7_DESIGN, SESSION, ISSUES, FUTURE_ARCHITECTURE, FUTURE_VERTICALS, GO_LIVE_PLAYBOOK, STRATEGY_NEXT, STATIONS, ISSUE_D0_TIMING
- Merged: STRATEGY_NEXT + GO_LIVE_PLAYBOOK -> `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md` (13KB, was 72KB)
- Merged: STATIONS → ARCHITECTURE_V2.md (station reference in NWP section)
- Condensed: ISSUE_D0_TIMING → TODO.md backlog item
- Active docs: 18 → 8

### Dry Run Validation Strategy
- D-1: TRADE (validate isotonic + hold-to-binary)
- D-0: SHADOW (collect signals for Apr 13 simulation)
- D-2: SHADOW (collect signals for expansion analysis)
- Go-live decision: Apr 13 — need PF > 1.5 across 6+ resolved dates

---

## [2026-04-06c] — Wave 9: DB Split into 3-Tier Architecture

### DB Split (Story 4 complete)
- Monolithic `weather_trading.db` replaced by 3 purpose-built databases:
  - `data/trading.db` (94 MB) — orders, positions, signals, calibration, equity
  - `data/weather.db` (4.2 GB) — nwp_forecasts, station_daily, wu_daily, ensemble
  - `data/market_ts.db` (30 GB) — market_snapshots, bbo_history, raw_responses
- `db_router.py` routes all connections via `get_conn(tier)` — trading/weather/market
- Cross-tier JOINs use SQLite ATTACH (automatic in router)
- 25+ modules migrated from raw `sqlite3.connect` to `get_conn(tier)`
- Migration verified: row counts match per table (trading 377K, weather 16.5M, market re-copied after V1 race)

### Per-Tier Maintenance (Story 4.4)
- `db_maintenance.py` updated for per-tier backup, archive, and VACUUM schedules
- Archive: gzip CSV to `data/archive/` — snapshots 14d, raw_responses 7d, BBO 30d
- Backup: 3 daily + 2 weekly retained, gzip compressed, per-tier schedules

### Wave 9 Summary (all 4 stories complete)
- Story 1: Archive old data — 7M rows archived to 976 MB gzip
- Story 2: Backup optimization — 3 daily + 2 weekly, gzip, ~150 GB savings
- Story 3: Connection router — `db_router.py` with tier-aware `get_conn()`, 25+ files migrated
- Story 4: DB split — 3 separate files, per-tier maintenance, end-to-end verified

---

## [2026-04-06b] — Isotonic PK Fix, Hold-to-Binary, D-2 Shadow, XGB Batch

### Isotonic Calibration PK Bug — CRITICAL FIX
- `bucket_calibration_state` table had PK `(city, lead_hours)` — missing `signal_source`
- XGB `save_to_db("xgb")` silently overwrote OLS rows via `INSERT OR REPLACE` every 6h
- Result: only 20 INTL OLS calibrations survived (US cities completely uncalibrated)
- **Fix**: Recreated table with PK `(city, lead_hours, signal_source)`, recalibrated all 38 cities
- Now: OLS=73 + XGB=53 = 126 calibrations, verified stable through full trainer cycle
- US cities now calibrated: NYC D-1 45% Brier improvement, Atlanta 42%, Chicago 29%

### OLS + Isotonic Backtest Simulation (3,944 trades, Mar 2026+)
- Isotonic: +$7,917 P&L (+35%), PF 1.52 → 1.71, WR 74.4% → 75.1%
- Top gains: Toronto +$7.1K, Chicago +$1.1K, Munich +$1.1K, Dallas +$867
- 4 cities hurt by overcorrection: Seattle -$1.3K, Paris -$1.2K (net positive)
- CQR: zero effect (2.5% flagged) — dropped from production consideration
- NO side is engine: 89% WR, PF 2.02, 98% of total P&L

### Hold-to-Binary Strategy (all tiers)
- Simulated Hold vs TP across all price buckets, edge buckets, sides
- Hold beats TP in every segment — $30,598 vs $3,854 (TP destroys 87% of P&L)
- Binary resolution pays $1.00; TP sells winners early at $0.06-$0.65
- **Implemented**: `TP_EXECUTE_SELLS=False` in v2/config.py (env: `V2_TP_EXECUTE_SELLS`)
- ExitMonitor still tracks tp_activated + trail_peak as shadow data
- Shadow TP events logged: `grep "TP SHADOW" logs/v2_error.log`

### D-2 Shadow Signals Enabled
- Added D+2 to signal engine target_dates (was only D-0 + D-1)
- Fixed h2p cap: 36h for trading leads, 60h for D-2 shadow
- D-2 signals now flowing to v2_signals (shadow only, no OMS dispatch)
- Backtest: D-2 raw PF 1.28 (marginal), D-2 + isotonic PF 1.71 (unproven live)
- All INTL, zero US D-2 data — need 7+ days shadow data before any promotion

### XGB Walk-Forward Batch Job
- Created `scripts/xgb_backtest_batch.py` with progress tracking
- Saves to `xgb_backtest_results` table (separate from OLS — prevents data wipe)
- Progress: `logs/xgb_backtest_progress.json` (per-city), completion: `logs/xgb_backtest_COMPLETE`
- Running overnight (~4-6h for 38 cities)

### Bug Fixes
- exit_monitor.py: format string had 5 placeholders but 4 args (TypeError on TP activation)
- RT shadow log: added market_date, shares, entry_price for self-contained replay
- Backtest market_prices: stores terminal/resolved prices not entry — noted for future fix

### Skills & Docs Updated
- `/health`: isotonic calibration check replaces conformal, PK validation added
- `/validate`: calibration table integrity, XGB backtest table, bankroll corrected to $5K
- `/edge-analysis`: hold-to-binary, CQR deprecated, D-2 shadow, epoch date fixed to 2026-04-07
- `/audit`: TP shadow mode reference, bankroll corrected to $5K

### BBO Data Status
- 2.8M rows collecting across 44 cities (8 days, Mar 30 — Apr 6)
- bbo_logger running in V2 (30s sample or 1c delta)
- Avg spread: 5.1% (NYC 2.0% tightest, Lucknow/Taipei 5-5.8% widest)
- Analysis pending — feeds spread-aware execution routing + market making feasibility

## [2026-04-06] — XGB Calibration Fix + Strategy J + Infrastructure Cleanup

### XGB Model
- Removed dead features: is_celsius (both regions), HRRR/NBM (INTL only)
- Feature count: US 36 (was 37), INTL 34 (was 37)
- Region-aware `_build_feature_names(region)` and `_nwp_feature_models` per instance
- Retrained: US 6,034 samples, INTL 14,825 samples
- Top features: US=NBM 21%/GFS 16%/ICON 14%, INTL=ensemble 45%/ECMWF 14%/ICON 11%

### Isotonic Calibration
- Extended to XGB: separate `_xgb_bucket_calibrator` in ModelServer
- `calibrate_from_db()` accepts `signal_source` param (ols/xgb)
- DB schema: `signal_source` column added to `bucket_calibration_state` PK
- OLS and XGB calibrations fully separated (no cross-contamination)

### Performance Fix
- Fixed O(n^2) rolling bias in `_load_rolling_bias()`: bisect_left replaces linear scan
- Retrain time: 3+ hours → ~68 min (still bottlenecked by data loading)

### Strategy J Defined (A/B analysis on 869 matched trades)
- OLS+Isotonic: PF 1.11, +$280 (best overall model)
- XGB as NO confirmation filter + CQR gate (not primary)
- CQR: 49% caution / 51% go. Caution NO = PF 0.79, Go NO = PF 1.14
- CQR backwards for YES: caution YES = PF 2.73 (never gate YES)
- Lotto TP 3x optimal: +$3,797 vs hold -$399 (96% hit 3x intraday)
- Kill NO 70-85c dead zone (PF 0.90, 518 trades)
- Cap MAX_EDGE at 15% (15%+ PF 0.92, model overconfident)
- Edge sweet spot: 7-15% (PF 2.0-2.66)
- YES edge real: 21% WR vs 9% random (2.3x)
- NO edge negative: 76% WR vs 91% random

### Post-Seasonal Performance (225 trades, Apr 3-5)
- Overall: PF 1.46, Sharpe 1.2, ROI +17%, MAE 2.17
- INTL YES: PF 2.64, INTL D-1: PF 1.80
- US still negative: PF 0.89

### Infrastructure
- Cleaned 104GB WAL (from 7 duplicate V2 instances via launchd)
- Found 162GB backup directory (8 daily × 32GB)
- Dashboard: date filter added to open positions
- Architecture audit completed (coupling matrix, scaling limits, migration path)

### Branch: feat/xgb-calibration-fix (3 commits, pending merge)

---

## [2026-04-04] — Full Retrain + WU Backfill Complete

### Model Improvements
- OLS: seasonal features (sin/cos doy) + decay weights (half-life 14d) + Ridge regression
- XGB: seasonal features added (35→37 features), retrained US + INTL
- MAE improvement: 1.97° → 0.85° (57% reduction), 32/36 cities better
- US MAE: 3.41→0.85 (-75%), INTL MAE: 1.34→0.85 (-37%)

### Data Backfill
- NWP: all 38 cities at 461 days (Jan 2025→Apr 2026) via Open-Meteo
- WU: all 38 cities at 366 days (Apr 2025→Apr 2026) — full year
- OLS training samples doubled (NYC 205→408)

### Early Results (54 post-fix trades)
- WR: 98.1% (53/54 wins), PF: 1,350
- no_expensive: 36/36 wins (was PF 0.98 pre-fix)
- Pre-fix comparison: 63% WR, PF 1.07 on 1,195 trades

---

## [2026-04-03] — Per-Bucket Calibration + Ridge Regression + CQR Sizing

### Critical Fixes

| Fix | Root Cause | Impact |
|-----|-----------|--------|
| Ridge regression (OLS) | `np.linalg.lstsq` gamma explosion: 9 correlated NWPs + ~100 samples → γ=±511 | Shenzhen D-1 was 1200.8°C, now 26.5°C. All cities max\|γ\|<5 |
| °F/°C unit guard | Mar 12-16 signals stored °F for °C cities (90K contaminated) | 3-layer defense: signal_engine blocks, calibrator filters, health_check detects |

### Features

| Feature | Details |
|---------|---------|
| Per-bucket isotonic calibration | Replaces conformal OLS. IsotonicRegression per (city, lead) on 293K data points. Brier -18-39%. Applied directly in ModelServer.predict() |
| CQR binary sizing | Simplified 3-band → binary: adj<0.5 = 0.5x size on INTL NO (p=0.022). "Wide" band was empty |
| BBO denormalization | 787K bbo_history rows backfilled with city/bucket/side. Token map refreshes every 5min |
| Health check: model units | Flags INTL cities with °F predictions and US with °C as CRITICAL |

### Data

- 64 (city, lead) calibration pairs active
- 787K BBO rows, 38 cities, 4+ days (Mar 30-Apr 3)
- Post-cut performance (Apr 1+): 76.5% WR, PF 2.93 on 51 closed trades

---

## [2026-04-01] — Gate 1 Executed + D-0 Kill + D-2 Shadow + Audit Round

### Statistically Validated Cuts (deployed in code)

| Cut | Trades | p-value | P&L Saved | Implementation |
|-----|--------|---------|-----------|---------------|
| US D-0 killed | 94 | 0.017 | +$154 | signal_engine: block US lead<12h entirely |
| yes_edge_5_10 killed | 18 | 0.003 | +$157 | Legacy — no new positions assigned |
| London/Miami/LA killed | 76 | <0.0001 | +$314 | Auto-tier (AT2) |

After cuts: 621 trades, PF 2.32, +$1,821. Rest excluding top 10: +$418.

### Watch List (not cut, monitoring)

| Item | p-value | Reason |
|------|---------|--------|
| no_expensive <10% | 0.978 | Neutral — mean +$0.01/trade. Monitor with fee impact. |
| yes_edge_5_plus | 0.944 | Neutral — high variance, not sig negative. |
| Europe D-0 | — | 33 trades, too few. Noon gate active. |

### Features

| Feature | Details |
|---------|---------|
| D-2 shadow collection | Signals logged for lead=24-48h, OMS dispatch blocked. V1 US D-2 NO was PF 1.82 (+$2,291). |
| D-0 dual gate | Gate A: noon local (all cities). Gate B: US D-0 full kill. APAC/INTL D-0 preserved. |
| INTL D-0 noon gate | Blocks INTL D-0 before noon local. APAC unaffected (ET morning = their evening). |

### Audit Round (7 bugs fixed, 529 tests passing)

| Bug | Fix |
|-----|-----|
| IcebergOrder crossed at ask (5% taker fee) | Changed to signal price (passive maker) |
| _get_city_tier() silent exception | Added log.warning on import failure |
| evaluate() connection leak | Wrapped full body in try/finally |
| Kill early-return skipped shadow logging | Moved kill check after shadow logging |
| LimitWithEscalation escalated to ask | Capped at mid+1tick |
| XGB warm-start 50 rounds (underfits) | Increased to 250 + 500-round fallback |
| TIER_SIDE_POLICY["kill"] missing NO block | Added no_factor=0.0 |

### Analysis & Documentation

| Doc | Content |
|-----|---------|
| ISSUE_D0_TIMING.md | Full D-0 analysis: root cause, running max/HRRR assessment, case study, 4 hypotheses |
| ARCHITECTURE_V2.md | OLS per-lead model sets (12 at D-0, 10 at D-2), XGB 35 features listed |
| GO_LIVE_PLAYBOOK.md | Gate 1 executed, Gate 2 plan, go-live config, ongoing cadence |
| STRATEGY_NEXT.md | Auto-tier design, conformal/CQR promotion plan |
| MARKET_MAKING_DESIGN.md | 13-section MM design (from Mar 31 session) |

---

## [2026-03-31] — Moscow + Auto-Tier + Maker-First Execution + R1 Refactor

### Features

| Change | Details |
|--------|---------|
| **Moscow onboarded (#38)** | 12 NWP models (icon_eu + metno regional), UUWW station, °C, Europe/Moscow TZ, T3 at 3%. 100% backtest HR (64 dates, 0.80°C MAE). ERA5 23,742 rows, WU 90 days, NWP 1,171 rows, 83% atmospheric coverage. |
| **R1: V1 scheduler slimmed** | Disabled 5 redundant V1 jobs (autoexec, risk_check, d0_fast, hrrr_morning, metar_intraday). V2 handles all trading. V1 now runs WU collector + cross-check + portfolio_sim only. |
| **Stale order cleanup on restart** | `v2/main.py` — new `_cleanup_stale_orders()` runs before Redis hydration. Cancels orphaned new/sent/acked orders from previous run so dedup index doesn't block new orders. Gate 3 requirement. |
| **CITY_ALLOCATIONS rebalanced** | 38 cities sum to 1.0000. Trimmed losers: Shanghai 7→6%, London 6→5%, Paris 6→5%, Chicago/Munich/Miami/Tel Aviv/Toronto 4→3%, Singapore 2→1%. Zero tier changes. |
| **MM design doc** | `docs/MARKET_MAKING_DESIGN.md` — 13-section design for weather market making (quote placement, inventory mgmt, adverse selection, implementation waves MM1-MM4). |
| **Lotto fill strategy** | Added to `docs/GO_LIVE_PLAYBOOK.md` — PassiveLimit only, D-0 only, volume gate >5K, spread entry, $5 max per lotto, 30-50% fill rate target. |
| **Conformal/CQR promotion plan** | Added to `docs/STRATEGY_NEXT.md` — shadow analysis results, promotion steps, timeline (Apr 6 re-check, Apr 13 sizing backtest). |
| **AT2 Auto-tier system** | `scripts/auto_tier.py` — weekly evaluation of 30-day rolling PF/WR/trades. Demotions auto-applied, promotions require 2 consecutive weeks + human confirm. DB-based `tier_overrides` table (no restart needed). Kill at PF<0.5. Emergency demote at PF<0.3. Allocation normalization (sum=1.00). Wired into Sunday trainer loop. Health check shows pending promotions. 16 unit tests. |
| **Maker-first execution** | AggressiveTaker disabled in `v2/execution.py`. All orders now post as limit (maker = 0% fee + 25% rebate). LimitWithEscalation capped at mid+1tick (never crosses ask). Polymarket 5% taker fee on weather makes taker unviable. Analysis: 60% maker fill rate (+$623) vs 100% taker (+$867) — breakeven at ~75% fill rate. |

### Bugs Fixed

| Bug | Root Cause | Fix |
|-----|-----------|-----|
| **5 US cities WU data in °C** | `wu_collector` Mar 29 fetch used old code (scheduler not restarted after fix commit). Houston/Austin/Denver/LA/SF stored as metric. | Converted 5 rows °C→°F in wu_daily. Restarted scheduler. |
| **Conformal widths 30-60° for new US cities** | WU °C data created residuals of 49°F → conformal thought model is wildly inaccurate. | Fixed WU data. Forced conformal recalibration. 5 cities still have high widths (model accuracy issue, not calibration bug). |
| **Istanbul/Mexico City/Moscow tier comments** | Config comments said "T4" but allocation was 0.03 (T3 threshold). | Fixed comments to "T3". |

### Analysis Performed

| Analysis | Key Finding |
|----------|------------|
| Post-fix performance (Mar 28+) | 303 trades, 75.6% WR, PF 1.70, +$425 dry / +$168 realistic |
| Exit strategy breakdown | `yes_edge_5_10` is -$157 (11% WR, 18 trades) — kill candidate |
| City profit factors | London PF 0.15, Miami PF 0.18 — kill candidates. HK PF 4.48, Shanghai PF 5.33 — top performers |
| OLS conformal shadow | Width predicts WR (81% tight vs 72% wide) but weak on NO side specifically |
| XGB CQR shadow | Medium band (0.5-1.0) is sweet spot: 80.6% WR, +$419. Tight band overconfident (-$71). CQR <0.7 on YES lotto = profitable, ≥0.7 = 0 winners. |
| New US cities | 93-98 OLS samples, MAE 5-11°F. Model maturity issue, not data backfill. Need 150+ samples (~May). |
| D-0 Mar 31 low positions | Only 3 cities (NYC, Istanbul, Toronto) had Polymarket markets for Mar 31. System correct. |

---

## [2026-03-30] — METAR Batch + Safety TP + Hold Removal

### Changes (with exact locations)

| File | Line(s) | What Changed | Why | How |
|------|---------|-------------|-----|-----|
| `v2/collectors/station.py` | 46-72 | **NEW** `run_cycle()` override | METAR batch must run BEFORE per-city fetch to populate cache | Override calls `_fetch_metar_batch()`, stores in `_metar_cache`, then `super().run_cycle()` |
| `v2/collectors/station.py` | 260-340 | **NEW** `_fetch_metar_batch()` | V2 had no METAR — relied on V1 scheduler. METAR = raw station obs, 0.00°C MAE vs WU | Single HTTP call to aviationweather.gov with all 37 ICAOs, parse JSON, return dict[station → obs list] |
| `v2/collectors/station.py` | 88-95 | `fetch()` reads `_metar_cache` | Per-city fetch needs to include METAR data from the batch | If `_metar_cache` has data for city's station, extend results |
| `v2/collectors/station.py` | 215-260 | **NEW** `_fetch_open_meteo_current()` | INTL obs were 1-24h stale (Open-Meteo hourly historical). Mexico City was 24h stale. | `current=temperature_2m` parameter on same forecast endpoint. 15-min resolution, zero extra API cost |
| `v2/collectors/station.py` | 80-87 | Wired current weather into INTL fetch | INTL cities need fresher obs for running max (#67) | Added `_fetch_open_meteo_current()` call in else branch alongside hourly |
| `v2/collectors/station.py` | 325 | `float(visib)` → `parse_float(visib)` | METAR visibility can be `"6+"` (>6 miles) — `float()` crashes | `parse_float()` returns None for non-numeric strings |
| `v2/collectors/station.py` | 320-325 | All numeric fields: `float()` → `parse_float/parse_int` | Same class of bug — any METAR field could have non-numeric values | `parse_float(wspd)`, `parse_int(wdir)`, etc. |
| `v2/position_manager.py` | 77 | `DEFAULT_EXIT = "hold"` → `"safety"` | Hold = no TP protection. In live, unprotected positions lose money on reversals | Safety fallback: 2.0x activation, 20% pullback. Dead-man's switch. |
| `v2/position_manager.py` | 72 | **NEW** `"safety": (2.0, 0.20, 0.75)` in EXIT_RULES | Safety segment needs TP config | Conservative params: 2x activation (needs to double), 20% pullback (wider than normal 15%) |
| `v2/position_manager.py` | 74 | **NEW** `"hold": (2.0, 0.20, 0.75)` in EXIT_RULES | 537 old DB positions have exit_strategy='hold' — need backward compat | Maps old hold to safety TP params so existing positions get protection |
| `v2/position_manager.py` | 150-158 | `get_exit_config()` fallback | Previously returned `{tp_activation: None}` for unknown segments — unprotected | Now returns safety TP + logs WARNING. Never returns None. |
| `v2/position_manager.py` | 107 | Docstring: "or hold" → "Always has trailing TP" | Documentation accuracy | Reflects new behavior: no unprotected positions |
| `.claude/skills/health/SKILL.md` | 18-21 (new) | 4 new METAR health checks | Need to verify METAR flowing for all 37 cities | Checks: batch errors, per-city freshness, source distribution, running max Redis |
| `.claude/skills/health/SKILL.md` | 1, 62 | Task count 13→14 | HrrrWatcher added as 14th task | Updated process check + diagnostic ladder |
| `tests/test_metar.py` | NEW (65 lines) | 7 METAR parsing tests | Verify temp conversion, VRB wind, 37 station config, source tag | Unit tests for parsing edge cases |
| `tests/test_position_manager.py` | 74-98 | 5 tests updated | hold→safety, added backward compat + unknown segment tests | `test_no_lotto_safety`, `test_hold_backward_compat`, `test_unknown_segment_gets_safety` |

### Bugs Fixed (Rounds 10-11)

| # | Sev | File:Line | Bug | Why It Matters | Fix |
|---|-----|-----------|-----|---------------|-----|
| 29 | P1 | `station.py:325` | `float("6+")` crashes METAR batch | Entire METAR cycle fails, all 37 cities lose METAR data | `parse_float()` returns None gracefully |
| 30 | LOW | DB: position #987 | Last hold position with NULL tp_activation | Unprotected in live — no TP on reversal | Patched to safety (2.0x) |

### Data Validation

| Check | Method | Expected | Status |
|-------|--------|----------|--------|
| METAR flowing for all 37 | `SELECT source, COUNT(*) FROM station_obs_hourly WHERE source='metar' AND obs_time > datetime('now','-6 hours') GROUP BY source` | 37 stations with data | PASS |
| Mexico City obs fresh | `redis-cli HGETALL "pm:obs:Mexico City"` | latest_time within 60 min | PASS (was 24h stale before) |
| Istanbul obs fresh | `redis-cli HGETALL pm:obs:Istanbul` | latest_time within 60 min | PASS |
| Zero NULL tp_activation | `SELECT COUNT(*) FROM v2_positions WHERE tp_activation IS NULL AND status='open'` | 0 | PASS |
| Zero hold positions | `SELECT COUNT(*) FROM v2_positions WHERE exit_strategy='hold' AND status='open'` | 0 | PASS |
| METAR matches WU | Compare METAR daily max vs wu_daily.max_temp for INTL | 0.00°C error | PASS (verified London, Tokyo, HK) |
| Safety never fires (normal) | `grep "safety" logs/v2_error.log` for position creation | 0 occurrences | PASS |

---

## [2026-03-29] — New Cities + Conformal Fix + Audit Fixes

### New Cities Onboarded
- **Istanbul**: 12 NWP models (icon_eu regional), LTBA station, T3 allocation (3%)
- **Mexico City**: 11 NWP models (global only, no mesoscale), MMMX station, T3 allocation (3%)
- ERA5 + NWP + WU backfill complete for both. OLS + XGB INTL retrained.
- Istanbul 100% hit rate, 1.06°C MAE. Mexico City 100%, 0.54°C MAE (best INTL MAE).
- Total cities: 37

### Conformal Calibration Fix (critical)
- **Root cause**: Pre-Mar-18 INTL signals had `posterior_mean` in °F (before native °C migration). 30-day calibration window mixed °F and °C residuals → INTL conformal widths inflated 20-47x (London 34.6 → should be 2.2).
- **Fix**: Added `market_date >= '2026-03-18'` filter to exclude pre-migration data. Narrowed window to 14 days.
- **Result**: London width 34.6 → 2.16°C. Hong Kong 36.9 → ~2.5°C. US unchanged.
- Applied to both OLS conformal and XGB CQR calibration.
- XGB CQR INTL adjustments now correct: D-0 0.55, D-1 0.65 (tightening — INTL 1°C buckets need narrower intervals).

### Audit Fixes (9 rounds, 28 bugs total)

| Round | Focus | Bugs | Key Findings |
|-------|-------|------|-------------|
| 1 | Initial #68/#67 build | 10 | 3 P0 crashes in HRRR re-eval (wrong DB call, wrong parser, bad guard) |
| 2 | Verification | 3 | Cosmetic (comments, docstrings) |
| 3 | Post-restart runtime | 4 | XGB warm-start never fired (date bug), running max oscillated (TTL race) |
| 4 | Deep sweep | 2 | Negative temp parsing, overnight HRRR TTL |
| 5 | Final sweep | 1 | AUDIT CLEAN (1 stale comment) |
| 6 | Timezone + temperature units | 4 | **2 CRITICAL**: wu_collector hardcoded US_CITIES (5 cities got °C), conformal °F/°C mixing |
| 7 | Conformal boundary | 1 | Mar 18 D-1 signals still in °F → changed cutoff to Mar 19 |
| 8 | Race conditions | 1 | 3 batch UPDATEs missing `AND status='open'` guard |
| 9 | Final race guards | 2 | 2 more UPDATEs missing guard. All 11 now guarded. |

| Severity | Count | Examples |
|----------|-------|---------|
| P0 / CRITICAL | 5 | DB connection crash, short label parser crash, WU °C for US cities |
| HIGH | 2 | XGB never retrained daily, running max oscillated |
| P1 | 3 | Month-end crash, double signal gen, negative temp regex |
| MEDIUM | 6 | Dead alpha code, conformal corruption, race conditions |
| P2 / LOW / P3 | 12 | Stream subscription, comments, TTL gaps, regex ordering |

**Round 1 (10 bugs)** — Initial build audit:
- **#1 P0**: `sqlite3.connect(get_db())` passed connection object → use `config.DB_PATH`
- **#2 P0**: `parse_bucket_boundaries(bucket)` wrong function for short labels → new `parse_short_bucket()`
- **#3 P0**: Short label `(0,0)` guard was truthy → explicit `lo == 0 and hi == 0` check
- **#4 P1**: End-of-month crash `replace(day=now.day+1)` → `timedelta(days=1)`
- **#5 P1**: HRRR event fires signal gen twice → set regular debounce key inside HRRR handler
- **#6-10 P2**: Duplicate STREAM_HRRR, HRRR streams for 35 cities (should be 11), regex ordering, DB path inconsistency, duplicate constant

**Round 2 (3 bugs)** — Cosmetic:
- **#11-13 P3**: Misleading comments, docstring overpromising, path construction style

**Round 3 (4 bugs)** — Post-restart:
- **#14 HIGH**: `_has_new_wu_data()` checked TODAY not YESTERDAY — XGB warm-start never fired
- **#15 HIGH**: `TTL_OBS=900s` shorter than collector cycle — running max oscillated. Raised to 3600s.
- **#16 MEDIUM**: Alpha 0.5x sizing dead code — gate at 0.7 blocked it. Lowered to 0.85.
- **#17 LOW**: HRRR `replace(hour+1)` at hour 23 → `timedelta(hours=1)`

**Round 4 (2 bugs)** — Deep sweep:
- **#18 P1**: `parse_short_bucket` failed on negative temps (`≤-1°C`, `-3°C`). Fixed with `-?\d+`.
- **#19 P2**: `TTL_FORECASTS=7200s` — HRRR expired overnight. Raised to 14400s.

**Round 5** — AUDIT CLEAN (1 stale comment fixed)

**Round 6 (4 bugs)** — Timezone/temperature deep audit:
- **#20 CRITICAL**: `wu_collector.py` hardcoded 6 US cities — Austin/Denver/Houston/LA/SF got °C WU data. 20 bad rows deleted, re-fetched as °F. Derived from `config.CITIES` now.
- **#21 CRITICAL**: Conformal calibration mixed pre-migration °F data with post-migration °C — widths inflated 20-47x. Added `>= '2026-03-18'` date filter.
- **#22-23 MEDIUM**: XGB CQR same unit mixing + pre-migration INTL signals in °F (inert, date-filtered)

**Round 7 (1 bug)** — Conformal boundary:
- **#24 MEDIUM**: Conformal date boundary Mar 18→19 (Mar 18 D-1 signals still in °F). 5 INTL cities (Seoul, Shanghai, Singapore, Tokyo, Wellington) had inflated lead=24 widths.

**Round 8 (1 bug)** — Race condition:
- **#25 MEDIUM**: 3 batch UPDATEs (resolve_position, check_deep_stop_loss, check_price_resolution) missing `AND status='open'` race guard. Could double-add P&L if ExitMonitor closes concurrently.

**Round 9 (2 bugs)** — Final race guards:
- **#26-27 LOW**: 2 more UPDATEs (batch TP partial exit, dry_resolver) missing status guard. All 11 UPDATEs now guarded.

### Health Check Cleanup
- Budget violations: now checks V2 orders (was V1 at $10K bankroll — false violations)
- Live equity stale: removed WARNING (V1-only, V2 uses effective_bankroll)
- Pending redemptions: downgraded to INFO (pre-live cleanup)
- Market-miss logs: downgraded from WARNING to DEBUG (D+2 markets not existing is expected)

### V2 METAR Batch Fetch for All 37 Cities
- **NEW**: `_fetch_metar_batch()` in V2 station collector — single HTTP call to aviationweather.gov
- Fetches all 37 primary_station ICAOs in one request (was V1-only for original 21 cities)
- METAR matches WU perfectly: 0.00°C MAE for INTL, 0.72°F for US (same physical instrument)
- Istanbul (LTBA) and Mexico City (MMMX) now have METAR data for the first time
- Stores both temp_f and temp_c on every row (consistent with existing pattern)
- Runs once per cycle BEFORE per-city fetch (cached in _metar_cache, consumed by fetch())
- Fixed `visibility='6+'` crash (METAR uses "6+" for >6 statute miles — parse_float handles it)
- Tagged as `source='metar'` for tracking alongside `iem`, `nws`, `current`, `open_meteo`
- V2 no longer depends on V1 scheduler for METAR data

**Validation strategy**:
- `redis-cli HGETALL pm:obs:{city}` — latest_time should be within 30-60 min for all INTL cities
- DB: `SELECT source, COUNT(*), MAX(obs_time) FROM station_obs_hourly WHERE station='MMMX' GROUP BY source` — should show `metar` alongside `current` and `open_meteo`
- Compare METAR daily max vs WU actual: should be 0.00°C for INTL (same instrument)

### Open-Meteo Current Weather API for INTL Cities
- INTL station obs upgraded from hourly historical (1-24h stale) to current weather API (15-min fresh)
- Fixes Mexico City (was 24h stale — running max broken), improves all 26 INTL cities
- New source tag `current` in station_obs_hourly alongside existing `open_meteo` (historical kept for backfill)
- Zero additional API cost — `current` parameter added to same forecast endpoint call
- US cities unaffected (still use IEM 4-min + NWS real-time)
- Running max (#67), intraday narrowing, and alpha-gated sizing now work properly for ALL 37 cities

### Dashboard
- Trade Book: added date filter (All/Today/picker) and status filter (All/Open/Closed)

### Dev Workflow + Skills
- new-market skill: added retrain + signal testing steps, updated rate limit note for Pro key
- WU backfill: always fetch imperial, convert to °C for INTL (some stations return empty metric fields)

### Position Fix
- Re-classified 10 stale `hold` positions to correct exit strategies (created while V2 ran old code pre-TP-expansion)

---

## [2026-03-27] — #68 HRRR Watcher + #67 Running Max D-0 Signal

### HRRR Watcher (#68) — US D-0 Forecast Speed
- **NEW**: `v2/hrrr_watcher.py` — dedicated fast-polling for 11 US cities
- Polls HRRR every 20s during HH:35-55 window, active 12-23 UTC (08-19 ET)
- Delta threshold ≥1.5°F (95.7% bucket crossing rate, data-validated from 12,827 pairs)
- Publishes `hrrr_update` priority event → signal engine with 30s debounce (vs 300s normal)
- Position re-evaluation: flags open positions where HRRR invalidates bucket (log-only, no auto-close)
- Redis cache: `pm:hrrr:{city}:{date}` with delta tracking
- Supervised task in v2/main.py with auto-restart
- 18 unit tests

### Running Max D-0 Signal (#67) — Observation Blending (ALL 35 cities)
- Per-city METAR-WU bias correction (`correct_metar_bias()` in utils.py)
  - Shanghai -0.8°C, Chicago +0.4°F, Toronto -0.3°C, etc. (30-day measured)
- Alpha-gated sizing: 1.5x afternoon (alpha<0.3), 0.5x morning (alpha>0.7)
- Alpha ≥0.3 hard gate: no observation blend before ~10:00 local
- METAR staleness check: skip narrowing if obs >30 min old
- Dual logging: every intraday signal logs `narrowed_edge` AND `original_edge` for 7-day A/B
- `parse_short_bucket()` in utils.py: parses '72-73', '15°C', '≥28°C' for position re-evaluation
- `alpha_sizing_multiplier()` in utils.py: reusable sizing helper
- 24 unit tests (bias correction, alpha sizing, bucket parsing)

### Audit Fixes (8 bugs found and fixed)
- **P0**: `sqlite3.connect(get_db())` passed connection object → use `config.DB_PATH`
- **P0**: `parse_bucket_boundaries(bucket)` wrong function + missing arg → `parse_short_bucket()`
- **P0**: Short label `(0,0)` guard was truthy → explicit `lo == 0 and hi == 0` check
- **P1**: End-of-month crash `replace(day=now.day+1)` → `timedelta(days=1)`
- **P1**: HRRR duplicate signal gen (double fire) → set regular debounce key
- **P2**: Duplicate `STREAM_HRRR` constant → import from `v2.config`
- **P2**: HRRR streams subscribed for all 35 cities → filter to 11 US HRRR cities
- **P2**: Regex ordering in `parse_short_bucket` → INTL °C patterns before US

### Documentation & Tooling
- STORIES.md: #68 and #67 fully refined with What/Why/How, risks, mitigations
- STRATEGY_NEXT.md: Running max convergence data, METAR-WU bias table, validation plan
- edge-analysis skill: 7 new validation steps (#20-26) for post-build assessment
- dev-workflow skill: no-silent-failures mandate, utils.py convention, feature branch rule
- TODO.md: build priority updated, #70 done

---

## [2026-03-26] — Wave 7b Audit Fixes + TP Expansion + Real-Time ExitMonitor

### Bug Fixes (30 total across 6 audit iterations)
- **P0**: Rate limit 429s (semaphore 10→2, 1.5→2s delay), P&L overwrite (COALESCE), OMS mode contamination, naive datetime fail-open
- **P1**: Live bankroll ($2.5K→$4K), SELL orders, XGB deepcopy, async I/O, dedup TOCTOU (UNIQUE index)
- **P2**: Nested connections, budget decrement, unrealized P&L in loss cap, connection leaks, dedup re-entry
- **Audit 2**: Rejected order KeyError (5 missing keys), bid/ask passthrough to order dict
- **Audit 3**: V1 collectors disabled, WAL pragma, busy_timeout, TradeConfig default
- **Audit 4**: Iceberg live ack, lifecycle error isolation, conn leak, ≤ bucket alignment
- All 30 bugs verified with regression tests. Audit iteration 5+6 CLEAN.

### Trailing TP Expansion (V1 sim: +$55K on 882 orders)
- `yes_edge_5_plus`: YES + edge ≥5% → 3.0x (removed 10% ceiling)
- `yes_lotto`: YES + lotto <10¢ any bucket → 8.0x (removed tail-only restriction)
- `no_expensive`: NO + entry ≥50¢ → 1.2x (new segment, V1 sim: +$2.7K)
- 130 existing positions migrated from hold to new TP segments
- Deep SL 80%: implemented then disabled same day (77% false positive on V1 legacy, and V2 exits at 0¢ not 14¢ due to 5-min check frequency)

### Real-Time ExitMonitor (NEW)
- `v2/exit_monitor.py`: subscribes to WebSocket price updates, checks TP/resolution per-position on every tick
- Architecture: WebSocket → asyncio.Queue → worker → per-position SQLite checks
- Lifecycle loop reduced 300s → 60s as fallback
- Per-position methods: `check_single_trailing()`, `check_single_price_resolution()`
- Race guard: `AND status='open'` on all UPDATEs prevents double-counting

### Dashboard
- Responsive layout (mobile-friendly KPI grid, min-w tables)
- Bucket probability distribution chart (model vs market, city/date/lead selector)
- Entry-time market price marker (dashed gold line)
- TP Status column (TRAILING/ARMED with peak/trigger/distance)
- Partial TP P&L shown in yellow
- Model source label (OLS/XGB pill)
- Lead toggle (D-0/D-1/All)
- Sign formatting fix (Cost/Value plain $, P&L keeps +/-)
- Budget display corrected (40/60 split)

### Configuration
- Budget split: 50/50 → 40/60 D-0/D-1 (D-1 has 2x ROI)
- D-1 position cap: 120 → 150
- V1 collectors disabled (V2 handles all collection)
- ICON-EU added to Tel Aviv + Ankara (449 days backfilled)
- XGB retrained: all 3 models at 35 features
- Collector semaphore: 10 → 2, delay: 0 → 2s

### Documentation
- 5 outdated docs archived (MODEL_REFACTOR_PLAN, REDIS_ISSUES, STORIES, STRATEGY, STRATEGY_ANALYSIS)
- strategy_next.md: TP expansion analysis, SL analysis, D-0 utilization review
- Skills updated: /health (CPU, 429s, heartbeat key), /edge-analysis (shadow comparison, segment analysis)

---

## [2026-03-25c] — V2 Dry-Run Position Resolver Fix

### Bug Fix
- **Position resolver WU query broken** (pre-existing): `resolve_expired_positions()` queried `wu_daily.max_temp_f`/`max_temp_c` — columns don't exist. The column is `max_temp` (native units per city). Fixed to use station-based lookup with `max_temp`. Dry-run positions were **never resolving** via WU fallback.

### New Resolution Source
- **Market snapshot resolution (Source 1.5)**: When winning bucket YES price ≥97¢ in `market_snapshots`, resolves both **winners AND losers** without WU data. Previously only WebSocket `market_resolved` (live-only) and price resolution at ≥97¢ (winners only) worked.
- Resolution priority: WebSocket → Snapshot (≥97¢) → WU daily → skip

### Standalone CLI
- `python -m v2.dry_resolver [--date YYYY-MM-DD] [--mode dry|live]`

### Results
- 35 V2 positions resolved (was 0 resolved ever). 11 wins (+$90), 17 losses (-$130). Net -$40.
- 120 open positions remaining (all for today/tomorrow — correct).

---

## [2026-03-25b] — Audit Fixes, MAPIE CQR, Bias Window, Merge

### Bug Fixes (from deep audit)
- **MAPIE estimator order**: Fixed `[q10, q90, q50]` (was `[q10, q50, q90]`) — MAPIE expects `[lower, upper, median]`
- **wu_daily column name**: `max_temp` (was `max_temp_f` in OLS calibration + analyze_conformal queries)
- **Dead parameter**: Removed unused `model` param from `_calibrate_conformal_ols()`

### MAPIE Integration
- **ConformalizedQuantileRegressor**: Wired into `ConformalXGBWrapper.calibrate_mapie()` with `prefit=True`. Takes fitted XGB q10/q50/q90 models + calibration features. Hand-rolled CQR fallback if MAPIE fails.
- **build_calibration_set()**: Added to XGBoostTempModel — reuses training pipeline for recent N days of calibration data.

### Rolling Bias
- **Window 30→14 days**: Flushes °F→°C migration residuals from rolling bias. Post-migration (Mar 18+) model accuracy is fine (MAE 0.5-2.8°).

### Merged to main
- Branch `feat/model-registry-conformal` merged. 839 tests passing, 12 pre-existing failures.

---

## [2026-03-25a] — Conformal Shadow Data Persistence

### Data Persistence
- **6 new columns on v2_signals**: `conformal_width`, `cqr_adjustment`, `base_posterior_std`, `xgb_q10`, `xgb_q50`, `xgb_q90`. All NULLable — zero storage overhead for non-conformal signals.
- **base_posterior_std preserved**: Original model uncertainty saved before conformal/CQR overwrite. Previously destroyed in-place.
- **XGB quantiles logged**: q10/q50/q90 from XGBoost predictions now persisted for CQR calibration.

### Calibration Fix
- **OLS conformal**: Calibration now queries `v2_signals + wu_daily` (was querying nonexistent `forecast_log` table).
- **XGB CQR**: Calibration now queries `v2_signals.xgb_q10/q90` from xgb_base shadow rows (was querying missing `xgb_signal_log.pred_q10/q90` columns).

### Analysis
- **analyze_conformal.py**: Proper interval coverage check using `conformal_width`. New sizing_impact + xgb_quantile_analysis functions.
- 7 new tests (base_posterior_std preservation + _log_signals data persistence). 839 total passing.

---

## [2026-03-24g] — Model Registry + Conformal Prediction Shadow System

### Architecture
- **Model Registry** (`v2/model_registry.py`): Declarative routing for model variants. Replaces hardcoded Strategy G routing in signal_engine.py and model_server.py. `ModelConfig` dataclass + `ModelRegistry` class with `get_primary()`, `get_shadows()`, `get_all()`. Exchange-aware (Kalshi-ready). Code-driven (Python dict, not YAML).
- **Signal engine refactor**: Replaced 3 hardcoded routing decisions with registry lookups. Removed XGB D-1 gate (lines 670-683) — registry handles it declaratively. Shadow prediction loop now iterates all registered shadows.
- **`variant` column**: Added to `v2_signals` table. Tracks which model variant (ols_base, xgb_base, ols_conformal, xgb_cqr) generated each signal.

### Conformal Prediction (Shadow Mode)
- **`v2/conformal.py`**: `ConformalOLSWrapper` (split conformal on OLS residuals, per-lead quantiles) + `ConformalXGBWrapper` (CQR on XGB quantile predictions). ~10-15 lines of core math each.
- **Calibration**: OLS uses rolling 30-day residual window (re-calibrates every 6h). XGB CQR calibrates from resolved xgb_signal_log entries.
- **Wired into ModelServer**: `predict_conformal()` and `predict_cqr()` methods. Registered as shadow variants — automatically picked up by signal engine's refactored shadow loop.
- **Shadow only**: Conformal predictions logged to v2_signals but NOT dispatched to OMS. Observe for 7+ days before any promotion decision.

### Testing
- 87 registry tests (US/INTL routing, exchange filtering, Strategy G parity, mutation)
- 19 conformal wrapper tests (calibration, coverage, normalization, edge cases, serialization)
- 0 regressions (818 pre-existing tests still passing)

### Analysis
- `scripts/analyze_conformal.py`: Edge comparison, signal filtering impact, calibration coverage, lotto impact check. Run after 7+ days of shadow data.

### Dependency
- Added `mapie>=0.9` to pyproject.toml (XGB CQR validation)

---

## [2026-03-24f] — Limit Order Simulation, Slippage Fix

### Strategy
- **Limit order simulation**: When book slippage >10%, fill at target price instead of crossing ask. Slippage was eating 17% of deployed capital ($52 on $302 wagered). Day 1: slippage turned +$16 into -$21.
- **Hypothesis documented**: Limit orders + missed fills may generate better returns than aggressive fills + slippage. Tracking fill rate, opportunity cost, net comparison by price tier. Assess at day 7.
- **Trailing TP coverage gap found**: High-edge YES positions (>10% edge) classified as HOLD — no trailing TP. Chicago 48-49 at 170% ROI with no profit-taking. Analysis plan added for day 7.

### Clean Restart #3
- All positions marked legacy again (slippage-affected orders from earlier today)
- Fresh start with limit order simulation active
- 32 orders on clean slate, $302 wagered, 12% utilization

---

## [2026-03-24e] — DB Maintenance, Dashboard ROI%, Test Fixes

### Infrastructure
- **#35a DB maintenance built**: `scripts/db_maintenance.py` — archive (28d snapshots, 90d logs to gzip), backup (SQLite API + integrity verify, 7+4 retention), integrity check (PRAGMA, WAL, orphans). All verified on live 7.5GB DB.
- **Launchd plists installed**: `com.polymarket.maintenance` (2am ET daily), `com.polymarket.dashboard` (KeepAlive auto-restart). 4 services total.
- **Backups**: `data/backups/` on same disk. Cloud/external drive is future work.

### Dashboard
- ROI% column added to trade book (sortable)
- Duplicate forEach removed from trade rendering

### Tests
- All 112 V2 tests passing (0 failures)
- Fixed: test_min_edge_thresholds (D-2 killed), test_generate_signals_full_pipeline (Strategy G mocks)
- Config: XGB_CONFIDENCE_ENABLED marked V1 deprecated

---

## [2026-03-24d] — Slippage Routing, Regional XGB Live, Clean Restart

### Strategy (Live)
- **#41 Slippage-first algo routing**: ≤2% aggressive, 2-4% limit escalation, 4-10% passive, >10% skip. Hong Kong 26°C at 148% slippage would now be skipped.
- **#38 Regional XGB live**: XGB-US (2,770 samples) + XGB-INTL (6,507 samples) trained and hot-loaded. Routes by city region with global fallback.
- **#39 XGB D-1 shadowed**: XGB D-1 signals logged but not traded (PF 0.57).
- **10 new cities enabled**: All at T3 (2%), trade_enabled=True. 35 cities total.
- **NYC promoted T4→T2** (5%) — top P&L earner (+$15.4K V1).

### Clean Restart
- All prior positions marked legacy (3rd reset — first with full strategy stack)
- $2,500 bankroll, $0 deployed, 0 positions
- D-0/D-1 budget split 60/40 at portfolio + city level
- All timezone filters verified working (h2p, INTL gate, avoid hours)

### Dashboard
- Dynamic ROI from `base_bankroll` API field (not hardcoded)
- Slippage Cost KPI tile with avg % subtitle
- Orders panel: filter buttons (All/Today/D-0/D-1/OLS/XGB/Slippage), sortable, edge + slip columns
- Sortable positions panel (City, Date, Side, Entry, P&L, %, Cost, Exit)
- Equity bar chart (daily P&L bars + equity line, dual axis)
- All queries exclude legacy positions
- Orders API includes simulated_fill_price

### Fixes
- City budget split by lead (was portfolio-only, D-1 blocked D-0 at city level)
- Slippage/orders queries exclude legacy
- Config: V1 live section marked DEPRECATED

---

## [2026-03-24c] — Bankroll $2,500, City Budget Lead Split, Strategy Backlog

### Config
- Bankroll increased $1,000 → $2,500. Portfolio cap $2,000, D-0 pool $1,200, D-1 pool $800.

### Budget
- City-level budget now also splits 60/40 by lead (was portfolio-only). D-1 orders were blocking D-0 at the city level — only 5 D-0 orders placed today despite $534 available.

### Strategy Backlog (#38-#46 added to TODO)
- #38 Regional XGB split (ready, 30 min)
- #39 Shadow-log XGB D-1 (ready, 15 min)
- #40 Contrarian analysis with regional XGB (depends on #38)
- #41 Slippage-first algo routing (needs 1 week data)
- #42 Automated tier scoring (needs 30+ trades/city)
- #43 Enable 10 new cities at T4 (ready)
- #44 Conformal prediction MAPIE (after #34)
- #45 Entry timing h2p heatmaps (needs 30 days)
- #46 Fix dashboard ROI

### Analysis
- Slippage data: 18 orders with book walk, 14% avg (Munich 131%, most 1-4%)
- City tier mismatch: NYC at T3 is top earner (+$15K), Shanghai/London/Paris at T1 are P&L negative
- XGB D-1 live confirmation: -$166 past-peak losses (24 positions, 0 winners) matches PF 0.57 backtest
- Regional XGB backtest complete: US +3.2% HR, INTL +1.0%, 35 cities validated

---

## [2026-03-24b] — D-0/D-1 Budget Split, REST Book Fallback, Issue Tracking

### Budget
- **D-0/D-1 budget split (60/40)**: D-1 was consuming 92% of budget, blocking all D-0 signals. Now independent pools.
- `_load_deployed_capital` returns (total, city, d0, d1) for lead-aware budget checks.
- Dashboard shows per-lead budget utilization with red/green color coding.

### Order Book
- **REST /book fallback**: 1,495 of 1,540 active tokens have no WebSocket book data (empty markets). Now falls back to REST `GET /book` pre-trade. 5s timeout, dry mode only.

### Fixes
- SL post-peak gate: changed from ET calendar date to city-local peak hour (3pm per city timezone)
- Reverted 3 premature Mar 24 SL positions (fired before peak)
- Fixed log message: "Failed to check stop losses" → "Failed to check price resolution"

### Documentation
- **docs/ISSUES.md created**: 20 tracked issues (7 HIGH, 7 MEDIUM, 6 LOW)
- **docs/STRATEGY_NEXT.md rewritten**: corrected lead analysis, restored conformal prediction visualizations
- **docs/CHANGELOG.md**: comprehensive session changelog

---

## [2026-03-24] — SL Removed, TP Validated on Real Price Paths, Order Book Depth, Polymarket Resolution

### Strategy Changes
- **Stop-loss REMOVED**: Backtested on 5.5M real price snapshots (7 dates). SL 30% = -$23K vs hold +$51K. Binary markets dip through SL before resolving. Every SL variant (20-50%, anytime/post-peak) is negative.
- **Trailing TP VALIDATED**: +$435K vs hold +$51K on real price paths (PF 11.18). All 3 segments profitable: yes_lotto +$377K, no_core +$5.4K, yes_edge_5_10 +$1.6K.
- **Price resolution added**: Close winners at ≥97% market price — frees capital without waiting for Polymarket WS or WU data.
- **Position lifecycle**: Trailing TP → Price Resolution (≥97%) → Polymarket WS → WU fallback. No SL.

### #31b Order Book Depth Integration
- WebSocket subscribes with `level=2` — full L2 book depth per token
- In-memory order book maintained, depth summary in Redis (`pm:depth:{token}`)
- OMS reads depth, passes to execution algos (IcebergOrder uses real depth, AggressiveTaker warns on thin book, PassiveLimit skips deep queues)
- Dry fill simulation: `walk_book()` computes size-weighted avg fill from book levels → becomes entry_price
- `simulated_fill_price` column in v2_orders, dashboard shows per-trade slippage %

### Polymarket Resolution via WebSocket
- `market_resolved` event handler in clob_ws → writes `pm:resolved:{condition_id}` to Redis
- Position resolver checks Polymarket first (minutes), WU fallback (next day)
- `resolution_source` tracked per position: `price_resolved`, `polymarket`, `wu`
- Modular design for future Kalshi integration

### Mode Isolation
- `v2_positions.mode` column added — dry/live fully independent
- OMS dedup, risk gate, bankroll, position manager, dashboard all scoped to mode
- `hours_to_peak > 36` gate blocks -$9.5/trade losing zone (timezone-normalized per city)
- Budget tracks open positions only — closed/resolved positions free capital

### Dashboard
- Deployed capital + available budget KPIs in risk panel
- Per-trade slippage % column (sortable)
- Resolution source badges: PR (green), SL (red), PM (purple), WU (orange)
- Sort on Side, Lead, Source, Exit, Status columns
- Avg slippage KPI in trade book header

### New Cities Backtest + Data
- ERA5 climatology backfilled for all 10 new cities (23,742 days each)
- Atmospheric features backfilled for 10 new + 3 low-coverage existing cities
- OLS walk-forward results: Austin 81%, Denver 77%, Houston 79%, Beijing 97%, all China 96-97%
- XGB global backtest: US cities 41-80%, China 97-98%
- Backtester fix: US_CITIES derived from config temperature_unit (not hardcoded list)

### Strategy Analysis (docs/STRATEGY_NEXT.md)
- **Contrarian conviction**: When OLS disagrees with XGB, primary model wins its region (US OLS PF 14.61, INTL XGB PF 7.69). Pending regional XGB split validation.
- **Entry timing**: 30-36h sweet spot (+$54.6 avg). H2P optimization deferred (need 30+ days data).
- **Conformal prediction (MAPIE)**: Added to roadmap — adaptive uncertainty intervals for bucket probs.
- **Rejected**: SL (all variants), agreement-as-confidence, OLS-US core bets.

---

## [2026-03-23c] — Audit Fixes, New Cities Onboarded, Dashboard Analytics

### Critical Audit Fixes
- **Bucket parsing (CRITICAL)**: Position resolver passed short labels ("60-61", "≤35") to `parse_bucket_boundaries()` which returned (0,0) for all — every YES resolved as lost, every NO as won. Fixed with `_check_bucket_match()` that parses short labels directly.
- **Live budget cap (CRITICAL)**: `_load_deployed_capital` hardcoded `mode='dry'` — live mode had no portfolio budget cap. Fixed to use `V2_TRADE_MODE`.
- **Bid/ask passthrough (CRITICAL)**: Signal engine never passed bid/ask to OMS — risk gate spread check was dead, execution algos degraded to entry price. Fixed: reads `best_bid`/`best_ask` from `pm:prices:{token_id}` in Redis.
- **Daily loss cap timezone**: UTC midnight → ET midnight (matches V1).
- **Position cap**: 80 → 150 (portfolio cap is the real constraint).
- **Latency tracking**: `latency_ms` column in v2_orders, computed at order creation, displayed in dashboard.

### New Cities Onboarded (data collection only)
- **US**: Austin (KAUS), Denver (KDEN), Houston (KIAH), Los Angeles (KLAX), San Francisco (KSFO)
- **China**: Beijing (ZBAA), Chengdu (ZUUU), Chongqing (ZUCK), Shenzhen (ZGSZ), Wuhan (ZHHH)
- All `trade_enabled=False`, allocation=0%. WU backfill complete (90 days each). NWP backfill in progress.
- Config: 35 cities total (25 active + 10 collecting).

### Dashboard Improvements
- Lead day distribution (D-0/D-1 pills with wagered amounts)
- Tier distribution (T1-T4 by OLS/XGB source)
- Lead column in orders table
- Latency KPI card (avg + P95)

### Documentation
- **STATIONS.md revamped**: unified format, all 35 cities in regional tables (US/Europe/Asia-Pacific/Americas), resolution details, NWP model inventory, onboarding pipeline stages
- **new-market skill**: Step 8 now mandatory doc updates (STATIONS.md, CHANGELOG.md, MEMORY.md)
- CHANGELOG updated through current changes

### Files Changed
- `v2/signal_engine.py` — bid/ask from Redis, h2p gate, budget mode-aware
- `v2/oms.py` — opposing positions, trade_enabled, size cap 8%, latency_ms, position cap 150
- `v2/risk_gate.py` — ET daily loss cap, position cap 150
- `v2/position_manager.py` — `_check_bucket_match()` for short labels
- `dashboard_v2_api.py` — lead/tier distribution, latency KPIs
- `static/dashboard.html` — lead/tier pills, latency card, lead column
- `config.py` — 10 new cities, WU country codes
- `docs/STATIONS.md` — full revamp

---

## [2026-03-23b] — V1 Parity Fixes, Budget from DB, New Cities Discovered

### V1 Parity Fixes (HIGH severity)
- **DB-backed budget**: signal engine `_load_deployed_capital()` reads from v2_orders (survives restarts). Fixes double-deployment after process restart.
- **Opposing position check**: OMS blocks YES if NO exists on same bucket (and vice versa). Prevents guaranteed-loss hedges.
- **trade_enabled check**: OMS reads `calibration_state.trade_enabled` per city. Respects dashboard toggle.
- **Per-position 8% cap**: max single order = 8% of effective bankroll ($80 at $1K).
- **INTL hours-to-peak gate**: signal engine now blocks h2p < 6h for INTL cities (-55% ROI without this).
- **Dashboard legacy filter**: all queries exclude `status='legacy'` positions/orders. Fixes phantom $9.5K cost.

### New Polymarket Cities (10)
- **US (°F)**: Austin, Denver, Houston, Los Angeles, San Francisco — 3 market dates each
- **China (°C)**: Beijing, Chengdu, Chongqing, Shenzhen, Wuhan — 7 market dates each
- Status: market snapshots collecting, zero WU/NWP data. Need onboarding + backfill before trading.

---

## [2026-03-23] — Wave 7 Complete (#30-#33), Dashboard, $1K Bankroll

### Wave 7 Execution Layer
- **Pre-#30**: v2_signals 4 new columns, XGBoost in ModelServer, Strategy G routing (OLS-US/XGB-INTL), shadow signal logging, XGB weekly retrain with hot reload
- **#30 OMS**: order state machine (8 states), signal→order pipeline via direct call, dry/live mode switch, Exchange adapter wrapping V1 ClobClient, OMS dedup (prevents duplicate orders)
- **#31 Execution**: 4 pluggable algos (AggressiveTaker >8%, LimitWithEscalation 5-8%, PassiveLimit 3-5%, IcebergOrder >$200), select_algo() routing in both dry/live mode
- **#32 Position Management**: hybrid exit strategy assignment (3 trailing segments + hold), trailing TP monitor with partial exit (75% sell, 25% holds), position resolver (WU actuals vs bucket), position lifecycle loop (every 5 min)
- **#33 Risk Gate**: 5 composable pre-trade checks (daily loss cap 20% of bankroll, max positions 80, bid/ask spread, stale data 300s, ensemble spread sizing), WARNING logs on every rejection
- **Compounding**: optional toggle (V2_COMPOUNDING), effective_bankroll() with 10% floor

### Bug Fixes
- **INTL hours-to-peak gate missing**: V2 signal engine was not enforcing h2p < 6h gate for INTL cities. Hong Kong D-0 (h2p=4), Seoul (h2p=3), Wellington (h2p=-1) were getting through. Fixed.
- **Token IDs in Redis**: market collector reads from rec.meta not rec.fields. 146 token keys now populated for <1ms OMS lookup.
- **OMS dedup**: 163 duplicate orders found and cleaned. _is_duplicate() prevents repeat orders on same city+date+bucket+side.
- **Audit fixes**: XGB city race condition (shallow copy), budget reset ET timezone, signal logging busy_timeout, stale threshold 30s→300s, sync bridge auto-restart, shares mismatch (round_to_tick), signal_id trace chain, intraday bankroll, avoid-hours filter.

### Dashboard
- **V2 Trading Dashboard**: FastAPI + Tailwind dark theme (port 8070)
- 8 API endpoints: summary, positions, equity, orders, risk, trailing, cities, trades
- Live mark-to-market P&L from Redis (10s auto-refresh)
- KPI cards, equity curve, trade book, risk gate progress bars, city P&L, algo distribution

### Config
- **Bankroll**: $10K → $1K (matching planned live deployment)
- **Daily loss cap**: fixed $500 → dynamic 20% of effective bankroll ($1K → -$200)
- **All $10K orders cleaned**: 73 orders + 80 positions marked legacy

### Documentation
- Layer 2 data storage: SQLite/Redis architecture + 6 scaling concerns + PostgreSQL migration criteria
- Complete trade + position pipeline diagram in WAVE7_DESIGN.md
- Execution algo table with market conditions and rationale
- XGB decomposition timeline (regional split ~Apr, per-city ~Aug)
- 9 memory files archived, MEMORY.md updated

### Tests: 67 passing
- 16 OMS (state transitions + dry mode safety)
- 16 execution (algo selection + mid price + chunk sizing)
- 15 risk gate (spread calc + ensemble sizing)
- 15 position manager (exit strategy assignment + P&L)
- 5 bankroll (fixed vs compound modes)

### Files Created
- `v2/oms.py`, `v2/exchange.py`, `v2/risk_gate.py`, `v2/position_manager.py`, `v2/bankroll.py`, `v2/execution.py`
- `dashboard_v2_api.py`, `static/dashboard.html`
- `scripts/validate_v2_execution.py`
- `tests/test_oms.py`, `tests/test_risk_gate.py`, `tests/test_position_manager.py`, `tests/test_bankroll.py`, `tests/test_execution.py`

---

## [2026-03-22] — #29 Phase 2 Validated, Wave 7 Ready

### Validation
- **#29 PASSED**: 48h parallel collector run confirmed all 4 collectors producing, 15/15 Redis spot-checks passed. Wave 6 complete.
- Pre-Wave 7 audit: DB integrity OK, 271K V2 signals, 25/25 Redis obs fresh, 0 book streams, 14MB memory.

### Analysis
- **Strategy G + compounding (6 dates, 518 orders)**: $10K → $71,496 with hybrid exit (+615% return). Hold: $57K (+471%). Hybrid adds +$14K via zero-drawdown compounding.
- **XGB shadow**: 6 resolved dates confirmed (Mar 16-21), 27,920 resolved signals. Strategy G threshold met.
- **v2_signals schema gaps identified**: missing `local_hour`, `hours_to_peak`, `local_lead`, `signal_source` — blocker for Wave 7 OMS.

---

## [2026-03-21] — DB Recovery, Redis Fixes, Exit Strategy Correction

### Critical Fixes
- **DB corruption recovery**: SQLite DB malformed after unclean shutdown (Mar 20 reboot). Recovered 3.3GB of 3.4GB via `.recover`. Root cause: WAL/SHM files not flushed during reboot while scheduler + V2 both writing.
- **Redis forecast TTL fix**: Forecast/ensemble keys had 2h TTL, expired when smart poller had nothing to fetch. Signal engine silently produced nothing for 6+ hours. Fix: sync bridge now runs alongside collectors as safety net.
- **Redis book stream removal**: 94 book streams consuming 120MB with zero consumers. Removed writes from `clob_ws.py`. Memory: 125MB → 3MB.
- **Signal engine observability**: Added per-cycle metrics (forecast_miss, market_miss, budget_cap) + WARNING log on data pipeline failures. 18 silent `return` statements → structured logging.

### Analysis — Exit Strategy Corrected
- **Trailing TP $154K was a timestamp bug**: `order_log.ts` (ET local) compared against `market_snapshots.fetch_ts` (UTC) as raw strings. Simulation saw pre-entry price movements as post-entry spikes. One trade alone (Tel Aviv, 0.1¢ entry) generated $166K phantom profit.
- **Corrected finding**: Hold to resolution beats all trailing TP configs in binary weather markets. Winners pay $1.00/share; selling early always costs more than it saves.
- **Hybrid exit identified**: Selective trailing TP on 3 low-win-rate segments adds +10.5% vs pure hold. YES Edge 5-10% → trail 3x, YES Lotto Tail → trail 8x, NO Core → trail 1.5x.
- Wave 7 design doc updated with corrected exit strategy, DB backup design, Redis architecture, modular trading engine architecture.

### Files Changed
- `v2/main.py` — sync bridge always runs alongside collectors
- `v2/clob_ws.py` — book stream writes removed
- `v2/signal_engine.py` — per-cycle observability metrics + structured logging
- `docs/WAVE7_DESIGN.md` — corrected exit strategy, compounding, DB backup, Redis streams, pre-#30 prep
- `docs/REDIS_ISSUES_2026-03-21.md` — new: full analysis of TTL, book stream, observability issues

---

## [2026-03-18c] — Dedup Audit, Backtester °C Fix, Order Cleanup, XGBoost Shadow Analysis

### Bug Fixes
- **Live tracker missing validation metrics**: `autoexec.py` Step 4b (live tracker loop) called `execute_signal()` without `local_hour`, `hours_to_peak`, `local_lead`. Was the 6th and final call site missing metrics. Now all 6/6 call sites pass all 3 metrics.
- **Backtester °C unit fix**: `scripts/backtester.py` station_daily path always read `max_temp_f` for all cities. INTL cities predict in °C, causing unit mismatch. Fixed with COALESCE branch: `max_temp_c` preferred, `(max_temp_f - 32) * 5/9` fallback. In practice no INTL cities have station_daily data (all use WU), so this is defensive. Verified: NYC 45% hit / 2.19°F MAE (no regression), Tokyo WU 95% hit / 1.14°C MAE.

### Operational
- **Order cleanup**: Resolved 176 noise entries (cancelled/error/blocked → resolved=1, pnl=0). Resolved 19 past-date live orders against WU actuals (net P&L -$63.72). Cancelled 25 stale "placed" orders (past-date, no fills). 3 filled live orders (Ankara/London/Shanghai Mar 18) left for natural resolution.
- **Dedup audit (E1a)**: Traced 4-layer dedup in `execute_signal()`: (1) Data API position check (live only), (2) DB positions table, (3) order_log active check, (4) opposing position check. Plus atomic INSERT OR IGNORE with partial unique index for dry-run. No gaps found. Cross-lead dedup works via order_log key (no lead_hours in key = blocks second lead on same bucket).

### Analysis
- **XGBoost shadow data**: 2 resolved dates (Mar 16-17), 1,803 resolved signals, +$23.6K total P&L.
- **Core (≥$0.10 entry)**: 1,321 signals, 63.4% WR, +$27.8K P&L, 41% ROI. NO side: 76.6% WR, +$15.2K. YES side: 27.7% WR, +$12.5K. Consistent both dates.
- **Lotto (<$0.10 entry)**: 482 signals, 5.4% WR, -$4.1K P&L. Expected on 2 dates — need volume for asymmetric payouts.
- **XGB decorrelation**: 52% side agreement (near coin-flip). XGB standalone (OLS null): 65.1% WR, +$10.5K — real value-add on core trades OLS misses.
- **Insufficient data**: Need 5+ resolved dates (have 2). Wait until ~Mar 20 before any ensemble weight decisions.

### Files Changed
- `trading/autoexec.py` — live tracker: added validation metrics
- `scripts/backtester.py` — station_daily °C COALESCE fix for INTL cities

---

## [2026-03-18b] — Harden All execute_signal Call Sites

### Bug Fixes
- **`run_d0_fast()` missing validation metrics**: D-0 fast loop (every 5 min, scheduler.py) called `execute_signal()` without `local_hour`, `hours_to_peak`, `local_lead`, or `lead_hours`. Caused Buenos Aires 12:02 UTC order with all metrics NULL and uncapped 39% edge. Now computes metrics per city using city-local timezone (same formula as autoexec).
- **`run_d0_fast()` missing INTL gate**: No hours-to-peak gate — INTL cities could place confirmed-outcome orders within 6h of peak. Now enforces `INTL_MIN_HOURS_TO_PEAK`.
- **`run_hrrr_morning()` missing validation metrics**: HRRR morning play (cron 8-12 ET, hrrr_morning.py) called `execute_signal()` without metrics. Now computes per city + enforces INTL gate. Skip reason logged to summary.
- **`run_model_signals()` missing validation metrics**: CLI function (executor.py) called `execute_signal()` without metrics. Now computes once before signal loop. Supports D-0 and D-1 via date delta.
- **`run_tracker_signals()` missing validation metrics**: CLI live-tracker function (executor.py) called `execute_signal()` without metrics or `lead_hours`. Now computes per city + enforces INTL gate.
- **Cleaned up `__import__` hacks**: `run_d0_fast()` used `__import__("zoneinfo")` and `__import__("datetime")` inline. Replaced with proper imports at function scope.

### Files Changed
- `scheduler.py` — `run_d0_fast()`: metrics + INTL gate + proper imports
- `trading/hrrr_morning.py` — `run_hrrr_morning()`: metrics + INTL gate
- `trading/executor.py` — `run_model_signals()`: metrics; `run_tracker_signals()`: metrics + INTL gate

---

## [2026-03-18a] — Timezone Lead Fix, D-2+ Kill, INTL Hours-to-Peak Gate, Validation Metrics

### Trading Logic
- **Fixed timezone lead calculation**: Lead hours now computed using each city's local timezone instead of ET. Prevents mislabeling D-0 as D-1 for international cities placed in evening ET. `get_tradeable_dates()` returns only today + tomorrow (2 dates, not 3).
- **Killed D-2+ trading**: `MAX_LEAD_HOURS` reduced from 48 to 24. D-2+ was net -$2,143 / -9% ROI. Only D-0 and D-1 signals generated. `EDGE_BY_LEAD` and `INTL_EDGE_BY_LEAD` dictionaries cleaned of lead=48 entries.
- **INTL hours-to-peak gate**: International orders blocked when placed < 6h before peak temperature (market already knows the outcome, true INTL D-0 was -55% ROI / -$3,836). US has no gate (profitable even after peak due to lotto edge). Configurable via `config.INTL_MIN_HOURS_TO_PEAK` / `config.US_MIN_HOURS_TO_PEAK`.
- **Validation metrics logged**: Every order now records `local_hour`, `hours_to_peak`, and `local_lead` in `order_log` for post-hoc analysis. Schema auto-migrates.

### Bug Fixes
- **CRITICAL: Live CLOB re-check min_edge**: `executor.py` live CLOB re-check was using `signal.get("min_edge", 0.03)` — hardcoded 3% fallback instead of the per-lead threshold (5-12%). Now uses the `min_edge` function parameter passed from autoexec, falling back to 8% (most conservative).
- **Toronto NWP model**: Removed `ncep_nbm_conus` (US-only CONUS model) from Toronto's NWP model list. Toronto is Canadian — NBM doesn't cover it.
- **US afternoon orders not blocked**: Fixed gate condition from `hours_to_peak < min_htp` to `min_htp > 0 and hours_to_peak < min_htp` — prevents negative hours_to_peak from blocking US orders when US gate is 0.

### V2 Consistency
- **V2 signal_engine**: Removed lead=48 from `MIN_EDGE` and `INTL_MIN_EDGE` dictionaries. Added `lead_hours > 24` early return to skip D-2+ forecasts.
- **V2 model_server**: Updated docstring — `lead_hours: 0, 24` (was `0, 24, 48`).

### Tests
- Updated `test_wave1.py` assertions: `MAX_LEAD_HOURS == 24`, D-2+ lead filtering, `EDGE_BY_LEAD` no longer contains key 48.

### Analysis (see docs/FINDINGS_2026-03-17.md)
- US vs INTL deep dive: US +$30K (65% ROI) vs INTL +$713 (4% ROI)
- True INTL D-0: 26% WR, -55% ROI — orders placed after peak are worthless
- INTL hours-to-peak gate simulation: blocking <6h saves $3,836 with zero impact on profitable trades
- Compounding simulation: 6x profit-taking chosen ($60K trigger, take 50% gains, $111K total value)
- Core strategy (10-50c) performs independently: $19,767 P&L, 91% ROI, PF 2.43

---

## [2026-03-17c] — V2 App Nap Fix + WS Noise Reduction

### V2 Infrastructure
- **Root cause found for V2 stalling bug**: macOS App Nap was suspending the V2 process. The watchdog launched V2 via `subprocess.Popen` — child processes don't inherit launchd App Nap protection. Process state went `SN` (suspended), freezing the entire asyncio event loop (heartbeat, Redis writes, signals).
- **Fix**: Created `com.polymarket.v2.plist` — V2 now managed directly by launchd with `KeepAlive=true` and `ProcessType=Interactive`, same as V1 scheduler. Process state is now `S` (healthy), heartbeat writing, all 21 models + obs keys in Redis.
- **Killed orphan V2 process** (duplicate from prior watchdog restart).

### V2 Model Trainer
- **Fixed London/Seoul model fitting**: `model_trainer.py` created `BayesianTempModel(city=city)` without `use_wu=True`. London/Seoul only had 6 station samples (need 22 for regression). Fixed to use `config.WU_TRAIN_ENABLED`. All 21 cities now fit successfully.

### CLOB Websocket
- **Reduced WS disconnect noise**: Polymarket drops websocket connections every ~10 min (server-side timeout). Downgraded `ConnectionClosedError` from ERROR to DEBUG — these are expected reconnects, not errors. Real errors still log at ERROR with backoff.

---

## [2026-03-17b] — Daily Loss Cap + Dashboard Cleanup

### Risk
- **Daily loss cap**: Changed live from dynamic 8% of equity to flat -$500 for stress testing. Was blocking trades at -$136 (8% of $1,701 wallet); now allows full $500/day drawdown.

### Dashboard
- **Removed `dashboard_live.py`**: Obsolete Dash-based live dashboard (port 8061). Replaced by `polymarket_dashboard.html` + `serve_dashboard.py` (port 8062) — standalone HTML with Data API proxy, no Python dependencies.
- **Updated references** in `dashboard_v2.py` to point to new dashboard.

### Operational
- Scheduler restarted to pick up flat $500 daily loss cap (was running old dynamic code).

---

## [2026-03-17a] — Operational Scripts Update + CLOB Pricing + Bankroll Increase

### Config
- **LIVE_BANKROLL_START**: $3,000 → $4,000 (user deposited ~$1,000 additional capital)

### Operational Scripts — Data API Alignment
All 5 operational scripts updated to reflect Data API as source of truth for live trading:

- **health_check.py**: Added `tp_tracking`, `spread_log`, `live_equity_log` table size checks. New `check_data_api()` section (positions, portfolio value, closed positions, redeemable). New `check_live_positions()` section (equity snapshot freshness, TP tracking, spread log, cancelled orders).
- **health_ops.py**: Added `check_live_trading()` — Data API positions/closed/redeemable, equity snapshot status, live order stats. New tables in TABLE_MINIMUMS. Live trading section in report output.
- **integration_test.py**: Schema checks for `tp_tracking`, `spread_log`, `live_equity_log`. New `test_data_api_connectivity()` (positions, value, closed-positions, field schema). New `test_live_dry_isolation()`. Improved error handling: missing forecast data → WARN not FAIL.
- **code_audit.py**: Fixed Method 3 false positive (skips comments). New `audit_data_api_integration()` — verifies executor, risk, equity, redeem use Data API. New `audit_live_db_patterns()` — flags `create_position()` outside dry-run. Fixed autoexec check to recognize indirect Data API delegation.
- **edge_analysis.py**: New `live_pnl_analysis()` — open/closed positions, unrealized/realized P&L, by-city breakdown from Data API. New `slippage_analysis()` from `spread_log`. Both sections in report output.

### CLOB Live Pricing (from previous session)
- **executor.py**: Live orders now use CLOB `/price?token_id=X&side=BUY` for real neg-risk-aware pricing instead of stale snapshots. Edge re-checked at live price. Fallback to `/midpoint`.

### Test Fixes
- `test_wave1.py::TestTickSizeFallback` — fixed mock to use real temp DB instead of fragile MagicMock chains that broke on dedup check changes.

### Dashboard
- **polymarket_dashboard.html**: Standalone portfolio dashboard on port 8062. City extraction, closed-positions for realized P&L, local proxy with Data API fallback.

### Operational
- V2 process restarted (was SUSPENDED/SN state, obs data stale for 21/21 cities).
- 4 new Polymarket cities detected: Madrid, Milan, Taipei, Warsaw (not yet onboarded).

---

## [2026-03-16s] — Data API as Source of Truth for Live Trading (V1 COMPLETE)

### Architecture Change
- **Live trading now reads from Polymarket Data API** instead of maintaining DB position state. Eliminates the positions/exits/fills/reconcile sync bugs that caused 3 incidents this week (83 phantom exits, $1,659 phantom loss, 8h trading block).
- **Dry-run unchanged** — still uses DB (never touches Polymarket).

### New Files
- `trading/data_api.py` — `DataAPIClient` class wrapping `/positions`, `/closed-positions`, `/value`, `/activity` endpoints. Plus `tp_tracking` table functions for house money TP strategy.
- `dashboard_live.py` — Standalone live trading dashboard on port 8061. Data API as primary source for positions, KPIs, equity. Decoupled from dry-run dashboard.

### Changes Per File
- **executor.py**: Live dedup checks Data API before DB. Live orders write `tp_tracking` instead of `positions` table. Fixed `condition_id` reference before assignment bug (would crash live mode).
- **equity.py**: Live bankroll reads Data API positions for open value. DB fallback on error. Daily loss cap flat $500 (matches dry-run).
- **redeem.py**: Live redeemable discovery via `get_positions(redeemable=True)`. CLOB resolution gate preserved.
- **risk.py**: `monitor_all()` dispatches to `_monitor_live()` (Data API) or `_monitor_dry()` (DB). `can_trade(mode=)` and `check_daily_loss(mode=)` accept mode parameter. Live daily loss from Data API closed positions.
- **autoexec.py**: Live path skips fill tracking and reconciliation (Data API is source of truth).
- **dashboard_v2.py**: Live Trading tab removed (moved to dashboard_live.py). ~500 lines of dead code removed.
- **dashboard_live.py**: KPIs from Data API: Total Portfolio (wallet + positions), Unrealized P&L, Realized P&L (closed positions), Today's P&L, Win Rate, Profit Factor.
- **collectors/db.py**: Added `tp_tracking` table to schema.

### Bug Fixes
- **`condition_id` used before assignment in executor.py** — live dedup would crash with `NameError`. Moved assignment before Data API check.
- **`get_portfolio_value()` parsing** — `/value` endpoint returns `[{user, value}]` list, not a plain dict. Fixed to handle list response.
- **`get_daily_loss()` fix** — Activity feed doesn't carry P&L fields. Switched to closed positions filtered by today's timestamp.
- **Tick size errors**: 47 errors on Mar 16 are historical (09:45–09:46, pre-fix scheduler). Zero tick size errors after fix deployed.

### Tests
- 41 new tests in `test_trading.py` (86 total, up from 45): `TestDataAPIClient` (16), `TestTPTracking` (6), `TestRiskMonitorLive` (9), `TestRiskLimitsMode` (6), `TestEquityDataAPI` (3), daily loss cap test updated.

### Parity Check
- 32 API positions, 8 DB positions (expected divergence — DB no longer tracks live)
- 25 API-only (correct: Data API has all live positions, DB stopped receiving)
- 1 DB-only (Lucknow D+1, not yet on CLOB)
- 7 shared, 1 minor size mismatch (Dallas 48 shares, partial fill)

### Live Portfolio (Data API)
- 32 open positions, $757 position value, $2,087 wallet cash, **$2,844 total portfolio**
- 8 closed positions, realized P&L **-$119.87**
- Cost basis $1,053, unrealized P&L -$296

---

## [2026-03-16r] — Fix Duplicate Exits Blocking All Trading (Root Cause)

### Critical Bug Fix
- **Reconciliation reactivating closed positions** — `reconcile_positions()` blindly set `status='open'` for any position whose tokens still appeared on CLOB, including resolved-but-unredeemed positions. This caused a loop: risk monitor resolves position → reconciliation reactivates it → risk monitor resolves again → duplicate exit record. Every 3-min risk check × every 30-min reconciliation = exponential duplicates.
- **83 phantom exits** inflated daily loss from **$-85** (real) to **$-1,659** (phantom), exceeding both dry ($-500) and live ($-169) caps. Both systems were blocked from trading for ~8 hours.
- **Fix**: `reconcile.py` now skips positions with `status='closed'` — tokens remain on CLOB until CTF redemption, but we don't reactivate them.
- **Cleanup**: Deleted 83 duplicate exit records, restored correct daily P&L.

### Changelog 2026-03-16n Postmortem
- The earlier duplicate exit fix (guard in `record_exit()`) was necessary but insufficient. It prevented re-exiting within the same risk check cycle, but couldn't prevent reconciliation from resetting position status between cycles.

---

## [2026-03-16q] — Fix CTF Redemption Resolution Gate

### Critical Bug Fix
- **CLOB `tokens[].winner` is the only reliable resolution indicator** — previous code used Gamma API `outcomePrices` which is set when outcome is KNOWN but BEFORE UMA Oracle calls `reportPayouts()` on-chain. Redemption txs submitted against pre-resolution markets returned $0 payout (tokens not burned, no-op for neg-risk).
- **Replaced `_check_gamma_resolution()` with `_check_clob_resolution()`** — checks `tokens[].winner == True` AND `closed == True` before submitting redemption.
- **Added Data API `redeemable=true` endpoint** — `_check_data_api_redeemable()` uses proxy wallet address for monitoring, no auth required.
- **Added `no_payout` safety net** — if tx confirms but payout ≤ $0, mark as `no_payout` instead of `confirmed` to prevent double-counting.
- **Key learning**: `redeemPositions()` on unresolved neg-risk conditions is a NO-OP — tokens are NOT burned, returns $0. Safe to call but wastes gas/relayer quota.

### API Reference
- Resolution check: `GET /markets/{conditionId}` → `tokens[].winner`
- Redeemable positions: `GET https://data-api.polymarket.com/positions?user={proxy_wallet}&redeemable=true`
- Portfolio: `GET https://data-api.polymarket.com/positions?user={proxy_wallet}`

---

## [2026-03-16p] — Skip Forecasts on Scheduler Restart

### Bug Fix
- **Open-Meteo rate limiting from restart bursts** — `run_all_once()` fired `collect_forecasts()` on every scheduler restart, sending 201 API requests (21 cities × 10+ models) in a 5-second burst. With 24 restarts on Mar 16 (debugging unified execution), this burned 4,824 extra requests — blowing through 94% of the 10K/day free tier and triggering 682 HTTP 429 errors across 20 minutes.
- **Fix**: `run_all_once()` now skips forecasts by default. The 60-min scheduled cycle picks them up naturally. Pass `--with-forecasts` to force on startup.
- **Budget math**: Normal ops use ~6,400/day (64% of quota). Each restart now costs 0 forecast requests instead of 201.
- **V2 non-issue**: V2 smart polling checks freshness before fetching — no burst on startup by design.

---

## [2026-03-16o] — V2 Signal Engine Noise Filters (P1-P7)

### V2 Improvement
- **P1: Resolved market filter** — skip buckets where market price ≤0.02 or ≥0.98 (already settled)
- **P2: Signal dedup** — emit once per (city, date, bucket, side) per session; re-emit only if market moves >5%
- **P3: Consensus filter** — skip NO bets against >80% market consensus
- **P4: Minimum size/shares** — enforce $1 min size and 5 shares minimum
- **P5: Portfolio + per-city + per-signal budget caps** — track deployed capital, enforce 80% portfolio cap, per-city allocation, per-signal tier cap (T1 25%, T2 30%, T3 35%, T4 50%)
- **P6: Max signals per city-date** — cap at 8 signals per city-date
- **P7: Phantom edge filter** — block signals where model posterior collapsed (our_prob ≈ 0 or 1) producing artificial edge
- **Result**: V2 signals reduced from 93,022/day to 69 (99.9% noise reduction). V1 match rate: 27/67 (40%)
- **Constants added**: `_DEBOUNCE_SECONDS=300`, `_RESOLVED_MKT_FLOOR=0.02`, `_CONSENSUS_THRESHOLD=0.80`, `_MIN_SIZE_USD=1.0`, `_MIN_SHARES=5`, `_MAX_SIGNALS_PER_CITY_DATE=8`, `_MODEL_PROB_FLOOR=0.01`, `_MODEL_PROB_CEIL=0.99`

---

## [2026-03-16n] — Fix Duplicate Exits Inflating Risk Gate

### Critical Bug Fix
- **`record_exit()` allowed duplicate exits on closed positions** — Risk monitor and intraday exit logic re-processed already-closed positions on each 30-min cycle, creating duplicate exit records. No dedup guard existed in `positions.py`.
- **48 duplicate exits** found on Mar 16, inflating daily loss from $-425 to $-1,480 ($904 phantom losses). This falsely blocked the risk gate, preventing all new orders.
- **Fix**: Added status/shares guard in `record_exit()` — refuses to insert exits on positions with `status='closed'` or `shares <= 0.01`. Logs a warning instead.
- **Cleanup**: Removed 48 duplicate exit records, restoring correct daily loss of $-425.23.

---

## [2026-03-16m] — Unified Dry+Live Execution

### Architecture Change
- **Unified `auto_execute_unified()`** replaces separate dry and live scheduler jobs with a single pass that shares model fitting across modes
- **Model cache shared**: BayesianTempModel fitted once per city, reused for both dry and live signal generation (saves ~50% compute per 30-min cycle)
- **Full mode isolation verified**: budget tracking, order dedup, risk gates, and position management are all mode-aware with zero cross-contamination
- **Scheduler**: single `autoexec_unified` job replaces `autoexec` + `autoexec_live` jobs

### Signal Parity Verified
- 114/114 D-0+D-1 signals have identical edges (0.0000% mean difference)
- 80 D-2 signals correctly dry-only (live max_lead_hours=24)
- Zero live-only signals (no budget/dedup leakage)

### Isolation Audit
- **Budget**: dry ($17,708) and live ($834) tracked independently via `_load_deployed_capital(mode=...)`
- **Dedup**: `execute_signal` checks `status IN ('placed','partial','filled')` — dry_run orders invisible to live dedup
- **Risk gates**: Separate `RiskLimits` instances with different daily_loss_cap (-$500 dry, -8% equity live)
- **CLOB failure**: Aborts live execution, dry continues without spread checks

### Key Design
- Execution order: shared steps (fills, reconciliation, redemption, risk monitor) → DRY signals+orders → LIVE signals+orders
- `auto_execute()` accepts `model_cache`, `skip_shared_steps`, `clob_client` params for reuse
- `_audit_unified_orders()` compares dry vs live orders after each run, logs anomalies
- CLI: `python -m trading.autoexec --unified` for manual testing

---

## [2026-03-16l] — Fix Tick Size Default Breaking Live Orders

### Critical Bug Fix
- **Tick size default 0.001 → 0.01** — `_build_and_sign_order()` in `trading/executor.py` used `tick_size = "0.001"` as fallback when `client.get_tick_size()` failed. Most Polymarket weather markets require minimum 0.01. This caused **49 live orders to be rejected** with "invalid tick size (0.001), minimum for the market is 0.01", preventing **$1,881.60** from deploying.
- The `execute_signal()` GTC path (line 421) and `fills.py` repricing (line 460) already had the correct 0.01 fallback — only the FOK market order path was broken.

### Impact Analysis (Mar 15-17)
- **49 orders rejected** across 16 cities — the winning trades that made dry run profitable never executed live
- **Counterfactual Mar 16 P&L (resolved via market prices)**: +$502.20 (6W/4L) on $512 wagered
- Key wins missed: Tel Aviv 19°C YES (+$167), Lucknow 33°C YES (+$132), Lucknow 32°C NO (+$128), Paris 13°C NO (+$52), Tel Aviv 20°C NO (+$69)
- **31 Mar 17 orders still pending** ($1,370 at risk)
- Combined with 44 orders blocked by penny-bid spread check, **93 total orders ($4,330) were prevented** from executing

---

## [2026-03-16k] — Fix V2 International °C Hydration, Equity Fix, Dashboard Positions

### Critical Bug Fix (V2)
- **International °C hydration** — V2 Redis hydration (`_hydrate_forecasts`, `_hydrate_ensemble`, `_hydrate_obs`) was reading `high_f`/`temp_f` for ALL cities. International cities trained on native °C got °F inputs, producing wildly wrong posteriors (London 51.7°F instead of 12.0°C). Fixed: uses `high_c`/`temp_c`/`max_temp_c` for celsius cities, with COALESCE fallback.
- **Total equity double-counting** — `total_equity = wallet_balance + cost_basis` double-counted because wallet already has position costs deducted. Fixed to `wallet_balance + market_value` (queries latest market snapshot prices per position).
- **NO mkt_prob was NOT a bug** — validated that V1 and V2 use identical `mkt_prob = yes_price` logic with `entry_cost = 1 - mkt_prob` for NO side. Previous diagnosis was incorrect.

### Verification
- V1 and V2 model predictions are byte-identical given same inputs (Chicago: 0.000 difference across all buckets)
- London forecast range: 11.2-12.5°C (was 52-54°F before fix)
- Tokyo: 11.1-13.8°C, Seoul: 6.2-11.9°C, Sao Paulo: 27.2-31.5°C — all correct

### Dashboard Enhancement
- **Current Positions table** — added to live trading tab showing Date, City, Side, Bucket, Shares, Entry, Mkt Price, Cost, Mkt Value, P&L per position with totals

---

## [2026-03-16j] — Position Reconciliation Module

### New Feature
- **`trading/reconcile.py`** — CLOB-first position reconciliation. Fetches all trades from Polymarket API, computes real token holdings per asset_id, compares with DB positions, creates/updates/reactivates missing positions. Handles orphans (CLOB position not in DB) and discrepancies (share count mismatch >0.5).
- CLI: `python -m trading.reconcile` (dry run), `python -m trading.reconcile --execute` (fix)

---

## [2026-03-16i] — Fix Phantom Positions Blocking Budget

### Critical Bug Fix
- **Phantom position cleanup** — `check_fills()` GONE branch (order not on CLOB, no trades) cancelled the order but kept the position 'open' with original shares/cost_basis. These phantom positions accumulated over time ($511 across 16 positions), blocking 21% of budget and preventing new orders. Fixed: GONE branch now cancels both `order_log` and `positions` entries.

---

## [2026-03-16h] — Fix Double-Firing Orders on Resolved Markets

### Critical Bug Fix
- **Order dedup against order_log** — `execute_signal()` only checked positions table for dedup. After D-0 market resolution, position was 'closed' so `has_position()` returned False, allowing new orders on already-resolved markets. Added `order_log` check for existing active orders (placed/partial/filled) on same city+date+bucket+side. Cancelled 10 duplicate orders, recovered ~$280 locked capital.

---

## [2026-03-16g] — Live Trading Hardening: Budget, Fills, Repricing

### Critical Bug Fixes
- **Portfolio budget cap across dates** — `_load_deployed_capital` was counting per-date only, so orders on 3-17 and 3-18 each got their own full budget. Now counts ALL unresolved orders globally. Fixes overdeployment past 80% cap.
- **Spread check blocking all NO orders** — NO was treated as SELL but all Polymarket orders are BUY. Fixed: YES/NO/BUY all use buy-side checks.
- **Live budget isolation** — dry-run orders ($5,387) were counting against live budget ($2,400). Added `mode` parameter to isolate dry/live budgets.
- **Negative temp parsing** — regex `(\d+)` missed minus signs. "-11°C or below" parsed as 11 (positive). Fixed with `(-?\d+)`.
- **Double-counting deployed capital** — `positions.cost_basis` and `order_log.size_usd` both counted for the same live order. Fixed with NOT EXISTS dedup.
- **Tick size fallback** — changed from 0.001 to 0.01 (69% of live orders were rejected).
- **Intraday exits not firing for live** — checked `AUTOEXEC_MODE` instead of `LIVE_MODE` env var.
- **spread_log UPDATE syntax** — `UPDATE ... ORDER BY ... LIMIT` not supported in SQLite. Fixed with subquery.

### New Features
- **Market consensus filter** — blocks NO bets when market YES > 80%. Model can't compete with intraday data on high-consensus buckets.
- **2% slippage tolerance** — GTC limit orders price 2% above market to improve fill rate on thin weather markets.
- **Partial fill tracking** — orders with `size_matched > 0` but still LIVE on CLOB tracked as partial. Position shares/cost_basis updated to actual filled amounts. order_log shows placed/partial/filled/cancelled.
- **Fill tracker for open positions** — executor creates positions as 'open' immediately, but order_log stayed 'placed'. Fill tracker now also checks open positions, updating order_log on fill/cancel.
- **Stale order repricing** — GTC limit orders that drift >5% or >3 ticks below best ask are cancelled and re-placed at current price + 2% slippage. Only reprices if signal still has >3% edge at new price. Prevents dead capital on stale orders.

### Timezone Fixes
- **scheduler.py D-0 fast loop** — per-city timezone instead of NYC for international cities
- **bayesian_temp.py NWP staleness** — uses UTC consistently
- **risk.py cooldown** — UTC-aware comparison

---

## [2026-03-16f] — Atmospheric Backfill, XGBoost Decorrelation Achieved (r=0.607)

### Atmospheric Data Backfill
- **`--atmospheric` flag** added to `scripts/backfill_nwp.py` — backfills atmospheric columns (`shortwave_radiation_sum`, `sunshine_hours`, `precip_hours`, `wind_gust_mph`, `et0_mm`) on existing `nwp_forecasts` rows
- **137K / 179K rows updated** (76.5% coverage) across all 21 cities. Remaining 23.5% are temp-only regional models (NBM, HRRR, GraphCast) that don't provide atmospheric parameters.
- Atmospheric features now showing in XGBoost top-15 importance: `wind_gust_mph` (0.0076), `sunshine_hours` (0.0075), `et0_mm` (0.0074), `yesterday_actual` (0.0078)

### XGBoost Decorrelation — Below 0.7 Threshold
- **Error correlation r dropped from 0.726 → 0.607** — below the 0.7 decorrelation threshold. OLS+XGBoost ensemble is now structurally valuable (errors are sufficiently independent).
- **Residual std improved 2.34 → 2.26** — atmospheric features reduce XGBoost prediction uncertainty
- XGBoost raw MAE increased 1.17 → 1.68 due to walk-forward distribution shift (early training dates lack atmospheric data, later dates have it). Expected to stabilize as atmospheric coverage matures.

### Bug Fixes
- **`models_used` attribute** added to `XGBoostTempModel` — backtester compatibility fix. Missing attribute caused `AttributeError` when backtester accessed `model.models_used`.

### Metrics
- XGBoost v3 (atmospheric): 33 features, residual_std=2.26, error correlation r=0.607
- OLS MAE 1.02 vs XGBoost MAE 1.68 (walk-forward, distribution shift expected)
- Decorrelation threshold PASSED (r < 0.7) — ensemble strategy now viable

---

## [2026-03-16e] — Atmospheric Features, Remaining Audit Fixes, Decorrelation Push

### Atmospheric Feature Collection (Decorrelation Strategy)
- **5 new daily parameters** added to `forecast_collector.py`: `shortwave_radiation_sum`, `sunshine_duration`, `precipitation_hours`, `wind_gusts_10m_max`, `et0_fao_evapotranspiration` — fetched from Open-Meteo alongside existing temp/wind/precip
- **DB schema migration** — 5 new columns on `nwp_forecasts`: `shortwave_radiation_sum`, `sunshine_hours`, `precip_hours`, `wind_gust_mph`, `et0_mm`. Migration in `collectors/db.py._migrate()`.
- These features are information dimensions OLS doesn't see -> should decorrelate XGBoost errors from OLS

### XGBoost Feature Engineering Expansion (24 -> 33 features)
- **DB-derived features** (no collection needed, work on existing data):
  - `yesterday_actual` — autoregressive signal from training data. Importance: 0.0068 (top 15)
  - `forecast_revision` — GFS forecast volatility (max - min across fetches per date)
  - `ensemble_spread` — true spread from ensemble_forecasts table (not NWP point forecasts)
- **Atmospheric features** (new collection, NaN until data accumulates):
  - `shortwave_radiation`, `sunshine_hours`, `precip_hours`, `wind_gust_mph`, `et0_mm`, `wind_dir_dominant`
- **H1 fix: GraphCast** — added `gfs_graphcast025` to `NWP_FEATURE_MODELS`. Was collected but excluded from features.

### Remaining Audit Bug Fixes
- **C4 fix: Fragile deserialization** — `load_state()` replaced `model._Booster = booster` (private attribute) with `model.load_model(bytearray(raw_bytes))` (public API). More robust across XGBoost versions.
- **H1 fix: GraphCast in features** — `NWP_FEATURE_MODELS` now includes `gfs_graphcast025`. NaN for international cities (6 US cities only), handled natively by XGBoost.
- **predict_from_db() enhanced** — now loads atmospheric, yesterday's actual (from wu_daily/station_daily), forecast revision, and ensemble spread for single predictions
- **train_xgboost.py updated** — walk-forward and compare functions load all auxiliary data with proper date cutoffs

### Metrics
- XGBoost v2: 33 features, 7611 samples, residual_std=2.34
- Top features: kma_seamless (0.24), ens_mean (0.20), ukmo (0.15), icon (0.11), arpege (0.07)
- yesterday_actual contributing (importance 0.0068) — decorrelation signal working
- Atmospheric features at 0 importance (no historical data yet — will activate with collection)
- Model version bumped to `xgb_v2_*`

---

## [2026-03-16d] — XGBoost Audit, Shadow Logging, Dashboard, Bug Fixes

### Critical Bug Fixes (XGBoost Audit — 4 CRITICAL, 5 HIGH)
- **C1/C2: Walk-forward data leakage** — `wind_precip` loaded without `as_of_date` in both `walk_forward()` and `compare_models()`. Future wind/precip data leaked into evaluation, making walk-forward MAE/RMSE optimistic. Fixed: `wind_precip = wf_model._load_wind_precip(as_of_date=eval_date)` inside each loop iteration.
- **C3: Residual std computed on training data** — `residual_std` in `fit()` was computed on full dataset (train+val), underestimating uncertainty. Result: 1.72° (leaked) → 2.33° (honest, validation-only). Old value would have produced overconfident bucket probabilities and oversized bets. Fixed: compute on `X[eval_mask], y[eval_mask]` only.
- **H3: predict_from_db used wrong lead_hours** — No lead_hours filter in NWP query meant D-0 predictions could silently use D-3 forecasts. Fixed: added `WHERE COALESCE(lead_hours, 0) <= max_lead` filter matching BayesianTempModel behavior.
- **H5: Unknown city encoding silently maps to valid city** — `CITY_ENCODING.get(city, 0)` mapped unknown cities to index 0 (a real city). Fixed: default to -1 (XGBoost treats as distinct split).
- **M1: Misleading "Z" timezone suffix** — `save_state()` formatted ET time with "Z" (UTC) suffix. Fixed: uses `%z` for correct offset.

### Added
- **XGBoost shadow logging** — Every autoexec cycle now runs XGBoost in parallel with OLS (`_run_xgb_shadow()` in `autoexec.py`). XGBoost signals logged to new `xgb_signal_log` table with both XGB and OLS predictions side-by-side. Fire-and-forget: errors never block OLS trading.
- **XGBoost shadow resolution** — `resolve_xgb_shadow()` in `dry_pnl.py` resolves shadow signals against actual temperatures (same WU/station source hierarchy). Wired into autoexec resolution step.
- **Dashboard "OLS vs XGBoost" tab** — New third tab in `dashboard_v2.py` showing: KPI cards (signal count, win rate, hypothetical P&L, agreement %), cumulative P&L chart, per-city breakdown, edge scatter plot (XGB vs OLS), signal disagreement table.
- **XGBoost in operational agents** — Health check reports shadow signal count, freshness, model state. Edge analysis reports XGB shadow win rate, P&L, OLS agreement. Validate tests XGB model load + predict for NYC and London.
- **xgb_signal_log DB table** — 24 columns tracking XGBoost predictions alongside OLS comparisons, with resolution columns for hypothetical P&L tracking.

### Data Cleanup
- **Invalidated 6 Chicago ≥36 YES orders** — All caused by timezone bug. 3 live-placed ($90 exposure), 1 dry-run, 2 errors. Status set to `invalidated_tz_bug`, pnl=0.
- **Corrected P&L figures** — Previous $56K P&L was from buggy formula (payouts minus losses only, not subtracting cost of winning bets). Correct P&L: +$27,474 (52% ROI). Updated all memory files and docs.

### Metrics
- XGBoost residual std: 1.72° (leaked) → 2.33° (honest, validation-only)
- A/B (post-fix): OLS MAE 1.02 vs XGBoost MAE 1.17, error correlation r=0.734
- OLS wins all 21 cities — XGBoost needs atmospheric features (cloud cover, humidity, pressure) to unlock nonlinear advantage
- 58 integration tests pass (55 existing + 3 new XGBoost)
- Audit: CLEAN, Validate: 58/58 PASS, Health: HEALTHY

---

## [2026-03-16c] — Timezone Audit, XGBoost Model B, D-0 Freshness Fix, Global Min Edge

### Critical Bug Fixes
- **Timezone bug in live_tracker.py** — `date(obs_time)` without UTC offset caused Chicago live tracker to include previous-evening UTC observations, inflating `max_so_far` from 31°F to 36°F. Placed 3 bogus $30 YES orders on >=36 bucket ($90 total). Fixed by applying per-city UTC offset to all sources: `date(obs_time, ?) = ?`.
- **Timezone audit — 14 CRITICAL/HIGH bugs fixed** across 12 files: `trading/risk.py`, `trading/executor.py`, `trading/hrrr_morning.py`, `trading/autoexec.py`, `trading/fills.py`, `models/signals.py`, `models/live_tracker.py`, `models/bayesian_temp.py`, `models/xgboost_temp.py`, `models/comparison.py`, `models/decay_curve.py`, `scheduler.py`. All `datetime.now()` converted to `datetime.now(ZoneInfo("America/New_York"))`. All SQL `date(obs_time)` converted to `date(obs_time, offset)`.
- **order_log status tracking** — Added `_update_order_log_status()` to `fills.py`.
- **D-0 forecast freshness** — `predict_from_db()` in `bayesian_temp.py` now prefers freshest `fetch_ts` for D-0 instead of closest lead match. Chicago: 32.6°F → 30.6°F.

### Added
- **Global 3% minimum edge filter** — `MIN_EDGE = 0.03` in `signals.py`.
- **XGBoost Model B** — Full implementation in `models/xgboost_temp.py`. Global model, quantile regression, same interface as BayesianTempModel.
- **macOS App Nap prevention** — `ProcessType=Interactive` + `caffeinate -ims` wrapper.
- **`datetime.utcnow()` cleanup** in `scripts/agents/`.

---

## [2026-03-16b] — International D-0 Edge Hardening, Buenos Aires Demotion, Safety Fixes

### Changed
- **Buenos Aires demoted to T4** (`config.py`) — allocation 6% → 2%, NO-only. NWP models revise D-1→D-0 by 5-9°C; model's D-1 bets are rational at placement but become wrong as forecasts update. -$1,575 P&L.
- **Dallas promoted to T1** (`config.py`) — allocation 7% → 8%. +$10,325 P&L, 28 trades.
- **Allocation redistribution** — London 9%→10%, Paris 9%→10%, Shanghai 8%→9% (absorbed Buenos Aires's 4%).
- **International D-0 min edge raised to 12%** (`autoexec.py`, `v2/signal_engine.py`) — international D-0 was 26% win rate, -$3,597. New `INTL_EDGE_BY_LEAD` table: D-0=12%, D-1=8%, D-2=5%. US D-0 unchanged at 5%.
- **Redis health check** (`scripts/agents/health_ops.py`) — was falsely reporting CRIT because `config.REDIS_URL` doesn't exist in main config.py. Now falls back to `v2/config.py` → `redis://localhost:6379/0`.

### Fixed
- **Live tracker risk bypass** (`autoexec.py`) — live tracker was placed at Step 3c (before risk gate). Moved to Step 4b (after risk gate). Added excluded cities filter and explicit `lead_hours=0`.
- **Live tracker timezone** (`autoexec.py`) — `datetime.now()` → `datetime.now(ZoneInfo(tz_name))` for city-local date. Seoul/Tokyo/Singapore could be on wrong calendar date vs server.
- **Race condition dedup** (`executor.py`) — SELECT-then-INSERT pattern allowed duplicate dry-run orders under concurrent processes. Replaced with partial UNIQUE index on `(market_date, city, bucket, side, status)` + `INSERT OR IGNORE`.
- **Edge clamping overflow** (`signals.py`, `v2/signal_engine.py`) — `clamped_prob = mkt_prob + MAX_EDGE` could exceed 1.0 when `mkt_prob > 0.90`. Added `max(0.001, min(0.999, clamped_prob))` bounds.
- **Stale data cleanup** — deleted 1,940 stale GraphCast/MetNo rows for international cities, 1 Dallas duplicate order, backfilled 72 NULL `lead_hours` values.

### Testing
- Fixed `test_t2_medium_allocation` — Dallas T2→T1 after allocation change
- Fixed `test_min_edge_thresholds` — V2 MIN_EDGE values updated to match new thresholds
- All 422 tests passing

### Operational Checks
- **Audit**: CLEAN (10/10) — zero bugs, zero warnings
- **Validate**: PASS (55/55) — all schema, model, signal, pipeline tests pass
- **Health**: OK — all collectors fresh, scheduler running, Redis confirmed up (523 keys, 86.69MB)
- **Edge Analysis**: EDGE_CONFIRMED — 5-10% sweet spot, MAX_EDGE=0.10 validated

---

## [2026-03-16] — International Lotto NO Filter, Live Pilot Tuning, Dashboard Enhancement

### Added
- **International lotto NO filter** (`signals.py`) — blocks NO bets with entry cost <10¢ on international (°C) cities. 0/7 win rate in dry-run; 1°C bucket consensus is right ~75% of the time, making cheap NOs structurally -EV. US lotto NOs unaffected. Lotto YES, core, and expensive all remain.
- **`_is_international()` helper** (`signals.py`) — checks `config.CITIES[city]["temperature_unit"]` to distinguish US (°F) from international (°C) cities.
- **Live dashboard full detail** (`dashboard_v2.py`) — 11 sections: KPIs, equity curve, P&L by date, P&L by city, city by side, YES/NO breakdown, P&L by lead time, budget allocation, pending orders, all trade details, spread & slippage. All tables sortable. "Awaiting live data..." placeholders when empty.
- **Builder API credential setup** — 3 Keychain entries (`builder_api_key`, `builder_secret`, `builder_passphrase`) for gasless redemption via Polymarket Relayer.

### Changed
- **Live bankroll**: $500 → $3,000 (`LIVE_BANKROLL_START`). Tested $100 first (too small for Kelly sizing), then committed to $3K.
- **Daily loss cap (live)**: 5% → 8% of effective equity ($240 on $3K). Slightly more aggressive for higher capital efficiency.
- **NYC allocation**: 2% → 3% (T4 → T3). Top P&L city (+$16K) despite low bucket accuracy — lotto YES thesis works.
- **Atlanta allocation**: 2% → 1%. 34% hit rate, -$3,308 P&L. Still active for data collection.
- **Launchd plist**: Added `LIVE_MODE=true` to `EnvironmentVariables` for scheduler gating.

### Fixed
- **Dashboard pending count** — was counting blocked/error/skip orders as pending. Added `AND status NOT LIKE 'blocked:%'` etc.
- **CLI bypass** — `--live` flag now routes through `auto_execute_live()` (was using dry mode).
- **Deployed capital query** — `_load_city_deployed_capital()` now counts both `'dry_run'` and `'placed'` statuses.
- **Zero loss cap** — `daily_loss_cap=0.0` was falsy, defaulting to `MAX_DAILY_LOSS`. Fixed: `if daily_loss_cap is not None`.
- **Position cap** — `execute_signal()` now accepts `bankroll` param for live effective bankroll (was always using `DEFAULT_BANKROLL`).
- **Redemption stuck state** — pre-tx logging changed from `"submitted"` to `"queued"` so crashed redemptions get retried.
- **Dashboard logger** — `load_live_portfolio()` called `log.warning()` but `log` was undefined. Added `import logging`.
- **Stale test** — `test_t4_tiny_allocation` referenced NYC as T4 (now T3 after allocation change). Updated to use Atlanta/Singapore.

### Testing
- **10 new tests** (56 total in `test_signals.py`):
  - `TestIsInternational`: 3 tests (US cities, intl cities, unknown city default)
  - `TestIntlLottoNoFilter`: 4 tests (intl lotto NO blocked, intl lotto YES allowed, intl core NO allowed, US lotto NO allowed)
  - `TestGetCityTier`: 1 fix (NYC T4→T3)

---

## [2026-03-15] — Model Improvements, Strategy Tuning, Bug Fixes & Intraday Position Management

### Added
- **Intraday position management (#45)** — wired `generate_intraday_signals()` output to position lookup → exit decision → order execution in `scheduler.py:run_metar_intraday()`. Two exit conditions: YES+truncated (running max above bucket → YES dead), NO+floor with prob>40% (running max in bucket → NO at risk). Dry-run logs exits to `order_log` with `status='intraday_exit'`; live records exits via `PositionManager`. Cooldown set prevents repeated exit attempts on same position. Both in-memory cooldown (per-session) and DB-level dedup (survives restarts).
- **Intraday exit simulation** (`scripts/sim_intraday_exits.py`) — replays hourly station obs for resolved D-0 orders, computes narrowed posterior at each hour, checks exit conditions, compares exit P&L vs hold-to-resolution. Reports by exit reason, city, hour distribution, and full portfolio impact. Results: YES_truncated always +EV (+$423, 14/14 saved), NO_floor net -EV (-$4,058, 4/11 saved). Hold beats exit by $3,634 overall.
- **NO_floor disable flag** (`config.INTRADAY_NO_FLOOR_EXIT = False`) — disables NO_floor exits based on simulation showing they are -EV. YES_truncated exits remain active (provably +EV). Re-enable when more data is available for threshold tuning.
- **WU daily cross-check (#46)** — automated end-of-day comparison between METAR running max and WU daily max. Flags discrepancies >1°F (US) / >0.5°C (international). Logs to new `data_quality_log` table with severity levels (warning/critical). Scheduled at 09:00 UTC (1h after WU collection). Prevents false signals from station data corruption.
- **Dashboard: Model Calibration section** — edge-bin vs actual win-rate bar chart + per-city calibration table (City, N, Win%, Avg Edge, P&L, ROI). 177 resolved orders.
- **Dashboard: Ensemble Delta Calibration section** — bar chart of ensemble sample count per city with threshold line at 30 (green=calibrated, blue=default). Detail table with per-city delta, calibrated status, sigma_base, mean spread, rolling bias D-0/D-1. Status badge shows 1/21 calibrated (only NYC at delta=0.500).
- **V2 heartbeat** (`v2/main.py:_heartbeat_loop()`) — writes ISO timestamp to Redis (`pm:v2:heartbeat`) every 30s. Enables health check to detect stalled V2 processes (previously undetectable — process alive but event loop wedged).
- **V2 task supervisor** (`v2/main.py`) — auto-restarts crashed async tasks with exponential backoff (max 5 retries per task). Previously a single task crash would silently kill V2. Shuts down cleanly if a task exceeds max restarts.
- **Health check: V2 liveness** (`scripts/health_check.py`) — 5 new checks in `check_redis()`:
  - V2 heartbeat age (< 2min OK, 2-10min DEGRADED, > 10min STALE/CRIT)
  - V2 process state detection (running/suspended/zombie via `ps aux` STAT column)
  - Per-city obs data freshness in Redis (21 cities, 2h stale threshold)
  - Redis Streams health (stream counts by type, consumer group pending/lag)
  - Redis memory usage warning (> 100MB)
- **Dashboard: Intraday Position Management section** — status badges (NO_floor DISABLED / YES_truncated ACTIVE), intraday exit log table, 4-scenario exit flag matrix (Both OFF / YES only / NO only / Both ON) with simulated Net EV.
- **Dashboard: Exit Strategy Analysis** — replaced synthetic portfolio sim with TP/SL simulation on actual dry-run orders using real market snapshot price paths. 203 orders, per-trade TP/SL walk-through with tier-aware exits (lotto hold, core SL 30%, expensive SL 50%). Shows TP/SL P&L vs Hold P&L, exit type breakdown, equity curve from actual trading.
- **Dashboard: Profit Factor + Capital Efficiency KPIs** — Profit Factor (gross wins / abs(gross losses)), Capital Efficiency (P&L / total deployed), turnover ratio. Reordered KPI row: Profit Factor → Win Rate → Capital Efficiency → P&L → Portfolio Value → Deployed.
- **Dashboard: All tables sortable** — converted 8 remaining `dbc.Table` instances to `dash_table.DataTable` with `sort_action="native"` (trade detail, pending orders, budget, calibration, delta, intraday exits, city P&L, city+side).
- **Intraday exit P&L enrichment** — `load_intraday_exits()` looks up parent order + latest market snapshot to compute theoretical P&L for unresolved intraday exits.
- **Intraday exit 4-scenario matrix** (`scripts/sim_intraday_exits.py --matrix`) — runs all 4 flag combinations on resolved D-0 orders, prints comparison table. Results: YES only is optimal (+$423), NO_floor is -EV (-$4,058) in all combos.
- **Daily D-0 summary script** (`scripts/daily_summary.py`) — resolved trades, new orders, P&L by city with YES/NO split. Usage: `python -m scripts.daily_summary [--date YYYY-MM-DD]`.
- **Pre-regression bias debiasing** in `bayesian_temp.py` — subtracts per-model per-lead mean bias from NWP forecasts before OLS regression (complements existing post-prediction rolling bias)
- **WU daily collector** (`collectors/wu_collector.py`) — scheduled daily at 08:00 UTC, fetches yesterday's max temp for all 21 cities from Weather Underground API
- **Dashboard auto-refresh** — `dcc.Interval` triggers browser reload every 5 minutes. `app.layout` set to function reference so Dash rebuilds from DB on every page load. Header shows "Updated HH:MM:SS UTC" timestamp.
- **Dashboard YES vs NO KPI cards** — per-side P&L, win rate, and ROI cards in the Dry-Run Portfolio section. Query: `by_side` grouped from `order_log`.
- **Portfolio sim scheduled daily** (`scheduler.py:run_portfolio_sim()`) — runs at 09:30 UTC (after WU collection at 08:00 and cross-check at 09:00). Dashboard auto-refreshes to pick up new sim results.
- **Finding: Intraday budget bypass** — intraday position management can place counter-orders (e.g., NO after exiting YES) without going through per-city budget check in `autoexec.py`. Miami Mar 15: $460 > $400 cap (+15%). Minor edge case; will be addressed in V2 risk gate (#33).
- **Portfolio simulator** (`scripts/portfolio_sim.py`) — full portfolio sim with constraints (bankroll, exposure, per-city budgets), TP/SL exits, binary resolution, and comprehensive reporting
- **NWP backfill script** (`scripts/backfill_nwp.py`) — Historical Forecast API + Previous Runs API (92-day lookback, per-lead D-0/D-1/D-2/D-3)
- **WU outlier cleaner** (`scripts/clean_wu_outliers.py`) — detects WU vs station_daily disagreements >10°F, cross-references NWP consensus, removes bad entries
- **MODEL_COVERAGE_OVERRIDES** in `bayesian_temp.py` — per-model coverage threshold (HRRR at 50% vs default 75%)

### Changed
- **NWP model count**: US cities expanded from 3-5 models to 10-11 models (added ICON, GEM, UKMO, JMA, KMA, CMA, Arpege via backfill)
- **MAX_EDGE**: reduced from 0.40 to 0.10 in `signals.py`, `compare_signals.py`, `portfolio_sim.py` — model overconfident above 10%, 5-10% edge is the sweet spot
- **T4 YES disabled**: `yes_factor=0.0` for T4 cities (NYC, Atlanta, Seattle) — 0% YES win rate in backtest
- **Backtester MAE display**: removed stale `mae * 5/9` conversion for international cities (errors already in native °C)
- **WU collector added to scheduler** (`scheduler.py`) — cron job at 08:00 UTC
- **Health check: V2 liveness** — 5 new checks: heartbeat age (OK/DEGRADED/STALE), process state (running/suspended/zombie), per-city obs freshness, Redis Streams consumer lag, memory usage.

### Fixed
- **Dashboard stale data** — `app.layout = build_layout()` (static call) replaced with `app.layout = build_layout` (function reference). Old approach cached data at startup; new approach reloads from DB on every page view.
- **CRITICAL: Autoexec placing 0 orders** — three bugs in the executor pipeline silently killed all order placement from main autoexec. Only the D-0 fast loop (live_tracker path) was placing orders (4/day). After fixes: 12 orders per run, all 21 cities covered across runs.
  - **Bug 1: `get_tick_size` PolyApiException not caught** (`executor.py:347-349`) — `except (ValueError, KeyError, AttributeError)` didn't catch `PolyApiException` from CLOB API when market returns 404 for tick_size. Exception propagated up, killing the entire order for that signal. Fixed: broadened to `except Exception:` with fallback to `tick_size=0.001`.
  - **Bug 2: `OrderBookSummary` object treated as dict** (`executor.py:202-206`) — `client.get_order_book()` returns an `OrderBookSummary` dataclass, not a dict. Code used `book.get("bids", [])` and `bids[0]["price"]` which both fail with `AttributeError`. Fixed: changed to `book.bids or []` and `bids[0].price` (attribute access). Full CLOB client return type audit confirmed all other methods (`post_order`, `get_price`, `get_orders`, `get_trades`, `cancel_all`) return dicts — only `get_order_book` returns a dataclass.
- **WU data outliers**: removed 3 bad WU entries (2026-03-08: KORD, KDAL, KLGA — partial-day API errors giving wrong max temps)
- **Ensemble collector crash**: `sqlite3.OperationalError: database is locked` killed the APScheduler job. Added `sqlite3.OperationalError` to exception handlers in ensemble, market, and station collectors. Increased `busy_timeout` from 5s to 30s.
- **Buenos Aires °F unit bug**: order 5329 resolved with `actual_temp=81.9°F` instead of `29.0°C`. Root cause: autoexec resolved before WU data was available, fell back to station_daily °F. Re-resolved 15 orders from 2026-03-14 against WU data. Atlanta NO 76-77 outcome flipped (78→77°F).
- **14 orders missing `resolution_source`**: All 2026-03-14 orders now properly attributed to `wu_daily`.
- **Equity curve flat line** (`dashboard_v2.py`) — backtest data covers Dec 14 - Mar 14 but actual trading starts Mar 6. Equity curve showed flat $10K for 3 months. Fixed: filter to first active trading day before rendering.

### Fixed (late)
- **Intraday exit P&L bug**: EXIT_NO side check used `side == "NO"` but exit orders have side `EXIT_NO`. Fixed: `"NO" in exit_side`. Seoul P&L corrected from +$79,720 to -$200.
- **Dash DataTable format error**: `$+,.0f` format specifier not supported by Dash. Removed `+` prefix from all 6 format specifiers.

### Changed (late)
- **Dashboard rebuilt** (`dashboard_v2.py`) — replaced synthetic portfolio sim (from `sim_runs`/`sim_trades` DB tables) with exit strategy analysis computed from actual dry-run orders + real market snapshot price paths. Single source of truth for all P&L analysis. Added equity curve, tier/lead breakdowns, pending orders view.
- **Dashboard live reload** — data now reloads on every page view (was cached at startup, showed stale counts)
- **Dashboard: sortable city table** — `DataTable` with native sort on City, Tier, Trades, Win%, Wagered, P&L, ROI. Color-coded P&L/ROI (green/red).
- **Dashboard: city toggle chart** — dropdown filter for per-city cumulative P&L over time (TP/SL vs Hold + daily P&L bars). Useful for isolating per-city performance (e.g., Atlanta pre/post T4 NO-only policy).
- **Dashboard: equity curve anchor** — starts at $10K on Mar 5 (capital deployment start) instead of floating from first active trading day.
- **Portfolio sim `save_to_db()`** — persists sim results to 3 DB tables for dashboard consumption
- **Loop budget unified at 80%** (`autoexec.py:324`) — was 50% dry / 25% live. Old live budget ($2.5K) only covered 3 cities per 30-min run = 3.5 hours for all 21 cities. Now matches `MAX_PORTFOLIO_EXPOSURE` so all cities fire in a single run. Dry-run stress tests this; tune down for live if needed.
- **Tier-aware per-signal budget caps** (`signals.py:452-468`) — prevents a single signal from eating the entire per-city budget. Per-signal max is a fraction of city budget based on tier: T1 25% (→4 signals), T2 30% (→3), T3 35% (→3), T4 50% (→2). Result: 117 orders across 20 cities (was 4 orders across 3 cities before all fixes).
- **Dry-run/live code path parity** — full audit confirmed budget, sizing, and risk logic are identical between modes. Only intentional differences remain: spread check (non-blocking in dry), CLOB posting (live only), position creation (live only).

### Testing (late)
- **31 new tests** (115 total, all passing) covering bugs and features in this session:
  - `_check_exit_condition()`: YES truncated, YES not truncated, YES floor, NO floor high/low/boundary prob, NO not floor, NO truncated, NO floor disabled by config (9 tests)
  - `_manage_dryrun_exits()`: YES truncated logs exit, no exit when no condition, cooldown prevents duplicate, NO floor high prob exits (4 tests)
  - `run_wu_cross_check()`: no discrepancy within threshold, discrepancy flagged as critical (2 tests)
- **Previous 16 tests** covering executor/signal bugs:
  - `check_spread()`: empty/None bids/asks, both empty (blocked), API exception, string price conversion (6 tests)
  - `TestTickSizeFallback`: exception → fallback to 0.001, order still completes (1 test)
  - `TestGetCityTier`: T1/T2/T3/T4 classification, unknown city default (5 tests)
  - `TestTierSignalCap`: T1 25% cap (4 signals), T4 50% cap (2 signals), small signals untouched, mid-budget exhaustion (4 tests)

### Results (post-changes)
- **Portfolio sim**: +$36,439 P&L (+364% ROI), 7.4% max drawdown, Sharpe 12.38
- **US MAE improvements**: Chicago 3.16→1.28°F (-59%), Dallas 2.97→1.15°F (-61%), NYC 2.48→1.87°F (-25%)
- **TP/SL beats Hold by $3,955** (was losing to Hold before)
- **Dry-run P&L**: $24,382 → $25,686 after re-resolution (+$1,303)

---

## [2026-03-14] — Intraday Posterior, Agents, Station Fixes

### Added
- **Intraday posterior narrowing** — METAR-based live temperature tracking for D-0 position management (not signal generation)
- **Operational agents** (`scripts/agents/`) — health_ops, code_audit, edge_analysis, integration_test with Claude Code slash commands
- **Agent runner** (`scripts/agents/runner.py`) — run all/specific agents with `--json` and `--resolve` flags
- **Order health check** in `scripts/health_check.py` — validates order_log integrity
- **Resolution station reference doc** (`docs/STATIONS.md`)

### Changed
- **V2 architecture** (`docs/ARCHITECTURE_V2.md`) — async collectors, smart polling, OMS design
- **Dashboard** (`dashboard_v2.py`) — removed buggy intraday data display, added portfolio + exit strategy views

### Fixed
- **3 station mismatches** — corrected ICAO station codes for cities where resolution source didn't match Polymarket
- **Exposure tracking** — per-date + per-city-date tracking with per-city fairness budgets

---

## [2026-03-12] — Exit Strategy, Bankroll Centralization, Native Celsius

### Added
- **Exit strategy dashboard** in `dashboard_v2.py` — TP/SL simulation with tier-based rules (lotto/core/expensive)
- **Native °C pipeline** — international cities collect, store, model, and predict in native °C (no more °F→°C→°F roundtrip)
- **Parallel `_c` columns** in DB (`high_c`, `low_c`, `max_temp_c`) — collectors dual-write °C native + °F backward compat

### Changed
- **BANKROLL centralized** in `config.py` ($10K) — imported by dashboard, backtester, executor, risk
- **Tier thresholds**: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3% (canonical in `signals.py:_get_city_tier()`)
- **MAX_PORTFOLIO_EXPOSURE**: set to 80% (was 40%)
- **`parse_bucket_boundaries()`** returns native units (°F for US, °C for intl) — no conversion needed

---

## [2026-03-10] — Multi-City Expansion, CI/CD, Architecture

### Added
- **21-city expansion** — added 15 international cities (London, Paris, Tokyo, Seoul, etc.)
- **Regional NWP models** — ICON, GEM, UKMO, JMA, KMA, CMA, Arpege for all cities
- **Per-lead model fitting** — dedicated OLS regression for D-0 (with HRRR+GraphCast) and D-1 (with HRRR)
- **GraphCast** (`gfs_graphcast025`) — AI weather model for 6 US cities, D-0 only
- **Multi-city live tracker** (`models/live_tracker.py`) — real-time tracking across all cities
- **Backtester** (`scripts/backtester.py`) — walk-forward backtest with DB storage
- **Market history backfill** (`scripts/backfill_market_history.py`) — fetch resolved events from Gamma API
- **Dry-run P&L tracker** (`trading/dry_pnl.py`) — track paper trading performance
- **Auto-resolve** dry-run orders in autoexec loop
- **CI/CD** — pre-commit hooks, lint fixes, codebase formatting
- **V1 & V2 architecture docs**

### Changed
- **Market snapshot interval**: bumped to every 10 minutes
- **Sizing**: Half-Kelly with tier-based caps (lotto 3%, core 8%, expensive 6%)
- **D-0 fast loop** — aggressive sizing for same-day signals

---

## [2026-03-09] — Trading Infrastructure

### Added
- **Executor** (`trading/executor.py`) — signal generation → order placement pipeline
- **Autoexec** (`trading/autoexec.py`) — automated execution loop
- **Risk manager** (`trading/risk.py`) — exposure limits, daily loss cap, position limits
- **Position tracker** (`trading/positions.py`) — track open positions
- **Fills tracker** (`trading/fills.py`) — track order fills
- **HRRR morning strategy** (`trading/hrrr_morning.py`) — early D-0 signals from HRRR model

---

## [2026-03-06] — Foundation

### Added
- **Data pipeline** — forecast collector, ensemble collector, station collector, market collector
- **Scheduler** (`scheduler.py`) — APScheduler with cron jobs for all collectors
- **Bayesian temperature model** (`models/bayesian_temp.py`) — OLS regression on NWP ensemble
- **Signal generator** (`models/signals.py`) — edge calculation, bucket probability, sizing
- **Config** (`config.py`) — city definitions, allocations, API keys, model parameters
- **Health check** (`scripts/health_check.py`) — pipeline freshness monitoring
- **Backfill scripts** — historical data population
- **SQLite database** — `weather_trading.db` as canonical store
- **Launchd service** — `com.polymarket.weather.plist` with KeepAlive=true
