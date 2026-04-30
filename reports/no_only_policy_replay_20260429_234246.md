# NO-Only D-1 Policy Replay

Generated: 2026-04-29T23:42:46.473632+00:00
Epoch: `2026-04-07`

## Gate Result

- Active live posture pass: `True`
- OLS-confirmed rollback pass: `True`
- Gate: resolved dates >= 6 and PF >= 1.5

## Policy Summary

| Policy | N | Dates | Cities | WR | PF | P&L | ROI |
|---|---:|---:|---:|---:|---:|---:|---:|
| ols_confirmed_no_xgb_additive | 169 | 11 | 14 | 75.1% | 1.58 | $+1,226.88 | 14.8% |
| xgb_d1_no_capped_additive | 438 | 21 | 16 | 79.5% | 1.88 | $+787.19 | 18.1% |
| active_live_ols_confirmed_plus_capped_xgb | 462 | 21 | 16 | 79.7% | 1.67 | $+1,761.78 | 15.7% |

## Combined Policy By Price Band

| Band | N | Dates | WR | PF | P&L | ROI |
|---|---:|---:|---:|---:|---:|---:|
| 50-70c | 329 | 21 | 76.3% | 1.71 | $+1,608.59 | 17.6% |
| 85c+ | 122 | 20 | 89.3% | 0.90 | $-22.32 | -1.3% |
| <50c | 11 | 8 | 72.7% | 2.12 | $+175.51 | 52.8% |

## Combined Policy By Source

| Source | N | Dates | WR | PF | P&L | ROI |
|---|---:|---:|---:|---:|---:|---:|
| ols | 169 | 11 | 75.1% | 1.58 | $+1,226.88 | 14.8% |
| xgb | 293 | 21 | 82.3% | 2.05 | $+534.90 | 18.5% |

## Combined Policy By City

| City | N | Dates | WR | PF | P&L | ROI |
|---|---:|---:|---:|---:|---:|---:|
| Lagos | 10 | 6 | 100.0% | inf | $+141.67 | 34.7% |
| Istanbul | 49 | 20 | 93.9% | 15.45 | $+397.31 | 56.1% |
| Kuala Lumpur | 10 | 5 | 80.0% | 8.80 | $+155.92 | 42.1% |
| Moscow | 25 | 16 | 80.0% | 4.49 | $+509.35 | 46.0% |
| Singapore | 41 | 21 | 80.5% | 1.85 | $+188.61 | 17.8% |
| Taipei | 28 | 15 | 85.7% | 1.62 | $+51.05 | 12.3% |
| Shanghai | 42 | 17 | 73.8% | 1.52 | $+118.35 | 11.1% |
| Chengdu | 30 | 15 | 80.0% | 1.38 | $+40.43 | 8.7% |
| Dallas | 25 | 12 | 60.0% | 1.34 | $+34.40 | 13.8% |
| Shenzhen | 42 | 20 | 78.6% | 1.32 | $+48.12 | 8.9% |
| Toronto | 32 | 16 | 75.0% | 1.18 | $+32.99 | 4.8% |
| Chongqing | 30 | 16 | 86.7% | 1.13 | $+35.77 | 3.9% |
| Beijing | 22 | 13 | 81.8% | 1.11 | $+33.11 | 3.5% |
| Tokyo | 44 | 20 | 75.0% | 1.02 | $+8.77 | 0.6% |
| Chicago | 23 | 10 | 73.9% | 1.01 | $+0.79 | 0.3% |
| Guangzhou | 9 | 6 | 66.7% | 0.84 | $-34.86 | -6.5% |

## Notes

- Uses latest resolved D-1 NO signal per city/date/bucket/source from `v2_signals`.
- Scores against `wu_daily.max_temp` with native-unit bucket parsing.
- OLS requires `xgb_confirmed=1` and `xgb_disagree=0`.
- The NO `70-85c` entry band is excluded for all live BUY candidates.
- XGB pilot rows use `V2_XGB_LIVE_SIZE_MULTIPLIER` and `V2_XGB_LIVE_MAX_SIZE_USD` sizing controls.
