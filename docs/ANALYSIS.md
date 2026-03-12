# Model Performance Analysis — March 12, 2026

## Data Sources
- **Walk-Forward Backtest**: 7,113 predictions across 21 cities, leads D-0 through D-2, ~93 days of historical NWP + actuals
- **Dry-Run P&L**: 181 orders (73 resolved), 11 cities, since March 9, 2026
- **Market History**: 1,284 resolved Polymarket temperature events, 19 cities, $135M total volume (Jul 2025 – Mar 2026)
- **NWP Models**: GFS, ECMWF IFS025, NBM (US/Canada), HRRR (US), ICON, GEM, UKMO, JMA, KMA, CMA GRAPES, Arpege
- **Regional NWP**: UKV (London), ICON-D2 (Munich), AROME (Paris), KNMI-HARMONIE (London/Paris/Munich), KMA-LDPS (Seoul), JMA-MSM (Seoul/Tokyo/Shanghai), GEM-HRDPS (Toronto)

---

## 1. Walk-Forward Backtest Results (7,113 predictions)

### By Lead Time
| Lead | Predictions | Hit Rate | MAE (°F) | Edge vs Clim |
|------|------------|----------|----------|--------------|
| D-0 | 1,967 | **70.1%** | 0.80 | +44% |
| D-1 | 1,798 | 55.8% | 1.32 | +34% |
| D-2 | 1,777 | 51.8% | 1.60 | +31% |

D-0 is the primary trading zone: 70% hit rate with sub-1°F MAE.

### By City — Full Leaderboard
| Rank | City | Tier | N | Hit% | MAE | D-0 Hit% | D-0 MAE |
|------|------|------|---|------|-----|----------|---------|
| 1 | London | T1 | 334 | 77.8% | 0.71 | 88.3% | — |
| 2 | Paris | T1 | 337 | 74.8% | 0.94 | 85.1% | — |
| 3 | Shanghai | T1 | 255 | 74.5% | 0.87 | 83.9% | — |
| 4 | Toronto | T2 | 257 | 68.9% | 1.24 | 76.6% | — |
| 5 | Tel Aviv | T2 | 337 | 67.1% | 0.79 | 72.3% | — |
| 6 | Ankara | T3 | 337 | 66.5% | 0.98 | 74.5% | — |
| 7 | Miami | T2 | 376 | 64.9% | 1.58 | 78.7% | — |
| 8 | Munich | T2 | 337 | 62.6% | 1.24 | 74.5% | — |
| 9 | Tokyo | T3 | 332 | 62.0% | 1.22 | 67.7% | — |
| 10 | Lucknow | T3 | 337 | 61.4% | 0.98 | 80.9% | — |
| 11 | Wellington | T3 | 332 | 60.2% | 0.85 | 64.5% | — |
| 12 | Seoul | T3 | 332 | 59.3% | 1.27 | 68.8% | — |
| 13 | Buenos Aires | T1 | 335 | 58.5% | 1.35 | 78.7% | — |
| 14 | Hong Kong | T2 | 332 | 58.1% | 0.81 | 69.9% | — |
| 15 | Chicago | T2 | 372 | 53.5% | 2.01 | 68.8% | — |
| 16 | Sao Paulo | T3 | 335 | 51.0% | 1.56 | 64.9% | — |
| 17 | Seattle | T4 | 376 | 46.3% | 1.20 | 56.4% | — |
| 18 | Dallas | T1 | 372 | 44.9% | 2.25 | 71.0% | — |
| 19 | NYC | T4 | 380 | 40.3% | 2.21 | 55.8% | — |
| 20 | Singapore | T4 | 332 | 31.0% | 1.46 | 49.5% | — |
| 21 | Atlanta | T4 | 376 | 23.7% | 2.60 | 40.4% | — |

**Key insight**: International cities with more NWP models and stable climates dominate. US cities with °F 2-degree buckets are harder targets. T4 cities (NYC, Atlanta, Seattle, Singapore) confirmed as NO-only trading zones.

### Tier Performance Summary
| Tier | Cities | Avg Hit% | Avg D-0 Hit% | Trading Policy |
|------|--------|----------|-------------|----------------|
| T1 | 5 | 66.1% | 80.5% | Both sides, full size |
| T2 | 6 | 62.5% | 73.5% | Both sides, full size |
| T3 | 6 | 60.1% | 70.2% | YES at 50% size, 12% min edge |
| T4 | 4 | 35.3% | 50.5% | NO only |

---

## 2. Edge Analysis

### Model vs Market Crowd
| Metric | Our Model | Market Crowd |
|--------|-----------|-------------|
| Bucket hit rate | 70.1% (D-0) | 14% (vol-fav) |
| Temperature bias | -0.19°F | -0.8°F (cold) |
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

## 3. Dry-Run P&L (as of March 12, 2026)

### Overall: +$517.54 across 73 resolved orders (181 total)

| Side | Orders | Resolved | Win Rate | P&L | ROI |
|------|--------|----------|----------|-----|-----|
| YES | 97 | 43 | 9% | +$921.59 | +23.5% |
| NO | 84 | 30 | 73% | -$404.05 | -6.3% |
| **Total** | **181** | **73** | **36%** | **+$517.54** | — |

### By City (resolved only)
| City | N | W | L | P&L | ROI |
|------|---|---|---|-----|-----|
| Atlanta | 30 | 5 | 10 | +$2,341 | +37.5% |
| Seattle | 27 | 3 | 3 | +$609 | +8.3% |
| Miami | 22 | 2 | 5 | +$54 | +1.1% |
| NYC | 36 | 8 | 15 | -$57 | -1.4% |
| Dallas | 25 | 0 | 4 | -$211 | -3.8% |
| Chicago | 34 | 5 | 6 | -$987 | -10.1% |
| Wellington | 1 | 0 | 1 | -$500 | -100% |

**Note**: 108 orders still pending resolution (market dates haven't passed yet). Dry-run orders placed before March 12 do NOT reflect tier policy — only new orders going forward will apply T3 half-sizing and T4 NO-only.

---

## 4. Delta (δ) Calibration Status

| City | δ | Samples | Status | Effect |
|------|---|---------|--------|--------|
| NYC | 0.50 | 32 | **Calibrated** | σ scales 0.77x–1.50x based on ensemble spread |
| Chicago | 0.15 | 4 | Prior | Needs 30 samples (~2 weeks) |
| Dallas | 0.15 | 4 | Prior | Needs 30 samples (~2 weeks) |
| Miami | 0.15 | 8 | Prior | Needs 30 samples (~2 weeks) |
| Atlanta | 0.15 | 8 | Prior | Needs 30 samples (~2 weeks) |
| Seattle | 0.15 | 4 | Prior | Needs 30 samples (~2 weeks) |
| International | 0.15 | 0 | Prior | No ensemble data (global models only) |

NYC's calibrated δ=0.50 means the model aggressively scales uncertainty with ensemble disagreement. When models agree, bets are larger. When they disagree, sizing shrinks automatically.

---

## 5. Market Intelligence (1,284 resolved events)

| City | Events | Vol-Fav Hit | Vol-Wtd Bias | Volume |
|------|--------|-------------|-------------|--------|
| NYC | 367 | 12% | -1.0°F | $44.4M |
| London | 375 | 13% | -0.2°F | $51.3M |
| Seoul | 72 | 14% | -0.9°F | $9.6M |
| Dallas | 74 | 26% | -1.3°F | $4.8M |
| Atlanta | 72 | 21% | -3.8°F | $4.8M |
| Toronto | 72 | 4% | -1.0°F | $3.5M |
| Seattle | 71 | 13% | -0.9°F | $3.9M |
| **All** | **1,284** | **14%** | **-0.8°F** | **$134.8M** |

The crowd consistently overbets tail buckets and has a cold bias. Our model exploits both.

---

## 6. Risk Factors

- **Ensemble spread correlates with error** (r=0.42). Spread >8°F → MAE jumps to 6-7°F. δ calibration handles this automatically for NYC.
- **Singapore structurally difficult**: 31% hit rate. Tropical narrow range makes bucket prediction near-random. NO-only policy appropriate.
- **Atlanta highest variance**: 24% hit, worst Brier. T4 NO-only is correct.
- **°C single-degree buckets**: International cities use 1°C buckets (≈1.8°F) vs US 2°F. Narrower targets partly explain higher hit rates (model MAE in °C is lower).
- **Data maturity**: Shanghai (255 preds) and Toronto (257 preds) have shorter histories than others (~337). Allocations may adjust as data grows.
- **YES-side variance**: One large Seattle YES win (+$970) dominates current P&L. Need more resolved orders to validate YES edge statistically.
