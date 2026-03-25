# Strategy — Current + Pending Analysis

> Updated: 2026-03-24
> Status: Live strategy validated. Pending: regional XGB split, D-0/D-1 budget split, conformal prediction.

---

## Current Strategy (Live in V2)

**Strategy G + Trailing TP + Hold to Resolution**

| Component | Setting | Status | Evidence |
|---|---|---|---|
| Routing | OLS for US, XGB for INTL | Live | 16 dates OLS, 7 dates XGB |
| XGB filter | Top 8 per city-date by \|edge\|, min 3% edge | Live | Raw XGB = -$4.8K, filtered = +$15.8K |
| Trailing TP | 3 segments (yes_edge_5_10 3x, yes_lotto_tail 8x, no_core 1.5x) | Live | +$435K vs hold +$51K on real price paths |
| Price resolution | Close winners at ≥97% market price | Live | Frees capital without waiting for WU |
| H2P cap | 36 hours max | Live | 36h+ = -$9.5/trade on 125 orders |
| SL | **REMOVED** | Removed | 5.5M snapshots: every SL variant negative |
| Budget | 80% portfolio cap, shared D-0/D-1 | Live | **Needs split — see below** |

---

## Pending: Trailing TP Coverage Gap — High-Edge YES Positions

### Problem

Trailing TP only activates on 3 segments:
- `yes_edge_5_10`: YES + edge 5-10% → 3× activation
- `yes_lotto_tail`: YES + lotto (<10¢) + tail bucket → 8× activation
- `no_core`: NO + core (10-50¢) → 1.5× activation

**Everything else is HOLD** — including YES positions with edge >10%. Example:
Chicago 48-49 YES at 10.7¢, edge 32.1% → classified as `hold` (edge outside 5-10% range).
Currently at 170% ROI but no trailing TP to capture the gain.

This is a design gap: the original strategy assumed high-edge = high conviction = hold to $1.
But on real price paths, these positions spike and can pull back to $0 before resolution.

### Analysis Needed (Day 7+)

1. **Segment all YES positions by edge band** on the first week of V2 data:
   - Edge 5-10%: currently has trailing TP (3×). Is it activating? P&L impact?
   - Edge 10-20%: currently HOLD. Would trailing TP help?
   - Edge 20%+: currently HOLD. These are the highest conviction — do they resolve to $1 or crash?

2. **Run price path simulation** on resolved YES positions:
   - For each resolved YES trade, walk the price path and simulate:
     - Hold to resolution (current)
     - Trailing TP at 3× activation (same as yes_edge_5_10)
     - Trailing TP at 2× activation (lower threshold for high-edge)
   - Compare P&L across scenarios

3. **Check activation rates**: How often does the price actually reach 3× entry on YES trades?
   - 10¢ entry → needs 30¢ for activation. Is that realistic?
   - 5¢ entry → needs 15¢ for activation. More realistic for lottos.
   - If activation rates are <10%, the trailing TP is irrelevant (never fires).

4. **Decision matrix**:
   - If high-edge YES positions frequently spike then crash → add trailing TP
   - If they steadily climb to $1 → keep hold (TP cuts winners early)
   - If mixed → use activation multiplier based on entry price, not edge

### Options (if data supports trailing TP for high-edge)

A) Expand `yes_edge_5_10` to `yes_edge_5_plus` (all YES with edge ≥5%)
B) Add new segment `yes_high_edge` (edge >10%) with different activation (2× instead of 3×)
C) Make activation multiplier dynamic: lower entry → higher multiplier (lottos need more room)

### Status: Waiting for data — analyze at day 7 (Mar 31)

---

## URGENT: Slippage-Aware Algo Routing

### Problem

18 orders with book walk data show 14% average slippage. Extremes:
- Munich 16°C YES: target 5.5¢, actual ask 12.7¢ → **131% slippage**
- Toronto 6°C YES: target 28.5¢, ask 35.2¢ → **24% slippage**
- Most NO-side orders: 1-4% slippage (reasonable)

The current algo selection routes by edge (>8% → AggressiveTaker) which crosses at ask.
On thin weather books, the ask can be far above the mid/last trade price. Paying 131%
slippage eats the entire edge.

### Proposed Fix — Slippage-First Algo Routing

Current routing: edge >8% → AggressiveTaker, edge 5-8% → LimitWithEscalation, etc.
This ignores what the order book actually looks like. A 20% edge means nothing if the
spread eats 15% of it.

**New routing: check book slippage FIRST, then route by execution strategy.**

```
1. Fetch order book (WS in-memory or REST fallback)
2. Compute: book_slippage = (best_ask - target_price) / target_price
3. Route by slippage:

   slippage ≤ 2%  → AggressiveTaker    (spread is tight, pay it)
   slippage 2-4%  → LimitWithEscalation (try mid, escalate if needed)
   slippage 4-10% → PassiveLimit        (post at target, wait for fill)
   slippage > 10% → SKIP                (no liquidity, edge is illusory)
```

Edge still determines WHAT to trade (signal filtering, sizing). Slippage determines
HOW to execute it. A 25% edge signal on a 15% slippage book should use a limit order,
not cross the spread and give back 15% immediately.

### Impact

- Avoids the worst slippage (>10% trades become skips, 4-10% become limit orders)
- More unfilled orders (passive limits may timeout) but better fill quality
- Need to track fill rate on passive orders to calibrate the 4% threshold

### Hypothesis: Limit Orders + Missed Fills > Aggressive + Slippage

**Thesis**: If we use limit orders and accept that some trades won't fill,
the reduced slippage cost will generate better returns than filling every trade
at inflated ask prices. Missing trades is cheaper than overpaying.

**Evidence so far (day 1)**:
- Actual P&L (aggressive fills): -$21
- Simulated P&L (limit fills at target): +$16
- Slippage cost: $30 (17% of deployed capital)
- A winning day turned into a losing day purely from slippage

**What to track (assess at day 7+)**:
1. **Fill rate**: What % of limit orders would have filled? (Compare target price to
   subsequent market prices — did the price ever touch our target?)
2. **Opportunity cost**: How much P&L did we miss by not filling unfilled orders?
3. **Net comparison**: (limit P&L - missed opportunity) vs (aggressive P&L - slippage cost)
4. **By price tier**: Is the tradeoff different for lottos (<15¢) vs core (15-50¢) vs NO (>50¢)?

**Current implementation (2026-03-24)**:
- Slippage >10% → fill at target price (limit simulation)
- Slippage ≤10% → fill at ask (aggressive)
- `simulated_fill_price` tracks real ask for comparison

**If thesis confirms**: Move to actual limit orders in live mode. Accept lower fill rate
for better fill quality. Volume × edge × fill_rate may beat volume × (edge - slippage).

### Status: Collecting data. Assess at day 7 (Mar 31).

---

## Pending: Automated Tier Assignment

### Problem

Current city tiers are manually assigned and don't match performance:
- NYC at T3 (3%) is the top P&L earner (+$15,393) — should be T1
- Shanghai/London/Paris at T1 (8%) are P&L negative — should be demoted
- Atlanta at T4 (1%) is -$3,188 — should be killed
- New cities (10) have no allocation — need initial tiers

### Tier Criteria — Combine HR and P&L

Neither HR nor P&L alone is sufficient:
- **High HR, low P&L** (Shanghai 96% HR, -$424): Market prices correctly. No edge despite accuracy.
- **Low HR, high P&L** (NYC 28% HR, +$15K): Lotto edge. Market misprices tails.
- **High HR, high P&L** (Wellington 88% HR, +$2.2K): Real edge + accuracy. Best case.
- **Low HR, low P&L** (Atlanta 12% HR, -$3.2K): No accuracy, no edge. Kill.

### Proposed Scoring

```
tier_score = (pnl_roi_percentile × 0.6) + (hr_percentile × 0.4)
```

P&L ROI weighted 60% (edge matters more than accuracy for profitability).
HR weighted 40% (accuracy is a floor — below 20% HR on 2°F buckets is noise).

Tiers from score:
- T1 (8% alloc): top 20% by score
- T2 (5-7%): next 30%
- T3 (3%): next 30%
- T4 (1-2%): bottom 20%
- Kill (0%): negative P&L + below 20% HR after 30+ resolved trades

### For New Cities (no dry-run P&L yet)

Start at **T4 (2%)** using backtest HR as the initial signal:
- Austin 81%, Denver 77%, Houston 79% → T4 initially, promote after 30 resolved trades
- Beijing-Wuhan 96-98% → T4 initially, but INTL HR is inflated (1°C buckets)
- Need 30+ resolved dry-run trades per city before scoring on P&L

### Recalculation Frequency

Not weekly — that's too frequent for lotto-driven P&L (one big win skews the score).
- **Monthly** recalculation based on rolling 90-day P&L + last 30-day HR
- **Exception trigger**: if a city hits -3× its monthly budget, flag for review immediately
- Dashboard shows tier scores so you can override manually

### Status: TODO — build scoring script after 30+ resolved V2 dates (~mid-April)

---

## DONE: D-0 / D-1 Budget Split

### Problem

D-1 orders placed yesterday hold budget that blocks today's D-0 signals.
Currently deployed: $846 of $800 cap → D-0 signals blocked.

### OLS Lead Analysis (16 dates, 951 orders — reliable)

| Region | D-0 | D-1 | Verdict |
|---|---|---|---|
| US | PF 3.01, +$11K | PF 4.53, +$23K | Both profitable. D-1 better but D-0 still strong. |
| INTL | PF 0.40, -$3.8K | PF 1.71, +$6.2K | D-0 negative, D-1 positive. Strategy G routes INTL to XGB. |

### XGB Lead Analysis (7 dates, 875 filtered signals — directional)

| Region | D-0 | D-1 | Verdict |
|---|---|---|---|
| INTL | PF 2.21, +$51.6K | PF 0.57, -$4.3K | D-0 strong, D-1 negative. |

### Options

**A) Separate budgets**: D-0 gets 50%, D-1 gets 50%. Neither blocks the other.
- Pro: D-0 always has capital available
- Con: D-1 can't use idle D-0 budget

**B) D-0 priority**: D-0 signals deduct from a reserved pool first.
D-1 uses whatever's left. D-0 never blocked by D-1.
- Pro: Prioritizes the higher-edge window without hard splitting
- Con: D-1 gets squeezed on heavy D-0 days

**C) Kill XGB-INTL D-1**: Remove the negative segment entirely.
D-1 budget freed = more room for D-0.
- Pro: Removes -$4.3K drag, simple
- Con: Only 7 dates of data — could be noise

**Recommendation**: Option B (D-0 priority) + shadow-log XGB D-1 (don't trade, just log).
Revisit after 14+ resolved XGB dates.

---

## Pending: Regional XGB Split

### Status
Backtest running (task b5y8zmtgx). Sample results (3 cities each):

| Region | Global XGB HR | Regional XGB HR | Improvement |
|---|---|---|---|
| NYC | 29.8% | 34.7% | +4.9% |
| Chicago | 41.8% | 44.1% | +2.3% |
| Austin | 40.0% | 51.1% | +11.1% |
| Tokyo | 93.1% | 91.2% | -1.9% |
| London | 91.2% | 92.3% | +1.1% |

US regional clearly better. INTL flat. Full 35-city results pending.

### Implementation (when validated)
`train_cities` parameter already added to `XGBoostTempModel.__init__`.
Wire into weekly retrain: produce XGB-US + XGB-INTL separately.

---

## Pending: Contrarian Conviction Signal

### Finding (7 dates, 51 disagreements)

All disagreements are OLS=YES vs XGB=NO. By region:
- **US**: OLS wins 54% of disagreements, PF 14.61
- **INTL**: XGB wins 52% of disagreements, PF 7.69

### Hypothesis
When models disagree, boost the primary model's signal 1.5x.
OLS-US disagreement = OLS conviction. XGB-INTL disagreement = XGB conviction.

### Status
Waiting on regional XGB split results. Regional models should produce sharper disagreements.

---

## Pending: D-0 / D-1 Budget Split for Specific Model

### Finding

Each model has a natural lead time advantage:
- **OLS**: Best at D-1 (PF 4.53 US, 16 dates). Market hasn't repriced forecast yet.
- **XGB**: Best at D-0 (PF 2.21 INTL, 7 dates). Atmospheric features freshest same-day.

### Potential Strategy (needs more XGB data)

| Model | D-0 | D-1 |
|---|---|---|
| OLS-US | Keep (PF 3.01) | **Primary** (PF 4.53) |
| XGB-INTL | **Primary** (PF 2.21) | Shadow only until 14+ dates |

This naturally solves the budget problem: XGB-INTL fires D-0 during the day,
OLS-US fires D-1 the evening before. Different signal cycles, minimal budget overlap.

### Why Not Implement Now
- OLS lead analysis is reliable (16 dates, both leads profitable)
- XGB D-1 negative finding is on 7 dates only — could flip
- Killing XGB D-1 prematurely may miss real edge
- Shadow-logging XGB D-1 (log but don't trade) collects data for free

---

## Pending: Entry Timing Optimization (Per-City H2P Windows)

### Finding (V1, 868 resolved orders)

| H2P Bucket | Orders | Avg P&L | Status |
|---|---|---|---|
| 0-6h | 41 | -$4.2 | Blocked (INTL gate) |
| 6-12h | 34 | +$17.0 | Open |
| 12-18h | 59 | -$7.3 | Open |
| 18-24h | 40 | +$28.2 | Good |
| 24-30h | 71 | +$0.9 | Marginal |
| 30-36h | 81 | **+$54.6** | **Sweet spot** |
| 36h+ | 125 | -$9.5 | Blocked (h2p cap) |

### Current Gates (live)

| Gate | Threshold | Effect |
|---|---|---|
| h2p > 36 | Block | Eliminates -$9.5/trade zone |
| INTL h2p < 6 | Block | Eliminates near-peak INTL |
| Avoid hours ET | 11, 15, 17, 23 | Blocks PF < 1.0 hours |

### TODO
Need 30+ days data for per-city h2p heatmaps. Currently have 16 dates V1.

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
- **Trailing TP / Hold**: Exit rules are price-based, unaffected
- **Contrarian signal**: Disagreement detection unaffected
- **Entry timing**: H2P windows unaffected

Conformal improves the **input quality** to all strategies, not the strategies themselves.

### How It Works With Nonlinear Variables (NWS Alerts, Atmospheric)

Conformal doesn't care what's inside the model — it wraps the output.
The model handles nonlinear relationships (XGBoost with alerts, atmospheric features).
Conformal then asks: "historically, when this model made predictions in similar conditions,
how wrong was it?" and builds intervals from that.

**Conditional conformal** adapts intervals based on features:
- NWS alert active → past predictions during alerts had larger errors → wider interval
- Low ensemble spread → historically accurate → tighter interval
- City with volatile weather (Denver) → wider intervals than Miami

The nonlinearity is handled by the model, the uncertainty is handled by conformal.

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
- `pyproject.toml` — add `mapie` dependency

### Shadow Testing Active (2026-03-24, data persistence 2026-03-25)

**Status**: Shadow mode — conformal variants logging to v2_signals alongside base predictions. NOT trading. Promotion decision after 7+ days of shadow data.

**Implementation** (V2, not MAPIE-based for OLS):
- `v2/conformal.py`: `ConformalOLSWrapper` (split conformal, 30-day rolling residuals) + `ConformalXGBWrapper` (CQR on quantile predictions)
- `v2/model_registry.py`: `ols_conformal` and `xgb_cqr` registered as shadow variants
- Signal engine automatically picks up shadows via registry — no hardcoded routing
- Calibration runs post-fit in trainer loop (every 6h for OLS, weekly for XGB)

**Data available** (6 new columns on v2_signals):
- `conformal_width` — for OLS interval coverage checks
- `cqr_adjustment` — for XGB CQR interval widening analysis
- `base_posterior_std` — original model σ (before conformal overwrite, for sizing comparisons)
- `xgb_q10`, `xgb_q50`, `xgb_q90` — XGB quantile predictions (for CQR calibration + spread tracking)

**Verification criteria for promotion to primary**:
1. **Coverage**: 90% conformal interval contains actual ≥85% of the time
2. **Lotto impact**: Conformal filters <20% of lotto signals (acceptable loss)
3. **Edge shift**: Conformal edges within 50% of base edges (not too conservative)
4. **PF improvement**: Conformal-filtered signals have higher profit factor than base

**Analysis**: `python -m scripts.analyze_conformal --days 7`

### Risk

The main risk is **overthinning**: if conformal removes too many trades, absolute P&L drops
even if PF improves. Need to check that the remaining trades still produce enough volume
for the lotto-as-thesis strategy to work (lottos need volume — 1 in 10 hits).

**Mitigation**: Shadow mode for 7+ days. analyze_conformal.py specifically checks lotto impact. If >20% of lottos are killed, conformal stays shadow-only (or alpha is relaxed from 0.10 to 0.20).

- **Status**: Shadow testing active (2026-03-24)
- **Promotion**: After 7+ days data + verification criteria met

---

## Not Building (Rejected by Data)

| Strategy | Why Rejected |
|---|---|
| **Stop-loss (any %)** | 5.5M real price snapshots: SL 30% = -$23K vs hold +$51K. Binary markets dip through SL before resolving. Saves $12K on losers but costs $86K cutting winners. |
| **TP on Strategy G trade mix** | Hold +$56K vs TP +$51K on lead-filtered Strategy G. TP slightly hurts this specific trade mix (NO-side grinds miss $1 payout). Trailing TP still active for the 3 low-WR segments where it helps on broader trade mix. |
| Agreement-as-confidence | PF 1.0 on agreements — no edge |
| Only trade agreements | P&L drops 90% ($13K → $1.4K) |
| Skip disagreements | PF drops from 1.80 to 1.07 |
| Kill OLS D-0 (US) | 7-date artifact. 16-date data: PF 3.01, +$11K. Profitable. |
