# Guard Parameter Optimization + XGB Comparison

**Date**: 2026-04-18 (revised)
**Status**: Approved
**Scope**: Walk-forward guard parameter evaluation, XGB vs OLS segmented comparison on guard-eligible evaluations, and composite guard α blend restricted to point-in-time inputs.

**Disambiguation**: This spec covers the **running max guard** (`PositionManager.check_running_max_guard()`, `v2/running_max_model.py`, `v2/guard_shadow.py`). It is NOT the XGB disagree shadow path in `v2/signal_engine.py` tracked in the Apr 17 XGB replay plan. These are separate systems with separate data.

## Background

The running max guard fired 5 times in 57,517 evaluations (0.03% rate). All 4 resolved fires were false positives — the guard exited positions that actually won, forfeiting $46 while preventing $0 in losses. Meanwhile, $5,718 in NO losses went uncaught. The guard failed 2/3 promotion gates (net delta negative, B/C = 0). Active-date hit rate passed at 75%.

**Key diagnosis**: The 4 false positives + $5,718 missed losses means the exceedance model's p_hit is ranking the wrong situations, not just firing too rarely. The current thresholds (`floor_hour=15`, `GUARD_MIN_P_HIT=0.30`, `margin=0.030`) are already the tightened version from prior work. "Just loosen it" is the wrong default — loosening without changing the signal will likely create more bad exits.

The guard uses an empirical exceedance model (`p_hit` from station obs delta distributions), not OLS or XGB. XGB has 34,700 D-1 shadow signals in `v2_signals` that have never been evaluated as a guard input.

## Section 1: Guard Parameter Evaluation (Walk-Forward)

Evaluate the guard's four parameters on 902 resolved NO positions (dry, post-epoch, 12 dates).

**Validation method**: Walk-forward, NOT same-sample sweep. Split by date:
- **Train block**: dates 1-8 (find best combo on this block)
- **Test block**: dates 9-12 (evaluate on held-out dates)
- Also run leave-one-date-out cross-validation as a robustness check

This prevents the 7,425-combo overfit problem. Success requires positive net delta on the **test block**, not just the training block.

| Parameter | Current | Sweep range | Step |
|-----------|---------|-------------|------|
| `p_hit` threshold | 0.30 | 0.10 - 0.80 | 0.05 |
| `margin` | 0.030 | 0.00 - 0.10 | 0.01 |
| `floor_hour` | 15 | 10 - 18 | 1 |
| `min_entry_price` | 0.60 | 0.40 - 0.80 | 0.10 |

For each combo, compute:
- Total fires, true positives (fires on losers), false positives (fires on winners)
- Net delta = Σ(exit_ev - hold_pnl) across all fires
- Benefit/cost ratio = saved_losses / forfeited_gains
- Active-date hit rate

**Primary diagnostic**: If NO parameter combo produces positive net delta on the test block, the answer is "the exceedance model's p_hit signal is fundamentally broken for this task — move to Approach C." This is a valid and expected outcome given the 4/4 false positive rate.

Output: ranked combos by held-out net delta, train vs test comparison to detect overfit, heatmap of p_hit × margin on test block.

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

## Section 3: Composite Guard with XGB (Guard-Eligible Only)

Test blended p_hit: `p_hit_combined = α × exceedance_p_hit + (1-α) × xgb_bucket_prob`

**Critical restriction**: The blend must be evaluated ONLY on guard-eligible evaluations where both inputs are point-in-time:
- Exceedance p_hit: computed at the specific local hour with the running_max observed at that moment (intraday)
- XGB bucket_prob: the LATEST D-1 signal generated BEFORE the guard evaluation timestamp (not a future signal)

This means the evaluation set is smaller than Section 1 — only positions where we have both the exceedance model's intraday evaluation AND a prior XGB signal for that city/date/bucket.

Sweep α from 0.0 to 1.0 (step 0.1):
- α=1.0 = current guard (exceedance only)
- α=0.0 = XGB only
- α=0.5 = equal blend

For each α, run guard simulation with the same walk-forward split from Section 1. Compute net delta, TP rate, FP rate, B/C ratio on the held-out block.

Missing XGB signal for a position → fallback to exceedance-only (α=1.0 for that evaluation).

Output: α optimization curve on held-out data, recommendation with significance.

## Section 4: Script and Output

**Script**: `scripts/analyze_guard_optimization.py`

**Inputs** (all DB):
- `v2_positions` — resolved NO (dry, post-epoch)
- `v2_signals` — OLS + XGB shadow signals (with timestamp for point-in-time matching)
- `market_snapshots` — intraday price paths for exit_ev
- `wu_daily` — actuals for MAE
- `ExceedanceModel` — per-city p_hit
- `guard_shadow_counters` — for guard-eligible evaluation windows

**Run**: `python -m scripts.analyze_guard_optimization [--epoch 2026-04-07] [--output reports/]`

**Output**:
1. `reports/guard_param_sweep_YYYYMMDD.md` — walk-forward results, train vs test, overfit detection
2. `reports/xgb_vs_ols_segments_YYYYMMDD.md` — segmented comparison tables
3. `reports/guard_alpha_sweep_YYYYMMDD.md` — composite α on held-out data, recommendation

**Runtime**: ~5-10 min. No production code changes — pure analysis.

## Success Criteria

1. Walk-forward evaluation: does ANY parameter combo produce positive net delta on held-out dates? If not → exceedance model is broken, trigger Approach C.
2. XGB MAE vs OLS MAE by segment with directional confidence
3. α recommendation on held-out data: "XGB improves the guard" or "it doesn't"
4. Explicit diagnosis: is the guard's problem (a) thresholds, (b) signal quality, or (c) both?

## Future: Approach C (backlog)

If B shows the exceedance model is fundamentally limited, replace it with a fitted logistic/gradient-boosted model using: running_max, hour, XGB prediction, OLS prediction, entry_price, city regime, NWP spread. Walk-forward validation on resolved positions. Gated on B's findings.
