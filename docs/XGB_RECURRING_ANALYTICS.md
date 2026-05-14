# XGB Recurring Analytics

## Purpose

Use this workflow to answer three questions on a recurring basis:

1. Is XGB shadow actually present on D-0, D-1, and D-2?
2. On resolved post-epoch data, does XGB beat OLS on the same keys?
3. Does XGB add profitable new keys on top of the OLS baseline?
4. Is the D-1 NO capped additive XGB live sleeve behaving within size, reject, and PF expectations?
5. Is the approved exact-D0 XGB running-max live sleeve producing DB rows with CLOB IDs rather than hash-only blockers?

## Cadence And Next Run

Treat this as the living schedule for the XGB recurring loop. When a run is completed, update `Last run` to the actual execution date and move `Next run` forward by the listed cadence. The values below are seeded from the completed Apr 23, 2026 cycle, so a daily item next due on Apr 24 should roll to Apr 25 after it is run.

| Analytic | Frequency | Last run | Next run | Command / Input | Why it matters |
| --- | --- | --- | --- | --- | --- |
| XGB shadow coverage + `ScopeErr` drift check | Daily | 2026-04-23 | 2026-04-24 | `python -m scripts.validate_v2_execution --hours 168` or dashboard `/api/ops-xgb-shadow` | Confirms D-0/D-1/D-2 shadow is present and catches fresh scope drift before economics are interpreted. |
| XGB capped-live D-1 NO watch | Daily after rollout | 2026-04-29 | First post-restart cycle | `python -m scripts.validate_v2_execution --hours 24`, `python -m scripts.reconcile_live --fills`, and dashboard live orders/rejects | Confirms capped XGB D-1 NO is additive live, not oversized, not in `70-85c`, and reconciles cleanly against CLOB. |
| Exact-D0 XGB running-max order health | Every 30 minutes during rollout, then daily | 2026-05-14 | Next D0 XGB cycle | `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2`; dry-run `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20` | Confirms live D0 XGB DB rows have CLOB IDs, not hash-only rows, stale source gates, duplicate blockers, or sent-without-CLOB ghosts. |
| Fresh post-restart scope validation | Event-driven after every restart/reset | 2026-04-23 | Next service restart/reset | Fresh `v2_signal_blocks` slice plus `python -m scripts.health_check --post-restart`, `python -m scripts.validate_v2_execution --hours 24`, `python -m scripts.validate_v2_collectors --hours 48 --check`, and `python -m scripts.post_restart_gate` | Separates a real live-runtime regression from historical long-lookback residue. |
| All-lead OLS vs XGB artifact refresh | Weekly | 2026-04-23 | 2026-04-30 | `python -m scripts.analyze_xgb_ols_definitive --min-market-date 2026-04-07 --leads D-0,D-1,D-2 --shadow-hours 168 --output-dir reports` | Refreshes the stamped artifact with the newest resolved sample and current shadow snapshot. |
| Matched-key, additive-only, and Brier review | Weekly | 2026-04-23 | 2026-04-30 | Latest `reports/xgb_ols_post_epoch_*.md` artifact | Answers whether XGB beats OLS on the same keys, adds profitable new keys, or improves calibration enough to change governance. |
| Artifact trend rollup | Monthly | 2026-04-23 | 2026-05-23 | Compare the latest month of `reports/xgb_ols_post_epoch_*.md` artifacts | Prevents one short noisy window from driving a routing change; use it to track whether D-0/D-2 coverage and D-1 additive value are improving or decaying over time. |

## Daily Ops Check

1. Run `python -m scripts.validate_v2_execution --hours 168` or use the dashboard System Health XGB Shadow Coverage panel.
2. Check `ScopeErr` first. `ScopeErr > 0` means non-D1 `xgb_disagree` rows are being logged as active blocks. Treat that as stale or mis-scoped runtime and restart V2 before using XGB coverage data for governance.
3. Check `Coverage`, `missing_shadow_keys`, and `xgb_confirmed` / `xgb_disagree` counts by lead.
4. For live D-1 NO, check XGB accepted/rejected counts, `xgb_live_pilot_disabled`, `live_no_70_85c_block`, and realized XGB notional against `V2_XGB_LIVE_SIZE_MULTIPLIER` / `V2_XGB_LIVE_MAX_SIZE_USD`.
5. For exact-D0 XGB running max, check `db_clob_id_working_count`, `sent_without_clob_id_count`, `hash_only_working_count`, `ghost_blocked_duplicate_count`, and `ghost_blocked_opposing_count` before interpreting PF. `confirmed_working_count` is a backward-compatible alias for DB rows with `clob_order_id`; it is not a live CLOB existence check.
6. After a restart or scope fix, confirm with a short post-restart slice before escalating long-lookback `ScopeErr`. A 7-day or 24h window can retain historical pre-fix rows even when the fresh runtime is clean.

## Recurring Analysis Command

Run:

`python -m scripts.analyze_xgb_ols_definitive --min-market-date 2026-04-07 --leads D-0,D-1,D-2 --shadow-hours 168 --output-dir reports`

This writes a stamped artifact under `reports/xgb_ols_post_epoch_*.md` and prints the same analysis to stdout.

## How To Read The Report

1. Section C: OLS signal simulation by lead. This is the baseline research sleeve view.
2. Section D: XGB signal simulation by lead. If a lead is absent, resolved XGB sample is still too thin for economics.
3. Section E: Brier comparison. Lower is better; use matched-key views in section F for apples-to-apples model comparison.
4. Section F starts with a recent XGB shadow monitoring snapshot for D-0, D-1, and D-2. Use that table to confirm present-day shadow coverage before interpreting the resolved economics.
5. The rest of section F is the matched-key comparison. It tells you whether XGB beats OLS on the same resolved keys, and whether additive-only rows contribute profitable new keys outside the OLS baseline.
6. Section G: live vs signal divergence is the execution sanity check for D-1 live behavior.

## Governance Gates

Use the existing governance thresholds for any routing decision:

1. Segment-level conclusions: at least 6 resolved dates and 30 positions.
2. City-level conclusions: at least 10 resolved dates and 20 trades.
3. Kill or disable decisions: at least 10 resolved dates with `p < 0.05`.
4. For XGB additive promotion, require both matched-key and additive-only evidence to be positive on decision-grade sample. Do not promote D-2 on unresolved or thin XGB sample. Exact-D0 XGB running max is a separate approved live sleeve with its own order-health gate and PF review.

## Current Apr 23 Read

Source artifact: `reports/xgb_ols_post_epoch_20260423_043217.md`

1. OLS D-0 is flat to negative post-epoch: PF 0.96, P&L -$9.5.
2. OLS D-1 is flat to negative post-epoch: PF 0.96, P&L -$11.9.
3. OLS D-2 is the standout sleeve: PF 1.42, P&L +$90.4, driven by NO (+$105.0).
4. Resolved XGB sample is still D-1 only in the current artifact. D-0 and D-2 now appear explicitly in the section F shadow-monitoring snapshot, but they still do not have enough resolved rows yet for economics.
5. On D-1 matched keys, OLS slightly beats XGB: PF 0.97 vs 0.96, Brier 0.213 vs 0.216.
6. D-1 XGB additive-only keys are negative: 1,093 keys, PF 0.89, P&L -$11.9.
7. Combined all-lead `OLS + XGB additive` underperforms OLS alone: +$57.2 vs +$69.1.

## Current Apr 29 Live Decision

Source artifact: `reports/no_only_policy_replay_20260429_234246.md`

1. Active live strategy is OLS-confirmed D-1 NO plus capped additive XGB D-1 NO.
2. Active combined strategy cleared the go-live gate: 462 rows, 21 resolved dates, PF 1.67, ROI 15.7%.
3. Standalone capped XGB D-1 NO sleeve was the highest PF live sleeve: 438 rows, 21 resolved dates, PF 1.88, ROI 18.1%.
4. Superseded for exact-D0 XGB running max by the May 14 live sleeve decision below. Keep D-2 XGB in shadow until it has decision-grade resolved sample.
5. If XGB live behavior violates size, price-band, or reconcile expectations, disable additive XGB with `V2_XGB_LIVE_PILOT_ENABLED=false` and keep OLS-confirmed NO live as rollback.

## Current May 14 D0 XGB Live Decision

Source artifacts: `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md` and `docs/superpowers/plans/2026-05-14-d0-xgb-ghost-live-unblock.md`

1. Exact-D0 XGB running max is approved for live YES/NO routing under its dedicated source freshness, exact lead, and order-health gates.
2. D0 XGB order-health must be reviewed before PF: `working_count` is DB-working only; use confirmed working, sent-without-CLOB, hash-only, and ghost-blocked metrics.
3. Manual ghost reconciliation must be bounded: dry-run first, then `--apply --limit 20` only after review.

## Previous Apr 23 Conclusion

At the Apr 23 review, OLS remained primary and XGB stayed shadow. That conclusion is superseded for D-1 NO by the Apr 29 capped additive live decision and for exact-D0 XGB running max by the May 14 live decision above; it still applies to D-2 until that lead has decision-grade resolved sample.
