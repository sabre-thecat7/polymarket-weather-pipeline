# Post-Epoch Model, Guard, and Edge Review

Generated (UTC): 2026-04-16T05:32:15Z
Scope: maintenance timing check, Stories 14-18 validation follow-through, post-epoch performance review, keep/watch/disable guidance

## 1) Maintenance timing check

- Local host time at verification: 2026-04-16 01:31:55 EDT
- Scheduled maintenance window: 02:00 EDT via `com.polymarket.maintenance`
- Conclusion: the Apr 16 maintenance run had not happened yet when this review was performed, so the absence of Apr 16 backup artifacts/log lines was not a failure.
- Last evidenced unattended tiered run remains Apr 15 (`trading_2026-04-15.db.gz`, `weather_2026-04-15.db.gz`, `market_ts_2026-04-15.db.gz`).
- Launchd state at review: loaded, `runs = 21`, `last exit code = 0`, stdout/stderr both to `logs/maintenance.log`.

## 2) Story-group validation conclusion

- Story 14: fixed and working in runtime. Fresh `v2_signal_blocks` data since Apr 16 shows live guard activity: 32 `guardrail_divergence_block` rows and 18 `guardrail_xgb_disagree_block` rows.
- Story 16: fixed and working as the active containment layer. Fresh targeted dry-run on the main watchlist cities blocked 6/9 publish attempts.
- Story 17: fixed in code and validated through replay; replay evidence remains 33/33 INTL pass.
- Story 18: fixed and working. Guard + diagnostics regression rerun passed (31/31), and live API smoke was already green.
- Story 15: partially successful, but not globally fixed. Walk-forward RidgeCV improved some cities, but did not remove coefficient/pathology risk across the INTL watchlist.
- Story 19: still warranted. RidgeCV plus runtime guards are reducing risk, but the latest review still shows multiple cities that require publish blocking rather than trusting the fitted coefficients.

## 3) Fresh model-state integrity checks

- `bucket_calibration_state` primary key still includes `signal_source`: PASS
- Calibration counts: `ols=100`, `xgb=68`
- Missing US OLS calibrations: none
- OLS backtest table integrity: `14630` rows across `38` cities
- XGB backtest table: not present in this environment / not yet populated here

## 4) Fresh targeted pathology audit

Command:
`/Users/sabre/polymarket/.venv/bin/python -m scripts.story16_trainer_dry_run --city Taipei --city Shenzhen --city Chongqing --city Istanbul --city Beijing --city Amsterdam --city 'Kuala Lumpur' --city Lucknow --city Busan`

Artifact:
- `reports/story16_trainer_dry_run_intl_20260416_052524.md`

Result:
- Publish pass: 3/9 (`Istanbul`, `Amsterdam`, `Busan`)
- Publish blocked: 6/9 (`Taipei`, `Shenzhen`, `Chongqing`, `Beijing`, `Kuala Lumpur`, `Lucknow`)
- Dominant block reasons: `coef_negative_weight_count` (5), `behavior_panel_gap_p95` (2), `coef_worst_weight` (1)

Interpretation:
- The coefficient problem is not solved everywhere.
- The safety mechanism is working: risky cities are being blocked before publish.

## 5) Post-epoch performance snapshot (`market_date >= 2026-04-07`)

### Dry overall

- All dry: 10 resolved dates, 785 closed positions, WR 67.8%, P&L `+$2,019.97`, PF `1.40`
- INTL dry: 10 resolved dates, 678 closed positions, WR 70.1%, P&L `+$2,402.42`, PF `1.57`
- US dry: 9 resolved dates, 107 closed positions, WR 53.3%, P&L `-$382.45`, PF `0.56`

### Dry by side

- YES: 9 resolved dates, 108 closed positions, WR 17.6%, P&L `+$1,774.39`, PF `2.19`
- NO: 10 resolved dates, 677 closed positions, WR 75.8%, P&L `+$245.58`, PF `1.07`
- INTL YES: 9 resolved dates, 88 closed positions, WR 21.6%, P&L `+$2,055.51`, PF `2.69`
- INTL NO: 10 resolved dates, 590 closed positions, WR 77.3%, P&L `+$346.91`, PF `1.12`
- US YES: 5 resolved dates, 20 closed positions, WR 0.0%, P&L `-$281.12`, PF `0.00`
- US NO: 9 resolved dates, 87 closed positions, WR 65.5%, P&L `-$101.33`, PF `0.83`

### Dry by lead

- All currently resolved post-epoch dry positions in this slice are D-1.
- D-1 dry: 10 resolved dates, 785 closed positions, P&L `+$2,019.97`, PF `1.40`
- INTL D-1 dry: 10 resolved dates, 678 closed positions, P&L `+$2,402.42`, PF `1.57`
- US D-1 dry: 9 resolved dates, 107 closed positions, P&L `-$382.45`, PF `0.56`

### Live

- All live: 7 resolved dates, 94 closed positions, WR 64.9%, P&L `+$6.26`, PF `1.03`
- INTL live: 7 resolved dates, 80 closed positions, WR 70.0%, P&L `+$44.01`, PF `1.35`
- US live: 4 resolved dates, 14 closed positions, WR 35.7%, P&L `-$37.75`, PF `0.34`

## 6) Keep / watch / disable review

Data gates used:
- Keep/watch at city level: at least 10 resolved dates and 20 closed trades when possible
- Formal disable requires 10+ resolved dates and stronger statistical evidence; none meet that full bar yet

### Keep

- Istanbul: 10 dates, 44 trades, P&L `+$596.73`, PF `3.74`
- Shenzhen: 10 dates, 37 trades, P&L `+$453.15`, PF `3.35`
- Singapore: 10 dates, 32 trades, P&L `+$267.81`, PF `2.52`

### Watch

- Taipei: strong dry P&L (`+$1,143.14`, PF `4.78`) but only 8 resolved dates and it still fails the publish audit on worst-weight / negative-weight count / panel-gap checks.
- Chongqing: positive realized dry P&L (`+$74.57`, PF `1.96`) but only 9 dates and still blocked by the publish audit.
- Busan: publish passes, but only 7 dates and 12 trades; not enough evidence yet.
- Amsterdam: publish passes, but only 6 dates and 13 trades and realized P&L is still slightly negative (`-$15.32`).
- Sao Paulo, Jakarta, Seoul, Ankara: positive or near-flat realized dry results, but not yet strong enough or large enough to move out of watch.
- Lucknow: enough data to judge directionally (10 dates, 25 trades) and still poor (`-$95.48`, PF `0.60`), but not yet at the formal disable gate.
- Buenos Aires: enough data to judge directionally (10 dates, 26 trades) and still weak (`-$84.84`, PF `0.66`), but not yet at the formal disable gate.
- US cohort generally remains watch-to-avoid. Region-level US dry PF is `0.56`, and US YES is clearly broken in this slice.

### Disable

- No city clears the strict formal disable gate yet.
- NYC is the closest soft-disable candidate on realized results (`-$181.12`, one-sided date-level p-value `0.0076`), but it only has 6 resolved dates in the post-epoch slice, below the 10-date governance threshold.

## 7) Recommended operating conclusion

- Treat Stories 14, 16, 17, and 18 as validated.
- Treat Story 15 as containment-improved but not solved.
- Keep Story 16 publish audit as mandatory; do not trust walk-forward RidgeCV by itself.
- Keep Story 19 in the contingent queue; the latest evidence still supports a constrained fallback evaluation if INTL pathology risk remains after more data accumulates.
- Keep live focus on the stronger INTL names (`Istanbul`, `Shenzhen`, `Singapore`) and keep Taipei under review despite strong dry P&L because the model audit and live divergence telemetry are still warning on it.
- Re-check unattended maintenance after the 02:00 EDT window actually passes.