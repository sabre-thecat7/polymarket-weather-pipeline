# Guard Parameter Optimization + XGB Comparison

**Date**: 2026-04-18
**Status**: Approved
**Scope**: Data-driven guard recalibration via parameter sweep, XGB vs OLS segmented comparison, and composite guard evaluation with blended p_hit.

## Background

The running max guard fired 5 times in 57,517 evaluations (0.03% rate). All 4 resolved fires were wrong — the guard exited positions that actually won, forfeiting $46 while preventing $0 in losses. Meanwhile, $5,718 in NO losses went uncaught. The guard failed 2/3 promotion gates (net delta negative, B/C = 0). Active-date hit rate passed at 75%.

The guard uses an empirical exceedance model (`p_hit` from station obs delta distributions), not OLS or XGB. XGB has 34,700 D-1 shadow signals in `v2_signals` that have never been evaluated as a guard input.

## Section 1: Guard Parameter Sweep

Sweep the guard's four parameters on 902 resolved NO positions (dry, post-epoch, 12 dates):

| Parameter | Current | Sweep range | Step |
|-----------|---------|-------------|------|
| `p_hit` threshold | 0.30 | 0.10 - 0.80 | 0.05 |
| `margin` | 0.030 | 0.00 - 0.10 | 0.01 |
| `floor_hour` | 15 | 10 - 18 | 1 |
| `min_entry_price` | 0.60 | 0.40 - 0.80 | 0.10 |

For each combo, compute on resolved positions:
- Total fires, true positives (fires on losers), false positives (fires on winners)
- Net delta = Σ(exit_ev - hold_pnl) across all fires
- Benefit/cost ratio = saved_losses / forfeited_gains
- Active-date hit rate

Output: ranked top 10 combos by net delta, heatmap of p_hit × margin.

Diagnose whether the current guard fails because: (a) thresholds too strict, (b) exceedance model p_hit is biased, or (c) margin too tight.

## Section 2: XGB vs OLS Shadow Comparison

For each resolved NO position, match OLS and XGB D-1 signals from `v2_signals`. Compare:

- **Prediction accuracy**: MAE of `posterior_mean` vs `wu_daily` actual
- **Probability calibration**: `our_prob` vs actual bucket hit rate
- **Edge quality**: NO call win rate per model

Segmented by:
- Lead (D-0, D-1)
- Tier (lotto <10¢, core 10-50¢, mid 50-70¢, expensive 70-85¢, very_exp 85¢+)
- Edge bucket (<3%, 3-5%, 5-7%, 7-10%, 10-15%, 15%+)
- Region (US °F vs INTL °C)
- City (all 44, top/bottom 10 by XGB advantage)

Key metrics per segment: OLS MAE vs XGB MAE (delta), OLS WR vs XGB WR on NO, OLS PF vs XGB PF (simulated), agreement rate, disagreement outcomes.

## Section 3: Composite Guard with XGB

Test blended p_hit: `p_hit_combined = α × exceedance_p_hit + (1-α) × xgb_bucket_prob`

Sweep α from 0.0 to 1.0 (step 0.1):
- α=1.0 = current guard (exceedance only)
- α=0.0 = XGB only
- α=0.5 = equal blend

For each α, run guard simulation using Section 1's best parameter combo with `p_hit_combined`. Compute net delta, TP rate, FP rate, B/C ratio.

XGB signal: `our_prob` for the specific bucket. Missing XGB → fallback to exceedance-only.

Output: α optimization curve, recommendation with significance.

## Section 4: Script and Output

**Script**: `scripts/analyze_guard_optimization.py`

**Inputs** (all DB):
- `v2_positions` — resolved NO (dry, post-epoch)
- `v2_signals` — OLS + XGB shadow signals
- `market_snapshots` — intraday price paths for exit_ev
- `wu_daily` — actuals for MAE
- `ExceedanceModel` — per-city p_hit

**Run**: `python -m scripts.analyze_guard_optimization [--epoch 2026-04-07] [--output reports/]`

**Output**:
1. `reports/guard_param_sweep_YYYYMMDD.md`
2. `reports/xgb_vs_ols_segments_YYYYMMDD.md`
3. `reports/guard_alpha_sweep_YYYYMMDD.md`

**Runtime**: ~5-10 min. No production code changes — pure analysis.

## Success Criteria

1. Find at least one parameter combo with positive net delta (current: -$46)
2. XGB MAE vs OLS MAE by segment with directional confidence
3. α recommendation: "use XGB in guard" or "don't"
4. If no combo has positive net delta → guard concept needs redesign (trigger Approach C)

## Future: Approach C (backlog)

If B shows the exceedance model is fundamentally limited, replace it with a fitted logistic/gradient-boosted model using: running_max, hour, XGB prediction, OLS prediction, entry_price, city regime, NWP spread. Walk-forward validation on resolved positions. Gated on B's findings.
