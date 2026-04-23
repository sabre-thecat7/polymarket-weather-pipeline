# XGB Recurring Analytics

## Purpose

Use this workflow to answer three questions on a recurring basis:

1. Is XGB shadow actually present on D-0, D-1, and D-2?
2. On resolved post-epoch data, does XGB beat OLS on the same keys?
3. Does XGB add profitable new keys on top of the OLS baseline?

## Cadence And Next Run

Treat this as the living schedule for the XGB recurring loop. When a run is completed, update `Last run` to the actual execution date and move `Next run` forward by the listed cadence. The values below are seeded from the completed Apr 23, 2026 cycle, so a daily item next due on Apr 24 should roll to Apr 25 after it is run.

| Analytic | Frequency | Last run | Next run | Command / Input | Why it matters |
| --- | --- | --- | --- | --- | --- |
| XGB shadow coverage + `ScopeErr` drift check | Daily | 2026-04-23 | 2026-04-24 | `python -m scripts.validate_v2_execution --hours 168` or dashboard `/api/ops-xgb-shadow` | Confirms D-0/D-1/D-2 shadow is present and catches fresh scope drift before economics are interpreted. |
| Fresh post-restart scope validation | Event-driven after every restart/reset | 2026-04-23 | Next service restart/reset | Fresh `v2_signal_blocks` slice plus `python -m scripts.health_check --post-restart`, `python -m scripts.validate_v2_execution --hours 24`, `python -m scripts.validate_v2_collectors --hours 48 --check`, and `python -m scripts.post_restart_gate` | Separates a real live-runtime regression from historical long-lookback residue. |
| All-lead OLS vs XGB artifact refresh | Weekly | 2026-04-23 | 2026-04-30 | `python -m scripts.analyze_xgb_ols_definitive --min-market-date 2026-04-07 --leads D-0,D-1,D-2 --shadow-hours 168 --output-dir reports` | Refreshes the stamped artifact with the newest resolved sample and current shadow snapshot. |
| Matched-key, additive-only, and Brier review | Weekly | 2026-04-23 | 2026-04-30 | Latest `reports/xgb_ols_post_epoch_*.md` artifact | Answers whether XGB beats OLS on the same keys, adds profitable new keys, or improves calibration enough to change governance. |
| Artifact trend rollup | Monthly | 2026-04-23 | 2026-05-23 | Compare the latest month of `reports/xgb_ols_post_epoch_*.md` artifacts | Prevents one short noisy window from driving a routing change; use it to track whether D-0/D-2 coverage and D-1 additive value are improving or decaying over time. |

## Daily Ops Check

1. Run `python -m scripts.validate_v2_execution --hours 168` or use the dashboard System Health XGB Shadow Coverage panel.
2. Check `ScopeErr` first. `ScopeErr > 0` means non-D1 `xgb_disagree` rows are being logged as active blocks. Treat that as stale or mis-scoped runtime and restart V2 before using XGB coverage data for governance.
3. Check `Coverage`, `missing_shadow_keys`, and `xgb_confirmed` / `xgb_disagree` counts by lead.
4. After a restart or scope fix, confirm with a short post-restart slice before escalating long-lookback `ScopeErr`. A 7-day or 24h window can retain historical pre-fix rows even when the fresh runtime is clean.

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
4. For XGB additive promotion, require both matched-key and additive-only evidence to be positive on decision-grade sample. Do not promote D-0 or D-2 on unresolved or thin XGB sample.

## Current Apr 23 Read

Source artifact: `reports/xgb_ols_post_epoch_20260423_043217.md`

1. OLS D-0 is flat to negative post-epoch: PF 0.96, P&L -$9.5.
2. OLS D-1 is flat to negative post-epoch: PF 0.96, P&L -$11.9.
3. OLS D-2 is the standout sleeve: PF 1.42, P&L +$90.4, driven by NO (+$105.0).
4. Resolved XGB sample is still D-1 only in the current artifact. D-0 and D-2 now appear explicitly in the section F shadow-monitoring snapshot, but they still do not have enough resolved rows yet for economics.
5. On D-1 matched keys, OLS slightly beats XGB: PF 0.97 vs 0.96, Brier 0.213 vs 0.216.
6. D-1 XGB additive-only keys are negative: 1,093 keys, PF 0.89, P&L -$11.9.
7. Combined all-lead `OLS + XGB additive` underperforms OLS alone: +$57.2 vs +$69.1.

## Current Conclusion

Keep OLS as the primary model. Keep XGB in shadow. Use the daily coverage check to make sure D-0/D-2 shadow is still firing, but do not claim additive value outside D-1 until those leads have resolved sample.