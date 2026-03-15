# Edge Assessment & Research Roadmap

> Updated: 2026-03-15 | 7 trading days | 203 resolved orders

## Honest Edge Assessment

### Do we have an edge?

Yes, but narrower than the numbers suggest. 7 days, 203 orders, 73% of P&L from lottos — not yet statistically significant. The 127.5% ROI could be skill or a hot streak amplified by a few lotto hits (Shanghai alone is 48% of total P&L).

**What IS real:**
- Model beats naive climatology by a wide margin — NWP ensemble + Bayesian updating is fundamentally sound
- Market IS inefficient on temperature tails — bucket probabilities for extremes are systematically mispriced, especially international cities where fewer participants pay attention
- NO-side edge is structural — PF 7.85 suggests the market consistently overprices unlikely outcomes (longshot bias)

**What's uncertain:**
- Whether 42.7% non-lotto ROI sustains at scale
- Whether lotto 6.2% win rate is real or lucky (need 200+ orders)
- Whether edge survives once/if more sophisticated players enter

### Are we better than most market participants?

Almost certainly yes. Most Polymarket weather traders use a single weather app, not running 11-model NWP ensembles with Bayesian probability estimation, Kelly sizing, per-city budgets, and systematic tier/lead/side policies.

### Honest risks

- **Concentration**: 3 cities = 90% of P&L. One structural model error in Shanghai/NYC/Dallas could flip the book.
- **Resolution source**: WU could change methodology or Polymarket could switch sources. Entire calibration breaks.
- **Liquidity**: At scale, we ARE the market in some buckets. Own orders move prices against us.
- **Sample size**: 7 days. Everything could look different at 60 days.

### Bottom line

Strategy is worth pursuing. Don't over-engineer — focus on surviving long enough to get 30-60 trading days. Biggest risk isn't model sophistication, it's premature scaling.

---

## Tier Performance (2026-03-15)

| Tier | Orders | Wagered | P&L | ROI | Win Rate | Profit Factor |
|------|--------|---------|-----|-----|----------|---------------|
| Lotto (<10¢) | 65 | $9,108 | $41,541 | 456% | 6.2% | 6.21 |
| Core (10-50¢) | 57 | $13,725 | $14,074 | 103% | 31.6% | 2.55 |
| Expensive (>50¢) | 81 | $21,563 | $1,009 | 4.7% | 77.8% | 1.27 |
| **Non-Lotto** | **138** | **$35,288** | **$15,083** | **42.7%** | **58.7%** | **2.17** |
| **All** | **203** | **$44,396** | **$56,624** | **127.5%** | **39%** | **3.72** |

### By Side

| Side | Orders | P&L | ROI | Win Rate | PF |
|------|--------|-----|-----|----------|----|
| YES | 101 | $16,121 | 83% | 14% | 2.08 |
| NO | 102 | $40,503 | 162% | 70% | 7.85 |

Lotto NO is the thesis: 9 bets, 3 hit, $38,385 P&L, PF 29.99.

---

## Research Roadmap — Generating More Edge

### 1. ML Post-Processing (decorrelated Model B) — HIGHEST PRIORITY

**Research: XGBoost / LightGBM ensemble post-processing**
- Train gradient-boosted model on same NWP inputs as current OLS baseline
- Could squeeze 1-2°F MAE improvement by capturing non-linear NWP interactions
- Key: must be decorrelated from OLS baseline to add value as a second model
- Papers: "Machine Learning for Weather Prediction Post-Processing" (Rasp & Lerch 2018)
- Implementation: fit on same walk-forward split, compare MAE/hit rate vs OLS

**Why this is the best first research target:**
- Same input data, no new collection needed
- XGBoost handles feature interactions that OLS misses (e.g., HRRR×wind = better cold front detection)
- Can run alongside current model as Model B — if decorrelated, ensemble of OLS + XGBoost should beat either alone

### 2. Atmospheric Features (new signal dimensions)

**Research: humidity, pressure, wind, cloud cover as model inputs**
- Currently using only temperature forecasts from NWP models
- Atmospheric context informs temperature: high humidity caps heating, pressure patterns drive cold/warm advection, cloud cover affects overnight lows
- Open-Meteo API already provides these — same API we use for NWP temps
- 500mb geopotential heights: strong predictor for temperature anomalies
- Surface wind speed/direction: cold fronts, lake-effect (Chicago), sea breeze (Miami)

**Implementation path:**
- Add humidity/pressure/wind to forecast_collector (parallel columns)
- Feature importance analysis in XGBoost to identify which atmospheric vars add signal
- Only keep features that improve out-of-sample MAE

### 3. Station-Level Climatological Normals (better prior)

**Research: NWS CLI normals vs ERA5 climatology**
- ERA5 is gridded reanalysis (coarse) — station-level normals from NWS CLIs are more precise
- Daily normals by station available from NWS/NCEI (30-year averages)
- Better prior → tighter Bayesian posterior → more accurate bucket probabilities
- Also needed for Kalshi (NWS CLI is their resolution source)

### 4. Proper Ensemble Calibration (EMOS / BMA)

**Research: Ensemble Model Output Statistics, Bayesian Model Averaging**
- Current approach: OLS regression + simple bias correction + delta-scaled sigma
- EMOS: fits NGR (Non-homogeneous Gaussian Regression) to ensemble — models both mean AND spread
- BMA: proper Bayesian weighting of ensemble members with calibrated uncertainty
- Both are well-established in meteorology, implementations exist in R (`ensembleMOS`) and Python
- Could replace our OLS + delta with a single properly calibrated framework

### 5. Market Microstructure (future, after model improvements)

- Order flow patterns: when do prices move? Is there predictable liquidity at certain times?
- Spread capture: passive limit orders to earn spread rather than crossing it
- Price impact modeling: how much do our own orders move the market?
- Cross-exchange signals: if Kalshi and Polymarket diverge, which converges to truth?

---

## Multi-Model Strategy

**Approach: decorrelated model ensemble**
- **Model A (current)**: OLS regression on NWP temps → Bayesian posterior → bucket probs (BASELINE)
- **Model B (research)**: XGBoost/LightGBM on NWP temps + atmospheric features → bucket probs
- **Model C (future)**: EMOS/BMA proper ensemble calibration → bucket probs
- **Ensemble**: weighted average of model probabilities, weights set by recent walk-forward performance
- **Key constraint**: models must be decorrelated. If Model B just learns the same signal as OLS with slightly different weights, combining them adds complexity without edge.
- **Decorrelation sources**: different algorithms (OLS vs tree-based), different features (temp-only vs atmospheric), different calibration (delta vs EMOS)

**Current setup is the baseline.** All research measured against OLS walk-forward MAE/hit rate.
