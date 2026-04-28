# baseline_v2 Gate Review

- Generated: 2026-04-27T22:45:20.575743+00:00
- Evidence stem: `ols_nwp_wu_benchmark_20260427_183409`
- Scope: report-only WU-resolved baseline_v2 gate evaluation.
- Resolver/label: WU daily max temperature. WU is not a live feature.
- Runtime impact: none. No model training, live routing, sizing, OMS behavior, or publish-state change.
- Gate: candidates require raw and date-folded calibrated NWP variants to be segment-grade with at least 6 resolved dates, 30 rows, positive P&L, and PF >= 1.4.

## Candidate Gates

| Gate | Raw Evidence | Calibrated Evidence | Status | Action |
|---|---|---|---|---|
| D-2 shared OLS/NWP agreement | N=1647, 18 dates, P&L $+130.42, PF 1.75 | N=1440, 18 dates, P&L $+107.87, PF 1.59 | PASS | Primary baseline_v2 candidate |
| NWP-only NO incremental sleeve | N=342, 19 dates, P&L $+15.38, PF 1.49 | N=116, 19 dates, P&L $+8.88, PF 1.44 | PASS | Secondary baseline_v2 candidate; monitor thin calibrated N |

## Exclusion Gates

| Gate | Raw Evidence | Calibrated Evidence | Status | Action |
|---|---|---|---|---|
| Broad all-lead NWP | N=5384, 19 dates, P&L $+19.74, PF 1.02 | N=4912, 19 dates, P&L $-12.26, PF 0.98 | EXCLUDE | Do not promote broad NWP |
| D-0 NWP | N=1696, 19 dates, P&L $-37.53, PF 0.87 | N=1923, 19 dates, P&L $-54.38, PF 0.83 | EXCLUDE | Exclude D-0 |
| D-1 NWP | N=1553, 19 dates, P&L $-46.72, PF 0.84 | N=1305, 19 dates, P&L $-49.98, PF 0.81 | EXCLUDE | Exclude D-1 |
| YES-only NWP | N=226, 19 dates, P&L $-13.47, PF 0.50 | N=593, 19 dates, P&L $-40.03, PF 0.39 | EXCLUDE | Exclude YES-only NWP |
| OLS/NWP conflicts | N=1198, 19 dates, P&L $-72.89, PF 0.69 | N=980, 19 dates, P&L $-48.85, PF 0.72 | EXCLUDE | Pass/no-trade when sources conflict |

## Probability Reliability

| Scope | Raw NWP | Calibrated NWP | Finding |
|---|---|---|---|
| Overall | Brier 0.1769, log loss 0.9980, gap -4.5% | Brier 0.1613, log loss 0.4956, gap 0.0% | Calibration fixes reliability, not economics |
| D-2 | Brier 0.1263, log loss 0.7747, gap -1.2% | Brier 0.1186, log loss 0.3939, gap 0.9% | Use calibrated NWP for scoring/monitoring |
| NO side | Brier 0.1928, log loss 1.0851, gap -5.7% | Brier 0.1746, log loss 0.5285, gap -0.6% | Calibration materially improves NO reliability |
| YES side | Brier 0.1095, log loss 0.6283, gap 0.4% | Brier 0.1050, log loss 0.3561, gap 2.7% | Reliability alone is not enough; economics are negative |

## Interpretation

Raw NWP remains more aggressive as a trading selector, while calibrated NWP is more reliable probabilistically. `baseline_v2` should therefore require both views: calibrated NWP for monitoring/scoring discipline and raw NWP as corroborating evidence that a sleeve still has useful market-selection power.

## Next To Do

| Priority | Task | Output |
|---|---|---|
| 1 | Run this evaluator after each weekly WU refresh | Gate drift table |
| 2 | Register only repeated passing candidates | Durable model-governance evidence |
| 3 | Keep runtime unchanged until promotion approval | No implicit routing/sizing change |
