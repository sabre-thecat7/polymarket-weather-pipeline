# Edge Assessment & Research Roadmap

> Updated: 2026-03-16 | 10+ trading days | 247 resolved orders (174 pending) | +$27,830 P&L (42.5% win rate)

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

### International vs US (2026-03-16)

| Region | Resolved | P&L | Win% | Key Finding |
|--------|----------|-----|------|-------------|
| US | 176 | +$28,506 | 42% | NYC (+$16K), Dallas (+$10K), Miami (+$4.5K) carry |
| International | 32 | +$720 | 25% | Wellington (+$2,831) only profitable city, 13 lotto losses |

**International lotto bets: 0/13 wins (-$3,053)**. Structural issue — 1°C buckets too tight for cheap tail bets. Lotto NOs blocked for international cities as of 2026-03-16. Sample size too small (most cities have 1-2 resolved orders) for city-level decisions.

**NWP consensus accuracy** (91 days, vs WU actuals):
- International 1°C bucket: 24% avg hit (15% Singapore to 35% Seoul)
- US 2°F bucket: 17% avg hit (6% Atlanta to 25% Seattle)
- US cities have worse bucket accuracy but higher P&L — edge comes from mispricing, not prediction accuracy

---

## XGBoost — What It Is and Why It Fits

### What is XGBoost?

XGBoost (eXtreme Gradient Boosting) is an ensemble machine learning method that builds decision trees sequentially, where each new tree corrects the errors of the previous ones.

**Core idea:** Instead of building one big model (like OLS), build many small models (shallow trees) that each fix the mistakes left behind.

### How it works — step by step

```
1. Start with a simple prediction (e.g., climatological average = 50°F)
2. Compute residuals: actual - prediction for every training sample
3. Fit a shallow decision tree to predict those residuals
4. Add that tree's predictions (scaled by learning rate) to the running total
5. Repeat steps 2-4 for N rounds (e.g., 100-500 trees)

Final prediction = initial guess + η·tree₁ + η·tree₂ + ... + η·treeₙ
                   where η = learning rate (typically 0.05-0.3)
```

### Example with our data

Suppose we're predicting NYC high temp on a March day:

```
Tree 1 (depth=3):
  IF hrrr > 48 AND ecmwf > 47:
    predict +2.1°F residual    (both warm models agree → warmer than average)
  ELIF gfs < 42 AND wind_speed > 15:
    predict -3.5°F residual    (cold front with wind → colder)
  ELSE:
    predict +0.2°F residual

Tree 2 learns from Tree 1's remaining errors:
  IF hrrr - gfs > 4 AND pressure_trend < -3:
    predict +1.8°F residual    (HRRR/GFS divergence + falling pressure → trust HRRR)
  ...

After 200 trees: prediction = 50 + 0.1·(2.1) + 0.1·(1.8) + ... = 48.3°F
```

Each tree is shallow (depth 3-6) and weak on its own. The power comes from the sequential correction — later trees pick up patterns that earlier trees missed.

### The math (simplified)

At each boosting round `t`, XGBoost minimizes:

```
Objective = Σᵢ L(yᵢ, ŷᵢ⁽ᵗ⁻¹⁾ + fₜ(xᵢ)) + Ω(fₜ)

Where:
  L(y, ŷ)  = loss function (squared error for regression: (y - ŷ)²)
  ŷᵢ⁽ᵗ⁻¹⁾  = prediction from all previous trees
  fₜ(xᵢ)   = new tree being added
  Ω(fₜ)    = regularization penalty (controls tree complexity)
           = γ·T + ½λΣⱼwⱼ²   (T = number of leaves, w = leaf weights)
```

The regularization term `Ω` is what prevents overfitting — it penalizes trees that are too deep or have extreme leaf values. This is critical for us because we have limited training data (~90 days × 21 cities).

XGBoost uses a second-order Taylor expansion of the loss function to find optimal splits efficiently:

```
Split gain = ½ [ G²_L/(H_L + λ) + G²_R/(H_R + λ) - (G_L+G_R)²/(H_L+H_R+λ) ] - γ

Where:
  G = Σ gradient (first derivative of loss)
  H = Σ hessian (second derivative of loss)
  L, R = left and right child after split
  λ = L2 regularization weight
  γ = minimum split gain threshold
```

A split only happens if the gain exceeds `γ` — this prunes useless splits automatically.

### Why XGBoost fits our use case

**1. Our data is tabular (structured rows and columns)**

Tree-based models consistently outperform other approaches on tabular data. This is empirically well-established across thousands of benchmarks. Our NWP forecast table is classic tabular:

```
date       | city    | gfs  | ecmwf | hrrr | nbm  | icon | ... | actual
2026-03-10 | NYC     | 45.2 | 44.8  | 46.1 | 45.5 | 44.9 | ... | 48.0
```

**2. Small dataset — regularization prevents overfitting**

We have ~90 days × 21 cities = ~1,900 training samples. Neural networks need 10-100x more. XGBoost's built-in regularization (max depth, learning rate, min child weight, L1/L2 penalties) keeps it honest on small data.

**3. Captures non-linear interactions OLS can't**

Our current OLS learns: `temp = 0.33×GFS + 0.16×ECMWF + 0.31×HRRR + ...`

Same weights regardless of weather regime. XGBoost can learn:
- "When HRRR and GFS disagree by >4°F, trust HRRR" (model disagreement signal)
- "When pressure is falling and wind is from the north, cold front incoming — ECMWF is more accurate" (conditional model skill)
- "When cloud cover >80%, the ensemble spread underestimates uncertainty" (non-linear uncertainty)

These are real meteorological patterns that a linear model simply cannot express.

**4. Built-in feature importance**

XGBoost tells us which features matter most (by split gain or frequency). This answers: "Is adding humidity actually helpful, or is it noise?" — critical for deciding whether atmospheric features are worth collecting.

**5. Handles missing data natively**

When HRRR hasn't updated yet (stale data), OLS either uses the stale value or we impute. XGBoost learns a default direction at each split for missing values — it routes the sample left or right based on which direction minimized loss during training. No imputation needed.

### How we'd apply it

**Phase 1: Direct replacement test**
```python
import xgboost as xgb

# Same training data as OLS — NWP forecasts → actual high temp
X = df[['gfs', 'ecmwf', 'hrrr', 'nbm', 'icon', 'gem', 'ukmo', 'jma', 'kma', 'cma', 'arpege']]
y = df['actual_high']

model = xgb.XGBRegressor(
    n_estimators=200,      # 200 boosting rounds
    max_depth=4,           # shallow trees (prevent overfitting)
    learning_rate=0.1,     # conservative step size
    min_child_weight=5,    # min samples per leaf
    reg_lambda=1.0,        # L2 regularization
    subsample=0.8,         # row sampling (like dropout)
    colsample_bytree=0.8,  # feature sampling per tree
)

# Walk-forward: train on days before test date, predict test date
model.fit(X_train, y_train)
pred = model.predict(X_test)  # single point prediction
```

**Phase 2: Add atmospheric features**
```python
# Same API (Open-Meteo), just more columns
X = df[['gfs', 'ecmwf', 'hrrr', ...,
         'humidity', 'pressure', 'wind_speed', 'wind_dir',
         'cloud_cover', 'ensemble_spread', 'model_disagreement']]
# XGBoost automatically learns which features matter
```

**Phase 3: Feed into existing Bayesian framework**
```python
# XGBoost predicts mean temperature → plug into our bucket probability math
xgb_mean = model.predict(X_today)         # point estimate
xgb_std  = estimate_uncertainty(model)     # from quantile regression or conformal prediction

# Same Gaussian CDF bucket probability calculation we already use
bucket_probs = compute_bucket_probs(xgb_mean, xgb_std, buckets)
```

**Phase 4: Multi-model ensemble**
```python
# Combine OLS (Model A) and XGBoost (Model B)
ols_mean, ols_std = bayesian_model.predict(date)
xgb_mean, xgb_std = xgb_model.predict(date)

# Weighted average — weights from recent walk-forward accuracy
w_ols, w_xgb = 0.5, 0.5  # or learned from validation performance
ensemble_mean = w_ols * ols_mean + w_xgb * xgb_mean
```

The key test is **decorrelation**: measure the correlation between OLS and XGBoost errors. If they make different mistakes (correlation < 0.7), combining them should beat either alone. If they make the same mistakes (correlation > 0.9), XGBoost isn't adding value beyond what OLS already captures.

### Key hyperparameters to tune

| Parameter | Range | What it controls |
|-----------|-------|-----------------|
| `n_estimators` | 100-500 | Number of trees (more = more capacity, slower) |
| `max_depth` | 3-6 | Tree depth (deeper = more interactions, more overfit risk) |
| `learning_rate` | 0.01-0.3 | Step size (lower = more trees needed, but more robust) |
| `min_child_weight` | 3-10 | Min samples per leaf (higher = more conservative) |
| `subsample` | 0.6-0.9 | Row sampling per tree (like dropout, reduces overfitting) |
| `colsample_bytree` | 0.6-0.9 | Feature sampling per tree (decorrelates trees) |
| `reg_lambda` | 0.1-10 | L2 regularization (higher = simpler trees) |

For our dataset size (~1,900 rows), lean toward: shallow trees (depth 3-4), aggressive regularization, lower learning rate with more trees. Cross-validate with walk-forward (not random split — temporal data must respect time ordering).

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
