# Current TODO

> Last updated: 2026-04-30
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
| NO-only live roster + D-1 routing rebalance | `docs/STORIES.md` |
| Restart / post-reset operations | `docs/POST_RESTART_RUNBOOK.md` |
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
| Active implementation log | `docs/STORIES.md` |

---

## Immediate Queue Before V3 Implementation

| Priority | Item | Done When | Status |
|---|---|---|---|
| 1 | Finish NO-only live roster + D-1 routing rollout validation | Story NR-6 validators, exact-policy replay, frozen-live observation, capped-live reconcile, and 3-day watch are complete | Restart complete; first-cycle policy watch passed with 0 accepted/filled YES, non-D1, or NO `70-85c` live BUYs. Capped-XGB runtime observation and 3-day watch remain active. |
| 2 | Set probation readiness env during rollout | `V2_LIVE_PROBATION_READY_CITIES` is explicitly set for Lagos, Guangzhou, and Kuala Lumpur only after the rollout checklist accepts them | Readiness checker passes for all three cities; env gate remains fail-closed by default |
| 3 | Run capped-live NO-only rollout and 3-day watch | Zero accepted/filled YES BUYs, zero accepted/filled D-0 BUYs, zero accepted/filled live NO `70-85c` BUYs, capped XGB D-1 NO accepted/rejected counts visible, clean CLOB/DB reconcile, and daily live PF/reject telemetry reported | Active in Story NR-6; first-cycle watch passed, XGB live count was 0, continue daily monitoring. |
| 4 | Patch stale Strategy G / XGB-primary language in `ARCHITECTURE_V2.md` | V2 doc no longer contradicts OLS live anchor and XGB shadow-only posture | Done |
| 5 | Add `docs/README.md` source-of-truth index | New contributors know which docs are current vs archived | Done |
| 6 | Run a docs link/stale-term sanity pass | Active docs do not point to moved strategy/Wave 9 files except as archive references | Done |
| 7 | Finish CLOB V2 cutover sign-off | Focused tests, V2 validators, post-restart health, manual BUY/cancel proof, scoped BUY proof, tracked SELL proof, and monitoring/runbook updates are complete | Done; monitor in `docs/STORIES.md` |
| 8 | Freeze V2 contract for V3 Phase 0 | Live product, data sources, DBs, Redis keys, OMS boundaries, and evidence artifacts are listed | Done; freeze doc and snapshot committed: `reports/v3_contract_snapshot_20260430_055713.json`. |
| 9 | Start V3 Phase 1 | `weather_quant/` package skeleton, core types, ids, time/temp utilities, and no-side-effect import smoke | Stories planned in `docs/STORIES.md`; implementation plan ready in `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md`. |

---

## Operating Watch List

| Cadence | Check | Source |
|---|---|---|
| Each signal cycle during first day after NO-only restart | Confirm 0 accepted/filled YES BUYs, 0 accepted/filled D-0 BUYs, 0 accepted/filled live NO `70-85c` BUYs, 0 duplicate active same-key BUYs, and capped-XGB counts visible | `docs/STORIES.md` Story NR-6 and `scripts.validate_v2_execution` |
| Daily | V2 health, post-reset gate after any restart, collector freshness, CLOB reconcile | `docs/POST_RESTART_RUNBOOK.md` |
| Daily for 3 days after CLOB V2 cutover | Live BUY/SELL reconcile, wallet drift, Story 23 validation, TP SELL chain, signal postability | `docs/STORIES.md` and `docs/POST_RESTART_RUNBOOK.md` |
| Daily | Live PF, dry/live gap, reject reasons, TP chain, XGB capped-live counts, XGB shadow coverage | `scripts.validate_v2_execution`, dashboard ops panels |
| Daily | Confirm XGB D-0 shadow rows exist for fresh D-0 market/forecast coverage | `scripts.validate_v2_execution`, dashboard ops XGB shadow panel |
| Every signal cycle for first 3 days, then daily for 2 weeks | D1/D2 NO live rollout monitor: accepted/rejected D1/D2 BUYs, off-roster/YES/D0 violations, same-key groups, exposure by city/lead, reject reasons, and `$2,200` cap usage | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` |
| Daily for 2 weeks after D2 live promotion | D1/D2 rollout success criteria: D2 config on, top-10 roster cardinality, `$2,200` total budget split `$1,100`/`$1,100`, zero policy violations, zero same-key over-cap groups, exposure within cap, reject telemetry present | `python -m scripts.check_d1_d2_success_criteria --hours 24` |
| Each signal cycle during passive pilot | NO empty-book passive pilot: open orders, open notional, fills/cancels, cap usage, stale-order cleanup, and whether zero fired means no qualifying candidate vs. a gated candidate | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` |
| Daily for first 7 pilot days, then weekly | Passive pilot recurring analytics: candidate funnel, fill/cancel/timeout mix, realized and unrealized P&L, adverse selection by lead/city/bucket/edge band, and comparison against skipped `algo_skip: empty_book` candidates | Save summary to `reports/no_empty_book_passive_YYYYMMDD.md` until a dedicated report script exists |
| Weekly | Same-key OLS/XGB recurring artifact | `docs/XGB_RECURRING_ANALYTICS.md` |
| Weekly | PF >= 1.5 model/sleeve governance | `docs/PF_1_5_MODEL_ONBOARDING.md` |
| Before V3 live canary | Recovery gate, Valkey contract, Postgres approval, shadow evidence | `docs/ARCHITECTURE_V3.md` and V3 contract docs |

---

## D1/D2 NO Live Top-10 Rollout

Purpose: run the approved aggressive D2+D1 NO strategy live now, using separate lead-specific top-10 city sleeves and explicit monitoring instead of a D2 shadow phase.

### Launch Scope

| Sleeve | Lead | Cities | Budget Target | Main Gates |
|---|---:|---|---:|---|
| D1 NO | 24h | Istanbul, Houston, Dallas, Moscow, Austin, Singapore, Hong Kong, Taipei, Chongqing, Wuhan | $1,100 | NO only, D1 roster, OLS needs XGB confirmation, block NO `70-85c`, min edge 8% |
| D2 NO | 48h | Buenos Aires, Istanbul, Madrid, Moscow, Warsaw, Busan, Taipei, Helsinki, Chengdu, Wuhan | $1,100 | NO only, D2 roster, D2 live enabled, min edge 5%, no default price-band block |
| Passive NO empty-book pilot | 24h/48h | Same D1/D2 rosters | $200 max open pilot notional | NO only, OLS only, empty book, min edge 15%, 25% size, $25/order max, 120s TTL |

### Required Commands

| Cadence | Command | Pass Condition |
|---|---|---|
| After each signal cycle for first 3 days | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` | Exit 0; no policy violations; no same-key over-cap groups |
| Daily for 2 weeks | `python -m scripts.check_d1_d2_success_criteria --hours 24` | Overall pass is true |
| Daily ops bundle | `python -m scripts.health_check --post-restart`; `python -m scripts.post_restart_gate --json`; `python -m scripts.validate_v2_execution --hours 24`; `python -m scripts.reconcile_live --fills` | No hard failures; warnings reviewed |
| Weekly evidence refresh | D1/D2 NO replay/report artifact | D1 and D2 top-10 sleeves remain above PF 1.5 before any top-15 expansion |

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

Do not expand to top-15 until the monitor has two clean weeks with zero accepted YES BUYs, zero accepted D0 BUYs, zero off-roster accepted D1/D2 BUYs, zero same-key over-cap groups, no unexplained wallet drift, and both sleeves remain above PF 1.5 in refreshed resolved evidence.

---

## Recurring Wallet Intelligence Analytics

Purpose: turn public high-EV wallet behavior into repeatable research evidence. This is an analytics-only workflow; it must not route orders, connect to CLOB, alter OMS/risk behavior, write to existing routed DBs, or change live policy.

### Build Queue

| Priority | Item | Script / Artifact | Why | How | Done When |
|---:|---|---|---|---|---|
| 0 | XGB D-0 shadow coverage | `v2/signal_engine.py`; tests in `tests/test_v2.py` | Wallet D-0 analysis needs real XGB D-0 research rows, not just D-1/D-2 fallback context | Keep live D-0 blocked, but persist registered XGB D-0 shadow rows when fresh forecast and market data exist | Done; focused and full V2 tests pass |
| 1 | Daily wallet intelligence report | Planned `scripts/build_wallet_intelligence_report.py`; output `reports/wallet_intelligence_daily_YYYYMMDD.{md,json}` | Reproduce the current three-wallet analysis without ad hoc SQL snippets | Read `data/wallet_analytics/wallet_intel.sqlite`, WU actuals, and OLS/XGB signal rows; render wallet/lead/side/PF/model-alignment sections | Daily report explains wallet archetypes, lead/side activity, resolved PF, unresolved watchlist, and model usefulness |
| 2 | XGB/OLS coverage decomposition | Planned report section and JSON fields | Show whether a model agreed, missed the bucket, or did not produce the right lead | Split labels into simple reasons: no city/date, wrong lead only, no exact bucket, adjacent bucket, exact bucket opposite side, exact same-side support | Report says in plain language why each wallet trade was or was not explainable by OLS/XGB |
| 3 | `wallet_594e` D-0 deep dive | Planned daily report section | Track the strongest current competitor signal: late D-0 high-price BUY NO | Break down D-0 YES/NO by price band, timing bin, city/date/bucket cluster, WU PF, loser clusters, and unresolved exposure | Report answers whether D-0 NO still works, where losses happen, and whether OLS/XGB agree |
| 4 | `original_friend` convex YES scout | Planned daily/weekly report section | Track cheap D-1/D-2 YES clusters that may reveal underweighted upside buckets | Summarize cheap YES by lead, city/date, bucket, price band, exact-bucket result, and model-disagreement wins | Report highlights cheap YES clusters worth shadow watching |
| 5 | `wallet_a49b` consensus/confirmation view | Planned daily/weekly report section | Decide whether the mixed YES/NO wallet is useful as confirmation rather than standalone signal | Flag same-side agreement with `wallet_594e`, same-side agreement with `original_friend`, and opposite-side conflicts on the same bucket | Report says whether `wallet_a49b` strengthens or weakens another wallet signal |
| 6 | Machine-readable watchlist queue | Planned `reports/wallet_intelligence_watchlist_YYYYMMDD.json` | Make current actionable research candidates easy to inspect and later dashboard | Emit unresolved clusters with wallet, city, date, lead, side, bucket, notional, avg price, model context, and reason code | JSON contains ranked `late_d0_no_watch`, `cheap_yes_convex_watch`, `consensus_confirm_watch`, and `model_gap_watch` rows |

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

### Simple Label Glossary

| Label | Plain Meaning | Quick Example |
|---|---|---|
| `no_exact_signal` | OLS looked at the same city/date/lead, but it did not publish the exact bucket the wallet bought. | Wallet bought Tel Aviv D-0 NO `27°C`. OLS had Tel Aviv D-0 rows, but not that exact `27°C` bucket. Useful clue, not direct agreement. |
| `same_bucket_positive_edge` | OLS looked at the exact same bucket and liked the same side as the wallet. | Wallet bought Miami D-0 NO `86-87°F`. OLS also said that exact bucket had positive NO edge. Direct model agreement. |
| `no_signal_group` | The model did not have rows for that same city/date/lead group. | Wallet bought D-0 NO, but XGB only had D-1/D-2 rows for that city/date. That is a coverage gap. |
| `model_opposes_side` | The model had the exact bucket, but liked the opposite side. | Wallet bought NO, but OLS/XGB edge favored YES. Treat as disagreement. |

### Recurring Cadence

| Cadence | Check | Script / Source | Actionable Insight |
|---|---|---|---|
| Intraday during active markets | Sync watched wallet public trades | `python -m scripts.sync_wallet_intelligence --max-trades 3200 --signal-source xgb` and repeat with `--signal-source ols` when model attribution is needed | Detect new unresolved high-notional wallet clusters before public API depth rolls off |
| Daily after WU labels update | Build wallet intelligence daily report | Planned `python -m scripts.build_wallet_intelligence_report --lookback-days 7` | Start with concise tables, then identify resolved PF by wallet/lead/side, model-confirmed winners, model coverage gaps, and live unresolved watchlist |
| Daily | Review `wallet_594e` D-0 NO | Daily report section | Confirm whether late/high-price D-0 NO remains high PF; watch for boundary-loss clusters that could erase small gains |
| Daily | Review `original_friend` D-1/D-2 cheap YES | Daily report section | Find convex D-1/D-2 YES clusters our model underweights |
| Daily | Review `wallet_a49b` D-1/D-2 confirmation | Daily report section | Treat `wallet_a49b` as confirmation/consensus for D-1/D-2 wallet signals; do not promote standalone until sample improves |
| Weekly | Build stability review | Planned `python -m scripts.build_wallet_intelligence_report --weekly` | Decide which wallet archetypes remain useful and which model gaps deserve feature work |

### Lead-Day Research Split

D-1 is the current live anchor, but D-1 and D-2 should remain active research lanes. Wallet intelligence suggests the other two watched wallets are more useful there than in the wallet_594e D-0 nowcast lane.

| Lead | Primary Wallets | Alpha Type | Daily Question | Current Action |
|---|---|---|---|---|
| D-0 | `wallet_594e` | Running-max / nowcast bucket elimination | Does high-price NO still work after same-day evidence appears? | Shadow-score wallet_594e only. |
| D-1 | Live model stack plus `original_friend`, `wallet_a49b` | Forecast edge, cheap YES convexity, wallet confirmation | Do public wallets confirm, oppose, or reveal missing D-1 buckets? | Keep live D-1 stable; run wallet research beside it. |
| D-2 | `original_friend`, `wallet_a49b` | Early forecast mispricing, cheap YES convexity, stale market prices | Do D-2 wallet clusters resolve before the market reprices? | Build ongoing D-2 research sleeve and watchlist. |

### Current Actionable Research Hypotheses

| Hypothesis | Source | What To Watch | Current Read |
|---|---|---|---|
| `late_d0_no_watch` | `wallet_594e` | D-0 BUY NO, high price, late timing, WU PF, loser clusters, OLS same-bucket NO support | Strongest current wallet signal; PF is promising but ROI is small and tail losses matter |
| `cheap_yes_convex_watch` | `original_friend` | Cheap D-1/D-2 BUY YES clusters, exact-bucket wins, model-disagreement wins | Primary D-1/D-2 wallet research stream; not a copy strategy yet |
| `consensus_confirm_watch` | `wallet_a49b` | D-1/D-2 same-side agreement with `original_friend`, model context, or strong unresolved clusters | Better as D-1/D-2 confirmation/consensus than standalone edge so far |
| `model_gap_watch` | OLS/XGB attribution | XGB city/date other-lead-only gaps; OLS no-exact but profitable adjacent/threshold buckets | Tells us whether model usefulness is exact support, adjacent support, or missing D-0 nowcast coverage |

### Current wallet_594e Summary Table

| Finding | Evidence | Meaning | Action |
|---|---|---|---|
| Best signal | D-0 NO: $62.6k notional, $735 scored P&L, PF 3.14 | wallet_594e is mainly a same-day NO trader | Keep shadow-only |
| Best slice | 95c+ NO: $61.9k notional, $996 scored P&L | Edge is high-priced bucket elimination | Add high-price NO watch |
| Best time | 15-17 local: $47.1k notional, $865 scored P&L, PF 30.31 | They likely wait for same-day evidence | Weight local afternoon higher |
| Avoid | D-0 NO below 85c lost money | Cheap NO is not the useful pattern | Filter cheap NO |
| YES side | D-0 YES PF 1.10 overall; tiny YES often appears beside big NO | Most YES is dust or hedge; real YES is rare exceptions | Split YES dust from YES exceptions |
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
| wallet_594e D-0 NO trigger | +2 | Wallet took the target action. |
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
| Wallet-triggered only | Does copying wallet_594e's D-0 NO pattern still work? | PF, ROI, win rate, loser clusters. |
| Running-max only | Can running max find the same dead buckets without wallet flow? | Overlap with wallet trades and standalone PF. |
| Wallet + running max | Does the wallet improve timing/selectivity? | PF lift versus running-max only. |
| Wallet + model context | Do exact/adjacent OLS/XGB checks filter losers? | PF lift and rejected-loser count. |
| YES exception review | Are non-dust YES trades a real reversal signal? | PF after same-bucket YES dust removal. |

---

## Historical Backlog

The old 2,000-line TODO mixed completed waves, stale go-live plans, old Strategy G assumptions, and active watch items. It is preserved at:

- `docs/archive/TODO_LEGACY_2026-04-23.md`

Use it for archaeology only. Do not treat it as current routing, sizing, storage, or model-governance truth.
