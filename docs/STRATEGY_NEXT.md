# Strategy Evolution — Pending Regional XGB Split Results

> Created: 2026-03-23
> Status: HYPOTHESIS — waiting on regional XGB backtest (task b5y8zmtgx)
> Depends on: Full 35-city regional split backtest results

---

## Current Strategy (Live in V2)

**Strategy G + SL 30% + Trailing TP**

| Component | Setting | Status |
|---|---|---|
| Routing | OLS for US, XGB for INTL | Live |
| XGB filter | Top 8 per city-date by \|edge\|, min 3% edge | Live |
| Stop-loss | **REMOVED** — destroys value on binary markets | Removed 2026-03-24 |
| Trailing TP | 3 segments (yes_edge_5_10 3x, yes_lotto_tail 8x, no_core 1.5x) | Live |
| Price resolution | Close winners at ≥97% market price | Live |
| H2P cap | 36 hours max | Live |

Backtested on real price paths (5.5M snapshots, 7 dates):
- **Hold only**: PF 1.88, +$51K
- **Trailing TP only**: **PF 11.18, +$435K** (best)
- **SL 30%**: PF 0.59, -$23K (REMOVED — destroys value on binary markets)
- SL kills winners that dip before resolving. Saves $12K on losers but costs $86K on winners.

---

## Proposed: Contrarian Conviction Signal

### Finding (from 7-date disagreement analysis)

When OLS and XGB disagree on the same bucket (51 instances over 7 dates):
- **All 51 disagreements are OLS=YES vs XGB=NO** (XGB is systematically bearish)
- **US cities**: OLS wins 54% of disagreements, PF 14.61. XGB PF 0.40.
- **INTL cities**: XGB wins 52% of disagreements, PF 7.69. OLS PF 3.97.

When they **agree** (68 instances): both barely break even (PF ~1.0).

### Hypothesis

**Disagreement = conviction signal for the region's primary model.**

- When XGB says NO on a US city and OLS says YES → OLS is right more often → **increase OLS size 1.5-2x**
- When OLS says YES on an INTL city and XGB says NO → XGB is right more often → **increase XGB size 1.5-2x** (i.e., bet NO harder)
- When they agree → no edge from agreement → **keep at 1x** (don't boost)

### Simulated Results (7 dates, global XGB, flat bankroll)

| Strategy | N | P&L | ROI | PF |
|---|---|---|---|---|
| Strategy G baseline + SL 30% | 341 | $24,791 | +88% | 6.01 |
| US disagree 1.5x + SL 30% | 341 | $28,969 | +101% | 6.75 |
| US disagree 2x + SL 30% | 341 | $33,147 | +113% | 7.46 |
| Both disagree 1.5x + SL 30% | 341 | $31,328 | +103% | 7.10 |
| Skip agree + disagree 2x + SL 30% | 273 | $33,369 | +123% | 9.35 |

### What Regional XGB Split Should Improve

The above uses global XGB for disagreement detection. A regional XGB-US model should produce
**sharper disagreements** on US cities because it's trained on US climate patterns only.
When US-trained XGB disagrees with OLS on a US city, it's a more informed disagreement
than global XGB which is diluted by INTL data.

### TODO — After Regional Backtest Completes

1. Compare regional vs global XGB: hit rate, MAE per city (backtest b5y8zmtgx)
2. Rerun disagreement analysis with regional XGB models
3. If regional disagreements are sharper → implement contrarian sizing in signal engine
4. If no improvement → keep global XGB, still use disagreement signal

### Implementation (if validated)

Signal engine changes:
1. After computing primary signal (OLS for US, XGB for INTL), compute shadow signal
2. Check if shadow disagrees (opposite side on same bucket)
3. If disagree: multiply primary signal size by CONTRARIAN_BOOST (1.5x)
4. If agree: keep at 1x (no boost — agreement has no edge)
5. Log disagreement/agreement for monitoring

Config:
```python
CONTRARIAN_BOOST = 1.5  # Size multiplier when models disagree
CONTRARIAN_ENABLED = True  # Feature flag
```

### Key Insight

**Don't use agreement as confidence.** The data shows agreement is noise (PF ~1.0).
The edge is in **disagreement** — it reveals when the primary model has high conviction
that the other model doesn't share, and on 7 dates of data, the primary model is right.

---

## Pending: Entry Timing Optimization (Per-City H2P Windows)

### Finding (from V1 868 resolved orders)

| H2P Bucket | Orders | Avg P&L | Status |
|---|---|---|---|
| 0-6h | 41 | -$4.2 | Blocked (INTL gate) |
| 6-12h | 34 | +$17.0 | Open |
| 12-18h | 59 | -$7.3 | Open |
| 18-24h | 40 | +$28.2 | Good |
| 24-30h | 71 | +$0.9 | Marginal |
| 30-36h | 81 | **+$54.6** | **Sweet spot** |
| 36h+ | 125 | -$9.5 | Blocked (h2p cap) |

Top 20 winners averaged 24.7h before peak — the information asymmetry window.

### Hypothesis

Each city/region has an optimal entry window driven by NWP update cycles:
- **GFS**: 00/06/12/18Z + ~4h processing → fresh data at 04/10/16/22 UTC
- **ECMWF**: 00/12Z + ~6h processing → fresh data at 06/18 UTC
- **HRRR**: hourly (US only)

Signal quality should spike after fresh NWP runs. Trading immediately after model updates
captures edge before the market reprices.

### TODO

1. Build `scripts/analyze_entry_timing.py` — per-city h2p heatmap with P&L
2. Correlate signal quality with NWP fetch_ts (are signals better right after model updates?)
3. Test: restrict to optimal h2p window per region — does PF improve without losing too many trades?
4. If validated: add per-city optimal entry windows to config, signal engine enforces them
5. Need 30+ days of data for reliable per-city windows (currently have 7 days V2 + 90 days V1)

### Current Gates (live)

| Gate | Threshold | Effect |
|---|---|---|
| h2p > 36 | Block | Eliminates -$9.5/trade zone |
| INTL h2p < 6 | Block | Eliminates near-peak INTL |
| Avoid hours ET | 11, 15, 17, 23 | Blocks PF < 1.0 hours |

---

## Pending: Conformal Prediction (MAPIE) — Adaptive Uncertainty

### The Problem

Our bucket probability computation assumes a fixed `residual_std` per model:
```
OLS predicts 50°F → residual_std = 2.3°F (always)
→ P(48-49 bucket) = 16.8% (from normal CDF)
→ Edge = our_prob - market_prob → sizing decision
```

This is wrong because **model confidence varies by condition**:
- Stable weather, models agree → real uncertainty is ±1.5°F, not 2.3°F
- Storm system, high spread → real uncertainty is ±4°F, not 2.3°F

The fixed std means we **overbet on uncertain days** and **underbet on confident days**.

### How Conformal Prediction Fixes It

```
Current (parametric — assumes bell curve):

     Model: "50°F"
     Fixed std: 2.3°F
         │
         ▼
    ┌─────────────────────────────┐
    │  Normal distribution        │
    │  Same shape every time      │
    │                             │
    │      ╭──╮                   │
    │    ╭─╯  ╰─╮                 │
    │  ╭─╯      ╰─╮              │
    │──╯   50°F    ╰──            │
    │  ±2.3°F always              │
    └─────────────────────────────┘
         │
         ▼
    P(48-49) = 16.8% always


With Conformal (empirical — uses actual past errors):

     Model: "50°F"
     MAPIE checks: "when conditions looked like this before, how wrong was I?"
         │
         ├─ Confident day (low spread, no alerts):
         │    Past errors: mostly ±1.5°F
         │    ┌──────────────────┐
         │    │    ╭────╮        │
         │    │  ╭─╯    ╰─╮     │  Tight interval
         │    │──╯  50°F   ╰──  │
         │    │  ±1.5°F         │
         │    └──────────────────┘
         │    P(48-49) = 24.2% → BIGGER edge → BIGGER bet
         │
         └─ Uncertain day (storm, high spread):
              Past errors: spread out ±4°F
              ┌────────────────────────────────┐
              │        ╭──╮                    │
              │    ╭───╯  ╰───╮                │  Wide interval
              │ ╭──╯   50°F   ╰──╮            │
              │─╯    ±4.0°F       ╰─           │
              └────────────────────────────────┘
              P(48-49) = 9.8% → LESS edge → SMALLER bet or NO BET
```

### Impact on Our Strategy

```
                        Current (fixed std)          With Conformal
                        ──────────────────          ──────────────
Signal quality:         Same edge estimate           Better edge estimate
                        for all conditions           (adaptive per prediction)

Trade selection:        Some bad trades pass         Uncertain trades filtered
                        edge filter (false edge)     (edge shrinks below threshold)

Good trades:            Undersized (std too          Properly sized (tight interval
                        wide → edge too small)       → bigger edge → bigger bet)

Lotto bets:             Tail probs overestimated     Tail probs calibrated
                        by normal assumption         by actual error distribution

Kelly sizing:           Based on assumed edge        Based on calibrated edge
                        (may be wrong)               (empirically grounded)

Net effect:             Fewer trades, higher PF      Same model, better decisions
```

### What Does NOT Change

- **MAE**: Same point predictions, same accuracy
- **Hit rate**: Same top bucket, same win rate
- **Strategy G routing**: Still OLS-US, XGB-INTL
- **SL/TP**: Price-based exits, unaffected
- **Contrarian signal**: Disagreement detection unaffected
- **Entry timing**: H2P windows unaffected

Conformal improves the **input quality** to all strategies, not the strategies themselves.

### Implementation

```python
# Current: bayesian_temp.py predict()
posterior_std = self.residual_std  # fixed, same for every prediction

# With MAPIE:
from mapie.regression import MapieRegressor
mapie_model = MapieRegressor(ols_model, method="plus", cv=5)
mapie_model.fit(X_train, y_train)  # calibrates on held-out folds
pred, intervals = mapie_model.predict(X_new, alpha=0.10)  # 90% interval
adaptive_std = (intervals[0][1] - intervals[0][0]) / (2 * 1.645)  # convert to std
# Use adaptive_std instead of fixed residual_std for bucket probs
```

Files to change:
- `models/bayesian_temp.py` — wrap OLS with MapieRegressor, use adaptive intervals
- `models/xgboost_temp.py` — wrap XGB with MapieQuantileRegressor
- `requirements.txt` / `pyproject.toml` — add `mapie` dependency

### Backtest & Calibration Plan

1. **Prototype on OLS**: Wrap existing OLS with MAPIE, walk-forward backtest
2. **Compare bucket probs**: Fixed-std vs conformal on same predictions — how different are they?
3. **Backtest edge quality**: Do conformal-filtered signals have higher PF than fixed-std signals?
4. **Coverage check**: Does the 90% interval actually contain the actual 90% of the time?
5. **If improved PF**: Apply to XGB, then deploy to V2 signal engine
6. **Calibration set**: Walk-forward uses 70% train + 30% calibrate from each window

### Risk

The main risk is **overthinning**: if conformal removes too many trades, absolute P&L drops
even if PF improves. Need to check that the remaining trades still produce enough volume
for the lotto-as-thesis strategy to work (lottos need volume — 1 in 10 hits).

---

## Not Building (Rejected by Data)

| Strategy | Why Rejected |
|---|---|
| **Stop-loss (any %)** | Backtested on 5.5M real price snapshots: SL 30% = -$23K vs hold +$51K. Binary markets dip through SL threshold before resolving. Saves $12K on losers but costs $86K by cutting winners. Every SL variant (20-50%, anytime/post-peak) is negative. |
| Agreement-as-confidence (boost when agree) | PF 1.0 on agreements — no edge |
| Only trade agreements | P&L drops 90% ($13K → $1.4K) |
| Skip disagreements | PF drops from 1.80 to 1.07 |
| OLS-US core bets | PF 0.59, -$1.1K — negative EV |
