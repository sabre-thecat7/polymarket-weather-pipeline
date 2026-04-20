# Apr 20 Checklist Run

Date: 2026-04-20
Scope: Execute the Apr 20 PF 1.5 integrity and evidence checklist using post-epoch data only.
Epoch: 2026-04-07

## Status Key

- `[ ]` not run
- `[x]` passed / completed
- `[!]` warning / monitor
- `[-]` blocked / not decision-grade

## Apr 20 Checklist

- [x] Integrity gate batch
  - [x] `health_check --post-restart`
  - [x] `validate_v2_execution --hours 24`
  - [x] `validate_v2_collectors --hours 48 --check`
  - [x] `reconcile_live --fills`
  - [!] `story23_daily_validation`
- [!] TP config and lifecycle check
  - [x] Verify current TP config matches Apr 19 sweep
  - [!] Check for first eligible live TP SELL lifecycle
- [!] Posture constraints check
  - [x] INTL-only live posture still in effect
  - [x] No US directional re-entry evidence
  - [!] No live-book churn / expansion evidence
- [x] Shadow filter review
  - [x] Evidence window and resolved-date count
  - [x] Filter decisions with p-values or explicit insufficiency
- [!] Baseline Apr 20 PF stance
  - [x] YES TP remains contributor
  - [!] NO TP remains disabled
  - [x] US D-1 remains weakest sleeve
  - [x] INTL D-1 remains baseline-positive sleeve

## Run Notes

- Integrity gate: GREEN.
- `health_check --post-restart`: GO. Collectors, Redis, and V2 process healthy.
- `validate_v2_execution --hours 24`: PASS. Orphan check clean; closed P&L positive.
- `validate_v2_collectors --hours 48 --check`: PASS. Forecast, station, ensemble, and market collectors all OK.
- `reconcile_live --fills`: PASS. 54 positions checked, 0 discrepancies.
- `story23_daily_validation`: WARN only. Live-city signals present, max abs `panel_gap=4.89`, hard blocks concentrated in non-live cities, but no resolved live-city accuracy rows yet.
- TP config on disk matches the Apr 19 sweep: `yes_lotto` 4x, `yes_edge_5_plus` 2x, harmful NO segments removed from `TP_SHADOW_EXECUTE_SEGMENTS`.
- TP lifecycle is not fully clean: live `tp_trailing` SELL orders exist and filled end-to-end, but the running live process is still creating `no_mid` / `no_expensive` sleeves and routing NO `tp_trailing` exits. Treat this as runtime config drift / refresh mismatch.
- Active live process started `2026-04-19 23:47:14+00:00`. No US live cities or open US live positions were found.
- Current runtime live roster is 15-city INTL, not the older 10-city hold documented in `docs/TODO.md`.
- Shadow-filter evidence window: 14 resolved post-epoch dates; 1,160 closed dry rows on the positions+orders+signals join.
- Shadow filter decision: `no_70_85c` -> DROP (`blocked PF 0.943`, `passed PF 0.888`, `p=0.1060`).
- Shadow filter decision: `edge_15pct` -> PROMOTE (`blocked PF 0.933`, `7-15% PF 1.309`, `p<0.0001`).
- Shadow filter decision: `cqr_caution` -> INSUFFICIENT DATA (0 executed XGB-primary NO rows in current post-epoch sample).
- Shadow filter decision: `xgb_disagree` -> PROMOTE on retrospective replay (`sample 809`, `agree PF 0.981`, `disagree PF 0.912`, `p=0.0224`).
- Current closed dry sample is effectively the D-1 book (`lead_hours=24` on all post-epoch closed rows). INTL D-1 remains positive (`975 trades`, `+$2022.48`, `PF 1.262`); US D-1 remains the weakest sleeve (`186 trades`, `-$1129.57`, `PF 0.500`).
- Side split inside the current D-1 book still says YES is the profit engine: INTL YES `PF 2.295`, `+$2201.79`; INTL NO `PF 0.970`, `-$179.31`; US YES `PF 0.006`, `-$626.62`; US NO `PF 0.691`, `-$502.95`.

## Apr 20 Implementation Follow-up

- TP/runtime drift fix shipped: `v2/position_manager.py` now clears stale `tp_activated` / `trail_peak` state whenever an open position refreshes into a disabled TP sleeve, and new disabled NO sleeves start unarmed.
- Shadow-filter promotion shipped: `v2/signal_engine.py` now hard-blocks D-1 `xgb_disagree` and D-1 `edge_15pct`. `no_70_85c` remains dropped; `cqr_caution` remains shadow-only.
- Live-book docs aligned: active ops docs now reflect the actual 15-city weighted INTL live roster from `v2/config.py` rather than the older 10-city note.
- Focused regression on changed paths: PASS (`tests/test_position_manager.py`, `tests/test_v2.py`, `tests/test_story18_diagnostics.py`).
- Static/code audit: CLEAN (`scripts.agents.code_audit`).
- Integration audit: WARN only for stale/missing recent upstream data in a small set of cities; 0 structural failures.
- Broader no-cov regression suite still has 8 unrelated failures outside this change set (`bucket_calibrator`, `e2e`, `intraday`, `model_registry`, `wave1`). None point at the edited TP/runtime or signal-engine paths.
- Runtime validators against the currently running process are green/warn-only: `health_check --post-restart` GO, `validate_v2_execution` PASS, `validate_v2_collectors` OK, `reconcile_live --fills` clean, `story23_daily_validation` WARN only because no resolved live-city accuracy rows are available yet.
- Restart assessment: REQUIRED. The running `v2.main` PID started before `v2/position_manager.py` and `v2/signal_engine.py` were edited, and V2 does not hot-reload Python modules. Current runtime validators therefore reflect the pre-edit process until V2 is restarted.
- Restart closeout (Apr 20): `com.polymarket.v2` was restarted through launchd and rolled cleanly from PID `20142` to `16100`; exactly one `v2.main` process remained.
- Post-restart gate closeout (Apr 20): `health_check --post-restart` GO, `validate_v2_execution` PASS, `validate_v2_collectors --check` OK, `story23_daily_validation` PASS, and `reconcile_live --fills` PASS.
- Remaining non-blocking procedure: `post_restart_gate` still reports one WARN in `ops_metrics_snapshot` for a `$53.70` DB-versus-CLOB committed-cash gap. Recheck after the next cycle; nothing else remains open from the restart checklist.

## TP Sell Audit (Apr 20b)

- The five Apr 19 live NO TP SELLs (`4691`, `4694`, `4698`, `4741`, `4747`) were legitimate. They were created while `no_mid` still had a live TP sleeve; the disable only became effective after the later V2 restart.
- The current source-position state on those rows (`exit_strategy='tp_hold'`, `tp_activation=NULL`, `tp_activated=0`) is expected post-fill cleanup from `apply_exit_fill()`, not evidence that the sells fired without TP parameters.
- The Shenzhen `>=32°C` YES TP question exposed a different issue: live batch fallback could arm TP from Redis `pm:market` snapshot `yes_price` even when executable YES `best_bid` never cleared the 4x activation threshold. Snapshot data reached `0.105`, but BBO best bid stayed below `0.01`.
- Fix shipped: `PositionManager.check_trailing_exits()` is now dry-only. Live TP arming/exits are now owned by `ExitMonitor`, which trails the executable YES `best_bid`.
- Post-fix verification: targeted regression passed (`tests/test_position_manager.py`, `tests/test_oms.py`, `tests/test_v2.py`), V2 was restarted again (PID `16100` -> `23470`), and post-restart validators remained green with only the existing `$53.70` committed-cash WARN.