# Model Performance Analysis — March 10, 2026

## Data Sources
- **Backtest**: 2,228 predictions across 6 US cities (NYC, Chicago, Dallas, Miami, Atlanta, Seattle), leads D-0 through D-3, ~90 days of historical NWP + actuals
- **Market History**: 1,284 resolved Polymarket temperature events, 17 cities, $135M total volume (Jul 2025 – Mar 2026)
- **NWP Models**: GFS Seamless, ECMWF IFS025, NCEP NBM (US), HRRR (limited)

---

## 1. Four-Way Baseline Comparison

| Metric | Climatology | Market Crowd | Raw NWP | Bayesian Model |
|--------|------------|--------------|---------|----------------|
| MAE (°F) | ~4.5 | — | 2.73 | **1.95** |
| Bias (°F) | 0.0 | -0.8 | -2.10 | **-0.42** |
| Bucket Hit Rate | ~12% | 14% | 25% | **45%** |
| Brier Skill Score | baseline | — | — | **+41%** vs clim |

**Key insight**: Each layer adds measurable value. Raw NWP already beats the market crowd, and the Bayesian layer adds another +28% MAE improvement and +20pp hit rate on top of raw NWP.

## 2. Individual NWP Model Performance

| Model | MAE (°F) | Bias (°F) | Hit Rate | Notes |
|-------|---------|-----------|----------|-------|
| HRRR | 2.24 | -1.16 | 44% | US only, short-range, small sample (N=186) |
| NBM | 2.56 | -1.68 | 31% | US/Canada only, good at D-0 |
| GFS | 2.64 | -1.64 | 32% | Global, moderate bias |
| ECMWF | 3.61 | -3.02 | 23% | Global, heavy cold bias |
| **Consensus (avg)** | **2.73** | **-2.10** | **25%** | Simple average of all models |
| **Bayesian Model** | **1.95** | **-0.42** | **45%** | Weighted regression + bias correction |

**All NWP models have systematic cold bias** (-1.2 to -3.0°F). ECMWF is the worst individual performer but contributes negative weight in the regression (acts as a contrarian signal). The Bayesian layer's primary value-add is bias correction and optimal model weighting.

## 3. Performance by Lead Time

| Lead | Raw NWP MAE | Model MAE | Raw Hit | Model Hit | Model Win Rate |
|------|------------|-----------|---------|-----------|----------------|
| D-0 | 1.93 | **1.10** | 29% | **59%** | 76% |
| D-1 | 2.78 | **1.88** | 23% | **44%** | 74% |
| D-2 | 2.99 | **2.25** | 25% | **39%** | 70% |
| D-3 | 3.21 | **2.59** | 24% | **36%** | 68% |

D-0 is the sweet spot: 59% bucket accuracy with 1.10°F MAE. The model beats raw NWP in 72% of all predictions (head-to-head).

## 4. Performance by City

| City | Raw MAE | Model MAE | Improvement | Model Hit | Market Vol Fav Hit |
|------|---------|-----------|-------------|-----------|-------------------|
| Seattle | 1.83 | **1.23** | -33% | 46% | 13% |
| Miami | 2.59 | **1.58** | -39% | 68% | 24% |
| Chicago | 2.36 | **1.98** | -16% | 53% | 27% |
| NYC | 3.13 | **2.10** | -33% | 35% | 12% |
| Dallas | 3.02 | **2.19** | -28% | 43% | 26% |
| Atlanta | 3.42 | **2.65** | -23% | 24% | 21% |

Miami has the highest hit rate (68%) due to stable subtropical climate. Atlanta is the weakest performer with the largest bias (-1.07°F). Seattle has the lowest MAE (1.23°F) — maritime climate is predictable.

## 5. Polymarket Market Behavior (1,284 events)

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

**The crowd is wrong 86% of the time.** Volume piles into tail buckets (≤X, ≥X) that rarely hit. Volume-weighted consensus runs cold (-0.8°F on average). Toronto is worst at 4% hit rate — essentially random noise.

## 6. Simulated Trading (vs climatology proxy)

| Metric | Value |
|--------|-------|
| Total trades | 19,244 |
| Win rate | 74% |
| Total wagered | $106,910 |
| Simulated P&L | +$156,139 |
| ROI | +146% |
| Best city | Dallas (+240%) |
| Best lead | D-0 (+373%) |

**Caveat**: Uses climatological probability as market price proxy. Real P&L will differ when tested against actual market prices (data accumulating now).

## 7. Risk Factors

- **Ensemble spread correlates with error** (r=0.42). Spread >8°F → MAE jumps to 6-7°F
- **Atlanta blowup risk**: 5 of 15 worst predictions. Cold bias + high volatility
- **March 10 outlier**: +10-13°F errors across cities, possible cold front model lag
- **YES trades**: 27% win rate (expected — specific bucket bets), but +519% ROI from asymmetric payoff

## 8. Model vs Market Head-to-Head (D-0 only, 326 matched events)

| | Count | Pct |
|---|---|---|
| Model correct, Market wrong | 177 | 54% |
| Both wrong | 137 | 42% |
| Both correct | 5 | 2% |
| Market correct, Model wrong | 7 | 2% |

**The model is 14x more accurate than the market crowd's volume favorite.**
