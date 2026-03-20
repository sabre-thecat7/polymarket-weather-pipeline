# Model Performance Analysis — March 12, 2026

> **Note**: Walk-forward backtest and market intelligence sections remain valid reference. Dry-run P&L section (Section 3) is a point-in-time snapshot from Mar 13 — see EDGE_ASSESSMENT.md for current numbers (251 resolved, +$27,474 P&L as of 2026-03-16). Delta calibration (Section 4) is also stale — see dashboard for live status.

## Data Sources
- **Walk-Forward Backtest**: 7,113 predictions across 21 cities, leads D-0 through D-2, ~93 days of historical NWP + actuals
- **Dry-Run P&L**: 182 orders (81 resolved), 11 cities, since March 9, 2026
- **Market History**: 1,284 resolved Polymarket temperature events, 19 cities, $135M total volume (Jul 2025 – Mar 2026)
- **NWP Models**: GFS, ECMWF IFS025, NBM (US/Canada), HRRR (US), ICON, GEM, UKMO, JMA, KMA, CMA GRAPES, Arpege
- **Regional NWP**: UKV (London), ICON-D2 (Munich), AROME (Paris), KNMI-HARMONIE (London/Paris/Munich), KMA-LDPS (Seoul), JMA-MSM (Seoul/Tokyo/Shanghai), GEM-HRDPS (Toronto)

---

## 1. Walk-Forward Backtest Results (7,113 predictions)

### By Lead Time
| Lead | Predictions | Hit Rate  | MAE (°F) | Edge vs Clim |
| ---- | ----------- | --------- | -------- | ------------ |
| D-0  | 1,967       | **70.1%** | 0.80     | +44%         |
| D-1  | 1,798       | 55.8%     | 1.32     | +34%         |
| D-2  | 1,777       | 51.8%     | 1.60     | +31%         |

D-0 is the primary trading zone: 70% hit rate with sub-1°F MAE.

### By City — Full Leaderboard
| Rank | City         | Tier | N   | Hit%  | MAE  | D-0 Hit% | D-0 MAE |
| ---- | ------------ | ---- | --- | ----- | ---- | -------- | ------- |
| 1    | London       | T1   | 334 | 77.8% | 0.71 | 88.3%    | —       |
| 2    | Paris        | T1   | 337 | 74.8% | 0.94 | 85.1%    | —       |
| 3    | Shanghai     | T1   | 255 | 74.5% | 0.87 | 83.9%    | —       |
| 4    | Toronto      | T2   | 257 | 68.9% | 1.24 | 76.6%    | —       |
| 5    | Tel Aviv     | T2   | 337 | 67.1% | 0.79 | 72.3%    | —       |
| 6    | Ankara       | T3   | 337 | 66.5% | 0.98 | 74.5%    | —       |
| 7    | Miami        | T2   | 376 | 64.9% | 1.58 | 78.7%    | —       |
| 8    | Munich       | T2   | 337 | 62.6% | 1.24 | 74.5%    | —       |
| 9    | Tokyo        | T3   | 332 | 62.0% | 1.22 | 67.7%    | —       |
| 10   | Lucknow      | T3   | 337 | 61.4% | 0.98 | 80.9%    | —       |
| 11   | Wellington   | T3   | 332 | 60.2% | 0.85 | 64.5%    | —       |
| 12   | Seoul        | T3   | 332 | 59.3% | 1.27 | 68.8%    | —       |
| 13   | Buenos Aires | T1   | 335 | 58.5% | 1.35 | 78.7%    | —       |
| 14   | Hong Kong    | T2   | 332 | 58.1% | 0.81 | 69.9%    | —       |
| 15   | Chicago      | T2   | 372 | 53.5% | 2.01 | 68.8%    | —       |
| 16   | Sao Paulo    | T3   | 335 | 51.0% | 1.56 | 64.9%    | —       |
| 17   | Seattle      | T4   | 376 | 46.3% | 1.20 | 56.4%    | —       |
| 18   | Dallas       | T1   | 372 | 44.9% | 2.25 | 71.0%    | —       |
| 19   | NYC          | T4   | 380 | 40.3% | 2.21 | 55.8%    | —       |
| 20   | Singapore    | T4   | 332 | 31.0% | 1.46 | 49.5%    | —       |
| 21   | Atlanta      | T4   | 376 | 23.7% | 2.60 | 40.4%    | —       |

**Key insight**: International cities with more NWP models and stable climates dominate. US cities with °F 2-degree buckets are harder targets. T4 cities (NYC, Atlanta, Seattle, Singapore) confirmed as NO-only trading zones.

### Tier Performance Summary
| Tier | Cities | Avg Hit% | Avg D-0 Hit% | Trading Policy                |
| ---- | ------ | -------- | ------------ | ----------------------------- |
| T1   | 5      | 66.1%    | 80.5%        | Both sides, full size         |
| T2   | 6      | 62.5%    | 73.5%        | Both sides, full size         |
| T3   | 6      | 60.1%    | 70.2%        | YES at 50% size, 12% min edge |
| T4   | 4      | 35.3%    | 50.5%        | NO only                       |

---

## 2. Edge Analysis

### Model vs Market Crowd
| Metric           | Our Model        | Market Crowd             |
| ---------------- | ---------------- | ------------------------ |
| Bucket hit rate  | 70.1% (D-0)      | 14% (vol-fav)            |
| Temperature bias | -0.19°F          | -0.8°F (cold)            |
| Accuracy vs clim | +44% improvement | Worse than clim on tails |

The market crowd is wrong 86% of the time on their volume-weighted favorite bucket. Our model is 5x more accurate at D-0.

### NO-Side Structural Edge
When our model says a bucket is overpriced (NO signal), that bucket almost never hits:
- NO-side win rate across all cities: **73%** (dry-run) to **98%+** (backtest implied)
- This edge is strongest in T4 cities where bucket prediction is hardest for everyone
- T4 NO-only policy eliminates the unprofitable YES side while keeping the structural NO edge

### YES-Side Edge by Tier
- **T1/T2**: YES trades viable — model accuracy high enough to identify winning bucket
- **T3**: YES only with 12%+ edge and half size — selective alpha
- **T4**: YES blocked — model can't reliably pick the winning bucket, but can reliably say which buckets WON'T hit

---

## 3. Dry-Run P&L (as of March 13, 2026)

### Overall: +$21,818 across 81 resolved orders (182 total), +199.3% ROI

| Side      | Orders  | Resolved | Win Rate  | P&L          | ROI         |
| --------- | ------- | -------- | --------- | ------------ | ----------- |
| YES       | 98      | 46       | 13%       | +$4,304      | +104.0%     |
| NO        | 84      | 35       | 71%       | +$17,514     | +257.1%     |
| **Total** | **182** | **81**   | **38.3%** | **+$21,818** | **+199.3%** |

### By City (resolved only)
| City         | N   | W   | L   | P&L     |
| ------------ | --- | --- | --- | ------- |
| Dallas       | 7   | 2   | 5   | +$8,492 |
| Sao Paulo    | 2   | 1   | 1   | +$5,114 |
| Buenos Aires | 2   | 1   | 1   | +$4,106 |
| Wellington   | 1   | 1   | 0   | +$3,071 |
| Atlanta      | 15  | 5   | 10  | +$2,362 |
| Seattle      | 9   | 5   | 4   | +$611   |
| Miami        | 7   | 2   | 5   | +$54    |
| NYC          | 23  | 8   | 15  | -$21    |
| Tel Aviv     | 1   | 0   | 1   | -$400   |
| Ankara       | 1   | 0   | 1   | -$400   |
| Chicago      | 13  | 6   | 7   | -$1,172 |

**Note**: 101 orders still pending resolution. P&L corrected on 2026-03-13: fixed NO P&L double-inversion bug (+$11K was hidden), re-resolved 2 international orders with correct °C temps (+$9.6K correction). YES wins are asymmetric lotto payoffs (13% win rate but +104% ROI). 70% of P&L concentrated in top 5 trades — small sample, needs more data.

---

## 4. Delta (δ) Calibration Status

| City          | δ    | Samples | Status         | Effect                                        |
| ------------- | ---- | ------- | -------------- | --------------------------------------------- |
| NYC           | 0.50 | 32      | **Calibrated** | σ scales 0.77x–1.50x based on ensemble spread |
| Chicago       | 0.15 | 4       | Prior          | Needs 30 samples (~2 weeks)                   |
| Dallas        | 0.15 | 4       | Prior          | Needs 30 samples (~2 weeks)                   |
| Miami         | 0.15 | 8       | Prior          | Needs 30 samples (~2 weeks)                   |
| Atlanta       | 0.15 | 8       | Prior          | Needs 30 samples (~2 weeks)                   |
| Seattle       | 0.15 | 4       | Prior          | Needs 30 samples (~2 weeks)                   |
| International | 0.15 | 0       | Prior          | No ensemble data (global models only)         |

NYC's calibrated δ=0.50 means the model aggressively scales uncertainty with ensemble disagreement. When models agree, bets are larger. When they disagree, sizing shrinks automatically.

---

## 5. Market Intelligence (1,284 resolved events)

| City    | Events    | Vol-Fav Hit | Vol-Wtd Bias | Volume      |
| ------- | --------- | ----------- | ------------ | ----------- |
| NYC     | 367       | 12%         | -1.0°F       | $44.4M      |
| London  | 375       | 13%         | -0.2°F       | $51.3M      |
| Seoul   | 72        | 14%         | -0.9°F       | $9.6M       |
| Dallas  | 74        | 26%         | -1.3°F       | $4.8M       |
| Atlanta | 72        | 21%         | -3.8°F       | $4.8M       |
| Toronto | 72        | 4%          | -1.0°F       | $3.5M       |
| Seattle | 71        | 13%         | -0.9°F       | $3.9M       |
| **All** | **1,284** | **14%**     | **-0.8°F**   | **$134.8M** |

The crowd consistently overbets tail buckets and has a cold bias. Our model exploits both.

---

## 6. Risk Factors

- **Ensemble spread correlates with error** (r=0.42). Spread >8°F → MAE jumps to 6-7°F. δ calibration handles this automatically for NYC.
- **Singapore structurally difficult**: 31% hit rate. Tropical narrow range makes bucket prediction near-random. NO-only policy appropriate.
- **Atlanta highest variance**: 24% hit, worst Brier. T4 NO-only is correct.
- **°C single-degree buckets**: International cities use 1°C buckets (≈1.8°F) vs US 2°F. Narrower targets partly explain higher hit rates (model MAE in °C is lower).
- **Data maturity**: Shanghai (255 preds) and Toronto (257 preds) have shorter histories than others (~337). Allocations may adjust as data grows.
- **YES-side variance**: Lotto YES winners (Dallas ≤59 at 0.4¢, Buenos Aires, Sao Paulo) drive huge asymmetric returns. 70% of P&L in top 5 trades. Need more resolved orders to validate if this is repeatable edge vs luck.
- **TP/SL policy updated (2026-03-13)**: Lotto (<10¢) no longer has TP/SL — backtest showed TP was cutting 22x winners to 3-4x, and SL caused $31K in premature exits.



  The real problems are simple:

  1. We're fighting our own DB instead of trusting Polymarket. We track positions, exits, P&L, budget all in SQLite. Then reconciliation fights with risk monitor over who
   owns truth. The duplicate exits bug is a symptom of this.
  2. The Data API already gives us everything for free:
    - Positions + P&L + market value → no need for positions table
    - Trade history → no need for fill tracker
    - Redeemable positions → no need for resolution gate logic
    - Wallet balance → no need for equity calculations
  3. Redemption is simple. Polymarket's redeemable=true endpoint tells us exactly what to redeem. We just call redeemPositions() on those. No need for UMA oracle checks,
  CLOB resolution gates, etc.
  4. Risk/TP/SL is overcomplicated. We have exits table, positions table, trail_high, runner_pct, partial_exit status — all creating state management nightmares. The Data
   API shows us current market value in real-time.

  What we actually need:
  - Signal → place order (CLOB API) — this works
  - Check positions (Data API) — replace DB tracking
  - TP/SL decisions (compare Data API prices to entry) — simplify
  - Redeem winners (Data API redeemable=true + CTF call) — simplify
- 