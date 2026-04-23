# Shadow Filter Review

Generated: 2026-04-21T21:19:16.610546+00:00
Epoch: 2026-04-07

## Decisions

- `no_70_85c` -> `KEEP_SHADOW` (`NO entry cost 70-85c` PF 1.109, `other executed NO` PF 1.002, p=0.0367)
- `edge_15pct` -> `DROP` (`abs(edge) > 15%` PF 1.013, `7-15% executed baseline` PF 1.436, p=0.9998)
- `cqr_caution` -> `INSUFFICIENT_DATA` (`cqr_adjustment < 0.5` PF n/a, `cqr_adjustment >= 0.5` PF n/a, p=n/a)
- `xgb_disagree` -> `PROMOTE` (`XGB disagrees with OLS NO` PF 1.008, `XGB agrees with OLS NO` PF 1.112, p=0.0034)

## Detail

| Filter | Decision | Evidence | Blocked N | Blocked P&L | Blocked PF | Passed N | Passed P&L | Passed PF | p-value |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| no_70_85c | KEEP_SHADOW | executed_ols_no | 604 | +363.94 | 1.109 | 538 | +11.60 | 1.002 | 0.0367 |
| edge_15pct | DROP | executed_d1_baseline | 668 | +90.07 | 1.013 | 656 | +2127.88 | 1.436 | 0.9998 |
| cqr_caution | INSUFFICIENT_DATA | executed_xgb_no | 0 | +0.00 | n/a | 0 | +0.00 | n/a | n/a |
| xgb_disagree | PROMOTE | retrospective_replay | 214 | +9.40 | 1.008 | 716 | +633.93 | 1.112 | 0.0034 |

### no_70_85c

- Decision: `KEEP_SHADOW`
- Evidence type: `executed_ols_no`
- Blocked comparator: `NO entry cost 70-85c` (604 rows, +363.94 P&L)
- Passed comparator: `other executed NO` (538 rows, +11.60 P&L)
- Note: D-1 post-epoch dry OLS NO positions; blocked group is 0.70 <= NO entry cost < 0.85.

### edge_15pct

- Decision: `DROP`
- Evidence type: `executed_d1_baseline`
- Blocked comparator: `abs(edge) > 15%` (668 rows, +90.07 P&L)
- Passed comparator: `7-15% executed baseline` (656 rows, +2127.88 P&L)
- Note: D-1 post-epoch dry baseline book; compares >15% edge against the 7-15% executed sweet spot.

### cqr_caution

- Decision: `INSUFFICIENT_DATA`
- Evidence type: `executed_xgb_no`
- Blocked comparator: `cqr_adjustment < 0.5` (0 rows, +0.00 P&L)
- Passed comparator: `cqr_adjustment >= 0.5` (0 rows, +0.00 P&L)
- Note: 0 executed XGB-primary NO rows in the current post-epoch D-1 sample.

### xgb_disagree

- Decision: `PROMOTE`
- Evidence type: `retrospective_replay`
- Blocked comparator: `XGB disagrees with OLS NO` (214 rows, +9.40 P&L)
- Passed comparator: `XGB agrees with OLS NO` (716 rows, +633.93 P&L)
- Note: Retrospective INTL OLS NO replay using current XGB models and live market buckets. Skipped 44 rows due to missing XGB, forecasts, or bucket alignment.
