# Current TODO

> Last updated: 2026-05-22
> Scope: current operating queue only. Historical wave backlog was moved to `docs/archive/TODO_LEGACY_2026-04-23.md`.
> Runtime impact: none.

---

## Source Of Truth

| Area | Current Document |
|---|---|
| V3 architecture | `docs/ARCHITECTURE_V3.md` |
| V3 implementation phases | `docs/REFACTOR_GUIDE.md` |
| Current V2 live architecture | `docs/ARCHITECTURE_V2.md` |
| Current PF/model promotion plan | `docs/PF_1_5_MODEL_ONBOARDING.md` |
| NO-only live roster + D1/D2 routing + risk gates | `docs/STORIES.md` |
| Restart / post-reset operations | `docs/POST_RESTART_RUNBOOK.md` |
| Canonical ops commands | `docs/OPS_COMMANDS.md` |
| V3 resilience | `docs/V3_RESILIENCE_RUNBOOK.md` |
| V3 Valkey hot cache | `docs/V3_HOT_CACHE_CONTRACT.md` |
| V3 Postgres approval | `docs/V3_POSTGRES_APPROVAL.md` |
| V3 model governance | `docs/V3_MODEL_GOVERNANCE.md` |
| V3 model observatory dashboard | `docs/V3_MODEL_OBSERVATORY.md` |
| V3 training/backtest | `docs/V3_TRAINING_BACKTEST_PLAN.md` |
| V3 Phase 0 implementation plan | `docs/V3_PHASE0_IMPLEMENTATION_PLAN.md` |
| V3 Phase 0 contract freeze | `docs/V3_PHASE0_CONTRACT_FREEZE.md` |
| V3 Phase 1 implementation plan | `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md` |
| Wallet intelligence sidecar | `docs/STORIES.md` Stories WI-1/WI-2 and `scripts/sync_wallet_intelligence.py` |
| Recurring analytics catalog | `docs/RECURRING_ANALYTICS.md` |
| Script/report cleanup policy | `docs/SCRIPT_REPORT_CLEANUP.md` |
| Active implementation log | `docs/STORIES.md` |

---

## Immediate Queue Before V3 Implementation

| Priority | Item | Done When | Status |
|---|---|---|---|
| 1 | Finish NO-only live roster + D1/D2 risk-gate rollout validation | Story NR-6 validators, exact-policy replay, frozen-live observation, capped-live reconcile, NRT-1 gates, and daily NO Gate Analytics are complete | Restart complete; NRT-1 gates are live. Continue policy watch for 0 accepted/filled unauthorized YES, 0 accepted/filled D0 outside the approved D0 XGB running-max sleeve, 0 D1 `70-85c`, 0 live NO `85c+`, 0 D2 below 10% edge, and 0 duplicate same-key BUYs. |
| 2 | Set probation readiness env during rollout | `V2_LIVE_PROBATION_READY_CITIES` is explicitly set for Lagos, Guangzhou, and Kuala Lumpur only after the rollout checklist accepts them | Readiness checker passes for all three cities; env gate remains fail-closed by default |
| 3 | Run NO-only risk-gate watch and two-week D1/D2 monitor | Zero accepted/filled unauthorized YES BUYs, zero accepted/filled D0 BUYs outside the approved D0 XGB running-max sleeve, zero accepted/filled D1 `70-85c` NO BUYs, zero accepted/filled live NO `85c+`, zero accepted D2 NO below 10% edge, capped XGB D1 NO accepted/rejected counts visible, clean CLOB/DB reconcile, and daily live PF/reject telemetry reported | Active in Story NR-6 and NRT-1; continue daily monitoring and add the NO Gate Analytics bundle below. |
| 4 | Patch stale Strategy G / XGB-primary language in `ARCHITECTURE_V2.md` | V2 doc no longer contradicts OLS live anchor, capped D1 XGB live routing, exact-D0 XGB live routing, and remaining XGB shadow posture | Done |
| 5 | Add `docs/README.md` source-of-truth index | New contributors know which docs are current vs archived | Done |
| 6 | Run a docs link/stale-term sanity pass | Active docs do not point to moved strategy/Wave 9 files except as archive references | Done |
| 7 | Finish CLOB V2 cutover sign-off | Focused tests, V2 validators, post-restart health, manual BUY/cancel proof, scoped BUY proof, tracked SELL proof, and monitoring/runbook updates are complete | Done; monitor in `docs/STORIES.md` |
| 8 | Freeze V2 contract for V3 Phase 0 | Live product, data sources, DBs, Redis keys, OMS boundaries, and evidence artifacts are listed | Done; freeze doc and snapshot committed: `reports/v3_contract_snapshot_20260430_055713.json`. |
| 9 | Start V3 Phase 1 | `weather_quant/` package skeleton, core types, ids, time/temp utilities, and no-side-effect import smoke | Stories planned in `docs/STORIES.md`; implementation plan ready in `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md`. |
| 10 | Design replacement drawdown/exposure control after clean live data matures | Enough clean D0/D1/D2 live samples exist to evaluate drawdown, source, side, city, and concentration behavior | Old V2 daily-loss cap is disabled for data collection; do not re-enable it unchanged. Use recurring analytics to design a better control. |

---

## Operating Watch List

Primary recurring analytics commands and report locations now live in `docs/RECURRING_ANALYTICS.md`. Keep this watch list focused on active rollout exceptions and escalation notes.

| Cadence | Check | Source |
|---|---|---|
| Each signal cycle during first day after any NO-policy restart | Confirm 0 accepted/filled unauthorized YES BUYs, 0 accepted/filled D0 BUYs outside the approved D0 XGB running-max sleeve, 0 accepted/filled D1 `70-85c` NO BUYs, 0 accepted/filled live NO `85c+`, 0 accepted D2 NO below 10% edge, 0 duplicate active same-key BUYs, and capped-XGB counts visible | `docs/STORIES.md` Story NR-6/NRT-1 and `scripts.validate_v2_execution` |
| Daily | V2 ops health bundle: health, post-reset gate after any restart, collector freshness, CLOB/live reconcile, wallet drift, and TP SELL chain | `docs/POST_RESTART_RUNBOOK.md`, `python -m scripts.validate_v2_execution --hours 24`, `python -m scripts.reconcile_live --fills` |
| Daily and after restart | Canonical operator command bundle for `/health`, `/validate`, `/edge-analysis`, `/post-reset`, and `/new-market` | `docs/OPS_COMMANDS.md`; use its `What | Why | How` summary format and prefer May 21 or May 22 for clean D0 XGB PF review |
| Daily | Live PF and policy telemetry: PF, dry/live gap, reject reasons, same-key cap pressure, TP chain, XGB capped-live counts, and XGB D0/D1/D2 shadow coverage | `scripts.validate_v2_execution`, dashboard ops panels, `scripts.monitor_d1_d2_no_live` |
| Daily for first 7 shadow days, then weekly if stable | D1 YES lotto shadow sleeve review: review dry/shadow PF/PnL, OLS vs XGB, overlap/disagreement, simulated fill/cancel behavior, duplicate-key rejects, cap usage, and city/source concentration | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h` |
| On demand | D1 YES lotto paused-live audit: confirm no unexpected live D1 YES BUYs, inspect legacy fills/cancels, and verify working live orders are not reposted | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h`; dashboard D1 YES lotto panel |
| Every 30 minutes during D0 XGB rollout, daily after stable | D0 XGB live order-health: hash-only working rows, sent-without-CLOB rows, DB rows with CLOB IDs, ghost-blocked duplicates/opposing rejects, deterministic CLOB rejects, hard 5-share floor misses, and post-restart fills | `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2`; red if `sent_without_clob_id_count > 0` for two checks, `ghost_blocked_duplicate_count > 0`, `ghost_blocked_opposing_count > 0`, `below_min_shares_count > 0`, `accepted_below_min_share_count > 0`, or `db_clob_id_working_count == 0` while new D0 XGB signals are firing |
| Daily for first 7 live days, then weekly if stable | D0 XGB running-max review: exact-D0 violations, PF, ROI/PnL, order/fill/reject/cancel/working counts, side split, price tier, edge bucket, city, source freshness, execution stage, lineage gaps, model variant counts, configured min-share floor, and confirmed-vs-hash-only working health | `/api/d0-xgb-running-max-metrics?mode=live&hours=24`; `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24`; green requires `below_min_shares_count == 0` and `accepted_below_min_share_count == 0` |
| Daily after WU settlements update for next clean data window | D0 XGB timestamp/source alignment: latest-key shadow vs linked signal-time vs live-fill PF, source PF, source age, side, tier, edge bucket, city, local hour, and hours-to-peak | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_timestamp_alignment_daily`; decide whether `nws_latest` should stay downgraded, become blocked, or recover; decide whether METAR/IEM should become the default D0 running-max fallback where WU intraday is unavailable |
| Daily during D0 XGB rollout, then after exchange/schema incidents | D0 XGB ghost-order reconciliation: hash-only working rows, missing CLOB orders, recovered CLOB ids, and rows marked terminal | Dry-run first: `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20`; apply only after review in bounded batches: `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --apply --limit 20` |
| Daily for 2 weeks after NO risk-gate update, then weekly | NO Gate Analytics: D1 vs D2 NO live performance, open NO exposure by lead/band, rejected-by-policy outcome replay, D2 OLS with/without XGB confirmation replay, and XGB shadow coverage/missingness | `python -m scripts.build_no_gate_analytics --window tightened_gates --output-dir reports` |
| Weekly | Simple D1/D2 roster review: use the May 5 tightened-gates window for city shuffles; compare current live roster vs all-city candidates, city winners/losers, tier, edge bucket, lead-hour uplift, and resolved-date count | `python -m scripts.build_no_gate_analytics --window tightened_gates --output-dir reports`; use the weekly NO Gate Analytics rollup; no separate script needed unless this becomes too manual |
| Weekly | NO calibration and XGB promotion review: bucket-hit calibration by price band, XGB disagreement audit, D2 XGB-confirmation promotion decision, and PF >= 1.5 sleeve check | `docs/XGB_RECURRING_ANALYTICS.md`, `docs/PF_1_5_MODEL_ONBOARDING.md`, NO Gate Analytics weekly rollup |
| During active rollout window | D1/D2 NO live rollout monitor: accepted/rejected D1/D2 BUYs, off-roster/unauthorized-YES/non-D0-XGB D0 violations, blocked-band violations, same-key groups, exposure by city/lead, reject reasons, and `$2,200` cap usage | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` |
| Daily for 2 weeks after D2 live promotion or gate change | D1/D2 rollout success criteria: D2 config on, reviewed roster cardinality, `$2,200` total budget split `$1,100`/`$1,100`, zero policy violations, zero same-key over-cap groups, exposure within cap, reject telemetry present | `python -m scripts.check_d1_d2_success_criteria --hours 24` |
| Each signal cycle during passive pilot | NO empty-book passive pilot: open orders, open notional, fills/cancels, cap usage, stale-order cleanup, and whether zero fired means no qualifying candidate vs. a gated candidate | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` |
| Daily for first 7 pilot days, then weekly | Passive pilot recurring analytics: candidate funnel, fill/cancel/timeout mix, realized and unrealized P&L, adverse selection by lead/city/bucket/edge band, and comparison against skipped `algo_skip: empty_book` candidates | Save summary to `reports/no_empty_book_passive_YYYYMMDD.md` until a dedicated report script exists |
| Weekly | Same-key OLS/XGB recurring artifact | `docs/XGB_RECURRING_ANALYTICS.md` |
| Weekly | PF >= 1.5 model/sleeve governance | `docs/PF_1_5_MODEL_ONBOARDING.md` |
| Ad hoc after CLOB/schema/exchange changes | Legacy CLOB cutover proof, Story 23 validation, and V1/V2 parity diagnostics | Completed cutover checks should not stay daily; use `python -m scripts.validate_v1_v2 --diagnostic-parity` only when investigating parity regressions |
| Before V3 live canary | Recovery gate, Valkey contract, Postgres approval, shadow evidence | `docs/ARCHITECTURE_V3.md` and V3 contract docs |

---

## D1/D2 NO Live Roster Rollout

Purpose: run the approved aggressive D2+D1 NO strategy live now, using separate lead-specific reviewed city sleeves and explicit monitoring instead of a D2 shadow phase.

### Launch Scope

| Sleeve | Lead | Cities | Budget Target | Main Gates |
|---|---:|---|---:|---|
| D1 NO | 24h | Karachi, Seattle, Paris, San Francisco, Miami, Shenzhen, Madrid, Toronto, Tokyo, Warsaw, Shanghai, Mexico City, NYC, Istanbul, Houston | $1,100 | NO only, D1 roster, OLS needs XGB confirmation, block NO `70-85c` and global `85c+`, min edge 8%; expanded to live-ready top-15 for utilization, keep sizing conservative until 6+ resolved dates confirm |
| D2 NO | 48h | Istanbul, Warsaw, Hong Kong, Busan, Chengdu, Moscow, Austin, Helsinki, Wuhan, Buenos Aires | $1,100 | NO only, D2 roster, D2 live enabled, min edge 10%, global `85c+` block, optional D2 OLS XGB confirmation defaults off; roster already updated, wait for more settled evidence before more swaps |
| Passive NO empty-book pilot | 24h/48h | Same D1/D2 rosters | $200 max open pilot notional | NO only, OLS only, empty book, min edge 15%, 25% size, $25/order max, 120s TTL |

### Required Commands

| Cadence | Command | Pass Condition |
|---|---|---|
| After each signal cycle for first 3 days after restart/gate change | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` | Exit 0; no accepted policy violations; no same-key over-cap groups |
| Daily for 2 weeks | `python -m scripts.check_d1_d2_success_criteria --hours 24` | Overall pass is true |
| Daily ops bundle | `python -m scripts.health_check --post-restart`; `python -m scripts.post_restart_gate --json`; `python -m scripts.validate_v2_execution --hours 24`; `python -m scripts.reconcile_live --fills` | No hard failures; warnings reviewed |
| Daily for 2 weeks after NRT-1, then weekly | NO Gate Analytics bundle | D1/D2 NO live PF, open MtM, rejected-policy replay, XGB shadow coverage, and D2 XGB-confirmation counterfactual are reviewed |
| Weekly evidence refresh | NO calibration and D1/D2 replay/report artifact | D1 expanded top-15 and D2 top-10 sleeves remain above PF 1.5 before any D2 expansion, D2 XGB-confirmation promotion, or further roster swaps; no D1 sizing increase until 6+ resolved dates |

### Recurring NO Gate Analytics

Purpose: make the new NO risk gates measurable without turning every slice into a separate daily task. Produce one daily report while the D1/D2 rollout is hot, then one weekly decision review once behavior stabilizes.

| Frequency | Analysis | Required Slices | Decision Use |
|---|---|---|---|
| Daily for 2 weeks after NRT-1, then weekly | NO Gate Analytics bundle | D1 vs D2 NO live PF, realized P&L, open MtM, exposure, reject reasons, same-key cap pressure, and live/dry gap | Decide whether the tightened D2 edge and `85c+` block are reducing weak exposure without killing all opportunity |
| Daily until XGB shadow coverage is stable, then weekly | D2 OLS with vs. without XGB confirmation | Routed D2 OLS rows, same-key XGB-confirmed rows, XGB-disagree rows, missing-XGB rows, realized/settled outcome where available | Keep D2 XGB confirmation report-only until it clearly filters losers and preserves enough winners |
| Daily | Rejected-by-policy outcome replay | `live_no_85c_plus_block`, `d2_no_edge_below_min`, `live_no_missing_price`, `live_no_missing_edge`, `d2_ols_xgb_confirmation_missing` when enabled, plus D1 `70-85c` block | Verify that blocked candidates remain analyzable and that rejected slices would not have helped live PF |
| Daily | XGB shadow coverage and missingness | Coverage by city/date/lead/bucket/side, missing forecast/market causes, D0/D1/D2 split, exact same-key availability | Decide whether XGB is auditable enough to become a hard D2 gate |
| Weekly | Simple D1/D2 roster review | May 5 tightened-gates replay: current live roster vs all-city candidates, top/bottom cities, uplift by tier, edge bucket, lead hour, and resolved-date count | Keep the updated D2 roster unless the May 5-window evidence contradicts it; keep D1 size conservative until 6+ resolved dates and only promote/demote when city and segment evidence agree |
| Weekly | NO calibration by price band | YES bucket-hit rate vs model probability for `<50c`, `50-70c`, `70-85c`, `85c+`, split D1/D2 and city tier | Detect ongoing NO overconfidence and tune price-band blocks or min edge |
| Weekly | XGB disagreement audit and promotion review | OLS-only winners/losers, XGB-confirmed winners/losers, XGB-disagree winners/losers, missing-XGB causes, sample size | Decide whether to enable `V2_D2_NO_REQUIRE_XGB_CONFIRM=true`, keep it report-only, or adjust the shadow data capture first |

### Recurring Analytics Load Review

Keep recurring work grouped by operator question, not by every metric. Active rollout checks may temporarily exceed the steady-state target; collapse them back once the rollout is stable. The steady-state target is three daily bundles plus the active strategy-specific rollout checks, then two weekly reviews:

| Keep / Change | Item | Reason |
|---|---|---|
| Keep daily | V2 ops health bundle | Safety and production correctness; this is the live system heartbeat. |
| Keep daily during rollout, then weekly | NO Gate Analytics bundle | Directly tied to new live risk gates and D2 promotion decisions. |
| Keep every 30 minutes during D0 XGB rollout, then daily | D0 XGB order-health bundle | Live D0 XGB can fire while CLOB health is broken; this is the fastest way to catch hash-only blockers and confirmed-fill failures. |
| Keep daily as one report | Wallet intelligence report | Research-only; `wallet_594e`, `original_friend`, and `wallet_a49b` should be report sections, not separate operator tasks. |
| Keep weekly | NO calibration/XGB promotion review | Weekly is enough for resolved evidence and avoids overreacting to tiny samples. |
| Keep weekly | PF >= 1.5 governance | Promotion/retirement gate for sleeves and models. |
| Demote to ad hoc | CLOB cutover 3-day checks, Story 23 cutover proof, legacy V1/V2 parity | Cutover is signed off; run only after exchange/schema changes or when diagnostics suggest a regression. |
| Retire when pilot ends | Passive pilot recurring analytics | Keep only while `passive_no_empty_book` is active; remove once promoted, paused, or retired. |

### Passive NO Empty-Book Pilot

Purpose: test whether strong NO candidates that previously rejected with `algo_skip: empty_book` can fill as small maker orders without creating stale-order or adverse-selection risk.

| Setting | Value |
|---|---:|
| Feature flag | `V2_NO_EMPTY_BOOK_PASSIVE_ENABLED=true` |
| Algo tag | `passive_no_empty_book` |
| Minimum edge | `15%` absolute edge |
| Size multiplier | `25%` normal size |
| Per-order max | `$25` |
| Open pilot cap | `10` orders / `$200` notional |
| TTL | `120s` |

Promotion requires clean cap behavior, no unexpected CLOB post errors, no stale open pilot orders beyond TTL, and positive realized/MtM evidence after enough fills. Until then, this pilot should not be scaled into the main `$2,200` D1/D2 sleeve.

#### Zero-Fire Watch

No passive pilot order immediately after restart is expected until a live OLS D1/D2 NO signal is inside the approved roster, passes policy/risk gates, has an empty live book, and has at least `15%` absolute edge. Treat zero fired as healthy when the monitor shows the pilot enabled, cap usage clean, and no fresh qualifying empty-book candidates.

Escalate only if `algo_skip: empty_book` continues appearing for live-scope OLS NO candidates that should qualify for the pilot, or if pilot candidates are rejected for cap/TTL/schema reasons. In that case, inspect the signal row, `v2_orders.reject_reason`, `execution_algo`, live book fields, lead/city roster, edge, and current open pilot notional before changing caps.

#### Recurring Passive Pilot Analytics

For the first 7 pilot days, publish a daily short note; after that, continue weekly until the pilot is promoted, paused, or retired. Each note should include:

| Section | Required Slices | Decision Use |
|---|---|---|
| Candidate funnel | strong live-scope OLS NO empty-book signals, tagged pilot orders, posted orders, fills, cancels, TTL expiries, cap rejects | Distinguish no opportunity from routing failure |
| Exposure safety | open order count, open notional, max age, stale-after-TTL count, CLOB post/cancel errors | Pause if stale orders or cap breaches appear |
| Performance | realized P&L, unrealized/MtM, fill price vs. signal price, final resolution when available | Decide whether the empty-book fills are accretive |
| Adverse selection | lead, city, bucket, edge band (`15-20%`, `20-25%`, `25%+`), tier, time-to-fill | Identify slices to pause, promote, or keep capped |
| Counterfactual | skipped `algo_skip: empty_book` candidates not captured by the pilot, normal live NO fills in the same sleeves | Measure whether the pilot is recovering missed NO edge |

Initial decision rules: keep the pilot unchanged while there are fewer than 20 fills unless there is a hard safety issue; pause immediately on policy violations, stale live pilot orders beyond TTL, unexplained CLOB errors, or materially negative early MtM concentrated in one city/lead/bucket; consider a controlled cap increase only after at least 20 fills with clean operations and non-negative realized plus unrealized evidence.

### Two-Week Expansion Gate

Do not expand to top-15 until the monitor has two clean weeks with zero accepted unauthorized YES BUYs, zero accepted D0 BUYs outside the approved D0 XGB running-max sleeve, zero off-roster accepted D1/D2 BUYs, zero same-key over-cap groups, no unexplained wallet drift, and both sleeves remain above PF 1.5 in refreshed resolved evidence.

---

## Recurring Wallet Intelligence Analytics

Purpose: turn public high-EV wallet behavior into repeatable research evidence. This is an analytics-only workflow; it must not route orders, connect to CLOB, alter OMS/risk behavior, write to existing routed DBs, or change live policy.

### Current Research Priority - 2026-05-08

The May 8 public position review changes the wallet-intelligence priority. Sidecar BUY-only PF is useful for recent behavior, but public weather position P&L shows the larger wallet edge is historical/position-level weather trading, especially cheap or early YES convexity. Keep the workflow analytics-only.

| Priority | Stream | Why It Matters | Immediate Question | Next Evidence Needed |
|---:|---|---|---|---|
| 1 | D-0 tail nowcast selection | `wallet_594e` still provides the cleanest same-day high-confidence signal, but late 98-99c NO entries have low ROI and tail-loss risk | Which D-0 NO or threshold positions are actually worth taking before they become fully priced? | Intraday running-max and remaining-heating distribution, bucket-shape meaning, executable price/depth, wallet timing/size, model exact/adjacent support, and resolved PF by price/time bucket |
| 2 | Early/cheap YES convexity | 594e and original_friend public weather P&L confirms that YES lotto can be the real alpha engine when entries are early/cheap enough | Which cheap YES bands have positive edge, and how should we size them without letting variance dominate? | Price-band PF/PnL, model edge at entry, city/lead/bucket-shape slices, position sizing by cluster, entry-to-reprice path, and sell/hold outcome |
| 3 | Wallet confirmation and model gaps | Wallet flow is most useful when it tells us what OLS/XGB missed or confirms a model-supported bucket | Are wallets finding adjacent buckets, stale prices, or true model blind spots? | Exact, adjacent, wrong-lead, opposite-side, and no-signal labels tied to settled P&L and public position components |

### D-0 Tail Nowcast Requirements

Goal: rank same-day tail candidates by expected value, not by wallet copy alone. The shadow/research lanes remain analytics-only; the approved D0 XGB running-max live sleeve is tracked separately below.

| Need | Details | Decision Use |
|---|---|---|
| Intraday actual state | Current running max by city/station, latest observation age, city-local market date/time, station/source quality, and WU resolver compatibility. WU intraday `startDate`/`endDate` must come from the city/station local date, not UTC. | Decide whether an exact/range bucket is already impossible, nearly dead, or still live |
| Remaining-day distribution | Same-day final-max forecast from hourly NWP/OLS/XGB context, recent drift, sun/diurnal window, and uncertainty bands | Estimate probability the final high crosses each bucket or tail threshold |
| Bucket-shape semantics | Separate exact, range, `>=`, and `<=` contracts; translate BUY NO into `final high outside bucket` and threshold-tail direction | Avoid mixing dead-bucket NO with tail-lock YES/NO |
| Market execution state | Best bid/ask, spread, depth, price band (`85-90c`, `90-95c`, `95-98c`, `98c+`), and time-to-close | Prefer positions with enough edge after spread and enough yield for the risk |
| Wallet behavior | First entry time, escalation, notional, price, whether 594e is early or only buying after the lock is obvious | Learn pre-lock triggers rather than chase 99c yield |
| Model context | OLS/XGB exact bucket, adjacent buckets, side edge, calibrated probability, and missingness reason | Separate model-supported trades from model gaps worth feature work |
| Resolved replay | No-lookahead replay at candidate timestamp, WU final high, hold-to-settlement P&L, PF, ROI, WR, and loser clusters | Choose candidate rules only after decision-grade sample; otherwise label insufficient data |

Minimum D-0 research output: a daily table of unresolved candidates with city/local date/bucket/side, bucket meaning, running max, observation source and age, remaining-day crossing probability, price/depth, wallet benchmark timing, model support, EV, expected yield, tail-loss flag, and recommended research action.

### D-0 Running-Max Nowcast Recurring Analytics

This is our weather-first D-0 strategy. `wallet_594e` and watched-wallet timing are benchmark evidence: they help label when the market noticed a bucket elimination or tail lock, but they are not the trigger and this is not a copy strategy.

| Cadence | What | Why | How |
|---|---|---|---|
| Daily | Shadow report | Track unresolved weather-first D-0 candidates before any routing discussion | Report running max, source age, coverage, executable quote/depth, bucket state, confidence, wallet benchmark overlap, and later resolved PF/ROI/miss/loss clusters |
| Each active D-0 cycle | Shadow/paper candidate run | Persist current weather-first candidates and simulated fills without touching OMS dry orders | `uv run python -m scripts.run_d0_shadow_benchmark --weather-db-path data/weather.db --market-db-path data/market_ts.db --trading-db-path data/trading.db`; writes only `d0_shadow_runs` and `d0_shadow_candidates` |
| Daily after WU labels update | D-0 shadow settlement | Convert unresolved paper fills into settled PF/P&L once final WU labels exist | `uv run python -m scripts.settle_d0_shadow_benchmark --weather-db-path data/weather.db --trading-db-path data/trading.db`; updates only `d0_shadow_candidates` settlement fields |
| Daily ops review | D-0 dashboard monitor | Catch stale observations, missing candidates, and poor settled paper performance before any dry-OMS bridge discussion | Review `/api/d0-shadow-monitor?hours=24&limit=50`, dashboard D-0 Shadow Monitor, and `ops_metrics` fields `d0_shadow_*` |
| Daily after D-0 shadow run | D-0 dashboard metrics report | Produce operator-readable D-0 running-max evidence and no-fill diagnostics | `uv run python -m scripts.report_d0_shadow_metrics --trading-db-path data/trading.db --hours 24 --output reports/d0_shadow_metrics_$(date +%Y%m%d).md`; review candidates, fills, no-fills, fill rate, source age, settled PF, ROI, active market days, city counts, and reason counts |
| Weekly | Source coverage and staleness audit | Confirm WU and fallback sources are reliable enough for same-day evidence | Review city/source-tier coverage, `d0_shadow_source_age_p95_min`, missing city-local dates, WU probe failures, and sanitized error classes |
| Weekly | Replay new 594e and watched-wallet D-0 trades as benchmark labels | Use public wallet timing as evidence of market recognition, not as the strategy | Re-run new wallet D-0 trades against replay-time running max, book snapshots, source age, bucket state, and settlement outcome |
| Weekly | Weather-first candidate replay independent of wallet actions | Prove the strategy can find D-0 candidates without wallet participation | Replay all eligible running-max / nowcast candidates from observation and market snapshots, then compare wallet overlap as a separate field |
| Monthly | Promotion review before any canary | Prevent shadow research from drifting into live routing | Require an operator-signed D-0 evidence package with replay/shadow metrics, monitor history, known source gaps, loss clusters, and proposed tiny-canary limits before any implementation plan is drafted |

### Daily D0 XGB Running Max Review

This is the live D-0 XGB running-max sleeve. The live gate is exact `lead_hours == 0`, not `<12h` or broad same-day. It is separate from the research-only D-0 shadow monitor above.

- Review `/api/d0-xgb-running-max-metrics?mode=live&hours=24`.
- Run `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24`.
- Run `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20` as a dry-run; use `--apply --limit 20` only after reviewing CLOB-missing hash-only rows.
- Record PF, ROI, PnL, order count, fill count, reject count, cancel count, and working count.
- Record exact-D0 violations, replacement count, missing lineage count, and model variant counts.
- Record order-health blockers: `hash_only_working_count`, `sent_without_clob_id_count`, `ghost_blocked_duplicate_count`, `ghost_blocked_opposing_count`, and `db_clob_id_working_count`.
- Record `below_min_shares_count`, `open_meteo_block_count`, `accepted_open_meteo_live_d0_xgb_count`, `accepted_edge_5_10_live_d0_xgb_count`, `accepted_policy_violation_count`, and reject reasons grouped by source, edge bucket, and side.
- Break down by side, price tier, edge bucket, city, source freshness, and execution stage.
- Treat `5-10%` live blocks and Open-Meteo live blocks as expected policy rejects unless a qualifying row bypasses the new gates.
- Green: no order-health blockers, overall PF >= 1.5, NO PF >= 2.0, YES PF >= 1.2, zero accepted Open-Meteo live D0 XGB BUYs, and zero accepted D0 XGB `5-10%` absolute-edge BUYs.
- Yellow: no order-health blockers, overall PF 1.1-1.5 or sparse fill count.
- Red: any order-health blocker persists for two checks, `db_clob_id_working_count == 0` while new D0 XGB signals are firing, overall PF < 1.1, stale-source rejects spike, or retained edge at fill is below floor.

### D0 XGB Live Safety Boundary

| Boundary | Rule |
|---|---|
| Scope | XGB-only, exact `lead_hours == 0`, city-local D-0 only, fresh running-max source required. |
| Budget | `$2,500` total, `$1,750` NO, `$750` YES. |
| Source downgrade | Proxy sources are size-reduced; stale or missing sources fail closed. |
| Execution | Mostly limit orders with bounded improvements, then final cross only if retained edge remains above floor. |
| Revalidation | Must recompute current edge context before repost/cross; never escalate from original signal edge alone. |
| Visibility | Orders must carry `execution_algo=d0_xgb_running_max_limit_escalation` and show in open orders, recent orders, tradebooks, and the D0 XGB metrics endpoint. |

### Cheap YES Convexity Investigation Requirements

Goal: test the lotto thesis with price, edge, and sizing, using public position P&L as the profitability source and sidecar trades as the timing/source clue.

| Need | Details | Decision Use |
|---|---|---|
| Price bands | Split at least `<1c`, `1-3c`, `3-5c`, `5-10c`, `10-15c`, `15-25c`, and `25c+`; keep legacy `lotto <10c` rollup | Find where cheap YES PF/ROI is real versus noise |
| Edge bands | Market price versus calibrated OLS/XGB probability at entry, including exact and adjacent-bucket support | Distinguish cheap because mispriced from cheap because impossible |
| Sizing bands | Shares/notional by individual bucket, same city/date cluster, wallet daily exposure, and whether entries pyramid after confirmation | Learn how much to risk per lotto and per cluster |
| Lead and timing | D-0/D-1/D-2/D-3+, local time, first-entry-to-reprice path, and whether wallet bought before or after forecast drift | Identify entries we can actually catch |
| Outcome source | Closed-position realized P&L, open realized component, open cash/MTM, and WU hold-to-settlement simulation labeled separately | Avoid confusing sidecar PF with real wallet P&L |
| Risk controls | Concentration, correlated adjacent buckets, max cluster loss, TP/sell opportunity, and stale-market detection | Keep convex wins without uncontrolled spray |

Minimum YES research output: a wallet-by-wallet table for `original_friend` and `wallet_594e` with YES P&L/PF by price band, model edge band, lead, city, bucket shape, and sizing band, plus examples of the biggest realized YES winners and their entry path before repricing.

### Build Queue

| Priority | Item | Script / Artifact | Why | How | Done When |
|---:|---|---|---|---|---|
| 0 | XGB D-0 shadow coverage | `v2/signal_engine.py`; tests in `tests/test_v2.py` | Wallet D-0 analysis needs real XGB D-0 research rows, not just D-1/D-2 fallback context | Keep non-approved live D-0 blocked, persist registered XGB D-0 shadow rows when fresh forecast and market data exist, and track the approved D0 XGB running-max live sleeve separately | Done; focused and full V2 tests pass |
| 1 | Daily wallet intelligence report | `scripts/build_wallet_intelligence_report.py`; output `reports/wallet_intelligence_daily_YYYYMMDD.{md,json}` plus `reports/wallet_intelligence_watchlist_YYYYMMDD.json` | Reproduce the current three-wallet analysis without ad hoc SQL snippets | Read `data/wallet_analytics/wallet_intel.sqlite`; render wallet/lead/side/bucket-shape/model-alignment sections and ranked watchlists | Initial script exists; next iteration should add WU-resolved PF tables and richer OLS/XGB adjacent-bucket decomposition |
| 2 | XGB/OLS coverage decomposition | Planned report section and JSON fields | Show whether a model agreed, missed the bucket, or did not produce the right lead | Split labels into simple reasons: no city/date, wrong lead only, no exact bucket, adjacent bucket, exact bucket opposite side, exact same-side support | Report says in plain language why each wallet trade was or was not explainable by OLS/XGB |
| 3 | `wallet_594e` high-confidence sleeves | Daily report section in `scripts/build_wallet_intelligence_report.py` | Track the strongest current competitor signal across both dead-bucket NO and threshold-tail certainty | Break down D-0 NO elimination separately from 95c+ `>=` / `<=` threshold YES/NO locks by lead, shape, side, price band, and cluster | Report distinguishes exact/range bucket elimination from upper/lower tail threshold certainty and highlights pre-lock candidates |
| 4 | `original_friend` convex YES scout | Planned daily/weekly report section | Track cheap D-1/D-2 YES clusters that may reveal underweighted upside buckets | Summarize cheap YES by lead, city/date, bucket, price band, exact-bucket result, and model-disagreement wins | Report highlights cheap YES clusters worth shadow watching |
| 5 | `wallet_a49b` consensus/confirmation view | Planned daily/weekly report section | Decide whether the mixed YES/NO wallet is useful as confirmation rather than standalone signal | Flag same-side agreement with `wallet_594e`, same-side agreement with `original_friend`, and opposite-side conflicts on the same bucket | Report says whether `wallet_a49b` strengthens or weakens another wallet signal |
| 6 | Machine-readable watchlist queue | Planned `reports/wallet_intelligence_watchlist_YYYYMMDD.json` | Make current actionable research candidates easy to inspect and later dashboard | Emit unresolved clusters with wallet, city, date, lead, side, bucket, notional, avg price, model context, and reason code | JSON contains ranked `late_d0_no_watch`, `high_conf_threshold_watch`, `cheap_yes_convex_watch`, `consensus_confirm_watch`, and `model_gap_watch` rows |
| 7 | Focused raw market trace | `scripts/analyze_wallet_market_trades.py` | Inspect arbitrary public wallet markets that are outside the normalized highest-temperature sidecar scope, including lowest-temperature markets | Read latest raw sidecar `/trades` snapshot or refresh public `/trades`; filter by market question; summarize first/last trade, side/outcome, price, size, notional, and timeline | Operator can answer whether specific visible positions look like entries, hedges, or dust without ad hoc API snippets |

### Required Report Tables

Every recurring wallet intelligence report should start with concise tables before detailed evidence. Use simple language so the report can be scanned quickly.

| Table | Plain Question | Required Columns |
|---|---|---|
| Quick findings | What matters today? | Finding, Evidence, Meaning, Action |
| Simple takeaways | What should we remember? | Question, Short Answer |
| Lead-day split | Which lead owns which research lane? | Lead, Primary Wallets, Alpha Type, Daily Question, Current Action |
| Wallet archetypes | What is each wallet useful for? | Wallet, Pattern, Evidence, Use, Caution |
| Watchlist actions | What should we monitor next? | Watch, Trigger, Why, Action, Safety |
| Model gaps | What did OLS/XGB miss or confirm? | Model, Label, Evidence, Meaning, Next Check |
| wallet_594e rule score | Which wallet_594e candidates are strongest? | Candidate, Score, Tier, Running Max, Price, Local Time, Model Context, Action |
| wallet_594e threshold locks | Is 594e buying an entire tail side rather than an exact bucket? | Candidate, Lead, Side, Bucket Shape, Meaning, Price, Notional, First Trade, Action |

### Simple Label Glossary

| Label | Plain Meaning | Quick Example |
|---|---|---|
| `no_exact_signal` | OLS looked at the same city/date/lead, but it did not publish the exact bucket the wallet bought. | Wallet bought Tel Aviv D-0 NO `27°C`. OLS had Tel Aviv D-0 rows, but not that exact `27°C` bucket. Useful clue, not direct agreement. |
| `same_bucket_positive_edge` | OLS looked at the exact same bucket and liked the same side as the wallet. | Wallet bought Miami D-0 NO `86-87°F`. OLS also said that exact bucket had positive NO edge. Direct model agreement. |
| `no_signal_group` | The model did not have rows for that same city/date/lead group. | Wallet bought D-0 NO, but XGB only had D-1/D-2 rows for that city/date. That is a coverage gap. |
| `model_opposes_side` | The model had the exact bucket, but liked the opposite side. | Wallet bought NO, but OLS/XGB edge favored YES. Treat as disagreement. |

### Recurring Cadence

Do not treat each watched wallet as a separate daily operator task. Build one daily report, with wallet-specific sections inside it, and one weekly stability review.

Commit hygiene: daily `wallet_intelligence_daily_YYYYMMDD.*`, `wallet_intelligence_watchlist_YYYYMMDD.json`, and routine `story21_candidate_vs_published_*.md` files are operating artifacts. Commit code/doc changes, schema changes, new watch definitions, weekly rollups, or runs that change a governance decision. Do not treat every stamped daily artifact as commit-worthy history.

| Cadence | Check | Script / Source | Actionable Insight |
|---|---|---|---|
| Intraday during active markets | Sync watched wallet public trades | `python -m scripts.sync_wallet_intelligence --max-trades 3200 --signal-source xgb` and repeat with `--signal-source ols` when model attribution is needed | Detect new unresolved high-notional wallet clusters before public API depth rolls off |
| Daily after WU labels update | Build one wallet intelligence daily report | `python -m scripts.build_wallet_intelligence_report --lookback-days 7` | Report sections cover `wallet_594e` D0 NO and threshold locks, `original_friend` D1/D2 cheap YES, `wallet_a49b` confirmation, resolved PF, model-confirmed winners, model gaps, and unresolved watchlists |
| Weekly | Build stability review | Planned `python -m scripts.build_wallet_intelligence_report --weekly` | Decide which wallet archetypes remain useful and which model gaps deserve feature work |
| Ad hoc when a public position looks interesting | Trace arbitrary wallet market trades | `python -m scripts.analyze_wallet_market_trades --wallet wallet_594e=0x594edb9112f526fa6a80b8f858a6379c8a2c1c11 --query "<market question>" --refresh` | Determine when the wallet opened the position, whether it was BUY/SELL, YES/NO, size, entry price, and whether opposite-side trades suggest a hedge |

### Lead-Day Research Split

D-1 is the current live anchor, but D-1 and D-2 should remain active research lanes. Wallet intelligence suggests the other two watched wallets are more useful there than in the wallet_594e D-0 nowcast lane.

| Lead | Primary Wallets | Alpha Type | Daily Question | Current Action |
|---|---|---|---|---|
| D-0 | `wallet_594e` | Running-max / nowcast bucket elimination | Does high-price NO still work after same-day evidence appears? | Shadow-score wallet_594e only. |
| D-1 | Live model stack plus `original_friend`, `wallet_a49b` | Forecast edge, cheap YES convexity, wallet confirmation | Do public wallets confirm, oppose, or reveal missing D-1 buckets? | Keep live D-1 stable; run wallet research beside it. |
| D-2 | `wallet_594e`, `original_friend`, `wallet_a49b` | Threshold-tail certainty, early forecast mispricing, cheap YES convexity, stale market prices | Can we detect 594e-style `>=` / `<=` tail locks before they trade at 98-99c, and do original_friend cheap YES clusters resolve before repricing? | Build ongoing D-2 threshold-lock and convex-watch sleeves. |

### Current Actionable Research Hypotheses

| Hypothesis | Source | What To Watch | Current Read |
|---|---|---|---|
| `late_d0_no_watch` | `wallet_594e` | D-0 BUY NO, high price, late timing, WU PF, loser clusters, OLS same-bucket NO support | Strongest current wallet signal; PF is promising but ROI is small and tail losses matter |
| `high_conf_threshold_watch` | `wallet_594e` | 95c+ BUY YES/NO on `>=` or `<=` threshold buckets, especially D-2 upper-tail YES locks | New 594e sleeve: high-confidence tail certainty rather than cheap convexity; actionable question is whether we can identify the lock before 95c+ |
| `cheap_yes_convex_watch` | `original_friend` | Cheap D-1/D-2 BUY YES clusters, exact-bucket wins, model-disagreement wins | Primary D-1/D-2 wallet research stream; not a copy strategy yet |
| `consensus_confirm_watch` | `wallet_a49b` | D-1/D-2 same-side agreement with `original_friend`, model context, or strong unresolved clusters | Better as D-1/D-2 confirmation/consensus than standalone edge so far |
| `model_gap_watch` | OLS/XGB attribution | XGB city/date other-lead-only gaps; OLS no-exact but profitable adjacent/threshold buckets | Tells us whether model usefulness is exact support, adjacent support, or missing D-0 nowcast coverage |

### Current wallet_594e Summary Table

| Finding | Evidence | Meaning | Action |
|---|---|---|---|
| Best signal | D-0 NO: $62.6k notional, $735 scored P&L, PF 3.14 | wallet_594e is mainly a same-day NO trader | Keep wallet-copying shadow-only; the separate exact-D0 XGB live sleeve has its own gates |
| Best slice | 95c+ NO: $61.9k notional, $996 scored P&L | Edge is high-priced bucket elimination | Add high-price NO watch |
| Best time | 15-17 local: $47.1k notional, $865 scored P&L, PF 30.31 | They likely wait for same-day evidence | Weight local afternoon higher |
| Avoid | D-0 NO below 85c lost money | Cheap NO is not the useful pattern | Filter cheap NO |
| YES side | D-0 YES PF 1.10 overall; tiny YES often appears beside big NO | Most YES is dust or hedge; real YES is rare exceptions | Split YES dust from YES exceptions |
| New YES sleeve | May 2 refresh showed 594e buying 95c+ D-2/D-1 `>=` YES thresholds | This is tail-threshold certainty, not original_friend-style cheap YES convexity | Add `high_conf_threshold_watch` and search for earlier pre-lock entries |
| Model gap | OLS `no_exact_signal` was strong; XGB D-0 history missing | Exact-bucket matching is too narrow | Add adjacent-bucket and post-fix XGB checks |

### wallet_594e-Only Rule And Score

Scope this rule to `wallet_594e` only. Do not mix in `original_friend` or `wallet_a49b`; those wallets have different archetypes and should be analyzed separately.

| Rule Part | Setting | Why |
|---|---|---|
| Wallet | `wallet_594e` only | Keeps the D-0 NO archetype clean. |
| Market | Highest-temperature only | Matches normalized sidecar rows. |
| Main side | D-0 BUY NO | Strongest current signal. |
| Main price | Prefer NO `>= 0.95`; test `0.90-0.95` separately | High-priced NO carried the edge. |
| Hard reject | NO `< 0.85` | Lower-priced NO lost in the scored sample. |
| Main time | 15-17 local | Best observed window. |
| Weak time flag | 21-23 local | Negative in the scored sample. |
| Required weather check | Running max says bucket is impossible, nearly dead, or late-day unlikely | The strategy should be bucket elimination, not blind wallet copy. |
| Required model check | Exact and adjacent OLS/XGB bucket context | Prevent `no_exact_signal` from hiding nearby support or opposition. |
| YES handling | Ignore tiny same-bucket YES dust; separately review real YES exceptions | Avoid training a fake YES strategy. |

| Score Input | Points | Meaning |
|---|---:|---|
| wallet_594e D-0 NO benchmark timing | +2 | Wallet timing matches the target action, as benchmark evidence only. |
| Running max makes bucket impossible | +5 | Strongest weather support. |
| Running max makes bucket nearly dead | +3 | Good but not guaranteed. |
| No running-max support | -5 | Do not copy without weather support. |
| NO price `>= 0.95` | +3 | Best observed price band. |
| NO price `0.90-0.95` | +1 | Test separately. |
| NO price `< 0.85` | Reject | Exclude from main strategy PF. |
| Local time 15-17 | +3 | Best observed time bin. |
| Local time 18-20 | +1 | Watch only. |
| Local time 21-23 | -2 | Weak/negative in current sample. |
| Exact same-side model support | +3 | Direct OLS/XGB agreement. |
| Adjacent same-side model support | +2 | Nearby context supports the wallet. |
| Exact opposite-side model signal | -4 | Model warns against the wallet side. |
| Boundary-loss risk | -2 | Bucket is close enough to final range to threaten small NO gains. |

| Shadow Sleeve | Question | Daily Metric |
|---|---|---|
| Wallet benchmark timing only | Does benchmarking against wallet_594e D-0 timing while preserving a weather-first strategy still show edge? | PF, ROI, win rate, loser clusters. |
| Running-max only | Can running max find the same dead buckets without wallet flow? | Overlap with wallet trades and standalone PF. |
| Wallet + running max | Does the wallet improve timing/selectivity? | PF lift versus running-max only. |
| Wallet + model context | Do exact/adjacent OLS/XGB checks filter losers? | PF lift and rejected-loser count. |
| D-2 threshold pre-lock | Can we detect 594e's 95c+ `>=` / `<=` certainty before it reaches 95c? | First wallet fill time, earliest observed market price below 95c, forecast support, later settlement. |
| YES exception review | Are non-dust YES trades a real reversal signal? | PF after same-bucket YES dust removal. |

### Wallet Intelligence Script Commands

| Task | Command | Output |
|---|---|---|
| Sync watched public wallets | `python -m scripts.sync_wallet_intelligence --max-trades 3200 --signal-source xgb` | Updates `data/wallet_analytics/wallet_intel.sqlite` and optional sidecar markdown. |
| Build daily intelligence report | `python -m scripts.build_wallet_intelligence_report --lookback-days 7` | Writes `reports/wallet_intelligence_daily_YYYYMMDD.md`, `.json`, and `reports/wallet_intelligence_watchlist_YYYYMMDD.json`. |
| Trace a specific raw public market | `python -m scripts.analyze_wallet_market_trades --wallet wallet_594e=0x594edb9112f526fa6a80b8f858a6379c8a2c1c11 --query "<market question>" --refresh` | Prints first/last trade, side/outcome, size, notional, entry price, and trade timeline for arbitrary market questions, including lowest-temperature markets. |

---

## Historical Backlog

The old 2,000-line TODO mixed completed waves, stale go-live plans, old Strategy G assumptions, and active watch items. It is preserved at:

- `docs/archive/TODO_LEGACY_2026-04-23.md`

Use it for archaeology only. Do not treat it as current routing, sizing, storage, or model-governance truth.
