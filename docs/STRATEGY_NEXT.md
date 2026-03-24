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

## URGENT: D-0 / D-1 Budget Split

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

## Pending: Conformal Prediction (MAPIE)

Adaptive uncertainty intervals for bucket probabilities. Replaces fixed `residual_std`
with per-prediction intervals calibrated on actual past errors.

- **Impact**: Fewer trades, higher PF, better Kelly sizing. MAE unchanged.
- **Risk**: May overthin lotto trades (tail probs shrink below edge filter).
- **Prototype**: 1 day. Walk-forward backtest, compare PF.
- **Blocked by**: #34 complete + regional XGB results.
- **Details**: See ARCHITECTURE_V2.md Model Serving section.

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
