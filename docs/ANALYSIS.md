# Model Performance Analysis — March 10, 2026 (Updated)

## Data Sources
- **Comparison Report**: 6,680 predictions across 18 cities, leads D-0 through D-3, ~93 days of historical NWP + actuals
- **Market History**: 1,284 resolved Polymarket temperature events, 19 cities, $135M total volume (Jul 2025 – Mar 2026)
- **NWP Models**: GFS, ECMWF IFS025, NBM (US/Canada), HRRR (US), ICON, GEM, UKMO, JMA, KMA, CMA GRAPES, Arpege
- **US cities**: 4 NWP models (incl. HRRR + NBM)
- **International cities**: 9-10 global models + regional models where available:
  - Toronto: GEM-HRDPS (2.5 km)
  - London: UKV (2 km), KNMI-HARMONIE (5.5 km)
  - Paris: AROME (1.5 km), KNMI-HARMONIE (5.5 km)
  - Munich: ICON-D2 (2 km), KNMI-HARMONIE (5.5 km)
  - Seoul: KMA-LDPS (1.5 km), JMA-MSM (5 km)
  - Tokyo: JMA-MSM (5 km)
  - No regional models: Tel Aviv, Ankara, Lucknow, Buenos Aires, Sao Paulo, Wellington

---

## 1. Overall Model Performance (18 Cities)

| Method | MAE (°F) | RMSE | Bias | Brier | Log Score |
|--------|---------|------|------|-------|-----------|
| Climatology | 6.77 | 8.82 | -2.97 | 0.841 | 2.416 |
| Equal-wt NWP | 1.92 | 2.59 | -0.87 | — | — |
| **Stage2 Bayesian** | **1.40** | **2.01** | **-0.19** | **0.530** | **1.088** |

**+79.4% MAE improvement** over climatology. **+27% improvement** over raw NWP average. Near-zero bias (-0.19°F).

## 2. Performance by Lead Time (All Cities)

| Lead | Climatology MAE | NWP MAE | Model MAE | Model Brier |
|------|----------------|---------|-----------|-------------|
| D-0 | 6.77 | 1.38 | **0.81** | 0.404 |
| D-1 | 6.77 | 1.88 | **1.35** | 0.536 |
| D-2 | 6.77 | 2.12 | **1.62** | 0.579 |
| D-3 | 6.77 | 2.31 | **1.88** | 0.618 |

D-0 is the sweet spot: 0.81°F MAE with Brier 0.40. This is the HRRR morning play zone.

## 3. Performance by City (Overall)

### US Cities (4 NWP models incl. HRRR)
| City | NWP MAE | Model MAE | Improvement | D-0 MAE | LOO MAE |
|------|---------|-----------|-------------|---------|---------|
| Seattle | 1.83 | **1.21** | -34% | 0.96 | 1.22 |
| Miami | 2.59 | **1.59** | -39% | 0.96 | 1.33 |
| Chicago | 2.36 | **1.94** | -18% | 0.86 | 1.93 |
| NYC | 3.24 | **2.19** | -32% | 1.64 | 2.13 |
| Dallas | 3.02 | **2.14** | -29% | 0.69 | 2.09 |
| Atlanta | 3.42 | **2.54** | -26% | 1.16 | 2.36 |

### International Cities (9-10 NWP models)
| City | NWP MAE | Model MAE | Improvement | D-0 MAE | LOO MAE |
|------|---------|-----------|-------------|---------|---------|
| London | 1.04 | **0.71** | -32% | 0.35 | 0.75 |
| Paris | 1.41 | **0.94** | -33% | 0.42 | 0.97 |
| Tel Aviv | 1.06 | **0.80** | -25% | 0.58 | 0.85 |
| Wellington | 1.30 | **0.86** | -34% | 0.59 | 0.81 |
| Lucknow | 1.95 | **0.96** | -51% | 0.47 | 0.99 |
| Ankara | 1.71 | **0.98** | -43% | 0.79 | 1.03 |
| Munich | 1.80 | **1.24** | -31% | 0.78 | 1.28 |
| Toronto | 1.65 | **1.26** | -24% | 0.92 | 1.34 |
| Tokyo | 1.47 | **1.20** | -18% | 0.85 | 1.26 |
| Seoul | 1.39 | **1.27** | -9% | 0.80 | 1.29 |
| Buenos Aires | 1.71 | **1.32** | -23% | 0.75 | 1.30 |
| Sao Paulo | 1.63 | **1.58** | -3% | 1.04 | 1.52 |

**International cities outperform US cities** on average — more NWP models in the ensemble and generally more stable climates. London (0.35°F D-0) and Paris (0.42°F D-0) are the most predictable.

## 4. Probability Calibration (Brier Scores)

| City | Climatology Brier | Model Brier | Improvement |
|------|------------------|-------------|-------------|
| Buenos Aires | 0.415 | **0.241** | -42% |
| Sao Paulo | 0.618 | **0.324** | -48% |
| Toronto | 0.704 | **0.386** | -45% |
| Lucknow | 0.721 | **0.398** | -45% |
| Tel Aviv | 0.895 | **0.449** | -50% |
| Miami | 0.823 | **0.451** | -45% |
| Wellington | 0.876 | **0.492** | -44% |
| London | 0.922 | **0.499** | -46% |
| Chicago | 0.827 | **0.524** | -37% |
| Seoul | 0.866 | **0.537** | -38% |
| Paris | 0.949 | **0.556** | -41% |
| Ankara | 0.932 | **0.575** | -38% |
| Munich | 0.914 | **0.605** | -34% |
| Tokyo | 0.909 | **0.622** | -32% |
| Seattle | 0.935 | **0.650** | -30% |
| Dallas | 0.966 | **0.653** | -32% |
| NYC | 0.908 | **0.714** | -21% |
| Atlanta | 0.963 | **0.796** | -17% |
| **ALL** | **0.841** | **0.530** | **-37%** |

## 5. Calibration Reliability

| Predicted Bin | Model Predicted | Actual Freq | Status |
|--------------|----------------|-------------|--------|
| 0-5% | 0.1% | 0.2% | OK |
| 5-15% | 9.5% | 8.6% | OK |
| 15-30% | 22.0% | 19.3% | OK |
| 30-50% | 38.9% | 37.5% | OK |
| 50-100% | 71.0% | 76.1% | Slightly under-confident |

Model is well-calibrated across all probability bins. Slight under-confidence at high probabilities (predicts 71%, actual 76%) — conservative, which is good for trading.

## 6. HRRR Morning Play Edge (D-0)

US cities with HRRR achieve near-perfect D-0 R²:

| City | D-0 R² | D-0 MAE | HRRR Morning Potential |
|------|--------|---------|----------------------|
| Dallas | 0.9952 | 0.69°F | Highest — 1-bucket accuracy |
| Chicago | 0.9947 | 0.86°F | Very high |
| Atlanta | 0.9733 | 1.16°F | High |
| Miami | 0.9605 | 0.96°F | High |
| Seattle | 0.9368 | 0.96°F | Good |
| NYC | 0.9341 | 1.64°F | Moderate — more volatile |

HRRR 12z data becomes available ~10am ET. Market prices at that time are typically 15-30¢ on the winning bucket. By afternoon, winning bucket drifts to 60-90¢. Average morning-to-afternoon drift on correct bucket: ~68%.

## 7. Polymarket Market Behavior (1,284 events)

| City | Events | Vol Fav Hit | Vol-Wtd Bias | Volume |
|------|--------|-------------|-------------|--------|
| NYC | 367 | 12% | -1.0°F | $44.4M |
| London | 375 | 13% | -0.2°F | $51.3M |
| Seoul | 72 | 14% | -0.9°F | $9.6M |
| Dallas | 74 | 26% | -1.3°F | $4.8M |
| Atlanta | 72 | 21% | -3.8°F | $4.8M |
| Toronto | 72 | 4% | -1.0°F | $3.5M |
| Seattle | 71 | 13% | -0.9°F | $3.9M |
| All | 1,284 | 14% | -0.8°F | $134.8M |

**The crowd is wrong 86% of the time.** Volume-weighted consensus runs cold (-0.8°F). Our model at 45% bucket hit rate is 3x more accurate than the market crowd.

## 8. Dry-Run P&L (as of March 10, 2026)

- **Overall**: +$85.31 P&L, +19.7% ROI, 29% win rate (96 resolved / 178 total)
- **NO trades**: 87% win, +$245.31, +92.9% ROI — portfolio backbone
- **YES trades**: 3% win, -$160.00, -95.2% ROI — pre-HRRR, expected to improve
- **Cities resolved**: NYC (26W/65L), Atlanta (1W/3L), Miami (1W/0L)

## 9. Risk Factors

- **Ensemble spread correlates with error** (r=0.42). Spread >8°F → MAE jumps to 6-7°F
- **Atlanta highest variance**: worst Brier (0.796), highest D-0 MAE of US cities
- **Sao Paulo weakest international**: only -3% improvement over raw NWP
- **YES trade fix**: HRRR morning play targets D-0 YES bets where R²≥0.93, should fix YES side P&L
- **International °C markets**: Single-degree buckets (vs 2°F US) — narrower targets, sharper model needed
