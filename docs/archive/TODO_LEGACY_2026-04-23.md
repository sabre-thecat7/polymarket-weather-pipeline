# Polymarket Weather Trading — TODO

> Updated: 2026-04-23
> Status: **LIVE** — $2.5K, 15 INTL cities. Story 23 signed off. Live funnel instrumented (Story 25). Live rejections audited: 84% below_min_shares, 16% dedup — all correct. XGB scope-error telemetry and recurring all-lead analytics are now shipped.
>
> **Architecture**: 3-tier split DB. 20 V2 async tasks. Running max exceedance model.
> **Strategy**: OLS + isotonic + sigma-calibrated probs (no sigma on sizing), D-1 primary, D-0/D-2 shadow. INTL-only TP live for `yes_lotto` (4x/15%/75%) and `yes_edge_5_plus` (2x/15%/75%). NO trailing TP disabled on all segments (BBO-corrected sweep: spread at fill consumes gain at every threshold), and startup refresh now clears stale NO TP activation state. Live TP arming/exits now run only through ExitMonitor's executable bid path; the snapshot-based batch fallback is disabled for live mode. US TP shadow-only (US D-1 YES TP at 1.2x shows +$1,069 potential but N=33 — governed Apr 22). D-1 `xgb_disagree` remains the active INTL OLS NO runtime block; `edge_15pct` has been removed from runtime per the refreshed Apr 21 review, while `no_70_85c` / `cqr_caution` continue to be governed from that artifact.
> **PF/model source of truth**: `docs/PF_1_5_MODEL_ONBOARDING.md` defines the current PF >= 1.5 plan, model-onboarding ladder, D-2 canary posture, and promotion gates.
> **Live set (runtime Apr 21)**: Chongqing 14%, Sao Paulo 10%, Singapore 9%, Jakarta 9%, Paris 8%, Shanghai 7%, Munich 7%, Seoul 6%, Tel Aviv 6%, Taipei 5%, Toronto 5%, Ankara 5%, Chengdu 4%, Istanbul 3%, Shenzhen 2%.
> **Dry PF baseline (post Apr 7)**: 1.22 on N=1,128. INTL D-1 YES: PF 2.32 (+$2,003). US D-1 YES drag: PF 0.47 (-$379). Path to 1.5 PF = suppress US + let corrected TP run.
> **Validated this session**: Story 23 signed off (5 resolved dates, MAE ≤2.15°C, 0 validation failures, 0 live hard blocks, live PF 1.49 on 89 trades). Live funnel instrumented (Story 25): 103 live rejections audited — 87 below_min_shares (correct, small-allocation cities), 16 duplicate_order_exists (correct dedup). OMS reject attribution shipped (`reject_reason` column). Model registry unified to OLS-primary everywhere with D-2 research sleeve. Guardrail_mode scoped to D-1 only (was incorrectly widened to D-0). P6b segment governance assessed: INTL NO clears all gates (dry+live), YES lotto PF 1.74 but Wilson gate structurally misfit for lotto. Apr 23 XGB follow-through: section 8 now exposes `ScopeErr` for non-D1 `xgb_disagree` drift, V2 was restarted through launchd (PID `73033` -> `50366`), fresh post-restart rows are D-1-only, and the refreshed recurring all-lead artifact (`reports/xgb_ols_post_epoch_20260423_043217.md`) now includes explicit D-0/D-1/D-2 shadow-monitoring alongside the resolved economics. Seoul→Wellington swap pending governance call.
> **Key finding (Story 23)**: model_biases omitted from all 3 Redis paths caused OLS to skip pre-regression debiasing. Austin 29°F divergence. Live cost ~$126 on Apr 17.

---

## Completed (Apr 17-18)

| #      | Item                                                                    | Status                                          |
| ------ | ----------------------------------------------------------------------- | ----------------------------------------------- |
| H20    | Remove sigma from sizing                                                | DONE — PF 1.32→1.48                             |
| H2     | TP sell order tracking                                                  | DONE                                            |
| H19    | Tracked trailing TP live (INTL eligible sleeves)                        | LIVE — Apr 17 initial, Apr 18 widened           |
| S21    | Constrained alpha selector                                              | DONE — all cities retrained with per-lead alpha |
| S22    | Fill tracking + calibration guard                                       | DONE                                            |
| S23    | model_biases Redis fix + panel-gap breaker                              | DONE — 108 tests, V2 restarted                  |
| —      | 10-city expansion + 15-agent audit + 10 critical fixes                  | DONE                                            |
| —      | Guard p_hit filter + param sweep + XGB guardrail demoted to shadow      | DONE                                            |
| —      | Startup reconcile SELL fill hardening                                   | DONE                                            |
| —      | Dashboard equity curve + TP labels                                      | DONE                                            |
| —      | Split-DB measurement validation + live fill reconcile (0 discrepancies) | DONE                                            |
| M6     | Story 23 daily validation automation                                    | DONE                                            |
| G1/G1b | Guard OOS review + param sweep + XGB comparison                         | DONE                                            |
| R1-R2  | Guard shadow telemetry + replay/runtime reconciliation                  | DONE                                            |

---

## Master Priority List (single ordered queue)

Execution order: 1→3→4→5→6→7→8→9→10→10b→10c→10d→10e→10f→11, with item 2 running daily in parallel.
Items 1-11 sustain PF ≥ 1.5. Items 12-19 are upside, optional protection, or later PF 2.0 work.

| #       | Item                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | When       | Status       |
| ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------- | ------------ |
| **1**   | **Monitor first live TP SELL at new config: yes_lotto 4x, yes_edge_5_plus 2x.** no_mid is disabled. Validate: activation fires → order submitted → fill → position updated to tp_hold. Close after first confirmed end-to-end cycle.                                                                                                                                                                                                                                                                                                       | MONITOR    | NON-BLOCKING |
| **1b**  | **TP activation sweep + config changes.** BBO-corrected sweep complete Apr 19 (bid/ask fills + entry-time anchoring). Results: yes_lotto upgraded 3x→4x (+$369 delta), no_mid **disabled** (-$327 at 1.05x — spread consumes gain), no_expensive/no_core disabled. 165+60 open NO positions DB-refreshed to NULL tp_activation.                                                                                                                                                                                                            | DONE       | DONE         |
| **2**   | **Story 23 post-fix monitoring — SIGNED OFF Apr 22.** 5 resolved dates (Apr 17-22), MAE 1.65-2.15°C, 0 model_validation_failures, 0 live hard blocks (last 5 days), live P&L cum +$77, dry P&L cum +$169. All checklist gates met. Temp launchd job can be removed.                                                                                                                                                                                                                                                                        | Apr 22     | DONE         |
| **3**   | **Finish split-DB hygiene.** Current ops/analysis readers now route by explicit tier (`trading` / `weather` / `market`) instead of the stale monolith for `v2_signal_blocks`, `panel_gap`, and related ad hoc reads. Remaining legacy migration/backtest scripts are separate cleanup, not measurement blockers.                                                                                                                                                                                                                           | Apr 21     | DONE         |
| **4**   | **Unify Redis serialization.** Canonical `BayesianTempModel.to_redis_dict()` / `from_redis_dict()` shipped; trainer and model server now share one Redis contract.                                                                                                                                                                                                                                                                                                                                                                         | Apr 20     | DONE         |
| **5**   | **Build P6a scorecard automation.** Shipped `scripts/build_p6a_scorecard.py` plus today's reproducible artifacts: `reports/p6a_region_lead_side_scorecard_20260420.md` and `.csv`. Extends P6a from region×side to region×lead×side per lead-horizon finding (US D-1 is the failure mode, not D-1 as a whole).                                                                                                                                                                                                                             | Apr 20     | DONE         |
| **6**   | **Turn US D-1 NO into a formal shadow suppression spec + telemetry lane.** Shipped `reports/us_d1_suppression_spec_20260420.md` and runtime shadow telemetry via `v2_signal_blocks.reason='us_d1_no_shadow'`. Shadow-only lane is live; no active routing block was added.                                                                                                                                                                                                                                                                 | Apr 20     | DONE         |
| **7**   | **Fix H18 auto-tier epoch filter + persistence.** `scripts/auto_tier` now respects `DRY_EPOCH_DATE` and persists tier state / audit rows before governance review.                                                                                                                                                                                                                                                                                                                                                                         | Apr 20     | DONE         |
| **8**   | **Run Apr 20 shadow filter review with real stats.** Shipped `scripts/build_shadow_filter_review.py`; the refreshed artifact now supersedes the old checkpoint note (`xgb_disagree` `PROMOTE`, `edge_15pct` `DROP`, `no_70_85c` `KEEP_SHADOW`, `cqr_caution` `INSUFFICIENT_DATA`).                                                                                                                                                                                                                                                         | Apr 21     | DONE         |
| **9**   | **Build Apr 22 governance package.** Shipped `scripts/build_apr22_governance_package.py`; the latest package still marks joint replay `NEEDS_WORK` and alpha decay `KEEP_HOLD_BASELINE`.                                                                                                                                                                                                                                                                                                                                                   | Apr 21     | DONE         |
| **10**  | **Apr 22 live-city roster review.** Shipped `scripts/build_live_city_roster_review.py`; targeted `Milan -> Toronto` swap at 5% applied, with no broader churn.                                                                                                                                                                                                                                                                                                                                                                             | Apr 21     | DONE         |
| **10b** | **Roster governance follow-up from latest artifact.** Apr 22 decision: keep the current 15-city live roster unchanged. `reports/live_city_roster_review_20260421_212001.{md,json}` still ranks `Wellington` as the first replacement for `Seoul` at 6%, but `reports/story21_candidate_vs_published_20260422_155347.md` retains `Wellington` as `audit_failed` (`behavior_panel_gap_p95`) while `Seoul` remains `published`. Flip only if Wellington clears the trainer-cycle audit or governance explicitly accepts the override/cutover. | Apr 22     | DONE         |
| **10c** | **Lotto dry-vs-live fire gap monitoring.** Shipped `collect_lotto_dry_live_gap` + `print_lotto_dry_live_gap` in `scripts/validate_v2_execution.py` (section 6). Tracks: lotto signal counts (OLS/XGB), fired/opened counts by mode, live-to-dry fire/open ratios, and top dry-only keys (dry fired, live silent). Focused tests added in `tests/test_split_db_ops_scripts.py`.                                                                                                                                                             | Apr 22     | DONE         |
| **10d** | **Dry-vs-live segment-gap monitoring.** Shipped `collect_dry_live_segment_gap` + `print_dry_live_segment_gap` in `scripts/validate_v2_execution.py` (section 7). Tracks live-scope signals by lead x side x tier, then compares dry/live order-open ratios plus live rejects/cancels/actives and top dry-only sleeves. Focused regression coverage added in `tests/test_split_db_ops_scripts.py`.                                                                                                                                          | Apr 22     | DONE         |
| **10e** | **Per-segment reject-reason attribution.** Section 7 now adds top live reject reasons per lead x side x tier segment, so dry/live sleeve gaps can be tied to concrete OMS reasons instead of aggregate reject counts alone. Focused regression coverage extended in `tests/test_split_db_ops_scripts.py`.                                                                                                                                                                                                                                  | Apr 22     | DONE         |
| **10f** | **Dashboard/API sleeve-gap watch.** Shipped `/api/ops-segment-gap` in `dashboard_v2_api.py` plus a System Health panel table in `static/dashboard.html`. Default daily watch is the 48h dashboard view; use `python -m scripts.validate_v2_execution --hours 48` for deeper ad hoc drill-down.                                                                                                                                                                                                                                             | Apr 22     | DONE         |
| **10g** | **XGB shadow coverage ops report.** Shipped section 8 in `scripts/validate_v2_execution.py` plus `/api/ops-xgb-shadow` and a System Health panel table. Use it to monitor D-0/D-1/D-2 XGB shadow coverage, `xgb_confirmed` / `xgb_disagree` state counts, `ScopeErr` drift, and whether XGB shadow is present enough to judge additive value.                                                                                                                                                                                              | Apr 22-23  | DONE         |
| **10h** | **Recurring XGB all-lead analytics workflow.** Shipped `scripts/analyze_xgb_ols_definitive.py --output-dir reports` plus `docs/XGB_RECURRING_ANALYTICS.md`. Refreshed artifact (`reports/xgb_ols_post_epoch_20260423_043217.md`) now carries explicit D-0/D-1/D-2 shadow monitoring at the top of section F. Current read: OLS D-2 is positive (PF 1.42, +$90.4), OLS D-0/D-1 are flat-negative, resolved XGB evidence is still D-1-only, D-1 matched-key XGB trails OLS slightly, and D-1 additive-only XGB keys are negative (-$11.9).   | Apr 23     | DONE         |
| **11**  | **Keep live book INTL-only unless Apr 22 package gives reason to change.** No US re-entry. INTL D-1 stays in baseline PF path. D-2 is research-only.                                                                                                                                                                                                                                                                                                                                                                                       | CONSTRAINT | —            |
| **12**  | **Keep running max guard in shadow, collecting runtime evidence.** Need 20+ unique fires under current params (~May 2). Guard is evidence collection, not live promotion.                                                                                                                                                                                                                                                                                                                                                                  | ~May 2     | TIME-GATED   |
| **13**  | **Guard promotion decision from runtime shadow evidence only, not replay.** Gates: net delta positive, B/C ≥ 2.0, active-date ≥ 70% on runtime data.                                                                                                                                                                                                                                                                                                                                                                                       | post-12    | BLOCKED      |
| **14**  | **Build dedicated live guard exit path only if promotion gate clears.** Guard triggers actual SELL via OMS.                                                                                                                                                                                                                                                                                                                                                                                                                                | post-13    | BLOCKED      |
| **15**  | **Leave XGB-in-guard and fitted-guard in backlog.** Apr 18 sweep shows no value. Revisit only if later evidence changes.                                                                                                                                                                                                                                                                                                                                                                                                                   | BACKLOG    | —            |
| **16**  | **P5 alpha decay review is now packaged.** Latest governance read is `KEEP_HOLD_BASELINE`; reopen only if fresh D-1 data flips the hold-vs-decay delta positive.                                                                                                                                                                                                                                                                                                                                                                           | Apr 21     | DONE         |
| **17**  | **H1 automated redemption live test.** Later ops cleanup, not PF-critical.                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | BACKLOG    | —            |
| **18**  | **H3 XGB shadow evaluation / Brier analysis.** First recurring artifact is now shipped. Current posture: keep XGB shadow-only; D-1 matched/additive evidence is negative, and D-0/D-2 still lack resolved XGB economics despite live shadow coverage. Re-run from `docs/XGB_RECURRING_ANALYTICS.md` as new dates resolve.                                                                                                                                                                                                                  | WATCH      | —            |
| **19**  | **Research lane:** NO price cap (≥80¢ PF 0.87), XGB disagreement threshold tuning, yesterday-actual feature, rolling bias correction, conditional sizing by model quality.                                                                                                                                                                                                                                                                                                                                                                 | BACKLOG    | —            |

### Key Constraints (updated Apr 22 evening)
- **Apr 22 governance complete.** Joint replay still `NEEDS_WORK`, alpha decay `KEEP_HOLD_BASELINE`. No US re-entry. INTL-only.
- **Seoul→Wellington** is the sole pending roster decision. Held for explicit sign-off.
- **Do not re-enable US directional routing.** US D-1 NO at 90/100 trades — decision-grade ~Apr 28.
- **Do not cut INTL D-1 to solve a US problem.** INTL D-1 remains positive baseline.
- **D-2 is research-only** until it clears execution-path and bankroll-aware replay gates.
- **Running max guard stays in shadow** until runtime evidence gates clear (~May 2).
- **Keep `xgb_disagree` scoped to D-1 INTL OLS NO block only.** Guardrail_mode now enforced at `lead_hours == 24`.
- **Treat any non-zero `ScopeErr` in section 8 or `/api/ops-xgb-shadow` as a restart-required runtime drift unless a fresh post-restart slice proves the new runtime is clean.** Long lookbacks can retain pre-fix rows after the service has been corrected.

### Apr 22 Governance Checklist (PF >= 1.5)

1. Keep the current INTL-only live roster unless a safety issue emerges. No US directional re-entry before the governance package is complete.
2. Do not expand or churn the live book unless M1, M3, M4, and M5 are green enough to trust the measurements and the TP chain.
3. Treat the current `xgb_disagree` block as a targeted D-1 governance rule, not a broader XGB-led strategy shift. Exceedance-only remains the preferred guard path.
4. Keep running max in shadow unless R2 replay/runtime reconciliation is clean and the OOS promotion gates still hold on the new dates.
5. Extend P6a from region x side to region x lead x side. This topic showed that the real failure mode is US D-1, not D-1 as a whole.
6. Use US D-1 NO as the primary future suppression candidate if the next review keeps it below breakeven; keep US YES monitor-only until it has decision-grade dates.
7. Keep INTL D-1 in the baseline PF path. Current resolved-signal review says it remains positive and should not be cut to solve a US problem.
8. Treat D-2 as a research sleeve, not a live expansion sleeve. Current shadow economics are strong, but D-2 still lacks execution-path evidence.
9. Fold this lead review into G2, G4, P5, and P6a rather than opening a separate feature lane. The immediate PF path remains integrity first, governance second, new alpha third.

---

## Story 23 Post-Fix Monitoring Checklist — SIGNED OFF 2026-04-22

### Sign-off evidence (Apr 22 evening)
- [x] 5 resolved market dates (Apr 17-21) with WU actuals
- [x] D-1 live-city MAE: 1.65–2.15°C across all 5 dates (within ±2.5° target)
- [x] Model validation failures: 0 (all time)
- [x] Live-city panel_gap_hard_block: 0 in last 5 days (Seoul Apr 18 was D-2 shadow, Dallas Apr 19 was non-live-scope)
- [x] Redis model presence: 15/15 live cities
- [x] Live P&L post-fix: +$77 cumulative (89 trades, PF 1.49)
- [x] Dry P&L post-fix: +$169 cumulative (557 trades, PF 1.36)
- [x] Prediction failures: 0
- [x] story23_daily_validation: PASS consistently since Apr 20
- [x] post_restart_gate: all 10 checks PASS
- [x] No systematic NO losses from cold bias (the original Story 23 regression)

### Cleanup Status
- [x] Temporary Story 23 launchd job removed from the repo; no user LaunchAgent copy remains
- [x] `scripts/story23_daily_validation.py` remains available for ad-hoc validation only

Latest follow-up (Apr 18):
- `uv run python -m scripts.health_check --post-restart` -> GO.
- `uv run python -m scripts.validate_v2_execution --hours 24` -> PASS.
- `uv run python -m scripts.validate_v2_collectors --hours 48 --check` -> OK.
- New post-reset artifacts are on disk: `docs/POST_RESTART_RUNBOOK.md`, `uv run python -m scripts.post_restart_gate`, and `.claude/skills/post-reset/SKILL.md`. Use them after any reboot or service reset in addition to `/health` and `/validate`.
- Exactly one `v2.main` process running.
- `uv run python -m scripts.reconcile_live --fills` checked 25 positions and found 0 discrepancies.
- Confirmed from `db_router.DB_PATHS` and direct SQLite inspection that `data/trading.db` is the authoritative measurement source; ad hoc reads against `data/weather_trading.db` can falsely show zero `v2_signal_blocks` and no `panel_gap` column.
- `measurement_integrity_check.py` now uses `db_router.get_conn("trading")` and current V2 schemas instead of stale monolith assumptions; rerun on Apr 18 showed 40 recent live-city signal rows, max live-city `panel_gap` 5.19, and zero live SELL orders/fills in the last 48h.
- Apr 21 split-hygiene sweep retargeted the remaining current ops/analysis readers to explicit tiers, including conformal/model comparison scripts, daily summaries, TP helpers, NWS/research collectors, reconciliation, and backtest/dashboard readers that depend on attached `market`/`weather` tables.
- Temporary daily Story 23 automation has been retired as scheduled automation: run `uv run python -m scripts.story23_daily_validation` ad hoc for the same model-bias, live panel-gap, post-fix accuracy, and TP live-exit checks. The temporary `com.polymarket.story23-validation.plist` launchd job has been removed.
- First Story 23 daily validator run returned WARN: Redis model presence is 10/10 live cities, but there are 4 live hard blocks, 1 live-city signal row above the 5°C panel-gap warning threshold, and Singapore remains a 6.03°C outlier.
- Remaining yellow item: 134 `panel_gap_hard_block` rows on Apr 18 are concentrated in non-live Los Angeles (130); actual live-book impact remains 4 live-city hard blocks.
- First post-fix live-city accuracy sample for resolved 2026-04-17 markets: latest OLS signal vs `wu_daily` shows MAE 1.72°C across the current live 10. Nine cities are within 0.31-1.85°C; Singapore is the main outlier at 6.03°C.
- Early post-fix realized P&L remains too small/noisy to call stabilized: closed positions with `market_date >= 2026-04-17` are live +$76.47 on 36 trades (PF 1.49) and dry -$50.36 on 159 trades (PF 0.97). Treat this as directional only until more dates resolve.
- Apr 20 TP/runtime follow-up: `PositionManager.refresh_open_tp_configs()` now clears stale `tp_activated` / `trail_peak` state when a sleeve is disabled, so NO TP-off posture no longer leaves open positions falsely armed after restart/manual refresh.
- Apr 20 filter follow-up: `xgb_disagree` and `edge_15pct` were promoted for the D-1 baseline book; `no_70_85c` stays dropped and `cqr_caution` remains shadow-only pending more executed XGB-primary NO data.
- Apr 20 live restart follow-up: `com.polymarket.v2` was restarted through launchd and rolled cleanly from PID `20142` to `16100`; exactly one `v2.main` process remained after restart.
- Apr 20 post-reset validation follow-up: `uv run python -m scripts.health_check --post-restart` -> GO, `uv run python -m scripts.validate_v2_execution --hours 24` -> PASS, `uv run python -m scripts.validate_v2_collectors --hours 48 --check` -> OK, `uv run python -m scripts.story23_daily_validation` -> PASS, and `/Users/sabre/polymarket/.venv/bin/python -m scripts.reconcile_live --fills` -> PASS.
- Apr 20 remaining ops warning: `uv run python -m scripts.post_restart_gate` returned WARN only for an `ops_metrics_snapshot` committed-cash gap of `$53.70` versus the CLOB view. Treat this as a monitor item for the next cycle, not a blocker.
- Apr 20 TP sell audit follow-up: the five Apr 19 live NO TP SELLs were legitimate pre-disable `no_mid` exits. Their current `tp_hold` / `tp_activation=NULL` state is expected post-fill cleanup, not proof of a missing TP threshold.
- Apr 20 live TP fix follow-up: Shenzhen `>=32°C` YES exposed that the live batch fallback could arm TP from snapshot `pm:market` `yes_price` even when executable YES bid never cleared activation. Live batch trailing is now disabled; live TP arming/exits are ExitMonitor-only. V2 was restarted again after this fix (PID `16100` -> `23470`), and post-restart validators remained green aside from the existing committed-cash WARN.
- Apr 20 governance-runtime follow-up: V2 was restarted again after the P6a / `us_d1_no_shadow` rollout so runtime matches the new governance posture. PID rolled cleanly from `33280` to `51463`, exactly one `v2.main` process remained, and `health_check --post-restart`, `validate_v2_execution --hours 24`, `validate_v2_collectors --hours 48 --check`, `post_restart_gate`, and `story23_daily_validation` all passed.
- Apr 21 filter-governance follow-up: refreshed `reports/shadow_filter_review_20260421_211916.md` supersedes the Apr 20 checkpoint note: `xgb_disagree` is `PROMOTE`, `edge_15pct` is `DROP`, `no_70_85c` stays `KEEP_SHADOW`, and `cqr_caution` remains `INSUFFICIENT_DATA`.
- Apr 21 governance package follow-up: `scripts/build_apr22_governance_package.py` produced `reports/apr22_governance_package_20260421_211939.{md,json}`. Joint replay still fails the PF / concentration gates (`PF 1.16`, without-top-10 `-$1360.46`), and alpha decay stays `KEEP_HOLD_BASELINE`.
- Apr 21 live-city decision: apply a one-for-one `Milan -> Toronto` swap at 5% and keep the other 14 live cities unchanged. Toronto is the only decision-grade post-epoch replacement that materially clears Milan on dry PF and P&L.
- Active live book on disk and in runtime is now the 15-city INTL weighted roster in `v2/config.py` with Toronto replacing Milan.
- Apr 22 report assessment follow-up: latest `reports/live_city_roster_review_20260421_212001.{md,json}` recommends `Seoul -> Wellington` at 6%, but this remains pending governance sign-off and has not been applied to runtime.
- Apr 21 live restart follow-up: `com.polymarket.v2` rolled cleanly from PID `51463` to `14152`; exactly one `v2.main` process remained.
- Apr 21 post-reset follow-through: runtime filter posture now matches the refreshed shadow-filter review (`edge_15pct` removed, `xgb_disagree` still active). Launchd rolled `com.polymarket.v2` from PID `14152` to `27980`; after warm-up, `health_check --post-restart` -> GO, `validate_v2_execution --hours 24` -> PASS, `validate_v2_collectors --hours 48 --check` -> PASS, `story23_daily_validation` -> PASS, and `post_restart_gate` -> PASS after matched-window signal-volume and weather-DB-backed obs-freshness checks replaced the prior false WARNs.
- Apr 21 ops-metrics follow-up: committed cash now uses remaining DB BUY notional instead of original order size, and `OMS._poll_live_fills()` now terminalizes partially filled orders when the CLOB reports `CANCELED`. The four stuck partial BUY rows (`5106`, `5110`, `5121`, `5146`) were marked `cancelled`, `committed_live_gap_usdc` returned to `0.0`, and `check_latest_ops_metrics()` now passes on the live trading DB.
- Apr 23 live-integrity follow-up: `scripts.reconcile_wallet_drift --json` now shows `committed_live_gap_usdc=-0.55` with no off-book DB BUY orders, `scripts.reconcile_live --fills` still reports 0 share mismatches, and `post_restart_gate` passes `ops_metrics_snapshot`. `scripts.reconcile_live` now classifies the 7 resolved-but-closed holdings as tracked-closed instead of false missing positions, and its `--fix` path prefers fill-backed orders when a true backfill is needed.
- Apr 23 daily ops rerun: the daily execution and XGB shadow audits were rerun on the current book. `validate_v2_execution --hours 48` and `--hours 168` both stayed PASS on order comparison; the 168h dry/live read still shows the main live gap in D-1 NO expensive (102 live opens vs 136 dry) and lotto live/dry opens at 40/64 (62.5%). XGB shadow coverage remains concentrated in D-1 at 85% (762 matched / 131 missing in the 168h slice). Fresh 6h shadow coverage is clean, while the 24h read still retains 3 D-2 `ScopeErr` keys from pre-restart residue, so use short-window reads before escalating runtime drift. `reconcile_live --fills` checked 44 positions and found 0 discrepancies, and `audit_yes_tp_sells --mode live` stayed clean with no suspicious YES trailing TP sells.
- Apr 23 committed-cash monitor rerun: the earlier `committed_live_gap_usdc=14.37` spike self-cleared on a later same-day rerun. `reconcile_wallet_drift --json` now shows `committed_live_gap_usdc=0.04` (`committed_live_db=93.35`, `committed_live=93.31`) across 4 partial DB BUY orders, all still present on the CLOB open-book, with no off-book DB BUY rows. Treat this as a transient in-flight lifecycle monitor item unless the gap re-expands or a row lingers off-book.
- Apr 23 `xgb_disagree` re-audit: promoted-window telemetry is still below the governance sample gate. Using unique `(city, market_date, bucket, side)` keys on resolved promoted dates, the live filter has only 1 resolved date so far (`2026-04-21`): blocked keys `8` (`+0.765`, PF `2.33`) versus passed `xgb_confirmed` keys `44` (`-2.36`, PF `0.75`). Directionally this still supports keeping the filter live, but it is far short of the 6-date monitor gate and 10-date governance threshold, so no posture change is justified yet.
- Apr 24 committed-cash rerun: `reconcile_wallet_drift` remains clean enough for monitor-only status. Current read is `committed_live_gap_usdc=0.07` (`committed_live_db=13.26`, `committed_live=13.19`) across 2 partial DB BUY rows, both still present on the CLOB open-book, with no off-book DB BUY orders.
- Apr 24 `xgb_disagree` re-audit: promoted-window evidence still has only 1 resolved date (`2026-04-21`), so the governance read is unchanged: blocked `8` deduped keys (`+0.765`, PF `2.33`) versus passed `44` confirmed keys (`-2.36`, PF `0.75`). Fresh shadow coverage is now clean for `ScopeErr` in both the 6h and 24h slices; the older 168h D-2 residue remains historical, not a fresh runtime drift.
- Apr 24 live TP sell-chain validation: `python -m scripts.audit_yes_tp_sells --mode live` stayed clean, and recent `v2_tp_events.exit_order` rows (`5775`, `5752`, `5273`, `5248`, `5156`, `5135`) all map to live `SELL` orders with `signal_source='tp_exit'`, `exit_reason='tp_trailing'`, and matching fills. The first live YES TP order -> fill -> closed-position chain is now validated end-to-end.
- Apr 24 daily execution + live-integrity rerun: `validate_v2_execution --hours 48` passed overall. Lotto live/dry fire ratio was `50.9%`, top live/dry gaps are now live-heavy D-1 NO mid / expensive rather than a missing-live leak, and reject attribution is dominated by expected `duplicate_order_exists` (`58`). XGB D-1 coverage is `82%`, D-2 coverage is `76%`, D-0 has no XGB shadow rows in the 48h slice, and the 48h `ScopeErr=8` remains D-2-only. `reconcile_live --fills` checked 51 positions with 0 discrepancies, `committed_live_gap_usdc=0.00` with 0 off-book DB BUY rows, and `post_restart_gate` WARN is limited to Story 23/Singapore accuracy warnings rather than execution integrity.
- Apr 24 Singapore outlier review: Singapore remains the worst current live-city accuracy outlier post-fix: D-1 OLS MAE `3.94°C` across 6 resolved dates, max miss `5.25°C`, and mean signed error `-3.94°C` (persistent cold bias). Latest NWP components for the worst dates are also mostly cold versus WU actuals, with JMA/ARPEGE/GFS frequently 3-5°C low. P&L impact is asymmetric: live NO is positive (`+122.82`, 15 closed of 18) while live YES is negative (`-26.28`, 10 closed). Treat this as a model-quality/side-risk monitor, not an immediate city cut.
- Apr 24 YES / XGB / ScopeErr deep dive: live YES is losing in every current live city that has closed YES trades since Apr 17 (`46` closed, `7` dates, `-184.70`, PF `0.125`, WR `6.5%`, 6/6 losing cities). Dry YES is mixed over the same current-live-city scope (`47` closed, `+340.98`, PF `1.497`) because Shanghai/Toronto offset four losing cities; matched live/dry YES keys are both deeply negative (live `-119.74`, dry `-394.90`), so wait for more dates before a kill decision but treat live YES sizing as the active risk. D-0 XGB shadow coverage is a real observability gap: OLS has D-0 rows post-epoch, but XGB has `0` D-0 rows since Apr 7 while D-1/D-2 XGB rows are current. D-2 `ScopeErr` currently affects only OLS primary `ols_base` D-2 NO telemetry with XGB disagreement (`8` unique keys in 48h, latest `2026-04-23T02:58Z`; 24h is clean), so it is not live execution drift unless fresh rows reappear.
- Apr 23 restart-gate rerun: `post_restart_gate --json` is WARN again, but the current causes are `story23_daily_validation`'s no-activity warnings plus a stale 168h max signal-to-order latency outlier (`159s`), not a fresh ops-metrics failure. Next daily run due remains `2026-04-24` for the four daily audit rows below.
- Apr 21 Story 23 follow-up: live-city panel-gap / hard-block checks now filter to the active live lead window (`lead_hours <= V2_LIVE_MAX_LEAD_HOURS`). The prior Seoul warning was a D-2 shadow row (`lead_hours=48`), not an active live-book panel-gap issue. Current Story 23 output has `live_rows_panel_gap_over_warn=0` and `hard_blocks_live=0`; the remaining validator warning is only that there are no resolved live-city accuracy rows yet.
- Live TP SELL chain interpretation tightened on Apr 18: `tp_activated=1` does not imply a missing SELL unless the position is in an eligible live TP sleeve. After the INTL-only rollout, monitor `yes_lotto`, `yes_edge_5_plus`, and `no_mid`; US sleeves remain shadow-only.

---

### Apr 22 follow-up notes
- Story 23 signed off. See sign-off evidence above.
- Live rejection audit (103 total, all correct): 87 `below_min_shares` (small-allocation cities hitting 5-share Polymarket floor — structural, not a leak), 16 `duplicate_order_exists` (dedup correctly blocking re-fires of filled positions), 0 unexpected rejections. Top offending cities: Hong Kong (22), Istanbul (17), Taipei (13), Shanghai (10).
- Live funnel (24h snapshot): 1,240 candidate events → 903 emitted → 34 positions opened (2.7%). 790 silent no-order skips dominate — gating telemetry is the constraint. Top block: `xgb_disagree` (337).
- Apr 22 `xgb_disagree` audit follow-up: keep the filter live for now, but monitor it explicitly. Full post-epoch retrospective replay still favors `PROMOTE` (blocked `230`, `-$37.37`, PF `0.97`; passed `792`, `+$435.79`, PF `1.06`, `p=0.0034`), while promoted live-path telemetry is still too thin to call and currently leans the other way on only one resolved date (`2026-04-21`). Use unique `(city, market_date, bucket, side)` keys for this audit; raw `v2_signal_blocks` rows are repeated-cycle events and overstate the block rate.
- Apr 22 XGB shadow follow-through: `python -m scripts.validate_v2_execution --hours 168` now prints section 8 for XGB shadow coverage by lead, and the dashboard System Health panel exposes the same rollup through `/api/ops-xgb-shadow`. Use this report to monitor whether D-0/D-1/D-2 XGB shadow is actually present before drawing additive-value conclusions from the shadow lane.
- P6b segment governance assessed: INTL NO clears all gates in both dry (1,144 trades, 17 dates, WR 75.1%) and live (226 trades, 13 dates, PF 1.34). YES lotto PF 1.74 but Wilson gate structurally misfit for lotto bets. US NO at 90/100 trades — decision-grade ~Apr 28.
- Seoul→Wellington: evidence still favors swap (Seoul PF 0.76↓, Wellington PF 0.97) but gap compressed from report. Pending governance call.
- OMS reject attribution shipped: `reject_reason` column, `_build_rejected_order()` helper, trade_disabled/dedup paths now persist audit rows.
- Model registry unified: OLS primary everywhere (US+INTL, D-0/D-1/D-2), XGB shadow. Guardrail_mode scoped to D-1 only.

## Operational Watch List (daily ops + recurring analytics)

### Recurring Run Schedule

Use this as the human-run cadence tracker for active ops and analytics work. When a run is completed, move `Last run` to the execution date and roll `Next run` forward by the listed cadence. Recurring analytics are required before governance changes, model promotion/demotion, roster changes, or live sizing/routing changes. XGB-specific interpretation details live in `docs/XGB_RECURRING_ANALYTICS.md`.

| Item                                         | Frequency                              | Last run   | Next run                   | Command / Source                                                                                                                                                                                            | Notes                                                                                                    |
| -------------------------------------------- | -------------------------------------- | ---------- | -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| **Daily execution + sleeve-gap audit**       | Daily                                  | 2026-04-27 | 2026-04-28                 | `python -m scripts.validate_v2_execution --hours 48` or dashboard System Health (`/api/ops-segment-gap`)                                                                                                    | Apr 27 PASS; keep watching sections 6-9 for lotto gaps, sleeve gaps, reject reasons, XGB coverage, `ScopeErr`, live YES, and latency spikes. |
| **Daily live integrity sweep**               | Daily                                  | 2026-04-27 | 2026-04-28                 | `python -m scripts.reconcile_live --fills`, `python -m scripts.reconcile_live --api-check`, `python -m scripts.post_restart_gate`, `/api/ops-metrics`                                                       | Apr 27 fill reconcile clean; API share mismatches were corrected with `--fix-api` and the follow-up `--api-check` returned 0 discrepancies. |
| **Daily live TP / SELL chain spot-check**    | Daily                                  | 2026-04-27 | 2026-04-28                 | `python -m scripts.audit_yes_tp_sells --mode live`, plus `v2_orders` live `SELL` rows and BBO context                                                                                                       | Apr 27 YES TP audit clean; continue confirming live exits use executable pricing and update positions cleanly. |
| **Daily XGB shadow coverage check**          | Daily                                  | 2026-04-24 | 2026-04-25                 | `python -m scripts.validate_v2_execution --hours 168` or `/api/ops-xgb-shadow`                                                                                                                              | Confirms D-0/D-1/D-2 shadow presence and flags fresh `ScopeErr` drift.                                   |
| **Daily YES lotto passive-limit audit**      | Daily until stable (then remove)       | 2026-04-27 | 2026-04-28                 | `python -m scripts.audit_yes_lotto_passive`                                                                                                                                                                | Routing audit (100% `passive_limit_yes_lotto`), `empty_book` rejection drop, fill rate, per-city distribution, adverse-selection check, cap-fire log, 7-day P&L vs baseline. Surfaces `YES_LOTTO_WARN` and `YES_LOTTO_KILL` events. **Removal criteria — all must be true**: (1) 14+ consecutive days of clean routing audit (`empty_book_regressions=0`); (2) live YES lotto PF >= 1.0 across 5+ resolved dates; (3) 7-day P&L back above -$100; (4) all 14 behavioral checklist items in spec marked validated. Once met, remove this row and rely on weekly spot-check. Spec: `docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md`. |
| **Weekly XGB all-lead artifact refresh**     | Weekly                                 | 2026-04-23 | 2026-04-30                 | `python -m scripts.analyze_xgb_ols_definitive --min-market-date 2026-04-07 --leads D-0,D-1,D-2 --shadow-hours 168 --output-dir reports`                                                                     | Refresh the stamped economics + monitoring artifact before any XGB governance call.                      |
| **Weekly WU baseline_v2 gate review**        | Weekly with WU benchmark refresh       | 2026-04-27 | 2026-05-04                 | `python -m scripts.evaluate_baseline_v2_gates --benchmark-stem <latest-ols-nwp-wu-stem> --output-dir reports`                                                                                                | Latest review: `reports/baseline_v2_gate_review_20260427_224520.md`; candidate gates passed for D-2 shared OLS/NWP agreement and NWP-only NO, while broad NWP, D-0, D-1, YES-only, and conflict sleeves remain excluded. Report-only; no runtime change. |
| **Weekly lineage evaluation ledger refresh** | Weekly                                 | 2026-04-27 | 2026-05-04                 | `python -m scripts.register_ols_evaluation --apply` plus lineage table-count smoke                                                                                                                          | Keeps the Wave 10 `model_evaluation_*` ledger current before challenger comparison, model-governance, or promotion/demotion decisions. |
| **Weekly Story 23 health spot-check**        | Weekly                                 | 2026-04-22 | 2026-04-29                 | `uv run python -m scripts.story23_daily_validation`                                                                                                                                                         | Story 23 is signed off; keep this as a lightweight weekly regression check unless a fresh issue appears. |
| **Weekly roster / trainer review**           | Weekly                                 | 2026-04-21 | 2026-04-28                 | Latest `reports/story21_candidate_vs_published_*.md` and `reports/live_city_roster_review_*.md`                                                                                                             | Reassess `Seoul -> Wellington` only if Wellington clears audit or governance accepts an override.        |
| **Monthly XGB trend rollup**                 | Monthly                                | 2026-04-23 | 2026-05-23                 | Compare the latest month of `reports/xgb_ols_post_epoch_*.md` artifacts                                                                                                                                     | Use this to judge trend persistence instead of reacting to a single weekly slice.                        |
| **US D-1 NO governance check**               | Deadline                               | 2026-04-22 | 2026-04-28                 | P6b / governance package review on updated resolved dates                                                                                                                                                   | Expected decision-grade date from current sample trajectory.                                             |
| **Running max guard shadow evidence review** | Deadline                               | 2026-04-23 | 2026-05-02                 | Guard shadow telemetry and runtime evidence review                                                                                                                                                          | Promotion stays blocked until runtime evidence gates clear.                                              |
| **Post-restart validation suite**            | Event-driven after every restart/reset | 2026-04-27 | Next service restart/reset | `python -m scripts.health_check --post-restart`, `python -m scripts.validate_v2_execution --hours 24`, `python -m scripts.validate_v2_collectors --hours 48 --check`, `python -m scripts.post_restart_gate` | Apr 27 rerun stayed execution-clean; remaining WARN is Story 23 no recent orders/fills/resolved accuracy rows. |

| #   | Item                                    | Command / Where                                                                                                                                                                                                                                              | What to look for                                                                                                                                                                                                                                                                                                                                                                | Status                                                                        |
| --- | --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| W1  | **Reconcile live fills**                | `python -m scripts.reconcile_live --fills` then `--fix-fills`                                                                                                                                                                                                | Monitor for any new DB/CLOB drift after restart; Apr 20 reconcile remained clean.                                                                                                                                                                                                                                                                                               | CLEAN 2026-04-20                                                              |
| W2  | **Calibration flat count**              | `calibration_flat_count` in ops_monitor, or check `bucket_calibration_state` for ratio < 3.0                                                                                                                                                                 | Degenerate flat probability distributions (Tokyo, Chengdu, Seoul were affected pre-S22)                                                                                                                                                                                                                                                                                         | MONITOR                                                                       |
| W3  | **Live TP SELL fires**                  | Hourly cron running. Check `v2_orders WHERE order_action='sell' AND mode='live'`                                                                                                                                                                             | Recent live YES TP exits are now confirmed end to end. Current validation used `v2_tp_events.exit_order` rows `5775`, `5752`, `5273`, `5248`, `5156`, and `5135`, each with a matching live `SELL` order and fill. Keep this as an ongoing monitor for future regressions rather than a first-fire wait.                                                                 | VALIDATED 2026-04-24                                                         |
| W4  | **Retrain cycle outputs**               | `reports/story21_candidate_vs_published_*.md` after each 6h cycle                                                                                                                                                                                            | Track blocked-city movement. Watch for cities stuck on stale models.                                                                                                                                                                                                                                                                                                            | MONITOR                                                                       |
| W5  | **Istanbul quality**                    | `/edge-analysis` Istanbul segment, retrain cycle reports                                                                                                                                                                                                     | Live sleeve is now PF 0.80 on 9 resolved dates; do not cut yet, but keep it under the Apr 22 governance gate.                                                                                                                                                                                                                                                                   | WATCH                                                                         |
| W6  | **Taipei retained model**               | Retrain cycle reports — check if Taipei publishes or stays retained                                                                                                                                                                                          | Still on old model. Constrained selector may be blocking updates.                                                                                                                                                                                                                                                                                                               | WATCH                                                                         |
| W7  | **Post-S23 model accuracy**             | `v2_signals` panel_gap column, `panel_gap_hard_block` / `panel_gap_shadow_warning` metrics                                                                                                                                                                   | Story 23 signed off. MAE 1.65-2.15°C on 5 dates. 0 live hard blocks last 5 days. Weekly check now.                                                                                                                                                                                                                                                                              | GREEN 2026-04-22                                                              |
| W8  | **Split-DB measurement-source hygiene** | `db_router.DB_PATHS`, ad hoc scripts, one-off sqlite commands                                                                                                                                                                                                | Ops/analysis measurement reads have been retargeted to explicit tiers. Treat any new query against `data/weather_trading.db` for `v2_signal_blocks` or `panel_gap` as a regression.                                                                                                                                                                                             | DONE 2026-04-21                                                               |
| W9  | **Live-city roster follow-through**     | Apr 21 roster-review artifact + next governance pass                                                                                                                                                                                                         | Toronto replaced Milan at 5%; keep the other 14 live cities unchanged unless a broader decision-grade replacement case appears.                                                                                                                                                                                                                                                 | ACTIVE 2026-04-21                                                             |
| W10 | **Live TP executable-path integrity**   | `v2_orders` where `mode='live' AND order_action='SELL'`, plus BBO checks                                                                                                                                                                                     | Apr 24 audit stayed clean and the recent ledger-backed YES exits map cleanly to tracked live `SELL` orders plus fills. Keep monitoring that future activations continue to use executable pricing and do not regress back to snapshot-only behavior.                                                                                                                           | MONITOR 2026-04-24                                                            |
| W11 | **Story 23 temp daily validator**       | `uv run python -m scripts.story23_daily_validation` or `logs/story23_validation.log`                                                                                                                                                                         | **SIGNED OFF Apr 22.** Launchd job removed; script remains for ad-hoc use.                                                                                                                                                                                                                                                                                                      | SIGNED OFF 2026-04-22                                                         |
| W12 | **Committed cash gap monitor**          | `uv run python -m scripts.post_restart_gate` or `/api/ops-metrics`                                                                                                                                                                                           | `committed_live_gap_usdc` should stay near `0.0`. Positive wallet basis drift can remain informational, but any renewed DB/CLOB committed gap means a partial/canceled order lifecycle regression. Apr 27 post-`--fix-api` gate passed committed cash at `0.2`; remaining post-restart WARN is Story 23 timing rather than execution integrity.                    | MONITOR 2026-04-27                                                            |
| W13 | **`xgb_disagree` live filter audit**    | `v2_signal_blocks.reason='xgb_disagree'`, `v2_signals.xgb_confirmed=1`, plus `wu_daily` actuals                                                                                                                                                              | Re-audit on resolved promoted dates using unique `(city, market_date, bucket, side)` keys, not raw block rows. Apr 24 rerun still has only 1 resolved promoted date (`2026-04-21`): blocked `8` keys (`+0.765`, PF `2.33`) versus passed `44` confirmed keys (`-2.36`, PF `0.75`). Keep live for now; do not demote/promote further until there are at least 6 resolved promoted dates, with 10+ as the governance threshold for a real filter decision. | WATCH 2026-04-24                                                              |
| W14 | **XGB recurring analytics schedule**    | `docs/XGB_RECURRING_ANALYTICS.md`, `python -m scripts.validate_v2_execution --hours 168`, `/api/ops-xgb-shadow`, and `python -m scripts.analyze_xgb_ols_definitive --min-market-date 2026-04-07 --leads D-0,D-1,D-2 --shadow-hours 168 --output-dir reports` | Apr 24 deep dive: D-0 XGB has emitted `0` rows since Apr 7 despite current D-1/D-2 XGB rows; investigate shadow logging/prediction path before using D-0 additive economics. `ScopeErr` is 24h clean; 48h/168h rows are D-2 OLS `ols_base` NO telemetry residue unless fresh rows reappear. Weekly all-lead artifact next `2026-04-30`.                                                                                      | WATCH 2026-04-24                                                              |
| W15 | **Live YES watch**                      | `python -m scripts.validate_v2_execution --hours 48`, section 9                                                                                                                                                                  | Apr 26 smoke run: live YES remains weak overall (`71` closed, `-159.49`, PF `0.44`, WR `6%`) while dry YES is positive (`105` closed, `+2341.50`, PF `2.65`). Apr 27 final ops kept section 9 in the daily gate; keep this as evidence gathering before any live YES sizing change. | WATCH 2026-04-27                                                              |
| W16 | **Data API share reconciliation**       | `python -m scripts.reconcile_live --api-check`; only run `--fix-api` after explicit review                                                                                                                                                                    | Apr 27 API check found 4 DB/Data API share mismatches: Jakarta `35°C NO`, Sao Paulo `29°C NO`, Toronto `19°C YES`, Ankara `19°C NO`. `--fix-api` scaled DB shares/cost basis to Data API holdings; follow-up `--api-check` and `--fills` both returned 0 discrepancies. | FIXED 2026-04-27                                                              |

---

## Ranked Backlog (Apr 18 update)

| #   | Item                                          | Why now                                                                                                                                           | Target               |
| --- | --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------- |
| B1  | Split-DB ops / analysis hygiene               | DONE Apr 21. Current ops/analysis readers now use explicit tier routing; only broader legacy migration/backtest scripts remain outside this pass. | CLOSED               |
| B2  | First live TP SELL lifecycle validation       | Closed Apr 24. Recent ledger-backed YES TP exits now map cleanly to tracked live `SELL` orders plus fills, so the first real order -> fill -> position update trace is complete. | CLOSED               |
| B3  | Singapore post-fix outlier review             | Reviewed Apr 24. Singapore remains the worst live-city D-1 accuracy outlier (MAE `3.94°C`, mean signed error `-3.94°C` on 6 resolved dates), but live NO is profitable while YES is the loser. Keep as a side-risk/model-quality monitor rather than an immediate city cut. | MONITOR              |
| B4  | Broader live-city re-rank beyond Toronto swap | Apr 21 review already applied the only clear decision-grade replacement. Live-only per-city samples are still too thin for broader churn.         | Next governance pass |
| B5  | D-0 XGB shadow coverage gap                   | D-0 has OLS signal keys but no XGB shadow rows since Apr 7, while D-1/D-2 XGB rows are current. Determine whether the D-0 XGB prediction path is failing or whether shadow logging drops all D-0 candidates because no XGB `shadow_sigs` pass tradeability thresholds. | Next XGB ops pass    |
| B6  | Live YES sizing decision                      | Section 9 is now available in the daily validator. Let it accumulate current-live-city, matched live/dry evidence before deciding whether to pause, reduce, or segment live YES exposure. | After next YES sample |

---

PF path notes:
1. **Four levers shipped today.** H20 (sigma sizing, PF +0.16), H19 (lotto TP, PF +1.22 on lotto sleeve), 10-city expansion, S21 (model quality). 10-agent audit cleaned up 5 critical bugs.
2. **Live sleeve PF 1.87** (108 trades, $2.5K bankroll). Broad dry PF ~1.50. Both above 1.5 target.
3. **Lead-horizon review changes the diagnosis, not the immediate live set.** INTL D-1 remains positive, US D-1 is the weak and market-dominated sleeve, and D-2 looks strongest only in shadow. Keep live INTL-only.
4. **Guard promotion and mid-tier kills remain gated.** Apr 19 / Apr 22 evidence thresholds unchanged.
5. **Live TP is INTL-only for now.** `yes_lotto`, `yes_edge_5_plus`, and `no_mid` can route tracked SELLs; US TP stays shadow-only and NO `no_core`/`no_expensive` still do not route live exits.

---

## URGENT — Live Operations (affects running system)

| #   | Item                                                          | Why                                                                                                                                                                                                                                                                                                                                                          | Status   |
| --- | ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------- |
| U1  | **Startup CLOB reconciliation**                               | Syncs DB with CLOB on restart, detects fills, cancels stale                                                                                                                                                                                                                                                                                                  | **DONE** |
| U2  | **Fill monitor checks sent+acked+partial**                    | Catches fire-and-forget orders that didn't update DB                                                                                                                                                                                                                                                                                                         | **DONE** |
| U3  | **`python -m scripts.reconcile_live [--fix]`**                | Polymarket Data API vs DB — creates missing positions                                                                                                                                                                                                                                                                                                        | **DONE** |
| U4  | **Cancel-and-replace stale orders (U5)**                      | Await CLOB cancel before placing new order — no race                                                                                                                                                                                                                                                                                                         | **DONE** |
| U5  | **Fill_monitor mode='live'**                                  | Was defaulting to 'dry' — live fills invisible to lifecycle                                                                                                                                                                                                                                                                                                  | **DONE** |
| U6  | **Partial fill tracking**                                     | Any fill creates position (was 0.9 threshold, missed 50-89%)                                                                                                                                                                                                                                                                                                 | **DONE** |
| U7  | **Config safety**                                             | V2_LIVE_CITIES filter empty strings, allocations use actual set                                                                                                                                                                                                                                                                                              | **DONE** |
| U8  | **Reconcile dedup + commit order**                            | Check for existing position before create, commit after success                                                                                                                                                                                                                                                                                              | **DONE** |
| U9  | **Canonical MtM backend unification**                         | Live loss-cap path still relies on fragile ATTACH-based market_snapshots reads via trading tier. Build explicit market-tier MtM helper; dashboard redesign out of scope.                                                                                                                                                                                     | **DONE** |
| U10 | **V2 lock file race + FD exhaustion**                         | O_TRUNC race allowed duplicate processes, SQLite connections leaked, FD limit exhausted → crash-loop every ~30 min since Apr 7. 149 live orders churned, 0 fills.                                                                                                                                                                                            | **DONE** |
| U11 | **Story 9 live restart verification + persisted kill-switch** | `hash_recovery_disabled` now persists across restart, startup reconcile honors it, and the Apr 14 launchd restart was verified with exactly one V2 PID plus a GO post-restart health gate.                                                                                                                                                                   | **DONE** |
| U12 | **Replace hash recovery with exact posted-order fingerprint** | `hash_struct()` != CLOB `orderID` (confirmed Apr 14). Hash recovery is permanently disabled. Exact posted price/shares now persist before first post, startup reconcile recovers missing ACKs by matching open orders, identity-write failures reject locally before post, and `reconcile_live --fix` remains the fallback for already-filled downtime gaps. | **DONE** |

### Restart Recovery Status (Story 9)

**Hash-based recovery is dead.** `hash_struct()` != CLOB `orderID` — confirmed on first
live order (order 3577, Apr 14 22:15 UTC). The CLOB server assigns its own order ID,
not the EIP-712 struct hash. Kill-switch triggered and persisted correctly.

The fill-loss-on-restart gap remains open for orders where the process dies between CLOB
post and ACK write. Workaround: `python -m scripts.reconcile_live --fix` after restart.

Next: Hash recovery is retired. U12 exact posted-order fingerprint recovery is live for still-open in-flight orders; use `python -m scripts.reconcile_live --fix` for already-filled downtime gaps.

Status:
- Story 9 infrastructure (order_hash column, runtime_state, validation gate) is live and
  useful for diagnostics. Hash recovery path disabled by persisted mismatch.
- P1c-a guard shadow persistence is live and independent of the hash issue.
- H17 passive slippage fix is live and independent.

## HIGH — PF 1.5 Pillars (quant-approved plan, 2026-04-12)

| #     | Pillar | Item                                                                                                                     | Status     | Date                                    |
| ----- | ------ | ------------------------------------------------------------------------------------------------------------------------ | ---------- | --------------------------------------- |
| P1a   | P1     | **Exceedance model** — p_bucket_hit per city/hour                                                                        | **DONE**   | Apr 12                                  |
| P1b   | P1     | **FP backtest** — +$330 delta, b/c 3.91, 67% active-date                                                                 | **DONE**   | Apr 12                                  |
| P1c   | P1     | **Guard in ExitMonitor (shadow)** — frozen spec, 3 audit rounds                                                          | **SHADOW** | Apr 12                                  |
| P1c-a | P1     | **Guard shadow evidence integrity** — freeze eval window, export replayable shadow data, verify restart-safe counters    | **DONE**   | Apr 14                                  |
| P1d   | P1     | **XGB fitted guard feature** — logistic model on bucket-hit                                                              | BLOCKED    | ~Apr 19 (needs 7d shadow)               |
| P1e   | P1     | **Dedicated guard exit (execute_guard_exit)** — first-class sell                                                         | BLOCKED    | OOS 70% active-date gate                |
| P3a   | P3     | **NO sizing overlay** — XGB <5% up, 5-10% haircut, calibration                                                           | **DONE**   | Apr 12                                  |
| P4a   | P4     | **Drawdown throttle** — 5%→0.8x, 10%→0.5x, 15%→0.25x                                                                     | **DONE**   | Apr 12                                  |
| P4b   | P4     | **City concentration cap** — 25% live, 35% dry                                                                           | **DONE**   | Apr 12                                  |
| P5    | P5     | **Alpha decay analysis** — model D-1 edge lifecycle                                                                      | DONE       | Apr 21 (packaged; `KEEP_HOLD_BASELINE`) |
| P6a   | P6     | **Region scorecard** — rolling 14d PF per region×side, extended to region×lead×side before any US or D-2 routing changes | **DONE**   | Apr 20                                  |
| P6b   | P6     | **Shadow segment governance** — all kills need 10+ dates + stat test                                                     | COLLECTING | ~Apr 22 (need 10+ dates)                |
| P7    | P7     | **Joint replay** — bankroll-aware validation, all layers                                                                 | **DONE**   | Apr 12                                  |

### Guard Shadow → Live Promotion Timeline

| Date       | Question                            | Action                                                                                                                                                                              |
| ---------- | ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Apr 12     | —                                   | Guard shadow deployed. Sizing overlay + drawdown throttle live.                                                                                                                     |
| **Apr 19** | **Is the guard real?**              | 7d OOS shadow data. Re-run backtest on new dates only. Active-date hit rate ≥ 70%? If yes → build P1d (XGB fitted feature) + P1e (guard exit). If no → inspect misses, keep shadow. |
| **Apr 22** | **Less lotto-dependent? PF > 1.5?** | 10+ post-epoch dates. Re-run joint replay. Without-top-10 positive? Segment kill/scale decisions (P6b). Alpha decay (P5). Region scorecard (P6a).                                   |

### Key Evidence Gates (unchanged)

| Decision             | Gate                                                               |
| -------------------- | ------------------------------------------------------------------ |
| Guard → live         | Net $ delta positive, b/c > 2.0, OOS active-date ≥ 70%             |
| Kill a segment       | 10+ post-epoch dates, 100+ trades, Wilson 95% CI below breakeven   |
| Kill a region×side   | 3 consecutive weeks PF < 0.90                                      |
| Enable partial exits | Full exits validated first, then shadow partials +$ delta 14+ days |

## HIGH — Other Items

| #   | Item                                                 | Why                                                                                                                                                                                                                                                                        | Status                                    |
| --- | ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| H17 | **Slippage gate blocks passive limit orders**        | Wide-spread orders now route to `PassiveLimit` instead of being rejected, and passive skip reasons reject locally without attempting order creation.                                                                                                                       | **DONE**                                  |
| H18 | **Auto-tier epoch filter + persistence**             | `scripts/auto_tier` now enforces `market_date >= DRY_EPOCH_DATE`, persists `city_tier_state` / `tier_audit_log`, and feeds the current tier recommendation into governance / roster review artifacts.                                                                      | DONE (validated Apr 20)                   |
| H19 | **Tracked trailing TP live (INTL eligible sleeves)** | Apr 17 shipped the initial `yes_lotto` live rollout and verified the tracked SELL path. Apr 18 widened INTL live TP to `yes_lotto`, `yes_edge_5_plus`, and `no_mid`. US TP remains shadow-only, and `no_core` / `no_expensive` still do not route live exits.              | **LIVE** (Apr 17 initial, Apr 18 widened) |
| H20 | **Remove sigma from sizing overlay**                 | Sigma double-counts uncertainty: once in probability (correct, Brier -2.4%) and again in sizing (redundant, costs +$1,176 P&L). `_sizing_multiplier()` now keeps sigma out of position sizing while preserving sigma in `model_server.predict()` and isotonic calibration. | DONE (validated Apr 17)                   |
| H1  | **Automated redemption live test**                   | NegRiskAdapter ABI fixed, tested on losers.                                                                                                                                                                                                                                | WAIT                                      |
| H2  | **TP sell order tracking**                           | TP exits are now persisted as tracked SELL orders with `order_action` / `source_position_id` / `exit_reason`, incremental SELL fill handling, and restart-aware SELL reconcile in `v2/main.py`. Required plumbing for H19 is now in place.                                 | DONE (validated Apr 17)                   |
| H3  | **XGB backtest analysis** (38/38 DONE)               | 20,783 predictions, 81.2% HR. Brier analysis pending.                                                                                                                                                                                                                      | ANALYSIS                                  |
| H10 | **Data retention policy**                            | Tier-aware market maintenance: raw 3d, snapshots hybrid 30d, BBO 30d.                                                                                                                                                                                                      | **DONE**                                  |
| H11 | **Reprice race condition**                           | CLOB cancel must succeed before DB update + new order. Sent-without-ID blocked.                                                                                                                                                                                            | **DONE**                                  |
| H16 | **Minimum order size fix**                           | OMS re-checks 5-share minimum after risk-gate sizing and rejects locally before exchange placement.                                                                                                                                                                        | **DONE**                                  |
| H4  | **Ops observability system (Option B)**              | ops_metrics + ops_alerts + pnl_daily + dashboard sparklines + macOS/Telegram alerts.                                                                                                                                                                                       | **DONE**                                  |
| H5  | **City filter leak**                                 | Defense-in-depth filter in signal_engine.py + OMS. V2 restarted.                                                                                                                                                                                                           | **DONE**                                  |
| H6  | **HRRR "Missing forecasts" errors**                  | HRRR/GraphCast now optional — graceful degradation.                                                                                                                                                                                                                        | **DONE**                                  |
| H7  | **XGB warm-start stale**                             | Was checking weather.db instead of trading.db (3-tier split bug). Fixed.                                                                                                                                                                                                   | **DONE**                                  |
| H8  | **Parallel dry OMS**                                 | Shadow dry run for all 44 cities alongside live. Same filters/strategy.                                                                                                                                                                                                    | **DONE**                                  |
| H9  | **Position dedup**                                   | create_position checks existing order_id+mode before INSERT. Istanbul 8C merged.                                                                                                                                                                                           | **DONE**                                  |

## OPS — Full Observability System (Option B)

**Goal**: Automated metrics collection + threshold alerting + trend dashboard. Blocks scaling past $500.

### OPS-1: Metrics Persistence (ops_metrics table + V2 task)

| #      | Component                           | Frequency  | What it captures                                                                                                                                                                                                                      |
| ------ | ----------------------------------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| OPS-1a | `ops_metrics` table                 | 15min      | heartbeat_age, signal_count, order_count, fill_count, cancel_count, reject_count, open_positions, daily_pnl, wallet_usdc, forecast_age_max, station_age_max, hrrr_coverage_pct, redis_cache_hits, exit_monitor_checks, tp_activations |
| OPS-1b | V2 async task `_ops_metrics_loop()` | 15min      | Writes row to ops_metrics. Checks thresholds. Logs WARNING/CRITICAL for breaches.                                                                                                                                                     |
| OPS-1c | Startup bootstrap                   | On restart | First row immediately so dashboard has data.                                                                                                                                                                                          |

### OPS-2: Execution Quality Tracking

| #      | Metric                                                                    | Frequency                  | Decision threshold                                                                                   |
| ------ | ------------------------------------------------------------------------- | -------------------------- | ---------------------------------------------------------------------------------------------------- |
| OPS-2a | Fill rate by city, by algo, by hour                                       | Per-cycle aggregated daily | If <10% for any city → investigate book depth                                                        |
| OPS-2b | Slippage: target vs fill price trend                                      | Per-fill                   | If avg >5% → switch algo routing                                                                     |
| OPS-2c | Cancel classification (timeout/empty book/repriced)                       | Per-cancel                 | If >80% timeout → extend PassiveLimit or switch to LimitWithEscalation                               |
| OPS-2d | CLOB error classification (rejection type)                                | Per-error                  | If nonce/balance errors → halt + alert                                                               |
| OPS-2e | Latency: signal→order→fill (P50/P95)                                      | Per-fill                   | If P95 >60s → investigate                                                                            |
| OPS-2f | Live-scope funnel: blocked → emitted → no-order/rejected/cancelled/filled | Daily validator run        | If silent no-order or cancel share dominates, investigate gating/routing before changing live policy |

### OPS-3: Model Accuracy Drift (daily)

| #      | Metric                                                   | Source                    | Threshold                                      |
| ------ | -------------------------------------------------------- | ------------------------- | ---------------------------------------------- |
| OPS-3a | Yesterday predictions vs WU actual — per city, per model | v2_signals + wu_daily     | MAE rising 3 consecutive days → retrain        |
| OPS-3b | Brier score trend (7d rolling)                           | v2_signals + v2_positions | If raw > calibrated by <5% → recalibrate sigma |
| OPS-3c | Sigma calibration coverage                               | sigma_calibration_state   | If <50% live cities calibrated → WARNING       |
| OPS-3d | XGB feature coverage (atmospheric cols not null %)       | nwp_forecasts             | If <60% for any city → backfill                |

### OPS-4: P&L Attribution (daily snapshot)

| #      | Metric                                      | Persisted to      | Use                          |
| ------ | ------------------------------------------- | ----------------- | ---------------------------- |
| OPS-4a | Daily realized P&L by city, side, lead      | `pnl_daily` table | Equity curve, drawdown calc  |
| OPS-4b | Cumulative equity (not computed on-the-fly) | `pnl_daily`       | Dashboard sparkline          |
| OPS-4c | Win rate rolling 7d/30d                     | `pnl_daily`       | Drift detection              |
| OPS-4d | Profit factor rolling 7d/30d                | `pnl_daily`       | If PF <1.0 for 7d → CRITICAL |
| OPS-4e | Max drawdown from peak                      | `pnl_daily`       | If >25% → halt               |

### OPS-5: Data Pipeline Health (15min)

| #      | Check                       | Source                    | Threshold                                |
| ------ | --------------------------- | ------------------------- | ---------------------------------------- |
| OPS-5a | Forecast freshness per city | Redis pm:forecasts:*      | Any city >4h stale → WARNING             |
| OPS-5b | Station obs freshness       | Redis pm:obs:*            | Any city >2h stale → WARNING             |
| OPS-5c | HRRR availability (US only) | Redis + logs              | <50% US cities with fresh HRRR → WARNING |
| OPS-5d | Market snapshot lag         | market_snapshots.fetch_ts | If >10min → WARNING                      |
| OPS-5e | METAR batch health          | Collector logs            | 3 consecutive batch failures → WARNING   |

### OPS-6: Alerting (threshold → action)

| Trigger                             | Severity | Action                       |
| ----------------------------------- | -------- | ---------------------------- |
| Heartbeat stale >5min               | CRITICAL | macOS notification + log     |
| Daily loss >80% of cap              | CRITICAL | macOS notification           |
| No fills in 4h during market hours  | WARNING  | Log + dashboard banner       |
| Model training failed               | WARNING  | Log + dashboard banner       |
| Wallet USDC < 50% bankroll          | CRITICAL | Halt new orders              |
| PF <1.0 rolling 7d (live)           | WARNING  | Review tiers                 |
| 5+ consecutive risk gate fail-opens | CRITICAL | Already wired (risk_gate.py) |
| Drawdown from peak >25%             | CRITICAL | Halt + review                |

### OPS-7: Dashboard Integration

| #      | Component                             | Endpoint                                           |
| ------ | ------------------------------------- | -------------------------------------------------- |
| OPS-7a | `/api/ops-metrics`                    | Time series of ops_metrics (sparklines)            |
| OPS-7b | `/api/ops-alerts`                     | Active alerts with severity + age                  |
| OPS-7c | "System Health" tab in dashboard.html | Sparklines for 15 KPIs, alert banner, trend arrows |
| OPS-7d | `/api/pnl-daily`                      | Daily P&L snapshots for equity curve               |

## Live Status — $500 / 5 Grind Cities

> **Historical snapshot (Apr 9).** Current state: $2.5K, 10 INTL cities. See header above.

**First live trades confirmed Apr 9.** 6 positions open:
- Istanbul 8°C NO — 37.1 shares @ $0.76 (no_expensive, merged partial fills)
- Istanbul 10°C NO — 9.9 shares @ $0.82 (no_expensive)
- Taipei 31°C NO — 6.8 shares @ $0.74 (no_expensive)
- Taipei 32°C NO — 7.3 shares @ $0.74 (no_expensive)
- NYC 56-57 YES — 5.0 shares @ $0.06 (yes_lotto)
- NYC 58-59 YES — 5.0 shares @ $0.15 (yes_edge_5_plus)

Wallet: $2,809.95 USDC. Live bankroll: $500 (compounding).
Cities: NYC, Dallas, Warsaw, Taipei, Istanbul.
All GTC limit orders. Hold-to-binary exit.

### Scaling Plan
1. **This week (Apr 9-13)**: $500 / 5 cities. Confirm fills track across restarts. Run `reconcile_live` daily.
2. **Apr 13**: 6+ resolved dates → check PF holds > 1.50
3. **Apr 22**: Tier decisions with 14d calibrated data → scale to $2K / 10 cities
4. **May**: $5K / 20+ cities (excluding proven losers)

---

## This Week (Apr 7-13) — Actionable

### MM Hybrid — DONE (2026-04-07)

7 stories, 71 tests, 10 new files, ~5,000 lines. 4-agent audit with 18 fixes. Wired into `v2/main.py` as 16th task. MM dashboard on port 8071. EOD jobs: resolve + rollup at 00:15 UTC. See `docs/STORIES.md` for full story breakdown.

| #    | Task                                                                                      | Status |
| ---- | ----------------------------------------------------------------------------------------- | ------ |
| MM-1 | **Architecture + MMOrderManager**: `v2/mm_oms.py`, `v2/mm_schema.py`, `v2/mm_bankroll.py` | DONE   |
| MM-2 | **Informed quote engine**: `v2/mm_engine.py` — isotonic fair value, lean/symmetric modes  | DONE   |
| MM-3 | **Requote loop**: `v2/mm_loop.py` — 30s cycle + event-driven triggers                     | DONE   |
| MM-4 | **Inventory + risk**: per-bucket $25 net, per-city $100 gross, -10% circuit breaker       | DONE   |
| MM-5 | **Dry-run MM**: `v2/mm_dry_sim.py` — BBO fill sim, RT matching, all 44 cities             | DONE   |
| MM-6 | **MM dashboard**: `mm_dashboard_api.py` — port 8071, fill rate, RT%, P&L, inventory       | DONE   |
| MM-W | **Wiring**: v2/main.py integration as 16th async task, EOD resolve + rollup               | DONE   |

### MM Engine Deferred Items (low priority, from 4-agent audit)

| #     | Item                                                                               | Severity | Notes                                    |
| ----- | ---------------------------------------------------------------------------------- | -------- | ---------------------------------------- |
| MM-D1 | DST: analytics hour slicer hardcoded -4h (EDT only), off by 1h Nov-Mar             | Low      | Only affects hour-dimension analytics    |
| MM-D2 | Redis pipeline: O(N) round trips per city per cycle in `mm_loop._get_city_bbo`     | Low      | Perf, not correctness                    |
| MM-D3 | Dashboard XSS: innerHTML with unescaped DB values                                  | Low      | Controlled data, internal dashboard only |
| MM-D4 | Dashboard 500s: no global exception handler, raw stack traces on DB error          | Low      | Internal dashboard only                  |
| MM-D5 | `_mid_history` leak: keys for resolved markets never cleaned (restart clears)      | Low      | Memory, bounded by cycle count           |
| MM-D6 | Spike shares: widened price doesn't recalculate shares (minor P&L skew in dry-run) | Low      | Dry-run only                             |
| MM-D7 | API limit param: `/api/mm/fills?limit=999999` unbounded                            | Low      | Internal dashboard only                  |
| MM-D8 | `local_hour`: listed in `slice_by` docstring but not implemented as dimension      | Low      | Analytics gap                            |
| MM-D9 | Monotonic clock: cooldown timers use `time.time()` instead of `time.monotonic()`   | Low      | NTP jump risk, unlikely                  |

### Directional Validation (P0 — runs in parallel)

| #    | Task                                       | Blocker?            | ETA                                                                                                           |
| ---- | ------------------------------------------ | ------------------- | ------------------------------------------------------------------------------------------------------------- |
| V-1  | Apr 7 positions resolve → first batch P&L  | Time (WU publishes) | Apr 8                                                                                                         |
| V-2  | XGB backtest analysis (batch 1: 38 cities) | XGB running (11/38) | ~Apr 9                                                                                                        |
| V-2b | XGB backtest batch 2: 6 new cities         | After V-2           | `python -m scripts.xgb_backtest_batch --cities Amsterdam Busan Helsinki Jakarta "Kuala Lumpur" "Panama City"` |
| V-3  | Daily P&L review + signal quality check    | None                | Daily                                                                                                         |
| V-4  | Accumulate 6+ resolved dates for go-live   | Time                | Apr 13                                                                                                        |

### Infrastructure (P1 — do when convenient)

| #   | Task                                              | Blocker?  | Est       |
| --- | ------------------------------------------------- | --------- | --------- |
| I-1 | Compress remaining backups + delete monolithic DB | XGB batch | After XGB |
| I-2 | Dashboard screenshot verify                       | None      | 10 min    |

---

## Next Week (Apr 14-20)

> **Historical snapshot.** Live trading is now active at $2.5K / 10 cities.

### If go-live passes (PF > 1.5 on Apr 13):

| #   | Task                                              | Notes                   |
| --- | ------------------------------------------------- | ----------------------- |
| L-1 | Go live D-1 ($5K, all cities)                     | Flip trade_enabled      |
| L-2 | **MM pivot → passive directional execution**      | See MM-P below          |
| L-3 | D-0 shadow analysis → enable INTL D-0 if PF > 1.3 | Week 2 expansion        |
| L-4 | Scale bankroll to $10-25K in tight-spread cities  | Based on depth analysis |

### If go-live fails:

| #   | Task                                     | Notes                               |
| --- | ---------------------------------------- | ----------------------------------- |
| F-1 | Diagnose: which cities/leads are losing? | Per-city P&L breakdown              |
| F-2 | Tighten edge filters (raise MIN_EDGE?)   | If PF 1.0-1.5                       |
| F-3 | Extend dry run 1 more week               | If inconclusive (<6 resolved dates) |

---

## MM Pivot: Passive Directional Execution (from Apr 8 analysis)

**Context**: Standalone spread-capture MM is NOT viable on weather binaries. 140 fills, $0 spread captured, $3.85 rebate income, 269x less capital-efficient than directional. Root causes: no mean reversion (prices converge to 0/1), one-sided flow (17min+ between opposite fills), no hedging, 67.8% bid adverse selection.

**Decision**: Kill standalone MM. Repurpose infrastructure for better directional execution + rebate harvesting.

### Phase 1: Passive Directional Execution (replaces AggressiveTaker)

| #     | Task                                                                                                                                                                    | Value                     | Est                     |
| ----- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- | ----------------------- |
| MM-P1 | **One-sided passive posting**: Model says NO → post bid at model price, wait for fill. Never quote both sides. Saves 2-5c spread per fill ($669 slippage on 140 fills). | $30-50/day saved slippage | Medium                  |
| MM-P2 | **Rebate harvesting**: Passive limit orders automatically earn 25% maker rebate. At $3K/day directional volume → $5-10/day free.                                        | $5-10/day                 | Free (comes with MM-P1) |
| MM-P3 | **Redirect MM bankroll to directional**: $2K MM bankroll → directional at 49% ROI = ~$50-80/day opportunity cost recovered.                                             | $50-80/day                | Config change           |

### Phase 2: Cross-Bucket Spread (genuine MM opportunity)

| #     | Task                                                                                                                                                       | Value                     | Est    |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- | ------ |
| MM-P4 | **Cross-bucket hedging**: Buy underpriced YES on bucket A, sell overpriced YES on bucket B (same city, same date). Partially hedged — buckets sum to 100%. | New revenue stream        | High   |
| MM-P5 | **Low-information window quoting**: Quote during 4-6h quiet periods between NWP updates (GFS 00/06/12/18Z + 4h). Widen/pull before forecast publishes.     | Reduced adverse selection | Medium |
| MM-P6 | **D-2/D-3 quoting only**: Fresh markets have wider spreads, less informed flow. D-0 is maximum adverse selection.                                          | Better fill quality       | Low    |

### Phase 3: Liquidity Rewards (if available)

| #     | Task                                                                                                                                                                                                       | Value                 | Est   |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------- | ----- |
| MM-P7 | **Monitor Polymarket Liquidity Rewards program**: If Q-Score rewards launch for weather markets, the existing MM infrastructure + 80% uptime = revenue from rewards pool ($5M+). Keep infrastructure warm. | $50-500/day potential | Watch |

### What to keep vs kill

| Component                           | Keep/Kill    | Reason                                         |
| ----------------------------------- | ------------ | ---------------------------------------------- |
| BBO WebSocket + REST fallback       | **Keep**     | Needed for TP exit pricing + passive execution |
| mm_fill_log / mm_quote_log          | **Keep**     | Execution analytics                            |
| mm_positions / mm_orders            | **Keep**     | Inventory tracking for cross-bucket            |
| MMOrderManager (dual-sided quoting) | **Kill**     | Dual-sided = adverse selection trap            |
| mm_dry_sim (RT matching)            | **Kill**     | No round trips on weather binaries             |
| mm_bankroll ($2K separate)          | **Redirect** | Merge into directional bankroll                |
| MM dashboard (port 8071)            | **Pause**    | Restart if cross-bucket or rewards launched    |

---

## Quant Backlog (from Apr 6 review)

| #    | Item                                                                                                                                                                                                                                                       | Value                                           | Effort                                | Priority      |
| ---- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------- | ------------------------------------- | ------------- |
| Q-1  | **Alpha decay timing optimization** — merged into P5 alpha decay analysis                                                                                                                                                                                  | Keep Apr 22 work on one thread                  | -                                     | MERGED -> P5  |
| Q-2  | **Cross-city spatial correlation** — Philly cold → NYC cold 2-6h later. Neighbor alert: if any city in region shows METAR surprise >2°F, widen all quotes in that group 10 min. Also: forecast bust propagation (GFS busts Chicago → likely busts nearby). | MM adverse selection defense, new signal source | Medium                                | MM Week 2     |
| Q-2b | **Synoptic regime detection** — polar vortex, heat dome, jet stream position affect entire regions. If 5+ cities bust same direction → regime shift → widen ALL regional quotes. Explicit regime state feature for XGB.                                    | Better risk mgmt + model feature                | High                                  | MM Week 2     |
| Q-3  | **Regime sizing** — size up when ensemble spread is tight (models agree)                                                                                                                                                                                   | Better sizing                                   | Low (ensemble_spread already in data) | Next week     |
| Q-4  | **Kalshi arbitrage** — same weather, different exchange/price                                                                                                                                                                                              | Risk-free overlay                               | High (exchange integration)           | After go-live |
| Q-5  | **Multi-exchange MM** — MM on Kalshi + Polymarket simultaneously                                                                                                                                                                                           | 2x MM surface area                              | High                                  | After Kalshi  |
| Q-6  | **Flow toxicity** — detect informed orders in BBO to avoid adverse selection                                                                                                                                                                               | Improves MM edge                                | Medium (BBO pattern analysis)         | After MM live |

---

## Bucket Calibration & Tier Optimization (from Apr 8 analysis)

**Problem**: OLS (and XGB) models calibrate sigma to temperature RMSE, not bucket outcomes.
`norm.cdf` converts point estimate → bucket probs using a sigma that's too narrow.
Result: 15% systematic NO overconfidence (p<0.0001, n=2,234 V1+V2 combined).
Both OLS and XGB share the same `norm.cdf` bottleneck. Bucket probs are wrong for BOTH models.

### Phase 1: Brier-Optimal Sigma (P0 — non-blocking, do NOW)

| #    | Task                                                                                                                            | Blocker? | Status   |
| ---- | ------------------------------------------------------------------------------------------------------------------------------- | -------- | -------- |
| BC-1 | **Brier-optimal sigma for OLS**: scan multipliers [0.7-2.0] per city per lead, pick min Brier. `sigma_calibration_state` table. | None     | **DONE** |
| BC-2 | **Brier-optimal sigma for XGB**: same approach. OLS avg 10.9%, XGB avg 17.0% Brier improvement.                                 | None     | **DONE** |
| BC-3 | **Wire into predict()**: `sigma_multiplier` param on OLS+XGB, ModelServer loads+passes, `v2_signals.sigma_multiplier` column.   | BC-1     | **DONE** |
| BC-4 | **Per-side isotonic**: `side` column in PK, trainer runs NO/YES/pooled per source.                                              | BC-1     | **DONE** |

### Phase 1b: Backtest Validation (before deploying sigma fix)

| #    | Task                                                                                                                                          | Blocker?   | Status   |
| ---- | --------------------------------------------------------------------------------------------------------------------------------------------- | ---------- | -------- |
| BC-5 | **Historical Brier backtest**: OLS -6.8%, XGB -10.6% Brier improvement. All sides, regions, models improve. Gate passed.                      | BC-1, BC-2 | **DONE** |
| BC-6 | **`sigma_multiplier` column in v2_signals**: added in BC-3 (DEFAULT 1.0). Existing rows = 1.0 (uncalibrated). New rows log active multiplier. | BC-3       | **DONE** |

### Phase 2: Deploy + Monitor (post-backtest validation)

Sigma fix **DEPLOYED** 2026-04-08 19:28 UTC. 551 signals generated, 62 with non-1.0 multiplier (D-1 leads).
Coverage: 25 cities calibrated (of 44). ~25 cities need 2-3 more resolved dates (~3-5 days). D-0/D-2 calibrations auto-populate as dates resolve via 6h trainer loop.

| #     | Task                                                                                                                                                                              | Blocker? | Status   |
| ----- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | -------- |
| BC-7  | **Calibration monitoring dashboard**: `/api/calibration` (sigma multipliers, Brier by side), `/api/calibration/tiers` (PF per tier, Wilson CI, edge flag). Added to dashboard_v2. | BC-6     | **DONE** |
| BC-8a | **Tier PF tracker**: 10 tiers, Wilson 95% CI vs breakeven, EDGE/NO_EDGE/UNCERTAIN flags. Live on dashboard, refreshes 30s.                                                        | BC-6     | **DONE** |

### Phase 3: Tier Decisions (after 7 days of calibrated data)

| #     | Task                                                                                                                                       | Blocker?             | Status |
| ----- | ------------------------------------------------------------------------------------------------------------------------------------------ | -------------------- | ------ |
| BC-9  | **Re-evaluate NO 60-75c**: currently PF 0.84-0.95 but sizing is overconfident. With calibrated sigma, re-check. Kill if PF < 1.0 persists. | BC-8a (14 days)      | WAIT   |
| BC-10 | **Scale proven grinds**: 2x NO 50-60c (PF 4.11, sig edge). Scale YES 15-20c (PF 1.27, sig edge).                                           | BC-8a (14 days)      | WAIT   |
| BC-11 | **XGB signal policy**: OLS PF=1.30 vs XGB PF=1.16. If decorrelation adds value, use ensemble. If not, demote XGB to confirmation-only.     | BC-8a + XGB backtest | WAIT   |
| BC-12 | **Kill YES 30c+ if still -EV**: V2 PF 0.94 but V1+V2 combined shows edge (CI [37-56%] vs 35% BE). Re-evaluate with calibrated data.        | BC-8a (14 days)      | WAIT   |
| BC-13 | **YES 20-30c US vs INTL split**: US PF 0.63 (n=19), INTL PF 1.97 (n=30). Both too small to act. Re-evaluate at n=50+ per region.           | BC-8a (14 days)      | WAIT   |

### Analytics & Decision Rules (ongoing)

| Metric                         | Source                          | Frequency | Decision threshold                                                      |
| ------------------------------ | ------------------------------- | --------- | ----------------------------------------------------------------------- |
| Brier score per side per model | v2_signals + v2_positions       | Daily     | If raw Brier > calibrated Brier by <5%, sigma is drifting — recalibrate |
| Tier PF with Wilson CI         | v2_positions                    | Daily     | If CI fully below BE for 14+ days → kill tier                           |
| Tier PF with Wilson CI         | v2_positions                    | Daily     | If CI fully above BE for 14+ days → scale tier                          |
| Model prob vs actual WR by bin | v2_signals + v2_positions       | Weekly    | Gap should shrink from 15% to <5% post-sigma-fix                        |
| NO overconfidence gap          | v2_signals + v2_positions       | Weekly    | Target: <5% gap in 80-100% model prob bins                              |
| XGB vs OLS PF ratio            | v2_positions (by signal_source) | Weekly    | If XGB PF < 1.0 for 3 weeks → demote to filter                          |
| Daily Sharpe (annualized)      | v2_positions daily P&L          | Weekly    | Target: >8.0. If <5.0, review tier allocation.                          |

### Key Statistical Ground Rules

- **Don't cut tiers until CI fully below breakeven** (Wilson 95% CI on WR vs avg entry price)
- **Don't scale tiers until CI fully above breakeven** for 14+ days post-calibration
- **Fix sigma BEFORE making tier decisions** — current PFs are distorted by overconfident sizing
- **V1+V2 combined data for contested decisions** — V2-only sample too small for many tiers
- **XGB backtest not blocking** — calibrate on existing data, refine when backtest completes

---

## Go-Live Decision (Apr 13)

Target: PF > 1.5 sustained across 6+ resolved dates with isotonic + hold-to-binary.
- D-1 dry run P&L is the primary signal
- D-0/D-2 shadow simulation informs expansion
- MM dry-run data supplements the decision (spread capture validation)
- See `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md` for full gates and checklist

---

## Pre-Live Checklist (from 5-agent audit, 2026-04-07)

### CRITICAL — blocks ALL live trading

| #   | Bug                                                                               | File                  | Fix                                                                     | Status         |
| --- | --------------------------------------------------------------------------------- | --------------------- | ----------------------------------------------------------------------- | -------------- |
| C1  | No fill tracking in live — ACKED orders never become FILLED, no positions created | `v2/oms.py`           | Async fill monitor loop (polls ACKED, detects fills, creates positions) | **DONE**       |
| C2  | Signal pipeline blocked 60-300s per live order (sequential algo await)            | `v2/oms.py`           | Fire-and-forget via ensure_future, fill monitor handles lifecycle       | **DONE**       |
| C3  | MM `post_only` NOT passed to CLOB — would send taker orders, pay 5% fee           | `v2/mm_engine.py`     | **N/A** — MM disabled (standalone MM killed Apr 8)                      | **CLOSED**     |
| C4  | MM ask-side sends BUY instead of SELL — doubles long exposure                     | `v2/mm_engine.py`     | **N/A** — MM disabled                                                   | **CLOSED**     |
| C5  | No MM live fill detection — `_check_dry_fills` gated by `mode=="dry"`             | `v2/mm_loop.py`       | **N/A** — MM disabled                                                   | **CLOSED**     |
| C6  | Shutdown doesn't cancel live CLOB orders — orphans fill untracked                 | `v2/main.py`          | _cancel_live_orders_on_shutdown() + exchange.cancel_all()               | **DONE**       |
| C7  | Stale forecasts used without age check — could trade on hours-old data            | `v2/signal_engine.py` | fetch_ts age check before predict()                                     | **DONE** (QF3) |

### HIGH — fix before first dollar

| #   | Bug                                                                           | File                     | Status                                                          |
| --- | ----------------------------------------------------------------------------- | ------------------------ | --------------------------------------------------------------- |
| H1  | Startup cleanup cancels DB but not CLOB orders — ghost fills                  | `v2/main.py`             | **DONE** — exchange.get_open_orders() + cancel_all() at startup |
| H2  | LimitWithEscalation overwrites first order ID — partial fills lost            | `v2/execution.py`        | **DONE** — clob_responses list tracks all IDs                   |
| H3  | Iceberg tracks only first chunk — rest orphaned                               | `v2/oms.py`              | Already tracked via clob_responses list in IcebergOrder         |
| H4  | No fee accounting in live P&L                                                 | `v2/position_manager.py` | **DONE** — taker fee deducted at resolution                     |
| H5  | No retry on CLOB API failures — network hiccup kills order                    | `v2/exchange.py`         | **DONE** — 1 retry with 2s backoff on place + cancel            |
| H6  | `pull_all` marks DB cancelled but CLOB order stays live on failure            | `v2/mm_oms.py`           | **CLOSED** — MM disabled                                        |
| H7  | No bulk `cancel_all()` — serial cancels take minutes for 200+ quotes          | `v2/exchange.py`         | **DONE** — concurrent cancel_all() via asyncio.gather           |
| H8  | `db_router` doesn't set WAL mode — write contention with 16 tasks             | `db_router.py`           | **DONE** (QF1)                                                  |
| H9  | MM dashboard bound to `0.0.0.0` — exposed to network                          | `mm-dashboard.plist`     | **DONE** (QF2)                                                  |
| H10 | TP sell path is DB-only — no CLOB sell order placed                           | `v2/position_manager.py` | **DONE** — routes through Exchange SELL in live mode            |
| H11 | OLS `predict()` hits SQLite every call via `check_staleness()`                | `bayesian_temp.py`       | **DONE** — 5-min TTL cache per city                             |
| H12 | `V2_TRADE_MODE` not in launchd plist (defaults dry — safe, update when ready) | `v2.plist`               | Config only — add when ready to go live                         |
| H13 | XGB feature count mismatch US/INTL — no assertion guard                       | `xgboost_temp.py`        | **DONE** (QF4)                                                  |
| H14 | HRRR watcher doesn't update main forecast Redis cache                         | `v2/hrrr_watcher.py`     | **DONE** — writes to pm:forecasts:{city}:{date} hrrr field      |

### Quick fixes (no code risk, do now)

| #   | Fix                                            | Est    | Status |
| --- | ---------------------------------------------- | ------ | ------ |
| QF1 | Set WAL mode in `db_router.get_conn()` (H8)    | 2 min  | DONE   |
| QF2 | Change MM dashboard to `--host 127.0.0.1` (H9) | 1 min  | DONE   |
| QF3 | Add forecast age check in signal engine (C7)   | 10 min | DONE   |
| QF4 | Add XGB feature count assertion (H13)          | 5 min  | DONE   |

### Limit-Only Enforcement (Apr 8)

All order paths verified limit-only (GTC). AggressiveTaker removed from select_algo.
Exchange.place_order() hardcoded to OrderType.GTC. No market orders possible.

### Medium Severity Sweep (Apr 9) — ALL DONE

3-agent parallel fix. 14 items, zero deferred.

| #   | Fix                                            | File                 | Status   |
| --- | ---------------------------------------------- | -------------------- | -------- |
| M1  | Redis.keys() → scan()                          | main.py              | **DONE** |
| M2  | TTL_FORECASTS 4h → 8h                          | config.py            | **DONE** |
| M3  | Consecutive failure counter (10→restart)       | main.py              | **DONE** |
| M4  | Lead hours snapped in _dynamic_sigma           | bayesian_temp.py     | **DONE** |
| M6  | ExitMonitor DB hold eliminated                 | exit_monitor.py      | **DONE** |
| M7  | Prediction failure metric                      | signal_engine.py     | **DONE** |
| M8  | IcebergOrder partial success detection         | oms.py               | **DONE** |
| M9  | LimitWithEscalation mid=0 guard                | execution.py         | **DONE** |
| M10 | risk_gate stale snapshot warning               | risk_gate.py         | **DONE** |
| M11 | Per-position error isolation in trailing exits | position_manager.py  | **DONE** |
| M12 | Unparseable bucket label warning               | bucket_calibrator.py | **DONE** |
| M13 | XGB train_cities thread safety                 | xgboost_temp.py      | **DONE** |
| M14 | bayesian_temp KeyError guard                   | bayesian_temp.py     | **DONE** |

### Low/Cosmetic Sweep (Apr 9)

| #   | Fix                                                   | Status   |
| --- | ----------------------------------------------------- | -------- |
| L1  | `if conn:` checks — confirmed correct (not redundant) | **N/A**  |
| L2  | walk_book tolerance → relative 1e-6                   | **DONE** |
| L3  | DAILY_LOSS_CAP_PCT comment clarified                  | **DONE** |
| L4  | Lockfile /tmp → ~/.polymarket_v2.lock                 | **DONE** |
| L5  | sys.exit(1) → raise RuntimeError                      | **DONE** |
| L6  | Risk gate circuit breaker (5 fail-opens → CRITICAL)   | **DONE** |

### Audit Summary (Apr 8-9)

- **4 rounds, 12 agents total, 47 findings + 6 low/cosmetic**
- Critical: 10 found, 10 fixed
- High: 12 found, 12 fixed
- Medium: 14 found, 14 fixed
- Low: 6 found, 5 fixed, 1 confirmed correct
- False positive: 5 (verified not bugs)
- **Everything fixed. Zero deferred. Zero regressions.**

---

## Backlog: D-0 Timing — Kill US D-0 Signals (#67/#68)

> Condensed from `ISSUE_D0_TIMING.md` (archived 2026-04-06). Full analysis: `docs/archive/ISSUE_D0_TIMING.md`.

- **US D-0 is negative at every hours-to-peak bucket** (94 trades, PF 0.48, -$154). Model can't beat an efficient market when weather is observable same-day. D-1 with the same model: PF 1.65, +$353.
- **Running max (#67) is breakeven** (+$3.56, PF 1.05 on 39 trades). Useful for position management (trailing TP), not signal generation. Narrowing divergence >2% is the only profitable intraday signal (+$243 vs -$32 when <2%).
- **Action**: Kill US D-0 signal generation entirely. Keep running max for TP management only. APAC D-0 tentatively retain (PF 2.16, but lotto-dependent). Europe D-0 needs 100+ trades before decision.

---

## Roadmap — Phases to Live

### Phase 0 — Validate Current Fixes (Mar 18–20) ✅ COMPLETE (2026-03-20)
48h dry-run with new code. No regressions. Started 2026-03-18 05:41 UTC.

- [x] Zero D-2+ orders placed — **PASS** (0 found in post-fix data)
- [x] INTL APAC cities blocked during afternoon/evening — **PASS** (0 orders with h2peak < 6h)
- [x] Bug: `run_d0_fast` + `hrrr_morning` + CLI trackers missing metrics — **FIXED** (2026-03-18b)
- [x] All new orders have `local_hour`, `hours_to_peak`, `local_lead` populated — **PASS** (verified 2026-03-20)
- [x] Same or better P&L trajectory — **PASS** (stable through 48h window)
- [x] V2 #25 validation: 48h continuous comparison — **COMPLETE** (56h run, 269K signals, 25 cities)

**Exit criteria**: 2 full days of clean dry-run data. Target: Mar 20 ~06:00 UTC.

### Phase 1 — Execution Pipeline Hardening — SKIPPED (V2 replaces)
Decision 2026-03-19: V1 E1-E6 bugs are architectural. V2 OMS (Wave 7) fixes them all. No point hardening V1.

See Execution Pipeline Hardening section below for historical reference. V2 Wave 7 (#30-34) addresses all of these structurally.

### Phase 2 — Small-Scale Live Test via V2 OMS (Apr 7–17)
$500 bankroll through V2 execution layer, 5 cities (NYC, Chicago, Miami, London, Seoul), D-0 only, 10 days.

- [ ] Fill rate > 80%
- [ ] Slippage < 3%
- [ ] P&L tracking error < $1 vs Data API
- [ ] Zero orphan orders or positions
- [ ] Zero duplicate orders
- [ ] Daily reconciliation clean

**Exit criteria**: 10 days clean on V2 OMS, all KPIs green.

### Phase 3 — Expand Live via V2 (Apr 17 – May 1)
$2,000 bankroll through V2, all 25 cities (21 original + Madrid, Milan, Taipei, Warsaw), D-0 + D-1. Strategy G routing active (OLS-US + XGB-INTL).

- [ ] 2 weeks positive P&L with clean execution
- [ ] Live P&L trajectory tracks dry-run trajectory
- [ ] All cities calibrated (δ_N ≥ 30)
- [ ] Strategy G region routing validated in production

**Exit criteria**: 2 weeks at $2K, positive P&L, clean execution on V2.

### Phase 4 — Full Scale (May 1+)
$4K+ bankroll through V2, compounding with 6x profit-taking, full TP/SL, intraday management.

- [ ] Enable compounding + 6x profit-taking ($60K trigger, take 50%)
- [ ] Enable TP/SL exit strategy
- [ ] Strategy G live: OLS-US lotto+core, XGB-INTL all tiers (region routing)
- [ ] Madrid, Milan, Taipei, Warsaw already onboarded (25 cities total) — validate live performance

### Phase 5 — V2 Cutover (May+)
V2 replaces V1 execution. V1 reduced to collectors-only, then decommissioned.

- [ ] Wave 6: Async collectors + NWS alerts collector + smart polling
- [ ] Wave 7: OMS with region routing (Strategy G), ensemble spread sizing, kill D-2, kill OLS expensive, forecast drift D-1 gate
- [ ] Wave 8: Observability + deployment packaging
- [ ] V2 shadow-trades alongside V1 for 2 weeks
- [ ] V2 takes over, V1 decommissioned

---

## Wave 1 — V1 Bug Fixes & Cleanup ✅ COMPLETE

### #1. Fix timezone lead-time bug in `autoexec.py` ✅
- **Priority**: CRITICAL
- **File**: `trading/autoexec.py` — `get_tradeable_dates()`
- **Problem**: Uses NYC `datetime.now()` to compute lead delta for all cities. Seoul/Tokyo D-0 is mislabeled as D-1, Wellington worse. Wrong edge thresholds (5% instead of 8%) and wrong model lead weights applied.
- **Fix**: Compute delta using each city's local date via `config.CITIES[city]["tz"]`.
- **Impact**: Every international dry-run order for East Asian/Oceanian cities has been using wrong parameters.

### #2. Disable D-3 trading ✅
- **Priority**: HIGH
- **File**: `trading/autoexec.py`
- **Problem**: D-3 shows -0.2% edge — confirmed zero value. Polymarket only has D-0/D-1/D-2 markets.
- **Fix**: Remove `lead_hours=72` from signal generation in autoexec. Keep D-3 in backtester for analysis.

### #5. Fix backtester DELETE wiping all cities ✅
- **Priority**: HIGH
- **File**: `scripts/backtester.py` — `save_results()`
- **Problem**: `DELETE FROM backtest_results` wipes ALL cities even when running `--city NYC`.
- **Fix**: Scope to `DELETE FROM backtest_results WHERE city IN (...)`.

### #9. Separate docs: architecture / strategy / analysis ✅
- **Priority**: MEDIUM
- **Files**: `ANALYSIS.md`, `STRATEGY.md` (root) → `docs/`; `docs/ARCHITECTURE_V2.md`
- **Action**: Move ANALYSIS.md and STRATEGY.md into `docs/`. Remove strategy sections from ARCHITECTURE that belong in STRATEGY.md. Remove analysis sections that belong in ANALYSIS.md. Update cross-references.

### #10. Rename `scripts/dashboard.py` → `scripts/cli_dashboard.py` ✅
- **Priority**: LOW
- **Problem**: Name collision with root `dashboard.py` (Streamlit).

### #11. Move CSV data files from `scripts/` to `data/` ✅
- **Priority**: LOW
- **Files**: `scripts/temperature_events.csv`, `scripts/temperature_markets.csv` → `data/`

### #12. Add dry-run spread check logging ✅
- **Priority**: HIGH
- **File**: `trading/executor.py` (line 355)
- **Problem**: `check_spread()` is skipped when `dry_run=True`. We've never validated spread behavior.
- **Fix**: In dry-run mode, still run `check_spread()` but log results instead of blocking.

### #13. Add per-position size cap (MAX_POSITION_PCT = 3%) ✅
- **Priority**: HIGH
- **Files**: `trading/risk.py`, `trading/executor.py`
- **Problem**: No per-position hard cap exists. A single bad bet could blow up the portfolio.
- **Fix**: Add `MAX_POSITION_PCT = 0.03` (3% of bankroll). Documented in ARCHITECTURE_V2.md Section 19.5 but not implemented.

---

## Wave 2 — Backtest Overhaul ✅ COMPLETE

### #3. Add walk-forward validation to backtester ✅
- **Priority**: CRITICAL — blocks everything downstream
- **File**: `scripts/backtester.py`
- **Problem**: `model.fit()` trains on ALL data including test dates. Regression coefficients, rolling bias, and delta calibration all see future data. Current MAE (1.40°F) and hit rate (45%) may be inflated 10-30%.
- **Fix**: For each test date, fit model only on data strictly before that date. Walk forward day by day.

### #4. Fix rolling bias forward-looking leak in `bayesian_temp.py` ✅
- **Priority**: CRITICAL
- **File**: `models/bayesian_temp.py` — `_compute_rolling_bias()`, `_calibrate_ensemble_delta()`
- **Problem**: Uses `datetime.now()` as anchor even for historical predictions. Forward-looking bias.
- **Fix**: Accept optional `as_of_date` parameter, use it in backtest mode.
- **Blocked by**: #3

### #7. Backtest HRRR morning play strategy ✅
- **Priority**: CRITICAL
- **File**: `trading/hrrr_morning.py`
- **Problem**: Our highest-conviction D-0 strategy (ULTRA/HIGH/MEDIUM/LOW tiers, $200-$500 sizing) has ZERO backtest validation.
- **Fix**: Simulate confidence-tier classification with historical HRRR forecasts. Compute win rates per tier.
- **Blocked by**: #3

### #8. Use real market buckets in backtester instead of static ✅
- **Priority**: HIGH
- **File**: `scripts/backtester.py`
- **Problem**: Uses 26 fixed 2°F buckets. Real Polymarket events have 9 shifting buckets per event.
- **Fix**: Pull actual bucket labels from `market_snapshots` or `market_history` for each event date.
- **Blocked by**: #3

---

## Wave 3 — Advanced Backtest & Risk ✅ COMPLETE

### #6. Build market-price backtest using real snapshots ✅
- **Status**: COMPLETE (Phase A + Phase B)
- **Phase A**: Uses `market_snapshots` for real entry prices, computes `model_prob - market_price` edge, applies slippage.
- **Phase B**: Price-path exit backtest (`backtest_price_path_exits()`) — simulates TP/SL triggers across intraday snapshots. 455 trades on backtest data, 51 on dry-run orders. Dashboard sections added to both `dashboard.py` and `dashboard_backtest.py`.

### #14. Add NWP staleness detection and auto-deweighting ✅
- **Priority**: HIGH
- **Files**: `models/bayesian_temp.py`, `collectors/forecast_collector.py`
- **Problem**: If ECMWF hasn't updated in 12+ hours, model still uses stale data at full weight.
- **Fix**: Per-model freshness check. Auto-deweight or exclude stale models. Log warnings.

### #15. Add correlated position risk discount ✅
- **Priority**: MEDIUM
- **Files**: `trading/risk.py`
- **Problem**: Multiple positions on same city-date are correlated — if model is wrong, all lose.
- **Fix**: Discount factor `1/(1 + 0.15 * n_correlated)` for same-date positions.

### #16. Add slippage model to backtester and executor ✅
- **Priority**: MEDIUM
- **Problem**: No slippage modeled anywhere. Real fills will be worse than simulated.
- **Fix**: Add spread-based slippage (half the bid-ask spread) to backtest P&L.

---

## Wave 4 — Edge Validation Gate (blocked by Waves 1-3) ✅ COMPLETE

### #18. Re-run walk-forward backtest and validate edge numbers ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: **PROCEED TO V2 BUILD**
- **Walk-forward (7,113 predictions, 21 cities)**:
  - D-0: 1,967 predictions, MAE 0.80°F, Hit rate 70.1%
  - Edge vs climatology: **+44%** (threshold was 4%)
- **Per-lead**: D-0 (70.1% hit), D-1 (55.8%), D-2 (51.8%), D-3 (46.9%)
- **Market edge**: Model hit rate 70.1% vs market vol-fav 14% — 5x more accurate at D-0

### #17. Update city allocation weights based on edge analysis ✅
- **Status**: COMPLETE (2026-03-12)
- **Implementation**: `config.CITY_ALLOCATIONS` dict + `RiskLimits.check_city_budget()` method
- **Tiers** (thresholds: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3%):
  - T1 (8-10%): Shanghai, London, Paris, Dallas
  - T2 (5-7%): Hong Kong, Toronto, Chicago, Munich, Tel Aviv, Miami
  - T3 (3%): NYC, Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington
  - T4 (1-2%): Atlanta, Seattle, Singapore, Buenos Aires
- **Per-tier side policy**: T3 YES at half size (12% min edge), T4 NO-only
- **International D-0 min edge**: 12% (separate `INTL_EDGE_BY_LEAD` table in autoexec.py)

---

## Wave 4b — Audit Bug Fixes ✅ COMPLETE (2026-03-12)

Critical bugs found during comprehensive trading code audit. All fixed.

### #38. Fix NO P&L double-inversion in `dry_pnl.py` ✅
- **Priority**: CRITICAL — hid $11K in real P&L
- **File**: `trading/dry_pnl.py`
- **Problem**: `no_price = 1.0 - price` but `price` already stores the NO token cost (from executor.py). Double-inversion made winning NO P&L calculations wrong. Reported +$359 / +1.5% ROI when real was +$11,398 / +104.1% ROI.
- **Fix**: Reverted to original simple formula: `shares = size / price` for both sides. Re-resolved all 81 orders.

### #39. Fix model_fair_value for NO positions in `executor.py` ✅
- **Priority**: HIGH — TP never triggered on NO positions
- **File**: `trading/executor.py` (line 465-468)
- **Problem**: Passed `our_prob` (YES probability) as model fair value for NO positions. For NO entry=$0.95, model_fv=$0.05 → TP defaulted to entry*1.5=$0.95 (same as entry).
- **Fix**: `model_fv = (1.0 - our_prob) if side == "NO" else our_prob`

### #40. Fix Kelly NO oversizing in `signals.py` ✅
- **Priority**: CRITICAL — sized cheap NO positions 3-9x too large
- **File**: `models/signals.py` — `kelly_fraction()`
- **Problem**: Used `|f_yes|` for NO bet sizing, but YES Kelly = `edge/(1-mkt)` while NO Kelly = `edge/mkt`. At mkt=0.90 (cheap NO at $0.10), oversized by 9x.
- **Fix**: Separate YES/NO Kelly computation with correct denominators. Added regression tests.

### #41. Remove premature resolution in `fills.py` ✅
- **Priority**: MODERATE — could wrongly settle live positions
- **File**: `trading/fills.py` — `_detect_resolution()` Method 3
- **Problem**: Snapped prices at 0.85/0.15 to 0/1 for past-date markets. A position with market price 0.86 (still trading) would be settled at 1.0.
- **Fix**: Removed Method 3. Method 1 (≥0.95/≤0.05) catches true extremes; Method 4 (≥2 days) handles stale markets.

### #42. Fix bucket boundary ≤N mismatch ✅
- **Priority**: MINOR — could flip win/loss for fractional temps
- **File**: `trading/dry_pnl.py` — `_bucket_contains_temp()`
- **Problem**: "≤35" used `temp <= 35` but signals.py used `temp < 36`. For 35.5°F: dry_pnl says NOT in bucket, signals says IN bucket.
- **Fix**: Changed to `temp < val + 1` (consistent with range bucket convention `[lo, hi+1)`).

### #43. Add per-tier SL policy in `risk.py` ✅
- **Priority**: HIGH — SL kills asymmetric lotto winners
- **File**: `trading/risk.py` — `compute_initial_tp_sl()`
- **Problem**: Stop-loss at 50% was applied to all tiers. For lotto entries (<10¢), any SL triggers immediately on normal volatility, killing the 10-30x asymmetric payoff.
- **Fix**: Entries <10¢ get `sl=0.0` (no stop loss). All existing `if sl and ...` guards automatically skip SL check.

---

## Wave 4c — WU Training Alignment & Intraday Position Management ✅ COMPLETE

### #44. Align model training with WU resolution source ✅
- **Priority**: CRITICAL — training/resolution mismatch affected real P&L
- **Status**: COMPLETE (2026-03-14)
- **Problem**: Model trained on `station_daily` (IEM/NWS) but Polymarket resolves against Weather Underground. On 17% of US city-dates, these disagree by >2°F — model optimized for the wrong target.
- **Fix**:
  - `config.WU_TRAIN_ENABLED = True` — global flag
  - `bayesian_temp.py._load_training_data()` joins `wu_daily` when `use_wu=True`
  - `signals.py` passes `use_wu=config.WU_TRAIN_ENABLED` at both signal generation points
  - `trading/dry_pnl.py` resolves against WU API as primary source
  - `scripts/backfill_wu.py` — backfilled 90 days for 21 cities
  - ERA5 station fallback: Dallas (KDAL→KDFW), London (EGLC→EGLL), Seoul (RKSI→RKSS)
- **Impact**: US hit rates dropped (NYC 56%→40%, Chicago 67%→42%) — old numbers were inflated by train/eval same-source bias. These are the honest numbers.

### #45. Wire intraday position management ✅
- **Priority**: CRITICAL — required before go-live for position defense
- **Status**: COMPLETE (2026-03-15)
- **Implementation** (`scheduler.py`):
  - `_check_exit_condition()`: YES+truncated→exit, NO+floor(prob>40%)→exit (NO_floor disabled via config)
  - `_manage_intraday_positions()`: Routes to dry-run or live exit handler
  - `_manage_dryrun_exits()`: Looks up `order_log` for active orders, logs exits with `status='intraday_exit'`
  - `_manage_live_exits()`: Looks up `positions` table, records exits via `PositionManager.record_exit(exit_type='intraday')`
  - Cooldown: in-memory set `_intraday_exit_cooldown` (per-session) + DB-level dedup (survives restarts)
  - Wired into `run_metar_intraday()` after signal generation, for every city with changed running max
  - 15 tests (9 exit condition + 4 dry-run management + 2 integration)
- **Simulation** (`scripts/sim_intraday_exits.py`): Replayed 34 D-0 orders. YES_truncated: 14/14 saved (+$423, always +EV). NO_floor: 4/11 saved (-$4,058, net -EV). Hold beats exit by $3,634. Tested thresholds 0.40/0.60/0.70 — Dallas NO 80-81 dominates losses at every threshold.
- **Decision**: `config.INTRADAY_NO_FLOOR_EXIT = False` — disabled NO_floor exits. Only YES_truncated active. Re-enable when more data available.

### #46. Add WU daily cross-check ✅
- **Priority**: MEDIUM
- **Status**: COMPLETE (2026-03-15)
- **Implementation** (`scheduler.py:run_wu_cross_check()`):
  - Compares METAR running max vs WU daily max for yesterday, all 21 cities
  - Thresholds: >1°F (US) / >0.5°C (international)
  - Severity: "critical" if diff > 3× threshold, else "warning"
  - Logs to `data_quality_log` table (new) with `check_type='wu_metar_crosscheck'`
  - Scheduled at 09:00 UTC (1h after WU collection at 08:00)
  - 2 tests (within threshold, flagged discrepancy)

---

## Wave 4d — Live Trading Pilot ✅ COMPLETE (2026-03-15)

### #47. Build live trading pilot with compounding equity ✅
- **Priority**: CRITICAL
- **Status**: COMPLETE (2026-03-15)
- **Implementation**:
  - `config.py`: `LIVE_BANKROLL_START=4000`, `LIVE_COMPOUNDING=True`, `LIVE_MAX_LEAD_HOURS=24`, `LIVE_EXCLUDED_CITIES={"Hong Kong"}`
  - `trading/equity.py`: Compounding bankroll from wallet USDC + realized P&L, logged to `live_equity_log` table
  - `trading/redeem.py`: Detects resolved winning positions, batches CTF redemptions via Polymarket Relayer (gasless). Builder API creds via 3-layer resolution (env/dotenv/Keychain). Tracked in `redemption_log` table.
  - `trading/autoexec.py`: `TradeConfig` dataclass isolates dry/live (separate bankroll, lead filter, budget, loss cap). `auto_execute_unified()` runs both modes in single pass with shared model cache.
  - `trading/executor.py`: `spread_log` table records bid/ask at order time, fill slippage tracked by `fills.py`
  - `scheduler.py`: Single `autoexec_unified` job (30 min) replaces separate dry+live jobs. Models fitted once, signals generated for both modes. Live gated by `LIVE_MODE=true`.
  - `trading/positions.py`: `record_exit()` guards against re-exiting closed positions (prevents duplicate exit accumulation)
  - `dashboard_v2.py`: Top-level tabs for Dry Run / Live Trading with equity curve + spread analysis
  - Launchd plist updated: `LIVE_MODE=true` in `EnvironmentVariables`
  - Daily loss cap: flat -$500 (stress test mode)
  - International lotto NO filter: blocked in `signals.py` (0/7 win rate, -$2,060)
  - 6 live trading bugs fixed (dashboard, CLI, deployed capital, zero loss cap, position cap, redemption)
  - 10 new tests (56 total in test_signals.py), all passing

---

## Wave 4e — XGBoost Model B (A/B Testing & Region Routing) — 4/6 COMPLETE

### #48. Build XGBoost Model B ✅
- **Priority**: HIGH
- **Status**: COMPLETE (2026-03-16c)
- **Implementation**:
  - `models/xgboost_temp.py`: Global model, quantile regression (q10/q50/q90), 18 features, same interface as BayesianTempModel
  - `scripts/train_xgboost.py`: Training script with walk-forward validation
  - `tests/test_xgboost.py`: 18 tests passing
  - DB schema: `xgb_calibration_state` table for model state persistence

### #49. XGBoost shadow logging & resolution ✅
- **Priority**: HIGH
- **Status**: COMPLETE (2026-03-16d)
- **Implementation**:
  - `trading/autoexec.py`: `_run_xgb_shadow()` runs every autoexec cycle in parallel with OLS. Fire-and-forget (errors never block trading).
  - `trading/dry_pnl.py`: `resolve_xgb_shadow()` resolves shadow signals against WU/station (same source hierarchy as OLS).
  - `dashboard_v2.py`: "OLS vs XGBoost" third tab — KPI cards, cumulative P&L chart, per-city breakdown, edge scatter, disagreement table.
  - Operational agents: health_ops reports shadow signal count/freshness, edge_analysis reports win rate/P&L/agreement, integration_test validates model load+predict, code_audit covers xgboost_temp.py.
  - DB: `xgb_signal_log` table (24 columns) tracking XGB predictions alongside OLS comparisons with resolution columns.
  - Scheduler restarted with shadow logging active.

### #50. XGBoost audit & bug fixes ✅
- **Priority**: CRITICAL
- **Status**: COMPLETE (2026-03-16d)
- **Bugs found and fixed** (8 total):
  - **C1/C2 (CRITICAL)**: Walk-forward data leakage — `wind_precip` loaded without `as_of_date`. Future data leaked into evaluation.
  - **C3 (CRITICAL)**: Residual std computed on training data (1.72° → 2.33° honest). Overconfident bucket probabilities.
  - **H3 (HIGH)**: `predict_from_db` used wrong lead_hours — D-0 could silently use D-3 forecasts.
  - **H5 (HIGH)**: Unknown city encoding silently mapped to valid city (index 0). Fixed to -1.
  - **M1-M3 (MEDIUM)**: Misleading "Z" timezone suffix, minor code quality issues.
- **Post-fix A/B**: OLS MAE 1.02 vs XGBoost MAE 1.17, error correlation r=0.734

### #51. Atmospheric features for XGBoost ✅
- **Priority**: HIGH — key to pushing r below 0.7 for decorrelation
- **Status**: COMPLETE (2026-03-16f)
- **Goal**: Add weather features that OLS cannot exploit (nonlinear interactions) to give XGBoost a differentiated edge.
- **New NWP features** (collector + DB schema + model):
  - Shortwave radiation (W/m²) — cloud cover proxy, drives afternoon heating
  - Sunshine duration (hours) — cumulative solar exposure
  - Precipitation hours — sustained rain suppresses highs
  - Wind gusts (km/h) — advection effects on temperature
  - ET0 evapotranspiration (mm) — energy balance indicator
- **DB-derived features** (no new collection needed):
  - Yesterday's actual temperature (WU daily) — persistence signal
  - Forecast revision (D-1 forecast vs D-0 forecast for same date) — model confidence
  - Ensemble spread (std across NWP models) — forecast uncertainty
- **Atmospheric backfill**: `--atmospheric` flag in `scripts/backfill_nwp.py` — 137K/179K rows updated (76.5% coverage, 21 cities). Remaining 23.5% are temp-only regional models.
- **Audit items fixed**: C4 (fragile deserialization → public API), H1 (GraphCast in feature set)
- **Result**: Error correlation r=0.726 → 0.607 (below 0.7 threshold). Residual std 2.34 → 2.26. Decorrelation achieved.
- **Bug fix**: `models_used` attribute added to `XGBoostTempModel` for backtester compatibility.

### #52. XGBoost shadow validation & feature improvements — IN PROGRESS
- **Priority**: HIGH — gates region routing decision
- **Blocked by**: #49 (shadow logging must be running), #51 ✅
- **Status**: IN PROGRESS (shadow logging active since 2026-03-16d. Region routing analysis done.)
- **Shadow status (2026-03-20)**: 79K signals, 699 resolved (4 dates: Mar 16-19). Core (≥10¢): 63.4% WR, +$27.8K, 41% ROI. Lotto (<10¢): 5.4% WR, -$4.1K (expected on 4 dates). XGB standalone (OLS null): 65.1% WR, +$10.5K. 52% side agreement confirms decorrelation.
- **Region routing analysis (2026-03-20)**: See `docs/STRATEGY_ANALYSIS_2026-03-20.md`.
  - XGB dominates INTL: PF 2.22, +$19,997. OLS dominates US: PF 2.26, +$28,862.
  - Strategy G selected: OLS-US lotto+core + XGB-INTL all tiers, D-0/D-1 only.
  - Best risk-adjusted: PF 3.21, ROI 106%, max DD $1,871.
  - Need 5+ resolved dates for live routing (~Mar 22). Have 4.
- **Bug**: `predict_from_db()` has type error (`lead_hours` str vs int comparison at line 702). Shadow logging works via different code path but standalone predict is broken.
- **Feature improvements (2026-03-17)**:
  - **Dead features found**: `forecast_revision` (6% coverage — needs multi-fetch GFS, only live data has it) and `ensemble_spread` (12% coverage — ensemble collection only started Mar 4, can't backfill) both have 0.0 feature importance. 90%+ NaN in training.
  - **Fix 1**: Replace `forecast_revision` with `forecast_drift` — cross-lead D-1 vs D-0 revision per model, averaged. 100% coverage from existing `nwp_forecasts` data. Captures genuine forecast revision as event approaches.
  - **Fix 2**: Replace `ensemble_spread` with `avg_rolling_bias` (mean 7-day model error per city) + `max_abs_rolling_bias` (worst single model). 100% coverage from `nwp_forecasts` + `wu_daily`. Captures dynamic model bias that OLS static debiasing misses.
  - **Fix 3**: Add weekly auto-retrain (Sunday after WU collection). Model currently static since Mar 16.
- **XGB vs OLS agreement analysis (2026-03-17)**: Only 8% of OLS dry-run trades have a matching XGB signal. Agreement filter would destroy P&L ($30K → $184). Models see fundamentally different opportunities — confirms region routing (#53), not confirmation gating.
- **Decorrelation**: Training r=0.607 (reliable, 7611 samples). Live r=0.113 (unreliable — 1 resolved date, all D-0). Need 5+ resolved dates to confirm.
- **Validation criteria**:
  - [x] XGBoost shadow signals accumulating correctly (79K+ signals, all cities/leads) ✅
  - [x] Error correlation with OLS < 0.7 (with atmospheric features) — **r=0.607, PASSED**
  - [x] Region routing analysis complete — Strategy G selected (see docs/STRATEGY_ANALYSIS_2026-03-20.md) ✅
  - [ ] 5+ resolved dates for live routing confidence (have 4, need ~Mar 22)
  - [ ] Resolution pipeline matching OLS for same market-dates (need more resolved dates)
  - [ ] XGBoost win rate within 5% of OLS on overlapping signals (insufficient data)
  - [ ] Fix `predict_from_db()` lead_hours type bug
  - [ ] Replace dead features (forecast_revision, ensemble_spread) with high-coverage alternatives
  - [ ] Retrain model with new features, verify nonzero importance
  - [ ] Weekly auto-retrain mechanism
- **Decision gate**: Decorrelation confirmed (r=0.607 < 0.7). Region routing analysis done — Strategy G selected. After 5+ resolved dates (~Mar 22), proceed to #53 region routing implementation.

### #53. Implement region routing (Strategy G: OLS-US + XGB-INTL)
- **Priority**: HIGH — +$15K P&L uplift vs status quo in simulation
- **Blocked by**: #52 (must validate 5+ resolved dates for XGB-INTL confidence)
- **Status**: PENDING (strategy selected, waiting for data gate ~Mar 22)
- **Approach**: Region routing, NOT weighted averaging. Analysis (docs/STRATEGY_ANALYSIS_2026-03-20.md) shows OLS dominates US (PF 2.26) while XGB dominates INTL (PF 2.22). Blending dilutes both. Route signals to the better model per region.
- **Strategy G — "Clean Routing"**:
  - **US cities**: OLS for lotto + core tiers only. Kill OLS expensive (PF 0.81, -$1,049).
  - **INTL cities**: XGB for all tiers (lotto + core + expensive). XGB expensive INTL PF 5.04.
  - **Both**: D-0 + D-1 only. Kill D-2 (-EV for both models).
  - Simulated: PF 3.21, ROI 106%, max DD $1,871 (best risk-adjusted of 10 strategies tested).
- **Implementation in V2**:
  - Signal engine: `REGION_ROUTING = True` flag. City → region lookup. Route to OLS or XGB model server.
  - Config: `OLS_MAX_PRICE = 0.50` (kill expensive), `XGB_ENABLED_REGIONS = ["INTL"]`, `MAX_LEAD_HOURS = 36`
  - Fallback: If XGB unavailable (model stale, retrain in progress), fall back to OLS for INTL
  - Wire into V2 OMS (#30) for clean signal → order routing
- **Disagreement-as-confidence signal** (secondary, post-routing):
  - When both models produce a signal for same bucket: size modulation based on agreement
  - Models agree (< 1°F gap): full size. Models disagree (> 3°F gap): reduce size
  - Lower priority than routing — implement after routing is validated
- **Previous weighted averaging analysis (2026-03-17)**: Best ensemble 90/10 = MAE 1.223 (-0.9% vs OLS 1.234). Superseded by region routing which is strictly better (+$15K P&L, lower DD).
- **Success criteria**: Strategy G beats status quo on P&L, PF, and max DD in live shadow (2 weeks)
- **Timeline**:
  - Now: Waiting for 5th resolved date (~Mar 22). Strategy G selected.
  - Mar 22-24: Re-run analysis with 5+ dates. If confirmed, implement routing in V2 signal engine.
  - Wave 7: Wire routing into OMS. A/B shadow for 1 week.
  - Go-live: Strategy G active from V2 launch.

---

## Execution Pipeline Hardening — SKIPPED (V2 replaces architecturally)

> Decision 2026-03-19: V1 E1-E6 bugs are architectural. V2 OMS (Wave 7, #30-34) fixes
> them all with proper state machine, event-driven fills, and Redis-backed positions.
> No point hardening V1 when V2 replaces the entire execution layer.
> Kept below for historical reference and V2 design requirements.

### Phase E1 — Order Placement & Dedup (CRITICAL)
Goal: Orders placed correctly, no duplicates, no phantom orders.

| #   | Priority | Task                                        | File(s)                      | Notes                                                                                                                                                                               |
| --- | -------- | ------------------------------------------- | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E1a | CRIT     | ✅ Audit order dedup logic end-to-end        | `executor.py`, `autoexec.py` | DONE (2026-03-18c). 4-layer dedup solid: Data API → positions → order_log → opposing. Atomic INSERT OR IGNORE for dry. No gaps. Fixed live tracker missing metrics (6th call site). |
| E1b | CRIT     | Audit order_log integrity                   | `executor.py`                | Every CLOB order must have matching order_log entry. No orphan CLOB orders without DB record                                                                                        |
| E1c | HIGH     | Fix spread logging (`book={}` always falsy) | `executor.py`                | Live spread data needed for slippage analysis                                                                                                                                       |
| E1d | HIGH     | Audit CLOB order builder                    | `executor.py`                | Tick size, price rounding, neg-risk token selection, signature. Validate against CLOB API spec                                                                                      |
| E1e | MED      | Add order placement integration test        | `tests/`                     | Place → verify on CLOB → cancel. Roundtrip test on testnet or with tiny amounts                                                                                                     |

### Phase E2 — Fill Tracking & Partial Fills (CRITICAL)
Goal: Accurate fill state. Know exactly what we own.

| #   | Priority | Task                               | File(s)                   | Notes                                                                                                           |
| --- | -------- | ---------------------------------- | ------------------------- | --------------------------------------------------------------------------------------------------------------- |
| E2a | CRIT     | Audit fill tracking end-to-end     | `fills.py`                | `size_matched` polling, status transitions (placed→partial→filled→cancelled). Verify against Data API positions |
| E2b | CRIT     | Fix cancel-and-replace orphan risk | `fills.py`                | Cancel can succeed, replace can fail = lost position. Need atomic or rollback logic                             |
| E2c | HIGH     | Reconcile DB positions vs Data API | `fills.py`, `data_api.py` | Periodic check: do our DB positions match what Polymarket sees? Alert on mismatch                               |
| E2d | HIGH     | Audit repricing logic              | `fills.py`                | `reprice_stale_orders()` — verify edge re-check, price bounds, no infinite reprice loops                        |
| E2e | MED      | Add fill tracking integration test | `tests/`                  | Place order → poll fills → verify DB state matches CLOB state                                                   |

### Phase E3 — Position Management & P&L (HIGH)
Goal: Accurate real-time P&L. Know our equity at all times.

| #   | Priority | Task                                             | File(s)             | Notes                                                                                                                                                                                                                   |
| --- | -------- | ------------------------------------------------ | ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E3a | CRIT     | Fix live P&L — $0 cost_basis on closed positions | `positions.py`      | Live P&L tracking completely broken. Can't compute equity, daily loss cap flies blind                                                                                                                                   |
| E3b | HIGH     | Fix dry/live budget isolation                    | `risk.py:698,719`   | `check_city_budget()` and `correlation_discount()` read live positions for dry-run                                                                                                                                      |
| E3c | HIGH     | ✅ Clean 176 stale order_log entries              | SQL + `autoexec.py` | DONE (2026-03-18c). 176 noise → resolved. 19 past-date live → resolved (P&L -$63.72). 25 stale placed → cancelled. Note: noise entries never affected dry budget (`_load_deployed_capital` only counts dry_run status). |
| E3d | HIGH     | Audit equity tracking                            | `equity.py`         | Compounding bankroll from wallet USDC + realized P&L. Verify math, edge cases (negative equity, redemption proceeds)                                                                                                    |
| E3e | MED      | Data API as P&L source of truth                  | `data_api.py`       | Use Data API activity/profit endpoints for live P&L instead of broken DB tracking                                                                                                                                       |

### Phase E4 — Exit Strategy & TP/SL (HIGH)
Goal: Exits fire correctly for both sides, no phantom exits.

| #   | Priority | Task                           | File(s)                    | Notes                                                                                            |
| --- | -------- | ------------------------------ | -------------------------- | ------------------------------------------------------------------------------------------------ |
| E4a | CRIT     | Fix TP/SL hardcoded "YES" side | `fills.py`                 | NO exits may use wrong token/side. Audit all exit paths                                          |
| E4b | HIGH     | Audit exit dedup               | `fills.py`, `positions.py` | Duplicate exits bug was fixed (2026-03-16n) but needs re-verification after fills.py changes     |
| E4c | HIGH     | Audit intraday exit logic      | `autoexec.py`, `fills.py`  | YES_truncated active, NO_floor disabled. Verify exit signals actually fire and execute correctly |
| E4d | MED      | Exit integration test          | `tests/`                   | Open position → trigger TP/SL → verify exit order placed → verify position closed                |

### Phase E5 — Redemption & Settlement (MED)
Goal: Winning positions automatically redeemed for USDC.

| #   | Priority | Task                             | File(s)                    | Notes                                                                        |
| --- | -------- | -------------------------------- | -------------------------- | ---------------------------------------------------------------------------- |
| E5a | HIGH     | Fix redemption spam ($0 entries) | `redeem.py`, `autoexec.py` | Was generating 500+ $0 REDEEM entries. Currently disabled                    |
| E5b | HIGH     | Handle neg-risk redemption       | `redeem.py`                | 36 conditions stuck with `no_payout`. Neg-risk may return wrapped tokens     |
| E5c | MED      | Re-enable redemption with guards | `autoexec.py`              | Only redeem when position.winner=True AND balance > 0. Rate limit to 1x/hour |
| E5d | MED      | Redemption integration test      | `tests/`                   | Resolve market → detect winner → redeem → verify USDC received               |

### Phase E6 — Full Pipeline Audit & Stress Test (before live restart)
Goal: End-to-end confidence.

| #   | Priority | Task                                  | Notes                                                                      |
| --- | -------- | ------------------------------------- | -------------------------------------------------------------------------- |
| E6a | CRIT     | Full code audit of trading/ directory | Every file in trading/ audited for bugs, edge cases, race conditions       |
| E6b | HIGH     | Simulate 100-order batch              | Dry-run with logging: verify dedup, budget caps, fill tracking, exit logic |
| E6c | HIGH     | Reconciliation script                 | Compare DB state vs Data API state. Run daily. Alert on drift              |
| E6d | MED      | ✅ Backtester °C unit fix              | `scripts/backtester.py`                                                    | DONE (2026-03-18c). station_daily path now reads native °C for INTL via COALESCE. In practice all INTL use WU (no station_daily data). NYC 45%/2.19°F, Tokyo 95%/1.14°C verified. |
| E6e | MED      | Document execution flow               | End-to-end diagram: signal → order → fill → position → exit → redeem       |

### Execution Pipeline Dependencies

```
E1 (Orders) → E2 (Fills) → E3 (Positions/P&L) → E4 (Exits) → E5 (Redemption)
                                                                      ↓
                                                              E6 (Full Audit)
                                                                      ↓
                                                              Live Restart
```

---

## Wave 5 — V2 Phase 1: Parallel Infrastructure ✅ COMPLETE (2026-03-20)

V1 keeps running unchanged. V2 components stand up alongside, read-only.

### #20. Stand up Redis instance and hydration script ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: Redis running, `hydrate_from_sqlite()` loads 531 keys in 0.15s (1.17MB). Covers models, forecasts, ensemble, obs, market prices, tokens, positions, risk state. Verification function confirms key counts. CLI: `python -m v2.redis_client --flush`.

### #21. Build async event loop and Redis Streams event bus ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `EventBus` class with `publish()` (XADD + auto-timestamp + stream trimming), `subscribe()` (consumer groups, XREADGROUP), `subscribe_pattern()` (dynamic stream discovery). 6 stream channels defined. Handles ConnectionError with retry. Sync bridge runs SQLite→Redis every 60s with exponential backoff. Main entry point (`v2/main.py`) orchestrates all tasks with graceful shutdown.

### #22. Build Polymarket CLOB websocket price feed ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `ClobWebsocket` class with persistent connection, auto-reconnect (exponential backoff), batch token subscriptions (50/msg). Handles initial book snapshots and price_change updates. Writes `{best_bid, best_ask, mid, spread, ts}` to Redis with TTL. Publishes `price_update` events to stream. `ws_refresh_loop()` adds new tokens every 5min. 11 test cases passing. Tested live: 65 price keys written.

### #23. Split model into background trainer + in-memory server ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `ModelServer` holds fitted state for all 21 cities in RAM. `predict()` is pure math (<10ms, no DB queries). Loads from Redis with SQLite fallback. Type coercion validated (Redis strings → numeric). `ModelTrainer` runs `fit()` in thread pool every 6h, publishes coefficients to Redis + event bus. Hot-reload via `on_model_refit()`. 26 test cases passing.

### #24. Build V2 signal engine (event-driven) ✅
- **Status**: COMPLETE (2026-03-12)
- **Result**: `SignalEngine` subscribes to forecast + station Redis Streams. On event: loads forecasts/ensemble/market from Redis, runs `ModelServer.predict()`, computes edge + Kelly sizing + tier side policy. Edge thresholds: D-0=8%, D-1=5%, D-2=3%. 30s debounce per city+date. Logs to `v2_signals` SQLite table for Phase 1 validation. `generate_all_now()` for manual testing. 14 test cases passing. Tested live: 21 models loaded, 42 city-dates processed.

### #25. Validate V2 Phase 1 — ✅ COMPLETE (2026-03-20)
- **Priority**: CRITICAL — gates Phase 2
- **Blocked by**: #22, #24
- **Status**: V2 stalling bug FIXED (2026-03-17c). Validation can now proceed.
- **V2 stalling bug — RESOLVED (2026-03-17c)**:
  - **Root cause**: macOS App Nap. Watchdog launched V2 via `subprocess.Popen` — child processes don't inherit launchd App Nap protection. Process state went `SN` (suspended), freezing the entire asyncio event loop.
  - **Fix**: Created `com.polymarket.v2.plist` with `KeepAlive=true` + `ProcessType=Interactive`. V2 now managed directly by launchd (same as V1 scheduler). Process state is `S` (healthy), heartbeat writing, 21/21 models in Redis.
  - **WS noise**: CLOB websocket disconnects every ~10 min (Polymarket server-side timeout). Downgraded to DEBUG level. Not a bug.
  - London/Seoul model fitting — FIXED (2026-03-17c). Root cause: `model_trainer.py` created `BayesianTempModel(city=city)` without `use_wu=True`. London/Seoul only have 6 station samples (need 22). V1 uses `config.WU_TRAIN_ENABLED=True`. Fixed to pass `use_wu=config.WU_TRAIN_ENABLED`.
- **V1 vs V2 coefficient comparison (2026-03-15)**: All 21 cities compared. Model set matches 20/21 (Seattle: V1 has HRRR in global, V2 doesn't — marginal 49.5% vs 50% threshold, both have HRRR in per-lead D-0). Intercept Δ mean=1.35, residual_std Δ mean=0.30, delta identical. Differences from V2 having ~7% more training data.
- **V1 vs V2 prediction comparison (Mar 15 D-0)**: 13/14 cities within 2°, mean μ diff=1.11°. Same top bucket for all international cities. US cities: occasional 1-bucket shift (normal coefficient drift). Singapore only outlier (2.33°C) — same top bucket regardless.
- **Intraday narrowing**: Added to V2 signal engine (2026-03-15). Station events now trigger `narrow_posterior()` with obs data from Redis.
- **Remaining validation**:
  - [x] **Fix V2 event loop stalling** — App Nap root cause, launchd plist fix (2026-03-17c)
  - [x] Fix London/Seoul model fitting failures — missing `use_wu=True` in model_trainer.py
  - [x] V2 intraday signals match V1 for same obs data — **CONFIRMED (2026-03-18)**. V1 fires EXIT_YES (position exit), V2 fires trading signals (edge computation). Different output types, same underlying obs. Seoul: V1 EXIT_YES 7°C at 06:12:20, V2 YES 7°C edge=+17% at 05:37:28 (both saw max=7.0°C). V2 generates 33 signals per city-date vs V1's 1-3 exits — V2 is more granular (every obs update), V1 only on exit triggers. Both read same `station_obs_hourly` data. Timestamp format differs (V1 naive UTC, V2 ISO+TZ offset) but events align within minutes.
  - [x] V2 signal latency < 5s from data event to signal — **CONFIRMED (2026-03-20)**. V2 generates signals within seconds of data events (intraday signals fire continuously, latest at 13:43 UTC).
  - [x] Run V2 with intraday for 48h, compare signal output quality — **COMPLETE (2026-03-20)**. V2 ran continuously from 2026-03-18 06:00 UTC to 2026-03-20 13:49 UTC (~56h). 269K signals across 25 cities, 10 dates. Signal quality matches V1 where timestamps align. Known gap: forecast_sync dedup blocks re-emission after morning cycle (Wave 6 #27 fixes this).
- **V2 data storage confirmed (2026-03-18)**: `v2_signals` table in SQLite (267K rows). 15 columns: id, ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, edge, kelly, size_usd, posterior_mean, posterior_std, trigger_event. Trigger types: `forecast_sync` (scheduled), `station_sync` (sync bridge), `intraday(max=X)` (obs update). ~1,600 signals/day.
- **V1 vs V2 signal comparison (2026-03-18)**:
  - **Volume**: V2 generates 8,933 signals (7,964 forecast_sync + 960 intraday + 9 station_sync) vs V1's 69 orders for Mar 18. V2 logs all passing signals; V1 applies execution-layer filters (spread, CLOB re-pricing, budget across runs).
  - **Coverage**: Both cover all 21 cities. V2 forecast_sync fires 00:29–06:02 UTC then P2 dedup blocks re-emission (requires >5% market move). V2 intraday fires all day. V1 autoexec fires every 30 min all day.
  - **Edge comparison (8 matched city-date-bucket-side)**:
    - Very close (Δ<3%): Munich YES 11°C (0.6%), NYC YES 38-39°F (1.2%), Tel Aviv NO 23°C (2.2%)
    - Moderate (Δ 3-4%): Atlanta NO 58-59°F (3.8%), Buenos Aires NO 30°C (3.4%)
    - Diverged (Δ 8-25%): Munich NO 13°C (7.9%), Singapore NO 32°C (11.9%), Miami NO 70-71°F (25.3%)
    - Divergences explained by hours of market price drift between V2 signal (~06:00 UTC) and V1 order (~08:30+ UTC)
  - **Gap: forecast_sync dedup too aggressive for continuous trading**. After morning cycle, V2 only generates intraday narrowed signals. V1 re-evaluates fresh forecast signals all day with current market prices. This is a known limitation — Wave 6 #27 (smart polling) and Wave 7 (CLOB websocket) will enable V2 to react to market price changes.
  - **Conclusion**: Signal quality matches where timestamps align. Too early to judge performance parity — need V2 execution layer for fair comparison.
- **Signed off**: 2026-03-20. 56h continuous run, 269K signals, 25 cities, all checks passed. Phase 2 unblocked.

---

## Wave 6 — V2 Phase 2: Data Layer Migration (blocked by Phase 1 validation)

V1 collectors keep running. V2 async collectors run in parallel (dual-write).

### #26. Build async collectors with dual-write (SQLite + Redis) ✅ COMPLETE (2026-03-20)
- **Priority**: CRITICAL
- **Blocked by**: #20, #21, #25 ✅
- **Result**: 4 async collectors (forecast, station, ensemble, market) extending `AsyncCollector` base class. Dual-write: SQLite → Redis → event publish. Parsed-field fingerprint dedup. Shared `utils.py` for DRY. 94 tests. PRs #2-7 merged.
- **Files**: `v2/collectors/base.py`, `v2/collectors/forecast.py`, `v2/collectors/station.py`, `v2/collectors/ensemble.py`, `v2/collectors/market.py`, `v2/collector_runner.py`, `utils.py`, `scripts/validate_v2_collectors.py`
- **Hotfix**: Station collector routed London/Seoul through IEM/NWS (wrong). Fixed to route by `temperature_unit` (°F=US, °C=INTL).
- **NWS alerts**: Deferred to Wave 7 (not needed until risk gate is built).

### #27. Implement tiered smart polling for NWP models ✅ COMPLETE (2026-03-20)
- **Priority**: HIGH
- **Blocked by**: #26 ✅
- **Result**: `v2/collectors/smart_poller.py` — 4 tiers (RAPID 5min, STANDARD 15min, SLOW 30min, BACKGROUND 60min). Per-model run_hours_utc + processing_delay_h. Availability windows prevent polling when no data expected. Exponential backoff on unchanged results. 22 tests. PR #5 merged.

### #28. Migrate international cities to native °C ✅
- **Priority**: HIGH
- **Status**: COMPLETE (2026-03-12)
- **Result**: All 15 international cities collect, store, model, and predict in native °C. DB has parallel `_c` columns (`max_temp_c`, `high_c`). Collectors dual-write (°C native + °F backward compat). Model reads via COALESCE. `parse_bucket_boundaries()` returns native units. Migration script: `scripts/migrate_celsius_columns.py`.

### #29. Validate V2 Phase 2 — COMPLETE ✅
- **Priority**: CRITICAL — gates Phase 3
- **Blocked by**: #26 ✅, #27 ✅, #28 ✅
- **Status**: PASSED 2026-03-22. All 4 collectors validated over 48h, 15/15 Redis spot-checks passed.
- **Incident (2026-03-21)**: DB corruption recovered via `.recover`. Redis TTL gap fixed (sync bridge safety net). Book streams removed (120MB→3MB). Signal engine observability added. See `REDIS_ISSUES_2026-03-21.md`.
- **Validation script**: `python -m scripts.validate_v2_collectors --hours 48` (PR #7)
- **First cycle results** (2026-03-20 14:45 UTC):
  - Forecast: 666 rows, 21/21 cities ✓
  - Station: 107 rows, 21/21 cities ✓
  - Ensemble: 189 rows, 21/21 cities ✓
  - Market: 1,628 rows, 148 events ✓
- **Validation checklist**:
  - [ ] V2 async collectors produce identical rows to V1 sync collectors
  - [ ] Redis state matches SQLite latest values
  - [ ] Fingerprinting correctly detects new vs unchanged data
  - [ ] Zero discrepancies over 48h
- **Cutover plan**: Soft — V2 primary + V1 backup (48h), then V1 collectors off.

---

## Wave 7 — V2 Phase 3: Execution Layer + Region Routing (blocked by Phase 2 validation)

V2 starts placing dry-run orders alongside V1. Strategy G region routing (OLS-US + XGB-INTL) wired into OMS.

### #30. Build Order Management System (OMS) with state machine — COMPLETE ✅
- **Priority**: CRITICAL
- **Blocked by**: #25 ✅
- **Status**: DONE 2026-03-22. Pre-#30 prep (signal schema + XGB in ModelServer) + OMS core built.
- **Built**: `v2/oms.py` (state machine, signal→order, dry/live mode), `v2/exchange.py` (CLOB adapter), Strategy G routing in signal engine (OLS-US/XGB-INTL + shadow), v2_signals schema extended (4 columns), XGB weekly retrain in model_trainer.
- **Verified**: 79 dry orders flowing, 16 unit tests (state transitions + dry mode safety), Strategy G routing confirmed (xgb for INTL, ols for US + shadows).

### #31. Build execution algorithms — COMPLETE ✅
- **Status**: DONE 2026-03-23. 4 algos: AggressiveTaker (>8%), LimitWithEscalation (5-8%), PassiveLimit (3-5%), IcebergOrder (>$200). select_algo() routes in both dry/live. 16 tests.

### #31b. Order book depth + Polymarket resolution — BUILT ✅
- **Status**: DONE 2026-03-23. Branch `feat/31b-order-book-depth`, merge after #34 completes.
- **4 stories (108 tests passing)**:
  - S1: L2 WebSocket (`level=2, custom_feature_enabled`), in-memory book, `pm:depth:{token}` Redis
  - S2: OMS reads depth → IcebergOrder real chunk sizing, AggressiveTaker depth warning, PassiveLimit queue skip
  - S3: Dry fill sim — `walk_book()` size-weighted avg fill → `entry_price`. Dashboard slippage KPI.
  - S4: Polymarket resolution via `market_resolved` WS event → Redis → resolver (PM first, WU fallback). `resolution_source` tracked. Modular for Kalshi.
- **Bug fixed**: PassiveLimit skip `target_price=0` → division by zero. Now routes to REJECTED.

### #32+#33. Position Management + Risk Gate — COMPLETE ✅
- **Status**: DONE 2026-03-23.
- **#33 Risk gate**: 5 checks (daily loss 20%, max positions, bid/ask spread, stale data, ensemble sizing). WARNING logs. 15 tests. All checks scoped to `mode` (dry/live independent).
- **#32 Position mgmt**: Hybrid exit (3 trail + hold), trailing TP monitor, partial exit, position resolver (WU actuals), lifecycle loop (5 min). Compounding with 10% floor. 15 + 5 tests.
- **Bug fixed**: INTL hours-to-peak gate was missing — added 2026-03-23.
- **Mode isolation (2026-03-23)**: `v2_positions.mode` column added. All layers scoped: risk gate, bankroll, position manager, OMS dedup, dashboard. Dry and live are fully independent (no cross-contamination of loss caps, position counts, compounding P&L).

### #34. Validate V2 Phase 3 — IN PROGRESS
- **Priority**: CRITICAL — gates Phase 4
- **Blocked by**: #29 ✅, #30 ✅, #31 ✅, #32 ✅, #33 ✅
- **Started**: 2026-03-23. Check ~Mar 30 with: `python -m scripts.validate_v2_execution --hours 168`
- **Config**: $1K bankroll, 25 cities, Strategy G (OLS-US + XGB-INTL), hybrid exit, compounding
- **Status (Mar 23)**: 88 open positions, $687 deployed (71% utilization), +$13 unrealized, 3ms avg latency
- **Bugs found and fixed during validation**:
  - [x] D+2 timezone leak: Wellington (UTC+13) passed `lead_hours > 24` check — added `hours_to_peak > 36` gate (36h+ is -$1,186 on 125 V1 orders)
  - [x] Live order dedup: 17 test orders from pre-dedup build — cleaned up, dedup now scoped to mode
  - [x] Mode isolation: `v2_positions` had no `mode` column — added with full pipeline threading (risk gate, bankroll, position manager, dashboard all scoped to mode)
- **Validation checklist**:
  - [ ] V2 dry-run orders match V1 within 1 signal
  - [ ] V2 reacts faster (measure latency gap)
  - [ ] Position management tracks correctly
  - [ ] TP/SL triggers work on real price movements
  - [ ] No D+2 orders (h2p > 36 gate verified)
  - [ ] Budget caps holding (<80% utilization)
  - [ ] Position resolver resolves correctly when WU data arrives
- **Cutover**: Disable V1 autoexec. V2 becomes the execution path. V1 scheduler.py reduced to collectors-only (if still needed).

---

## Wave 7b — Audit Fixes (2026-03-26) ✅ COMPLETE

Code audit + health check findings. **All 14 P0-P2 items fixed, merged, deployed.**
- Commit: `f854c36` (branch `wave-7b-audit-fixes` → `main`)
- V2 restarted: CPU 97% → 1.6%, 429 errors eliminated, XGB retrained (35 features)
- Dashboard updated: responsive layout, positions section, date fix, lead/value columns

### P0 Critical (all fixed)
- [x] **#47** Rate limit 429s — semaphore 10→3, 1.5s inter-city delay (`collectors/base.py`)
- [x] **#48** P&L overwrite — `COALESCE(pnl, 0) + ?` in resolve_position + check_price_resolution
- [x] **#49** OMS bankroll — `effective_bankroll(mode=self.mode)`
- [x] **#50** Naive datetime — `dt.replace(tzinfo=utc)` before subtraction

### P1 High (all fixed)
- [x] **#51** Live bankroll — `LIVE_BANKROLL_START` for live mode
- [x] **#52** SELL orders — parameterized side in `place_order`
- [x] **#53** XGB race — `deepcopy()` for `_era5_models` isolation
- [x] **#54** Async I/O — `asyncio.to_thread(_load_deployed_capital)`
- [x] **#55** Dedup TOCTOU — UNIQUE partial index + INSERT OR IGNORE

### P2 Improvements (all fixed)
- [x] **#56** Nested connections — `resolve_position(conn=)` parameter
- [x] **#57** Budget decrement — `city_lead_deployed += size` in loop
- [x] **#58** Unrealized P&L — mark-to-market via condition_id lookup in daily loss cap
- [x] **#59** Connection leaks — `try/finally` in check_daily_loss + check_max_positions
- [x] **#60** Dedup re-entry — exclude filled-but-closed orders

### #61. Fix dashboard timezone mismatch — P2
- **File**: `dashboard_v2_api.py:485`
- **Problem**: `/api/risk` uses UTC for "today", risk gate uses ET. Between 00:00-05:00 UTC, shows wrong day's P&L.
- **Fix**: Standardize on `America/New_York`.

### #62. Fix model_server primary_model routing — P2
- **File**: `v2/model_server.py:290`
- **Problem**: Checks global `xgb_loaded()` instead of per-region. US city with only INTL XGB loaded → `RuntimeError`.
- **Fix**: Check `self._get_xgb_for_city(city) is not None`.

### #63. Fix stale ask price in execution escalation — P2
- **File**: `v2/execution.py:194`
- **Problem**: After 60s sleep, escalated order uses original ask price. Market may have moved.
- **Fix**: Re-fetch bid/ask before escalation.

### #64. Update stale V1 tests — P3
- **Files**: `tests/test_signals.py`, `tests/test_wave1.py`
- **Problem**: 4 tests expect old allocations (25 cities) and old bankroll ($10K). Now 35 cities, $2.5K.
- **Fix**: Update test expectations to match current config.

### #65. Redeem 60 pending winning positions — P3
- **Command**: `python -m trading.redeem --execute`

### #66. Fix stale live equity snapshot — P3
- **Problem**: 8.5 days stale. Check equity logging in scheduler.

### #67. Add logging to signal engine silent returns — P3
- **File**: `v2/signal_engine.py:295,393,520,287`
- **Problem**: 4 bare returns without logging (avoid-hours, empty buckets, portfolio cap, bad date).
- **Fix**: Add `log.debug`/`log.warning` before each return.

### #68. Fix dry fill sync httpx blocking event loop — P3
- **File**: `v2/oms.py:556`
- **Problem**: `httpx.get()` (synchronous) in async method blocks event loop up to 5s per order.
- **Fix**: Use `httpx.AsyncClient` with `await`.

---

## Backlog — Strategy & Model Improvements

### #38. Implement regional XGB split
- **Priority**: HIGH — validated on full 35-city backtest
- **Effort**: 30 min
- **Impact**: +3.2% US HR, sharper signals. US regional beats global on 10/11 cities.
- **Blocked by**: Nothing — data validates it
- **What**: Wire `train_cities` into model_trainer weekly retrain. XGB-US trains on 11 US cities, XGB-INTL on 24 INTL.
- **Parameter already exists** in `XGBoostTempModel.__init__`

### #39. Shadow-log XGB D-1 (don't trade)
- **Priority**: HIGH — XGB D-1 PF 0.57 on 7 dates, confirmed by -$166 live losses
- **Effort**: 15 min
- **Impact**: Frees ~$190 D-1 budget for OLS D-1 (PF 4.53)
- **Blocked by**: Nothing — conservative move
- **What**: Signal engine computes XGB D-1 signals but doesn't dispatch to OMS. Logs to v2_signals for analysis.

### #40. Rerun contrarian analysis with regional XGB
- **Priority**: HIGH — validates or kills 1.5x disagreement boost hypothesis
- **Effort**: 1 hour
- **Impact**: US OLS PF 14.61 when XGB disagrees. Regional XGB should produce sharper disagreements.
- **Blocked by**: #38 (regional split)

### #41. Slippage-aware execution (refined)
- **Priority**: HIGH — $29 slippage cost on 23 orders (day 1 clean slate data)
- **Effort**: 2 hours
- **Current state**: Slippage routing built but uses Redis BBO (stale) instead of REST book (real). High-slippage orders still execute as AggressiveTaker.
- **Key insight**: Slippage % is misleading on lottos. NYC 44-45 YES paid 48% slippage ($5.83) but potential win is $92.68. Don't skip lottos — use limit orders instead.
- **Refined approach**:
  - Fetch REST /book BEFORE algo selection (not after)
  - Route by price tier + absolute slippage, not just %:
    - Lotto YES (<15¢): limit order at target, skip only if slippage >100% (2× price)
    - Core YES (15-50¢): limit order if slippage >20%, skip if >50%
    - NO side (50-90¢): limit order if slippage >10%, skip if >30%
  - Dry mode: simulate limit fill at target price (conservative) or book-walked price (realistic)
  - Live mode: actually place limit orders via PassiveLimit/LimitWithEscalation
  - TWAP for large orders on thin books (drip-feed over time)
- **Blocked by**: 3-4 days slippage data to calibrate per-tier thresholds
- **Data collecting**: simulated_fill_price logged on every order. Analyze at day 3-4.
- **Details**: `docs/STRATEGY_NEXT.md` slippage section

### #67. Running Max D-0 Signal Feature — P1 (OLS + all cities)
- **Priority**: HIGH — biggest untapped D-0 edge, only D-0 lever for 24 INTL cities
- **Status**: REFINED 2026-03-27 — see `docs/STORIES.md` Story 3 for full spec
- **Problem**: D-0 signals use NWP forecasts only. By afternoon, METAR running max constrains the outcome to ±1-2°F but the model ignores it. Market still prices the morning forecast.
- **Strategy**:
  - Phase A) **Observation-weighted blend**: `prediction = blend(OLS(forecasts), posterior(running_max, alpha))`
    - alpha < 0.3 (morning): 90% forecast / 10% observation — peak is hours away, running max is weak signal
    - alpha 0.3-0.7 (midday): 60% forecast / 40% observation — running max increasingly constrains
    - alpha > 0.7 (afternoon): 20% forecast / 80% observation — running max IS the answer, this is the 2.4h edge window
  - Phase B) **Running max trigger**: `running_max_change` event fires every 2 min METAR update → signal engine re-evaluates D-0 buckets
  - Phase C) **Alpha-gated sizing**: alpha > 0.7 → 1.5x Kelly size. alpha < 0.3 → 0.5x. Concentrates capital in afternoon when edge is highest.
- **Exists**: `models/live_tracker.py` (running_max, alpha, posterior), METAR collector (2 min), `station_sync` trigger
- **Needs**: Blend function, wire live_tracker → signal engine for D-0, alpha sizing multiplier, running_max trigger
- **Impact**: D-0 ROI from -5.7% → potentially positive. V1 intraday analysis confirmed 2.4h avg edge window. Afternoon buckets near running max get massive edge vs stale morning forecast prices.
- **Risks & Mitigations**:
  - Overfitting to running max in morning (alpha low) → false signals → **Alpha gate: only blend when alpha > 0.5**
  - METAR data gaps (station down, delayed feed) → stale running max used as truth → **Staleness check: skip blend if last METAR > 30 min old**
  - Over-trading afternoon churn (running max updates every 2 min) → **Signal dedup requires 5% market move + budget caps constrain**
- **Effort**: 1-2 days
- **Build order**: After April 2 review (confirm D-0 underperformance is structural, not noise)

### #68. Faster HRRR Reaction — P2 (US D-0 only)
- **Priority**: MEDIUM — dedicated HrrrWatcher, <60s latency (was 6.5 min)
- **Status**: REFINED 2026-03-27 — see `docs/STORIES.md` Story 2 for full spec
- **Problem**: Current latency from HRRR publication to order: ~90 seconds. Professional weather traders may be 30-60s faster.
- **Strategy**:
  - Phase A) **Time-aware HRRR polling**: HRRR runs every hour UTC, data available ~HH:45. Poll aggressively (10s) during HH:40-55 window only. 6 core US cities = 36 req/min for 15 min/hour. Silent rest of the hour.
  - Phase B) **Fast-path signal**: HRRR update detected → skip SQLite batch → direct Redis write to `pm:forecasts` → priority `hrrr_update` event → signal engine fires immediately → order in <15 seconds total latency (down from ~90s)
  - Phase C) **Delta threshold**: Only trigger fast-path when HRRR shifts ≥1.5°F from previous run AND shift crosses a bucket boundary AND creates ≥5% edge. Prevents churn from minor adjustments.
- **Exists**: Smart poller, HRRR collection for 11 US cities, event bus, signal engine trigger system
- **Needs**: Time-aware polling window in smart poller, HRRR delta detection (compare new vs stored), fast-path event type, direct Redis bypass for urgency
- **Impact**: Smaller edge window than #67 (1-3 min vs 2-4 hours) but captures morning forecast shifts when HRRR is most impactful. US cities only (11 cities with HRRR coverage).
- **Risks & Mitigations**:
  - 429 rate limits from aggressive polling → **Time-window only (HH:40-55), 36 req/min, silent otherwise. Zero sustained load.**
  - Signal churn from minor HRRR shifts (0.5°F noise) → **Delta threshold ≥1.5°F + must cross bucket boundary**
  - Over-trading US cities (HRRR fires 24x/day × 11 cities) → **Budget caps + dedup already constrain. Only adds faster trigger, not more capital.**
- **Effort**: 1 day
- **Build order**: Can parallel with #67. Independent implementation.

### #69. XGBoost Feature Engineering — Running Max + Market Price + Stability
- **Priority**: MEDIUM — piggybacks on #67, adds 2-3 features to XGB
- **Status**: DESIGN
- **Strategy**:
  - `running_max`: Current observed high from METAR. XGB learns nonlinear interactions ("when running_max=65 and HRRR=72 and alpha=0.8, bucket 66-67 has 60% prob") via tree splits — no explicit blend formula needed.
  - `market_yes_price`: Lagged market consensus (1-3 hours old, not current). XGB learns when market is over/under-confident. Avoids circular feedback.
  - `forecast_stability_6h`: Std of last 3 NWP runs for same city+date. Stable forecasts → higher XGB confidence. Unstable → wider uncertainty.
- **Current features**: 35 (12 NWP + 4 ensemble + 6 lead/city/season + 6 atmospheric + 4 bias + 3 autoregressive)
- **Impact**: Running max transforms D-0 XGB (handles nonlinearity better than OLS blend). Market price adds consensus signal. Stability filters noisy forecast days.
- **Risks & Mitigations**:
  - Running max leaks future into training → **Only use running max from BEFORE resolution time. Walk-forward validation confirms no leakage.**
  - Market price creates circular feedback (model predicts → price → model) → **Use LAGGED price (1-3h old). No feedback loop.**
  - More features → higher variance with 9K samples → **Monitor walk-forward MAE before/after. Drop feature if MAE worsens.**
- **Blocked by**: #67 (running max wiring) for the running_max feature. Market price and stability can be added independently.
- **Effort**: 1 day per feature + retrain

### #70. XGBoost Daily Retraining — DONE ✅ (2026-03-27)
- **Priority**: LOW — adaptive to seasonal transitions
- **Status**: BUILT AND AUDITED
- **Problem**: Weekly retrain (Sunday) means XGB is 0-7 days stale during spring warming. Model misses seasonal bias shift for up to a week.
- **Strategy**: After WU daily collection (08:00 UTC), trigger incremental XGB retrain. Warm-start from existing model (adds new trees, preserves existing). Takes <30 seconds. Run for all 3 regions (global, US, INTL).
- **Impact**: Adapts to seasonal transitions within 24h instead of 7 days. Spring warming bias correction 7x faster.
- **Risks & Mitigations**:
  - Catastrophic forgetting (new day overwrites patterns) → **Warm-start preserves existing trees, only adds new ones. Not a full retrain.**
  - Bad WU data corrupts model (outlier temperature reading) → **WU outlier filter (`scripts/clean_wu_outliers.py`) runs before retrain.**
  - CQR calibration breaks on daily model changes → **Verify CQR works with current 35-feature model first. If fragile, keep weekly retrain.**
- **Blocked by**: Verified CQR calibration working (#44 conformal promotion)
- **Effort**: 0.5 day

### OLS + XGB Improvement Roadmap

| #    | Model | What                     | Why                                                                                              | How                                                                                                                                      | Risk                                                    | Mitigation                                                                            |
| ---- | ----- | ------------------------ | ------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| #67  | OLS   | Running max D-0 signal   | D-0 ROI -5.7%. Afternoon: we know temp ±1-2°F, market prices morning forecast. 2.4h edge window. | Blend OLS + posterior(running_max, alpha). Alpha-weighted: morning 90/10 → afternoon 20/80. New trigger every 2 min. Alpha-gated sizing. | Overfitting morning alpha. METAR gaps. Afternoon churn. | Alpha gate >0.5. Skip if METAR >30 min old. Dedup + budget caps.                      |
| #68  | OLS   | Faster HRRR reaction     | Current 90s latency. Pro traders 30-60s faster. HRRR is best US short-range model.               | Poll 10s during HH:40-55 only. Fast-path: HRRR → Redis → signal <15s. Delta ≥1.5°F threshold.                                            | 429 rate limits. Signal churn. Over-trading US.         | Time-window only (36 req/min, 15 min/hr). Delta + bucket boundary check. Budget caps. |
| #69a | XGB   | Running max feature      | Same 2.4h window. XGB handles nonlinearity via tree splits — no explicit blend formula needed.   | Add `running_max` as feature. XGB discovers relationship from data.                                                                      | Future leakage in training.                             | Only use running max from BEFORE resolution. Walk-forward validation.                 |
| #69b | XGB   | Market price feature     | Market consensus IS information. XGB learns when market is over/under-confident.                 | Add `market_yes_price` (lagged 1-3h). Lag prevents circular feedback.                                                                    | Circular feedback.                                      | Use LAGGED price only, never current.                                                 |
| #69c | XGB   | Forecast stability       | Stable forecasts (3 runs agree) more reliable. XGB can weight accordingly.                       | Add `forecast_stability_6h` = std of last 3 NWP runs.                                                                                    | More features with 9K samples → overfit.                | Monitor walk-forward MAE. Drop if worse.                                              |
| #70  | XGB   | Daily warm-start retrain | Weekly retrain = 0-7 days stale during spring warming.                                           | Warm-start after WU daily (08:00 UTC). Adds trees, preserves existing. <30s.                                                             | Forgetting. Bad data. CQR breaks.                       | Warm-start preserves trees. Outlier filter. Verify CQR first.                         |

**Build priority**: #68 (1 day, clean) → #67 (1-2 days, highest impact) → #69a → #69b → #69c
**#70**: DONE (2026-03-27). Daily XGB retrain built and audited.
**#69b/#69c**: Deferred — need 200+ resolved XGB trades (~mid-April) before adding features.

### #71. Open-Meteo Professional API Key — P0 BLOCKER
- **Priority**: CRITICAL — blocks #68, blocks reliable forecast collection
- **Status**: PENDING PURCHASE
- **Problem**: At 22,700 requests/day, we're 2.3x over the free tier (10K/day). 176K 429 errors. Forecast cycles take 766s instead of 50s.
- **Cost**: €99/month (Professional tier)
- **What it unlocks**:
  - Unlimited API calls (eliminates 429s permanently)
  - **Ensemble Weather API** (51 ECMWF members → empirical bucket probabilities, better than conformal)
  - **Previous Model Runs API** (HRRR delta detection for #68, forecast stability for #69c)
  - **Historical Weather API** (backup resolution source, extended training data)
  - Reserved servers (higher reliability)
  - Commercial use license
- **Action**: Purchase key, add to config as `OPENMETEO_API_KEY`, pass in collector requests
- **Effort**: 15 minutes to wire after purchase

### #72. Kalshi Weather Market Integration — P1
- **Priority**: HIGH — same models, second exchange, doubles market access
- **Status**: DESIGN (see docs/KALSHI_DESIGN.md)
- **Problem**: We only trade on Polymarket. Kalshi has weather markets with different resolution source (NWS vs WU), creating:
  - Additional liquidity (more markets to trade)
  - Resolution source arbitrage (NWS says 72°F, WU says 71°F → bet both sides)
  - Regulatory diversification (Kalshi is CFTC-regulated US exchange)
- **What we already have**:
  - NWS station data collecting (station_collector.py)
  - KALSHI_DESIGN.md with initial architecture
  - Exchange adapter pattern (v2/exchange.py) ready for Kalshi adapter
  - Model infrastructure (same OLS/XGB, retrain target to NWS instead of WU)
- **What we need**:
  - Kalshi API adapter (REST, different from Polymarket CLOB WebSocket)
  - NWS resolution model (retrain with NWS actuals as target)
  - Cross-exchange position manager (track positions on both exchanges)
  - Kalshi market discovery (map their markets to our city/date/bucket structure)
  - Resolution source mapping (which NWS station per city per Kalshi contract)
- **Approach**: Build as a plugin to existing V2 system via Model Registry (add kalshi-ols, kalshi-xgb variants) and Exchange adapter pattern
- **Effort**: 3-5 days
- **Dependencies**: #71 (API key — need reliable forecasts for two exchanges)

### #42. Automated tier scoring
- **Priority**: MEDIUM — current tiers don't match performance (NYC T3 but top earner)
- **Effort**: 1 day
- **Impact**: Score = P&L ROI (60%) + HR (40%). Monthly recalculation.
- **Blocked by**: 30+ resolved V2 trades per city (~mid-April)
- **Details**: `docs/STRATEGY_NEXT.md` tier section

### #66. Trailing TP: order book fill simulation + live SELL routing — P1
- **Priority**: HIGH — before go-live
- **File**: `v2/position_manager.py:381`
- **Problem**: `check_trailing_exits()` computes sell revenue as `shares × current_price` (mid price from snapshot). No order book walk, no bid-side slippage, no actual CLOB order placed.
- **Dry mode**: Fill at mid price is acceptable (matches entry fill convention). Already documented in code.
- **Live mode**: Must route SELL through OMS → execution algo → exchange adapter with:
  - Order book walk for realistic bid-side fill price
  - Partial fill handling (thin books may not absorb 75% of shares at once)
  - IcebergOrder for large sells (drip-feed to avoid impact)
  - Exchange.place_order with side="SELL" (capability added in #52)
- **Blocked by**: Live mode cutover (#34 validation passing)
- **Related**: #52 (SELL capability), #41 (slippage-aware execution)

### #43. Enable 10 new cities at T4
- **Priority**: MEDIUM
- **Effort**: 30 min
- **Impact**: 10 more cities collecting live dry-run P&L data. All at T4 (2%) regardless of backtest HR.
- **Blocked by**: Nothing (data ready), but better after #38 (regional split)

### #44. Conformal Prediction — SHADOW TESTING 🔄
- **Priority**: MEDIUM — improves edge calibration, better sizing, fewer bad trades
- **Status**: SHADOW MODE (2026-03-24). Collecting data. Promotion decision at day 7+.
- **Built**: `v2/conformal.py` (ConformalOLSWrapper + ConformalXGBWrapper), wired into ModelServer + signal engine via Model Registry (#47b). Shadow signals logging to v2_signals with variant column.
- **Data persistence** (2026-03-25): 6 new columns on v2_signals (conformal_width, cqr_adjustment, base_posterior_std, xgb_q10/q50/q90). Calibration queries fixed (v2_signals source, not nonexistent forecast_log).
- **Impact**: Fixed residual_std → adaptive conformal width. Better bucket probs → better Kelly sizing.
- **Risk**: May overthin lotto trades. `scripts/analyze_conformal.py` checks lotto impact before promotion.
- **Analysis**: `python -m scripts.analyze_conformal --days 7` after 7+ days of shadow data.
- **Details**: `docs/STRATEGY_NEXT.md` conformal section

### #47b. Model Registry
- **Priority**: HIGH — architectural prerequisite for conformal, Kalshi, per-city XGB
- **Status**: COMPLETE (2026-03-24)
- **Built**: `v2/model_registry.py` — declarative `ModelConfig` + `ModelRegistry`. Replaces hardcoded Strategy G routing. Signal engine refactored to use registry lookups. 87 tests.
- **Impact**: Adding new model variants (conformal, Kalshi, per-city XGB) requires only registry entries, not signal engine code changes.

### #47c. V2 Dry-Run Position Resolver Fix ✅
- **Priority**: CRITICAL — V2 dry positions were never resolving (0 resolved ever)
- **Status**: COMPLETE (2026-03-25)
- **Root cause**: `resolve_expired_positions()` queried nonexistent `wu_daily.max_temp_f`/`max_temp_c` columns (should be `max_temp`). WU fallback silently failed on every call.
- **Fix**: Fixed WU query (station-based lookup with `max_temp`). Added market snapshot resolution as Source 1.5 (winning bucket YES ≥97¢ resolves both winners and losers). CLI: `python -m v2.dry_resolver`.
- **Result**: 35 positions resolved, 120 open (today/tomorrow — correct).

### #45. Entry timing per-city h2p heatmaps
- **Priority**: MEDIUM
- **Effort**: 1 day + 30 days data
- **Impact**: Per-city optimal entry windows aligned to NWP update cycles
- **Blocked by**: Data accumulation (need 30+ days for per-city reliability)
- **Details**: `docs/STRATEGY_NEXT.md` timing section

### #46. Fix dashboard ROI calculation — DONE ✅
- **Status**: DONE 2026-03-24. ROI uses `base_bankroll` from API, not hardcoded.

---

## Pre-Live: Execution Quality (BLOCKING go-live)

### #74. Log Historical BBO (best bid/ask) — P0
- **Priority**: CRITICAL — blocks realistic backtesting
- **Status**: TODO
- **Problem**: We only store mid prices. Can't simulate live execution without real bid-ask spreads.
- **Fix**: On every WebSocket price update, store `best_bid` and `best_ask` alongside mid in a new table or extend `market_snapshots`.
- **Effort**: 1 day
- **Blocked by**: Nothing — can start now

### #75. Limit-First Execution Routing — P0
- **Priority**: CRITICAL — aggressive fills lose money (-$660 in 7 days)
- **Status**: TODO
- **Problem**: `select_algo()` routes by edge threshold. In live, ALL orders should use PassiveLimit.
- **Fix**: Override algo selection: YES → limit at signal × 1.15, NO → limit at signal × 1.05. Cancel unfilled after 2h.
- **Effort**: 1 day
- **Blocked by**: Nothing

### #76. Trail best_bid Instead of Mid — P1
- **Priority**: HIGH — mid can be manipulated by fake asks
- **Status**: TODO
- **Problem**: `trail_peak` tracks mid price. Someone posts 95¢ ask → mid inflates → TP triggers at wrong level.
- **Fix**: ExitMonitor and position_manager use `best_bid` from Redis for trail tracking.
- **Effort**: 0.5 day
- **Blocked by**: #74 (need BBO in Redis — already there from WebSocket, just need to USE it)

### #77. TP Sell via LimitWithEscalation — P1
- **Priority**: HIGH — market-selling into thin bids loses 2-4¢/share
- **Status**: TODO
- **Problem**: TP exit currently simulates at mid. Live must post limit sell, escalate if unfilled.
- **Fix**: Route TP exits through OMS → LimitWithEscalation algo → exchange.place_order(side=SELL)
- **Effort**: 2 days
- **Blocked by**: #75 (execution routing)

### #78. Raise MIN_EDGE to 10% — P2
- **Priority**: MEDIUM — 5-10% edge bucket is -$70 (negative PF 0.86)
- **Status**: PENDING April 3 review (need 14+ days data to confirm)
- **Evidence**: 167 trades at 5-10% edge, PF 0.86. 10-15% bucket: 197 trades, PF 1.81.
- **Risk**: May reduce order volume by ~25%. But cuts losing trades.

### #79. Consider Disabling OLS D-0 YES — P2
- **Priority**: MEDIUM — 10% WR (worse than random 11%), -$132 on 20 trades
- **Status**: PENDING April 3 review
- **Evidence**: OLS D-0 overall is -$129. OLS D-0 YES specifically is catastrophic.
- **Alternative**: Wait for #67 (running max) validation — may fix D-0 accuracy

---

## Wave 8 — Observability + Deployment

### #35. Observability — PARTIALLY COMPLETE
- [x] **#35a DB maintenance** — archive (28d), backup (7+4), integrity check. Launchd at 2am ET.
- [x] **Dashboard launchd plist** — KeepAlive auto-restart on crash/reboot
- [ ] **Log rotation**: v2_error.log grows unbounded — add Python RotatingFileHandler or logrotate
- [ ] Alerts (Slack/Discord webhook on CRIT events) — lower priority
- [ ] Daily summary email (09:00 ET) — lower priority

### #36. WebSocket User Channel (Real-Time Fill Detection)
- **Priority**: HIGH — replaces polling for fill/cancel detection
- **Current gap**: Live mode would poll `GET /orders` every 30s to detect fills. Up to 30s blind window between order placement and fill confirmation.
- **Solution**: Subscribe to CLOB User channel (same WebSocket, authenticated) — receives instant push notifications for our orders.
- **Auth**: `{type: "user", apiKey, secret, passphrase}` — credentials already in macOS Keychain
- **Events received**: order placement confirmations, partial fills, full fills, cancellations
- **Integration**:
  - `v2/clob_ws.py`: Add user channel subscription alongside market channel (same connection or separate)
  - On fill event → update `v2_orders` status (ACKED→PARTIAL→FILLED), create position immediately
  - On cancel event → update order status, log reason
  - Replaces `LimitWithEscalation` polling (currently `asyncio.sleep(60)` then check)
- **Impact**: Fill detection from ~30s polling to sub-second push. Faster position creation, faster trailing TP activation, faster cancel-and-replace for limit algos.
- **Blocked by**: #34 validation (dry mode doesn't need fill detection)

### #37. Deployment Packaging
- Launchd plist for dashboard (auto-restart)
- V2 health reporter (not just heartbeat — report component status)
- Runbook for common operations (restart, flush Redis, rehydrate, manual resolve)

---

## Wave 9 — Multi-Market + Timing Optimization

### Kalshi Weather Market Integration
- **API**: REST + WebSocket, documented in `project_kalshi_research.md`
- **Resolution**: NWS CLI data (different from Polymarket's WU)
- **Architecture**: New `KalshiExchange` adapter alongside `PolymarketExchange` (Exchange ABC pattern already designed)
- **Same models**: NWP forecasts work for any resolution source
- **Cross-market arb**: If Kalshi and Polymarket price same city differently, trade the spread
- **Prerequisites**: V2 go-live stable, Exchange adapter pattern validated
- **Effort**: ~1 week (API integration, resolution source mapping, position isolation)

### Entry Timing Optimization
- **Finding (2026-03-23)**: Top 20 winners avg 24.7h before peak. Edge = information asymmetry in city local time.
- **Goal**: Build per-city optimal entry hour analysis. Find the h2p window with highest ROI per city/region.
- **Analysis needed**:
  - P&L by h2p bucket per city (not aggregated — each city may have different optimal window)
  - Correlate with NWP model update cycles (GFS 00/06/12/18Z, ECMWF 00/12Z)
  - Test: does restricting to optimal h2p window improve PF without losing too many trades?
  - Build: `scripts/analyze_entry_timing.py` — per-city h2p heatmap with P&L
- **Config change**: Per-city optimal entry window in config (not just global INTL_MIN_HOURS_TO_PEAK)
- **Priority**: MEDIUM — high value but needs 30+ days of data to be reliable

### NWP Cycle Timing Analysis
- **Hypothesis**: Edge spikes after fresh NWP model runs (GFS at ~4h after 00/06/12/18Z)
- **Test**: Compare signal quality for orders placed within 2h of NWP update vs 4h+ after
- **If confirmed**: Adjust signal engine to prioritize signal generation immediately after NWP updates
- **Data needed**: `nwp_forecasts.fetch_ts` vs `order_log.ts` correlation

---

## Wave 7c — Pre-Live (Apr 3-7)

### Completed (2026-03-31)
- [x] **#5 Stale order cleanup** — `v2/main.py:_cleanup_stale_orders()`. Cancels orphaned new/sent/acked on restart.
- [x] **#7 CITY_ALLOCATIONS rebalance** — 38 cities sum=1.00. Trimmed losers, zero tier changes.
- [x] **Moscow onboarded (#38)** — 12 models, T3, 100% backtest HR, all backfills done.
- [x] **R1 V1 scheduler slim** — 5 redundant jobs disabled. WU + portfolio_sim remain.
- [x] **5 bad WU rows fixed** — Houston/Austin/Denver/LA/SF °C→°F corrected.
- [x] **MM design doc** — `docs/MARKET_MAKING_DESIGN.md` (13 sections).

### Pending
- [ ] **#6 Redemption pipeline test** — `python -m trading.redeem --execute`. Deferred, needs discussion.
- [x] **AT2 Auto-tier script** — `scripts/auto_tier.py`. Built + tested (16 tests, 72 regression). Wired into Sunday trainer loop. Seeded from config.
- [ ] **AdaptiveLimit execution algo** — Replace PassiveLimit/LimitWithEscalation/IcebergOrder with single adaptive algo. Always maker (0% fee + 25% rebate), never crosses ask. Posts at signal price, reprices toward ask as volume confirms, stops if edge evaporates. Tracks weighted avg cost for TP on partial fills. Anti-spoofing via L2 depth monitoring. BBO backtest Apr 6, build for live. See `GO_LIVE_PLAYBOOK.md` for full design.
- [ ] **DB retention plan** — 20GB and growing ~2GB/day. market_snapshots is 17M rows (85% of DB). Archive config only covers 3 tables. Need to add: nwp_forecasts (keep 30d), station_obs_hourly (keep 30d), v2_signals (keep 90d), bbo_history (keep 14d). Backups are 75GB+ (keep 7 daily + 4 weekly). Run `python -m scripts.db_maintenance --archive` manually to test, then verify launchd is actually archiving.
- [x] **Gate 1 review (Apr 3)** — EXECUTED: US D-0 killed (p=0.017), yes_edge_5_10 killed (p=0.003), cities killed.
- [ ] **Gate 2 review (Apr 6)** — BBO analysis, slippage, conformal/CQR decision.
- [ ] **Gate 3 + GO LIVE (Apr 7)** — $500, 5 cities, 10 days.

---

## Wave 10 — Market Making (Design complete, implementation Apr 13+)

### #73. Weather Market Making on Polymarket
- **Priority**: MEDIUM — design doc complete (`docs/MARKET_MAKING_DESIGN.md`), BBO data collecting.
- **Status**: MM1 BBO analysis Apr 6, MM2 dry-run Apr 13, MM4 live Apr 27.
- **Rationale**:
  - We have better fair value estimates than anyone (37 cities, 11 NWP models, XGB, running max)
  - Currently paying the spread as a taker (14% avg slippage on thin weather books)
  - As a maker, we'd earn the spread (3-10¢ per bucket) + take directional risk only when model has edge
  - **Polymarket offers maker rewards/rebates** — additional incentive beyond spread capture
  - Natural evolution: taker → maker once you know fair value better than the market
- **Approach**: Look for open-source market making frameworks (e.g., Hummingbot, custom CLOB MM scripts) rather than building from scratch. Adapt to Polymarket's CLOB API.
- **Key components needed**:
  - Fair value quoting (model bucket_probs as mid, post bid/ask with configurable spread)
  - Inventory management (track exposure per bucket, widen spread when concentrated)
  - Cancel-and-replace (reprice as model updates — HRRR shifts, running max changes)
  - Queue priority (passive limit orders, not aggressive crossing)
  - Risk limits (max inventory per bucket, max total exposure, kill switch)
- **Risks**:
  - **Adverse selection**: Informed traders pick us off when we're stale (mitigate: fast reprice on model updates)
  - **Inventory risk**: Stuck with large position if market moves against us (mitigate: inventory limits + hedging across buckets)
  - **Latency**: Polymarket CLOB is not a traditional exchange — cancel latency matters for repricing
  - **Regulatory**: Market making on prediction markets may have different regulatory treatment than taking
  - **Capital at risk**: Maker has continuous exposure vs taker's discrete bets. Requires more capital and tighter risk management.
- **Prerequisites**: V2 go-live stable, live mode validated, slippage data from live fills, understanding of Polymarket maker incentive structure
- **Effort**: Research 1 week, implementation 2-3 weeks if adapting existing framework
- **Decision gate**: Evaluate after 30 days of live trading data (mid-May). Need to understand actual fill rates, slippage costs, and whether passive limits would have been better than aggressive fills.

---

## Backlog — New Cities Model Training

### Train models for 10 new cities
- **Cities**: Austin, Denver, Houston, Los Angeles, San Francisco (US), Beijing, Chengdu, Chongqing, Shenzhen, Wuhan (China)
- **Data**: WU backfill complete (90 days each), NWP backfill complete (3-5K records each)
- **Action**: Run walk-forward backtest per city, evaluate hit rate + MAE, assign tier if >55%
- **Commands**:
  - `python -m scripts.backtester --city "Austin" --walk-forward`
  - Repeat for each city
- **After backtest**: Set `trade_enabled=True` and assign T4 allocation (2%) for cities with >55% hit rate
- **Priority**: LOW — not blocking validation or go-live. Do when current 25 cities are validated.

### Evaluate XGB-INTL D-0 kill
- **Finding (2026-03-23)**: XGB-INTL D-0 has -1.4% ROI (negative edge) at flat sizing. OLS-US D-0 is +75%.
- **Action**: After 10+ resolved XGB dates, re-evaluate. If D-0 still negative, kill XGB-INTL D-0 and keep D-1 only.
- **Config change**: Add `XGB_INTL_D0_ENABLED = False` to signal engine.
- **Priority**: MEDIUM — monitor during #34 validation.

---

## Wave 8 — V2 Phase 4: Observability, Packaging & Deployment (blocked by Phase 3 validation)

### #35. Add observability: structlog, Prometheus metrics, alerts — PARTIALLY DONE
- **Priority**: HIGH
- **Blocked by**: #25 ✅
- **Done (2026-03-15)**:
  - V2 heartbeat (`_heartbeat_loop()` in `v2/main.py`) — writes to Redis every 30s
  - V2 task supervisor — auto-restarts crashed tasks with exponential backoff (max 5 retries)
  - Health check V2 liveness — heartbeat age, process state (running/suspended/zombie), per-city obs freshness, Redis Streams consumer lag, memory usage
- **Remaining**:
  - structlog (structured JSON logging)
  - Prometheus metrics: signal_latency_seconds, order_fill_latency_seconds, active_positions, daily_pnl, collector_rows_inserted, websocket_reconnects, model_refit_duration_seconds
  - Alerting pipeline: push notifications on CRIT health check findings
  - External watchdog: cron/launchd job that runs health_check and kills + restarts V2 on stale heartbeat

### #36. Deployment packaging and V1 shutdown
- **Priority**: HIGH
- **Blocked by**: #34, #35
- **Action**: Package V2 for reliable deployment. Replace V1 scheduler.py plist. Verify auto-restart. Shut down V1 entirely. SQLite remains canonical, Redis is cache.
- **Packaging**:
  - uv for dependency management (pyproject.toml + uv.lock already in place)
  - Docker Compose for VPS deployment: Python app + Redis, single `docker compose up`
  - Dockerfile: multi-stage build (uv install → slim runtime)
  - Environment config: .env file for secrets (API keys, wallet), env vars for runtime (REDIS_URL, DB_PATH)
  - Health check endpoint: FastAPI /health for Docker healthcheck
  - Launchd plist update for local Mac deployment (current setup)
- **VPS prep**:
  - Evaluate providers: Hetzner, DigitalOcean, or Railway for low-latency US East Coast
  - Redis persistence: RDB snapshots + AOF for crash recovery
  - SQLite backup: daily rsync or litestream for continuous replication
  - Log rotation: logrotate or Docker log driver
  - Monitoring: Uptime Kuma or similar for external health checks

### #38. Onboard new Polymarket cities
- **Priority**: MEDIUM
- **Blocked by**: #29 (validation) — want stable collectors before adding cities
- **Detected (2026-03-20)**: 10 new cities on Polymarket not yet in config:
  - **US (high value — HRRR/NBM/GraphCast coverage)**: Austin, Denver, Houston, Los Angeles, San Francisco
  - **China**: Beijing, Chengdu, Chongqing, Shenzhen, Wuhan
- **Per-city onboarding**: Use `/new-market` skill — research, config, backfill WU/NWP/ERA5, backtest, edge analysis
- **Priority order**: US cities first (OLS model strongest), then China cities
- **Note**: Madrid, Milan, Taipei, Warsaw already onboarded (config.py, 2026-03-19) but excluded from live until validated

---

## Wave 9 — Go Live (blocked by all above)

### #37. V2 go-live: full V2 execution cutover
- **Priority**: CRITICAL
- **Blocked by**: #34, #36
- **Note**: V1 live pilot already running ($4K, 21 active cities, D-0/D-1). 4 excluded: Madrid, Milan, Taipei, Warsaw (newly onboarded, no live markets yet). This task is for V2 to fully replace V1 execution.
- **Checklist**:
  - [x] Walk-forward D-0 edge > 4% (from #18) ✅
  - [x] HRRR morning play backtest validates (from #7) ✅
  - [x] V1 live pilot running with real capital ✅
  - [x] XGBoost Model B built and shadow logging active (#48-50) ✅
  - [x] V2 Phase 1 validated (2026-03-20, 56h run, 269K signals) ✅
  - [ ] Strategy G region routing validated and deployed (#53) — OLS-US + XGB-INTL
  - [ ] All V2 phases validated (Phases 2-4)
  - [ ] All risk safeguards active (position cap, staleness, correlation, spread checks)
  - [ ] Delta calibrated for top cities (30+ samples each) — tracked on dashboard, 1/25 calibrated (NYC only)
  - [ ] Observability and alerts operational
  - [ ] Rollback plan tested (kill V2 → restart V1 scheduler.py)
- **Scale-up plan** (post V2 cutover):
  1. Continue $4K compounding pilot through V2 transition
  2. After 2 weeks profitable on V2: increase bankroll to $5K
  3. After 4 weeks: evaluate scaling to $10K based on Sharpe and max drawdown

---

## Complete Dependency Graph

```
WAVE 1 — V1 Bug Fixes (parallel, start now):
  #1  Timezone fix ─────────────────────────────────────────────────────────────┐
  #2  Disable D-3 ──────────────────────────────────────────────────────────────┤
  #5  Fix DELETE scope ─────────────────────────────────────────────────────────┤
  #9  Doc separation ───────────────────────────────────────────────────────────┤
  #10 Rename dashboard ─────────────────────────────────────────────────────────┤
  #11 Move CSVs ────────────────────────────────────────────────────────────────┤
  #12 Spread check logging ────────────────────────────────────────────────────┤
  #13 Position size cap ───────────────────────────────────────────────┐       │
                                                                       │       │
WAVE 2 — Backtest Overhaul:                                            │       │
  #3  Walk-forward backtest ──┬────────────────────────────────────────┤       │
  #4  Fix rolling bias leak ──┤ (blocked by #3)                       │       │
  #7  HRRR backtest ──────────┤ (blocked by #3)                       │       │
  #8  Real market buckets ────┤ (blocked by #3)                       │       │
                              │                                        │       │
WAVE 3 — Advanced Backtest & Risk:                                     │       │
  #6  Market-price backtest ──┤ (blocked by #3, #8)                   │       │
  #14 Staleness detection ────┤                                ───────┤       │
  #15 Correlated risk ────────┤                                ───────┤       │
  #16 Slippage model ─────────┤                                       │       │
                              │                                        │       │
WAVE 4 — Edge Validation:     │                                        │       │
  #18 Validate edge numbers ──┤ (blocked by #3, #4, #5, #8)          │       │
  #17 Update allocations ─────┤ (blocked by #18)                      │       │
                              │                                        │       │
WAVE 4e — XGBoost Model B:    │                                        │       │
  #48 Build XGBoost ──────────┤ ✅                                     │       │
  #49 Shadow logging ─────────┤ ✅ (blocked by #48)                   │       │
  #50 XGBoost audit ──────────┤ ✅ (blocked by #48)                   │       │
  #51 Atmospheric features ───┤ ✅ (r=0.607 < 0.7 decorrelation)      │       │
  #52 48h shadow validation ──┤ IN PROGRESS (4/5 dates, ~Mar 22)      │       │
  #53 Region routing (Strat G)┤ (blocked by #52)                      │       │
                              │                                        │       │
WAVE 5 — V2 Phase 1:          │                                        │       │
  #20 Redis setup ────────────┤                                        │       │
  #21 Event bus ──────────────┤ (blocked by #20)                      │       │
  #22 CLOB websocket ─────────┤ (blocked by #20)                      │       │
  #23 Model server split ─────┤                                        │       │
  #24 Signal engine ──────────┤ (blocked by #20, #21, #23)            │       │
  #25 Phase 1 validation ─────┤ ✅ COMPLETE (2026-03-20)               │       │
                              │                                        │       │
WAVE 6 — V2 Phase 2:          │                                        │       │
  #26 Async collectors ───────┤ (blocked by #20 ✅, #21 ✅, #25 ✅)   │       │
  #27 Smart polling ──────────┤ (blocked by #26)                      │       │
  #28 Native °C migration ────┤ ✅ COMPLETE                           │       │
  #29 Phase 2 validation ─────┤ (blocked by #26, #28)                 │       │
                              │                                        │       │
WAVE 7 — V2 Phase 3:          │                                        │       │
  #30 OMS + region routing ───┤ (blocked by #25 ✅)                    │       │
  #31 Execution algos ────────┤ (blocked by #22, #30)                 │       │
  #32 Position mgmt ──────────┤ (blocked by #22, #30)                 │       │
  #33 Risk gate V2 ───────────┤ (blocked by #20, #13, #14, #15) ─────┘       │
  #34 Phase 3 validation ─────┤ (blocked by #29, #30, #31, #32, #33)         │
                              │                                                │
WAVE 8 — V2 Phase 4:          │                                                │
  #35 Observability ──────────┤ (blocked by #25 ✅)                            │
  #36 Deployment ─────────────┤ (blocked by #34, #35)                         │
                              │                                                │
WAVE 9 — Go Live:             │                                                │
  #37 AUTOEXEC_MODE=live ─────┘ (blocked by #18, #34, #36) ──────────────────┘

XGBoost track (#48-53) runs in PARALLEL with V2 Waves 6-7.
#53 region routing feeds into V2 Wave 7 OMS (#30 signal routing).
```

---

## Timeline

| Wave   | Tasks                | Target                | Key Milestone                                                                      |
| ------ | -------------------- | --------------------- | ---------------------------------------------------------------------------------- |
| **1**  | #1,2,5,9,10,11,12,13 | ✅ Mar 10-11           | V1 bugs fixed, code cleanup                                                        |
| **2**  | #3,4,7,8             | ✅ Mar 10-11           | Walk-forward backtest built                                                        |
| **3**  | #6,14,15,16          | ✅ Mar 10-11           | Risk safeguards + market-price backtest                                            |
| **4**  | #17,18               | ✅ Mar 12              | **Edge validated: +44% BSS, PROCEED**                                              |
| **4c** | #44-46               | ✅ All complete        | WU alignment + intraday pos mgmt + cross-check                                     |
| **4d** | #47                  | ✅ Mar 15              | Live trading pilot: $4K compounding, Builder API, D-0/D-1                          |
| **4e** | #48-53               | In progress (Mar 16→) | XGBoost: #48-51 done, #52 in progress (Strategy G selected), #53 pending (~Mar 22) |
| **5**  | #20-25               | ✅ Mar 12-20           | V2 Phase 1: all complete. #25 validated 2026-03-20 (56h, 269K signals)             |
| **6**  | #26,27,29            | Week of Mar 24        | V2 Phase 2: async collectors + NWS alerts + smart polling (#28 °C done early)      |
| **7**  | #30-34               | Week of Apr 7         | V2 Phase 3: OMS + region routing (Strategy G) + risk gate                          |
| **8**  | #35,36               | Week of Apr 14        | V2 Phase 4: observability + deployment                                             |
| **9**  | #37                  | Week of Apr 21        | **GO LIVE**                                                                        |

### Recommended Priority Order (as of 2026-03-20)

```
P0 — Unblock Trading (V1) — ✅ COMPLETE
P0.5 — BLOCKING live restart — ✅ COMPLETE (validated 2026-03-19)
P1 — Fix Live P&L — ✅ COMPLETE (E3c stale cleanup done 2026-03-18c)

NOW (parallel):
  1. #52 XGBoost 5th resolved date (~Mar 22) — gates Strategy G routing
  2. #26 V2 Phase 2: async collectors + NWS alerts collector
  3. #27 Smart polling (tiered NWP schedule)

NEXT:
  4. #53 Region routing implementation (Strategy G: OLS-US + XGB-INTL)
  5. #29 V2 Phase 2 validation
  6. #30 V2 OMS with region routing + kill D-2 + kill OLS expensive

LATER:
  7. #31-34 V2 Phase 3: execution algos + position mgmt + risk gate + validation
  8. #35-36 V2 Phase 4: observability + deployment
  9. #37 Go-live (V2 fully replaces V1)
```

**Rationale**: V2 Phase 1 validated. XGBoost needs 1 more resolved date for Strategy G confidence. Wave 6 (async collectors + NWS alerts) is the critical path. Strategy G routing goes into Wave 7 OMS. V1 execution hardening skipped — V2 OMS fixes all E1-E6 bugs architecturally.

### Critical Path

```
#25 (V2 Phase 1) ✅ → #26 (async collectors) → #29 (validate) → #30 (OMS) → #34 (validate) → #36 (deploy) → #37 (go live)
#52 (XGB shadow, 4/5 dates) → #53 (Strategy G routing) → feeds into #30 (OMS region routing)
#28 (°C migration) ✅ COMPLETE — removed from critical path
```

### Parallel Tracks

Three tracks run in parallel:
1. **XGBoost track** (#52-53): Validate shadow data → implement Strategy G region routing. Feeds into V2 OMS.
2. **V2 infrastructure track** (Waves 6-8): Async collectors, OMS, execution, observability.
3. **V1 live pilot**: Continues generating real P&L data and dry-run validation (719 orders, +$27.8K).

They converge at Wave 7 (OMS with region routing) and Wave 9 (go-live).

---

## Hard Constraints

1. **V1 scheduler.py keeps running** until V2 Phase 3 cutover. Data collection never stops.
2. **°C migration: ✅ COMPLETE** (2026-03-12) — all 15 international cities native °C.
3. **Rollback at any phase**: Kill V2 process, restart V1 scheduler.py. SQLite has all data.
4. **If walk-forward edge < 2%**: Stop. Rethink strategy before building V2. No point building infrastructure for a losing strategy.

---

## Task Count Summary

| Category                    | Count  | Status                                                                |
| --------------------------- | ------ | --------------------------------------------------------------------- |
| V1 Bug Fixes                | 8      | Wave 1 ✅                                                              |
| Backtest Overhaul           | 4      | Wave 2 ✅                                                              |
| Risk & Advanced Backtest    | 4      | Wave 3 ✅                                                              |
| Edge Validation             | 2      | Wave 4 ✅                                                              |
| Audit Bug Fixes             | 6      | Wave 4b ✅                                                             |
| WU Alignment & Intraday     | 3      | Wave 4c ✅                                                             |
| Live Trading Pilot          | 1      | Wave 4d ✅                                                             |
| XGBoost Model B             | 6      | Wave 4e (4/6 done: #48-51 ✅, #52 in progress, #53 pending Strategy G) |
| V2 Phase 1 (Infrastructure) | 6      | Wave 5 ✅ COMPLETE (#20-25 all done, validated 2026-03-20)             |
| V2 Phase 2 (Data Layer)     | 4      | Wave 6 (#28 ✅ done early, 3 remaining + NWS alerts)                   |
| V2 Phase 3 (Execution)      | 5      | Wave 7                                                                |
| Audit Fixes                 | 22     | Wave 7b (4 P0, 5 P1, 8 P2, 5 P3) — #47-68                             |
| V2 Phase 4 (Observability)  | 2      | Wave 8 (#35 partially done: heartbeat, supervisor, health checks)     |
| Go-Live                     | 1      | Wave 9                                                                |
| **Total**                   | **52** | **37 done, 15 remaining**                                             |
