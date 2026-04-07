# Strategy — Current + Pending Analysis

> Updated: 2026-03-30
> Status: V2 dry-run active (37 cities, 14 tasks). Realistic P&L +$218 (7 days, adjusted for slippage). 11 audit rounds, 29 bugs fixed. Slippage is #1 live risk — limit orders mandatory. April 3: #67/#68 validation + edge/city review. Market making is key to consistent profitability.

---

## CRITICAL: Live Execution Reality (2026-03-30 Analysis)

**Dry-run P&L is inflated.** Fills at mid price are fiction. Real execution costs:

| Scenario | 7-Day P&L | Portfolio | Return |
|----------|-----------|-----------|--------|
| Dry-run (mid fills) | +$850 | $3,376 | +35% |
| **Realistic (60% limit, 40% ask)** | **+$218** | **$2,744** | **+9.8%** |
| Worst case (all aggressive) | -$660 | $1,840 | -26% |
| Best case (all limit fills) | +$803 | $3,303 | +32% |

**Slippage cost**: $1,463 (entry) + $47 (TP exit) = $1,510 total on $5,900 wagered (25.6%).

### Live Execution Rules (MANDATORY before go-live)

| Rule | Why | Config |
|------|-----|--------|
| ALL orders via PassiveLimit | Slippage is 22% avg at ask — destroys all edge | `select_algo()` override |
| YES: accept fills ≤15% above signal | Lotto payoff (5-20x) absorbs 15% slippage | Limit price = signal × 1.15 |
| NO: accept fills ≤5% above signal | NO margin is thin ($0.45/trade avg) | Limit price = signal × 1.05 |
| Trail best_bid, not mid | Mid can be manipulated by high asks | `trail_peak` source change |
| TP sell via LimitWithEscalation | Don't market-sell into thin bids | TP exit routing |
| Log BBO history | Need real spread data for backtesting | WebSocket → SQLite |
| Start $500, 5 cities | Prove execution quality before scaling | Phase 2 config |

### What Survives Live Slippage

| Segment | Dry P&L | After Slippage | Survives? |
|---------|---------|---------------|-----------|
| YES lotto (<10¢) | +$616 | +$224 | **YES** |
| YES core (10-50¢) | +$2 | -$88 | **Breakeven** (need data) |
| NO cheap (<30¢) | +$189 | ~+$100 | **YES** (with TP) |
| NO mid (30-60¢) | +$75 | ~+$10 | **Thin** |
| NO expensive (>60¢) | -$15 | -$40 | **NO** |

### TP is Non-Negotiable (even for NO)

TP sell vs Hold to resolution on 81 NO positions: **TP better 81/81 times, saves $604.**
Even selling at the bid (worse than mid), TP captures gains before adverse binary resolution.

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
| SL (shallow) | **REMOVED** | Removed | 5.5M snapshots: every SL <50% variant negative |
| SL (deep 80%) | **DISABLED** | Removed same day | V1 sim looked good but real-time 5-min checks catch intraday dips V1 missed. 35 triggers, 77% would have won. -$287 drag. |
| Budget | 80% portfolio cap, 30/70 D-0/D-1 split, per-lead position caps (D-0: 150, D-1: 200) | Live | Updated 2026-03-27 |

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

### Case Study: Toronto #456 — 10°C YES (2026-03-26)

**The poster child for this gap.** Entry 5¢, peak 80¢ (16x), classified as HOLD.

- **Fails `yes_edge_5_10`**: edge 11.3% > 10% ceiling
- **Fails `yes_lotto_tail`**: bucket "10°C" is not a tail (≤/≥) bucket
- **Result**: 16x runner with zero trailing protection

**Risk scenario**: Toronto also holds 11°C NO (entry 70¢). If 11°C wins instead of 10°C:
- 10°C YES: +$87 unrealized → $0 (wiped)
- 11°C NO: +$3 → -$6 (loses)
- Net swing: +$83 → approximately -$50

**With 3x trailing TP**: Would have activated at 15¢ (3 × 5¢), sold 75% at ~68¢ (15% pullback from 80¢ peak), locking in ~$60+. Even if 11°C wins, the $60 is banked.

**This is not hypothetical** — the position is live and unprotected right now.

### Three Coverage Gaps Identified

| Gap | Rule Missing | Positions | Example |
|-----|-------------|-----------|---------|
| YES lotto non-tail | TP for all YES <10¢ (not just ≤/≥) | 92 (11 closed) | Toronto 10°C at 5¢ |
| YES edge >10% | Remove 10% ceiling on `yes_edge_5_10` | 144 (18 closed) | Tel Aviv 19°C at 11¢ |
| NO expensive >50¢ | Add `no_expensive` trailing TP | 379 (133 closed) | Toronto 11°C NO at 70¢ |

### V2 Price Path Simulation (4 dates, Mar 24-27 — PRELIMINARY)

| Strategy | Total P&L | vs Hold | Improvement |
|----------|-----------|---------|-------------|
| **TP 3x** | **+$350** | **+$206** | **+143%** |
| TP 2x | +$339 | +$195 | +135% |
| TP 5x | +$281 | +$137 | +95% |
| Hold | +$144 | baseline | — |

**Caveat**: Only 4 market dates (2 fully resolved). Mar 26 biased (only winners closed).
Need V1 simulation (1,100 orders, 16+ dates) to confirm. Running separately.

### Options (if data supports trailing TP for high-edge)

A) Expand `yes_edge_5_10` to `yes_edge_5_plus` (all YES with edge ≥5%)
B) Add new segment `yes_high_edge` (edge >10%) with different activation (2× instead of 3×)
C) Make activation multiplier dynamic: lower entry → higher multiplier (lottos need more room)
D) Add `no_expensive` segment (NO >50¢) with conservative 1.2-1.3x activation

### V1 Price Path Simulation (821 orders, 18 dates, Mar 9-26 — STRONG EVIDENCE)

| Strategy | Total P&L | vs Hold | Activations |
|----------|-----------|---------|-------------|
| **TP 3x** | **+$74,716** | **+$55,144** | 225/821 (27%) |
| TP 2x | +$72,095 | +$52,522 | 282/821 (34%) |
| TP 5x | +$72,180 | +$52,608 | 153/821 (19%) |
| Hold | +$19,573 | baseline | — |

**TP 3x is the clear winner: +$55K improvement over hold on 821 orders across 18 dates.**

By gap type (hold P&L):
- YES lotto non-tail: 169 orders, 7% WR, +$9,057
- YES edge >10%: 279 orders, 19% WR, +$8,706
- NO expensive >50¢: 540 orders, 74% WR, -$961 (NO grind barely loses on hold)

Key insight: 27% of positions activated 3x TP. That's 225 activations where the trailing
mechanism engaged and captured gains. The remaining 73% behaved like hold (TP never fired).
**TP 3x has zero downside** — it only triggers on positions that already ran 3x, and captures
75% of the gains before a potential pullback.

### Full KPI Comparison (882 orders, 18 dates)

| Metric | HOLD | TP 3x | Delta |
|--------|------|-------|-------|
| P&L | +$19,966 | +$77,850 | **+$57,884** |
| Profit Factor | 1.74 | **8.57** | +6.83 |
| Sharpe | 0.87 | **2.27** | +1.40 |
| Max Drawdown | $4,486 | **$547** | -$3,939 (8x less risk) |
| Win Rate | 51.8% | **72.1%** | +20.3% |
| Expectancy | $23/trade | **$88/trade** | +$66 |
| Top 5 concentration | 108% | **47%** | -61% (far less fragile) |
| Without top 5 | **-$1,501** | **+$41,569** | +$43K (system viable without luck) |

### Lotto Early-Kill Analysis

The concern: TP sells 75% of lotto winners at <$1, leaving upside on the table.

| | Amount |
|---|--------|
| Upside left on table (29 lottos sold early) | $16,777 |
| Downside saved (losers that spiked then crashed) | **$71,921** |
| **Net** | **+$55,144 (protection is 4.3x the cost)** |

Without TP, the system is -$1,501 excluding top 5 trades. With TP, it's +$41,569.
TP transforms a luck-dependent system into a broadly profitable one.

### Decision: IMPLEMENT TP 3x on all three gap segments

The data is conclusive across 18 dates and 821 orders:
- All three activation levels beat hold by 3-4x
- 3x narrowly beats 2x (+$2.6K) despite fewer activations — captures more per activation
- 5x is competitive but misses 72 activations that 3x catches
- **3x activation, 15% pullback, sell 75%** — same parameters as existing rules

**Implementation plan:**
1. Expand `yes_edge_5_10` to `yes_edge_5_plus` (remove 10% ceiling)
2. Expand `yes_lotto_tail` to `yes_lotto` (remove tail-only restriction)
3. Add `no_expensive` segment: NO + entry >50¢ → 1.5x activation (same as no_core)

### Status: DATA CONFIRMS. Ready to implement when approved.

---

## Deep Stop-Loss: NO Expensive 80% — IMPLEMENTED (2026-03-26)

### Rationale

Shallow SL (<50%) destroys value on binary markets — 82% of winners temporarily dip 10%+
before recovering to $1. But at **80% loss**, the position is essentially dead (NO token at
~14¢ = YES at 86%). Only 3% of winners (11/415) ever dip that deep.

### V1 Simulation (565 orders)

| SL Level | P&L | vs Hold | Winners Killed |
|----------|-----|---------|---------------|
| 10% | -$6,123 | -$5,130 | 341 (82%) |
| 30% | -$5,010 | -$4,017 | 194 (47%) |
| 50% | -$1,452 | -$459 | 51 (12%) |
| **80%** | **-$511** | **+$482** | **11 (3%)** |
| Hold | -$993 | baseline | — |

### Implementation
- `NO_EXPENSIVE_SL_PCT = 0.80` in `v2/position_manager.py`
- `check_deep_stop_loss()` runs every 5 min in lifecycle loop
- Only applies to `no_expensive` segment (NO + entry ≥50¢)
- Closes position at current price, resolution_source='stop_loss'
- Dashboard shows SL badge on closed trades

### DISABLED (same day, 2026-03-26)

**35 SL triggers fired. 77% (27/35) would have been winners if held.** -$287 drag exceeded
entire realized P&L (+$177). The V1 simulation used end-of-day snapshots which hid intraday
volatility. Real-time 5-min checking catches temporary dips that reverse by resolution.

**Key lesson**: Binary weather markets have extreme intraday volatility. A NO position at 70¢
can dip to 5¢ when the forecast temporarily shifts, then resolve to $1 when the actual temp
confirms. Stop-loss at ANY level interprets these temporary dips as permanent losses. Even
80% SL — which looked safe on V1 daily data — is destructive on real-time price paths.

**Conclusion**: No stop-loss of any kind on binary weather markets. The only valid exit
strategies are: trailing TP (captures upside), price resolution (confirms winners at 97%),
and binary resolution (hold to $0 or $1). Cutting losers early is always worse than holding.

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

## DONE: D-0 / D-1 Budget Split — IMPLEMENTED (updated 2026-03-26)

### Implementation

**Budget split updated: 50/50 → 40/60 (D-0/D-1)** on 2026-03-26.

| Control | Value | Location |
|---|---|---|
| D-0 budget | 40% of max_portfolio | `signal_engine.py:D0_BUDGET_PCT` |
| D-1 budget | 60% of max_portfolio | `signal_engine.py:D1_BUDGET_PCT` |
| D-0 position cap | 150 | `signal_engine.py:D0_MAX_POSITIONS` |
| D-1 position cap | 120 | `signal_engine.py:D1_MAX_POSITIONS` |

**Rationale**: D-1 has 2× ROI vs D-0 in both V1 (56.5% vs 25.9%) and V2 (8.9% vs 3.5%). D-1 places orders 24h ahead when market hasn't priced in forecasts. D-0 fires into already-efficient markets.

### D-0 Improvement Pipeline — #67 + #68

Two stories target D-0 improvement (currently -22.1% ROI OLS, -15.1% XGB US):

| Story | Scope | Mechanism | Expected impact |
|-------|-------|-----------|-----------------|
| **#68 HRRR Watcher** | 11 US cities | Faster reaction to HRRR forecast shifts (6.5 min → <60s) | Better entry timing on forecast changes |
| **#67 Running Max** | All 35 cities | Blend METAR observations with forecast via alpha weighting | Narrow distribution, improve post-crossover accuracy |

Both ship enabled with dual logging (narrowed vs original). 7-day validation via `/edge-analysis`.

### D-0 Utilization Assessment — REVIEW BY 2026-04-02

**Observation (2026-03-26)**: D-0 at 14% utilization ($146 / $1,031 budget), D-1 at 94%.

D-0 is starved not by budget or model coverage, but by **dedup** — D-1 orders placed 24h earlier already occupy the same (city, date, bucket, side). D-0 signals are generated (2,994 today) but only 14 became orders (0.5% conversion). International cities DO generate D-0 signals (1,469 today) — it's not a HRRR/model issue.

**Key question**: Is the 14% D-0 utilization costing us money we could be making?

- If D-0 keeps finding +3.5% ROI on the scraps D-1 leaves behind → free incremental profit, current system is optimal
- If D-0 utilization drops to near-zero with 40/60 split → D-1 is the whole strategy, D-0 is just insurance for late-breaking forecast changes
- Stacking (D-0 on top of D-1 same bucket) rejected — doubles concentration risk on same binary outcome without diversification benefit

**Check at day 7 (2026-04-02):**
1. D-0 utilization % and position count
2. D-0 incremental P&L (on buckets D-1 didn't take)
3. D-0 ROI vs D-1 ROI (confirm D-1 still dominates)
4. Whether HRRR D-0 for US cities outperforms non-HRRR D-0 for INTL cities
5. **#67 running max impact**: narrowed vs original edge on D-0 intraday signals (post-build)
6. **#68 HRRR watcher impact**: signals from `hrrr_update` trigger vs regular `forecast_sync` P&L

Per-lead position caps added to prevent over-diversification (was uncapped — D-1 hit 111 positions on Mar 25). Caps are checked before capital budget in `_load_deployed_capital()` (now returns 8-tuple with position counts).

### T4 NO-Only Deep SL via ExitMonitor — REVIEW BY 2026-04-02

T4 NO positions: 75% WR but only 2% ROI. Expensive entries (70-80¢) with tiny wins (+$1-2)
and full-cost losses (-$8-15). Prime candidate for deep SL.

**Previous SL attempt failed** because 5-minute lifecycle loop caught prices at 0¢ (too late).
**ExitMonitor now checks on every WebSocket tick.** At real-time frequency, 80% SL may catch
positions at 14¢ (20% remaining value) instead of 0¢.

**Test plan (April 2)**:
1. Review ExitMonitor stats: how fast are price changes detected?
2. For T4 NO positions that went to zero: at what price did they cross the 80% loss threshold?
3. Did the ExitMonitor see the price at that moment, or was it already past?
4. If ExitMonitor catches the 80% threshold in real-time: implement SL on T4 NO only, via ExitMonitor
5. Expected savings: ~$3-5 per losing T4 NO trade × 42 losers = $125-210

### #67 Running Max D-0 + #68 HRRR Watcher — BUILT (2026-03-27)

**Status**: BUILT, MERGED, COLLECTING DATA. Review target: **2026-04-03** (7 days).
Run `/edge-analysis` on that date to evaluate both features.

**Prerequisites resolved**:
- [x] live_tracker: `max_so_far` computed for all 35 cities via station_obs_hourly. 47 stations active.
- [x] METAR freshness: US 14-15 obs/hr (~4 min). INTL 2.5 obs/hr (~22 min). Sufficient for hourly alpha.
- [x] Alpha computation: `get_decay_alpha()` in `models/decay_curve.py` — city-specific, hour-aware.
- [ ] Historical simulation: deferred to Chunk 7 (post-build validation, not pre-build gate)
- [x] Edge cases: alpha < 0.3 → skip blend. METAR gap > 30 min → skip narrowing. No obs → forecast-only.
- [x] Signal engine trigger: `station_sync` already fires on obs updates. Enhance existing handler.
- [x] live_tracker → signal engine: Redis `pm:obs:{city}` already populated by station collector.
- [x] XGB 36th feature: XGB handles arbitrary features. Add column + retrain (#69a, depends on #67).

**Key data findings (new)**:

| City | Running max 50% crossover | METAR-WU bias | Peak hour |
|------|--------------------------|---------------|-----------|
| NYC | 13:00 local | +0.22°F warm | 15:00 |
| Chicago | 13:00 | +0.42°F warm | 17:00 |
| Dallas | 14:00 | +0.08°F | 16:00 |
| Miami | 11:00 | +0.26°F warm | 14:00 |
| Seattle | 13:00 | +0.21°F warm | 16:00 |
| London | 12:00 | -0.22°C cool | 14:00 |
| Tokyo | 15:00 (late!) | +0.12°C | 16:00 |
| Hong Kong | 11:00 | -0.18°C cool | 15:00 |
| Shanghai | 10:00 | **-0.77°C cool** | 13:00 |
| Toronto | 10:00 | -0.26°C cool | 16:00 |

**D-0 entry timing P&L (V2 closed positions)**:
- Before 13:00 local: 111 trades, 64% WR, +$48, **+4.8% ROI**
- After 13:00 local: 21 trades, 38% WR, -$25, **-17.0% ROI**
- Key insight: edge is in ANTICIPATION (narrowing before market does), not confirmation

### 7-Day Validation Checklist — REVIEW 2026-04-03

Run `/edge-analysis` and execute each item below. Mark pass/fail/action.

**#67 Running Max Validation:**

| # | Check | Query / Method | Pass Criteria | Action if Fail |
|---|-------|---------------|---------------|----------------|
| 1 | **Narrowed vs original edge (by local hour)** | `SELECT local_hour, AVG(edge) as narrowed, AVG(original_edge) as original FROM v2_signals WHERE trigger_event LIKE '%station%' AND lead_hours <= 12 GROUP BY local_hour` (join with v2_positions for P&L) | Narrowed P&L >= original P&L in hours 10-16 local | Disable alpha-gated sizing (revert to 1.0x) |
| 2 | **Late-day validation (post-13:00)** | Same query filtered to `local_hour >= 13`. Baseline: -17% ROI on 21 trades. | Narrowed ROI > -17% (improvement over stale-forecast baseline) | If worse, disable intraday blend for post-13:00 entirely |
| 3 | **Alpha-band P&L** | Group intraday signals by alpha band: `<0.3` (afternoon 1.5x), `0.3-0.7` (1.0x), `>0.7` (skipped). P&L and ROI per band. | Afternoon (1.5x) has highest ROI. Morning gate (>0.7) correctly blocked. | Adjust band thresholds or revert to flat 1.0x |
| 4 | **Bias correction bucket match** | For each city: compare running max (pre-correction vs post-correction) against WU actual. % landing in correct bucket. | Post-correction bucket match rate > pre-correction for high-bias cities (Shanghai, Chicago) | Recalibrate bias values from latest 30-day window |
| 5 | **METAR staleness skips** | `grep "Intraday skip.*obs stale" logs/v2_error.log \| wc -l` per city | < 5% of station events skipped per city | Investigate station reliability; consider increasing 30-min threshold |
| 6 | **Alpha gate effectiveness** | Count signals blocked by alpha > 0.7 gate: `grep "alpha gate" logs/v2_error.log \| wc -l` | Gate fires for morning hours (before ~10:00 local), passes for afternoon | If gate too aggressive (blocks good signals), lower to 0.8 |

**#68 HRRR Watcher Validation:**

| # | Check | Query / Method | Pass Criteria | Action if Fail |
|---|-------|---------------|---------------|----------------|
| 7 | **Detection latency** | `grep "TRIGGER" logs/v2_error.log` timestamps vs `v2_signals WHERE trigger_event='hrrr_update'` timestamps | Median < 60s from HRRR detection to signal | Check polling interval, debounce timing |
| 8 | **Trigger frequency** | `grep -c "TRIGGER" logs/v2_error.log` / days | ~2 city-date events/day (14/week) | If 0: check HrrrWatcher is running. If >10/day: threshold too low. |
| 9 | **HRRR signal P&L** | `SELECT trigger_event, COUNT(*), SUM(COALESCE(p.pnl,0)) FROM v2_signals s JOIN v2_positions p ... WHERE trigger_event IN ('hrrr_update','forecast_sync') GROUP BY trigger_event` | HRRR-triggered signals P&L >= 0 (not destroying value) | Increase delta threshold to 2.0°F or restrict to peak hours |
| 10 | **Position invalidation accuracy** | `grep "HRRR INVALIDATION" logs/v2_error.log` — for each flagged position, check final P&L | > 50% of flagged positions were actual losers | If < 50%: invalidation logic too aggressive, widen the 4°F buffer |
| 11 | **Delta distribution** | `redis-cli HGETALL pm:hrrr:*` → collect delta_f values across all cached entries | Most triggers at 1.5-3°F, few >5°F | If many >5°F: investigate data quality (lead transitions leaking through) |
| 12 | **Bucket crossing rate** | Of HRRR triggers logged, what % crossed a 2°F bucket boundary? | > 90% (design target: 95.7%) | If lower: threshold too low, false triggers on within-bucket shifts |

**Kill Switches:**

| Condition | Action | Config Location |
|-----------|--------|----------------|
| Narrowed ROI < original ROI after 7 days (item 2) | Disable alpha-gated sizing → revert to 1.0x | `utils.py:alpha_sizing_multiplier` → return 1.0 always |
| HRRR signals P&L negative after 14 days (item 9) | Raise delta threshold to 2.0°F | `v2/hrrr_watcher.py:HRRR_DELTA_THRESHOLD_F` |
| Bias correction worsens bucket match (item 4) | Zero out bias for that city in `_METAR_WU_BIAS` | `utils.py:_METAR_WU_BIAS` |
| HRRR invalidation < 50% accurate (item 10) | Widen YES buffer from 4°F to 6°F | `v2/signal_engine.py:_re_evaluate_positions_hrrr` |

### #69a Prerequisites — depends on #67
- [x] Running max wired into signal engine (#67 done, merged 2026-03-27)
- [ ] XGB feature pipeline accepts 36th feature (retrain after #67 validation)
- [ ] Walk-forward MAE comparison (with vs without running_max)
- [ ] No future leakage verified (only use running_max from BEFORE resolution time)
- [ ] Wait for #67 validation to pass (April 3) before building #69a

### Slippage Simulation Fix (2026-03-25)

Found and fixed a bug where the limit order threshold compared ask vs **algo target** instead of ask vs **signal price**. When algo overrode target_price to the ask, slippage check saw 0% and crossed the spread. Now compares against `signal_price` (original model price). Affected ~15 orders that filled at ask instead of limit.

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

## Pending: Kelly Cap for Overconfident Edge (20%+) — AWAITING DATA

### Problem (2026-03-25, 86 closed V2 positions)

20%+ edge signals deploy 54% of capital ($14K) but profit factor is only 2.92. The 10-20% edge bucket deploys 40% at PF 6.47 — twice the profit efficiency. Half-Kelly on a 30% edge sizes 2-3x bigger than a 10% edge signal.

### Proposed Fix

Cap effective edge at 15% for Kelly computation (even when model says 30%). Sizing flattens across the 10%+ range — model can still generate the signal, we just don't let it bet proportionally more when it claims extreme edges, because those edges are inflated.

### Status

Awaiting more data. Need 30+ days of V2 data to confirm the pattern is structural, not a Mar 24 cold-bias anomaly. Re-assess when resolved orders > 300.

### Action at 300 resolved
If 20%+ PF < 10-20% PF consistently, implement `KELLY_EDGE_CAP = 0.15` in signal_engine.py sizing.

---

## Pending: Seasonal Bias Correction (Adaptive Window + Equinox Feature)

### Problem (2026-03-25, NWP ensemble vs WU actuals, 7-day window)

NWP models have systematic cold bias during spring warming. 9 of 21 cities show >1°C warm-actual bias (model too cold):

| City | Bias | Direction |
|------|------|-----------|
| Hong Kong | +3.16°C | Model too cold |
| Buenos Aires | +2.14°C | Model too cold |
| Tel Aviv | +2.01°C | Model too cold |
| Seoul | +1.93°C | Model too cold |
| Warsaw | +1.44°C | Model too cold |
| Wellington | +1.37°C | Model too cold |
| Paris | +1.23°C | Model too cold |
| Singapore | +1.17°C | Model too cold |
| Munich | +1.09°C | Model too cold |

This directly causes losses: 11 of 17 V2 losses were NO positions where actual was warmer than model predicted. The model says "it won't be that warm" and it is.

### Root Cause

OLS regression coefficients learned from Dec-Feb data lag the spring transition. Pre-regression debiasing uses a fixed rolling window that's too slow to track rapid seasonal shifts.

### Combined Fix: Option A (Adaptive Bias Window) + Option B (Equinox Feature)

**Option A — Adaptive bias window** (reactive, catches drift after 3-5 days):
- Current: fixed 30-day rolling bias window
- Proposed: adaptive window that narrows during seasonal transitions
  - Compute bias volatility = std(daily_bias[-14:])
  - High drift (7d bias - 21d bias > 0.5°) → use 7-day window (spring/fall)
  - Low drift → use 21-day window (stable season, less noise)
- Touches: `models/bayesian_temp.py` `_compute_rolling_bias()` only
- Risk: Low — only affects bias correction, not regression itself

**Option B — Days-since-equinox feature** (predictive, zero-lag structural knowledge):
- Spring equinox = March 20 (day 79). Feature: `days_since_equinox = day_of_year - 79`
  - Jan 1: -78 (deep winter), Mar 20: 0 (equinox), Jun 21: +93 (summer solstice)
- For SH cities: use Sep 20 equinox (`day_of_year - 263`)
- Better than categorical `season`: captures the *transition ramp*, not just the label
- Touches: OLS predictor columns + XGB feature set (34 → 35 features)
- Risk: Requires retraining, could overfit without enough seasonal coverage

### How They Combine

| | Reactive (A) | Predictive (B) |
|--|---|---|
| When it helps | After 3-5 days of warm actuals | From day 1 of spring |
| Lag | 3-7 days (needs observed residuals) | Zero lag (equinox date is known) |
| What it fixes | Residual bias that B doesn't fully correct | Baseline seasonal shift (50-70% of bias) |

Without B, option A has to do all the heavy lifting. With B, A only handles small day-to-day wobble.

### Implementation Order
1. **B first** (equinox feature) — bigger structural fix, immediate impact
2. Retrain XGB + recalibrate OLS with new feature on historical data
3. **A second** (adaptive window) — catches residual drift the feature misses
4. Monitor: if B alone closes bias gap to <0.5°, A stays conservative

### Validation Plan
1. Walk-forward backtest on 90-day historical: compare MAE/bias with and without equinox feature
2. Check that equinox feature doesn't overfit: compare train vs test residuals
3. After A deployed: monitor that adaptive window reduces bias faster during known seasonal transitions
4. Overall: V2 NO-side loss rate should decrease if seasonal correction working

### Results (2026-03-25)

**Option A (adaptive window): DEPLOYED.** Replaces fixed 14d window with 7d/21d
adaptive. Buenos Aires -0.05 MAE, Munich -0.03 MAE. Others neutral. Architecture
ready for bigger transitions in Apr/May.

**Option B (equinox feature for OLS): REVERTED.** With 100 days single-season
data, equinox coefficient was ≈0 (-0.002). Extra parameter increased MAE +0.25
to +1.03. March bias unchanged. Needs multi-season data (6+ months).

**Option B (equinox feature for XGB): KEPT.** Replaces `day_of_year` with
hemisphere-aware `days_since_equinox`. XGB handles via tree splits. Will take
effect on next weekly retrain.

### Status: Option A deployed. Option B OLS deferred. Option B XGB awaiting retrain.

### Future Build: OLS Equinox Feature (deferred — needs multi-season data)

**What:** Add `days_since_equinox` as an OLS predictor column (same as what was tested).

**Why it failed (2026-03-25):** With 100 days of single-season data (Dec→Mar), the
equinox feature is monotonically increasing — OLS can't distinguish "seasonal position"
from "time passing." Coefficient converged to ≈0 (-0.002). Extra parameter increased
MAE by +0.25 to +1.03 from added regression variance.

**When to revisit:** When WU actuals span 6+ months (at least one full season transition).
Earliest: ~June 2026 (Dec 14 → Jun 14 = 6 months). Check that the training data covers
both warming (Mar→Jun) and cooling (Sep→Dec) transitions so the coefficient can learn
bidirectional seasonal adjustment.

**Infrastructure ready:**
- `config.HEMISPHERE` / `config.CITY_HEMISPHERE`: 35 cities classified (NH/SH/EQ)
- `models/seasonal.py`: `days_since_equinox(city, date)` function + 13 unit tests
- XGB already uses the feature (replaces `day_of_year`)
- OLS integration code was tested and reverted — re-apply from git history or
  re-implement (add equinox column to `X_rows` in `fit()`, extract coef at `beta_vec[1+2k]`,
  pass `target_date` to `_regression_predict()`)

**Validation protocol:** Same as this phase — walk-forward backtest comparing baseline
MAE/bias per city. Expect equinox coefficient to be significant (>0.01) when trained
on 6+ months. If coefficient is still ≈0 with multi-season data, the feature is
genuinely uninformative and should be dropped permanently.

---

## Daily Analysis Log

### 2026-03-25 — Strategy G Performance Review (111 closed, 3 resolved dates)

**Overall: +$189 realized, 67% WR, PF 1.73**

| Segment | N | WR | P&L | PF | ROI | Verdict |
|---|---|---|---|---|---|---|
| OLS D-0 | 27 | 56% | -$16 | 0.84 | -6% | **Losing money** |
| OLS D-1 | 30 | 93% | +$97 | 8.91 | +43% | Excellent |
| XGB D-0 | 54 | 57% | +$107 | 1.59 | +24% | Lotto-dependent |

**Key findings:**
- OLS D-0 is the only -EV segment (PF 0.84). 12 total losses, all binary wipeouts.
- XGB D-0 P&L is concentrated: top 2 trades (Tel Aviv +$93, Shanghai +$44) = 91% of profits.
- OLS D-1 is the steady grinder: 93% WR, only 2 losses. Most reliable segment.
- Zero signal overlap between OLS and XGB (different city/date/bucket combos).
- TP activated on only 4/111 positions (4%) — price resolution catches winners first.
- All 32 losses resolved via Polymarket (binary → $0). All 75 winners via price (≥97%).
- Munich XGB: 0W/3L, -$36 (all cold bias misses). Worst single-city performance.
- XGB actual slippage 8.2%, OLS 4.9% — XGB trades more lottos where spreads are wider.

**Changes implemented today:**
- Budget split 60/40 → 50/50 (equal D-0/D-1 capital)
- Per-lead position caps: D-0=150, D-1=120 (was uncapped, D-1 hit 111)
- Slippage sim fix: limit order threshold now compares vs signal price, not algo target
- Adaptive bias window deployed (7d/21d with drift detection, replaces fixed 14d)
- Lowered bias correction gate from n≥5 to n≥3 (matches short window sample sizes)
- XGB retrained with `days_since_equinox` feature (replaces `day_of_year`) + `bias_drift` feature
- Dashboard: budget/position caps display, ask spread rename

**Proposed next actions (implement when approved):**

1. **OLS D-0: Raise min edge to 10%** — PF 0.84 at current threshold is destroying value. The 5-10% edge bucket has 82% WR but only +1% ROI (wins too small to cover the wipeouts). 10%+ would filter to profitable signals only.

2. **XGB Munich: Exclude or raise edge to 15%** — 0W/3L, -$36 in 3 days. Cold bias hitting XGB hardest there. Model doesn't have enough local accuracy for Munich D-0.

3. **Kelly edge cap at 15%** — 20%+ edge signals deploy 54% of capital at PF 2.92 (OLS) and PF 1.00 (XGB). The 10-20% bucket is 2x more capital-efficient (PF 6.47). Cap effective edge for Kelly computation to flatten sizing across 10%+ range.

4. **D-1 budget: leave as-is** — 50/50 split + 120 cap is working. OLS D-1 at PF 8.91 is the best segment. Don't restrict it further.

5. **Monitor adaptive bias corrections** — 31 city-leads now getting corrections. Key: NYC D-0 (-1.25°F), Dallas D-0 (-0.86°F), Chicago D-1 (+2.81°F). Watch if these cities' D-0 accuracy improves in next 2-3 days.

6. **XGB bias_drift: check after 7 days** — Feature just added, model retrained. Needs training cycles with non-zero drift values to learn from it. Reassess Mar 31.

7. **OLS equinox feature: deferred** — Tested and reverted. Coefficient ≈0 with 100-day single-season data. Revisit June 2026 when we have multi-season coverage. Infrastructure ready (config.HEMISPHERE, models/seasonal.py).

---

## Conformal/CQR Promotion Plan (2026-03-30 Analysis)

**Status**: Shadow mode. 5 resolved dates. Check again **April 6** (10+ resolved dates needed).

### What's Working
- **OLS Conformal width predicts WR**: tight (<1.5°) = 81.3% WR, wide (6+°) = 73.2% WR, 8× avg P&L difference
- **CQR medium band** (0.5-1.0 adj) = 80.6% WR, +$419 P&L. Sweet spot for XGBoost.
- Both are per-region (US/INTL), not global.

### What's Not Working
- **CQR tight band** (<0.5 adj) = 73% WR, **-$71 P&L**. XGBoost overconfident when narrow.
- **Conformal useless for lottos** — tail events outside any reasonable interval. Zero lotto wins in any conformal band.
- **5 new US cities** (AUS/DEN/HOU/LA/SF) have broken conformal widths (12-32°F) because OLS MAE is 5-11°F. Conformal is correct — model is genuinely bad. Need ~150 samples (est. May 2026).

### Promotion Steps (when data supports)
1. **Conformal trade filter** — only trade when `conformal_width < threshold` (US: <6°F, INTL: <3°C). Cuts low-confidence trades.
2. **Kelly sizing by conformal width** — scale position size by `1/conformal_width`. Narrow = big bet, wide = small.
3. **CQR medium-band filter** — only trade XGB signals in 0.5-1.0 CQR band. Skip tight (overconfident) and wide (uncertain).
4. **Per-city conformal for NYC/MIA/ATL** — these have enough samples (188+). Conformal adds value by identifying which specific predictions to trust, even though the model itself won't dramatically improve.

### XGBoost Regional CQR
- **XGB-US**: 586 cal points, CQR adjustments D-0=1.75°F, D-1=2.86°F
- **XGB-INTL**: 1,421 cal points, CQR adjustments D-0=0.54°C, D-1=0.62°C
- Per-city XGB not feasible yet — need ~300+ samples/city, most have 90-106
- XGB retrains daily (50 warm-start rounds Mon-Sat, full 500 on Sunday)
- CQR recalibrates every 6h with OLS conformal (trainer loop)

### Timeline
| Date | Action |
|------|--------|
| Apr 6 | 10+ resolved shadow dates → re-run conformal width vs WR analysis |
| Apr 13 | 14+ dates → enough for conformal sizing backtest |
| May | New US cities reach 150+ OLS samples → conformal widths normalize |
| May+ | Per-city XGB feasible for top cities (NYC, Dallas, Chicago at 250+ samples) |

## Auto-Tiering System (AT2, built 2026-03-31)

**Automated weekly city tier evaluation. Concentrates capital on proven winners.**

### Design Decisions
- **Frequency**: Weekly (Sunday after XGB retrain). 30-day rolling data window.
- **Scoring**: Fixed thresholds (not percentile). PF + WR + resolved trades.
- **Human-in-loop**: Demotions/kills auto-applied. Promotions require human confirmation.
- **Implementation**: `tier_overrides` DB table (runtime, no restart). `config.CITY_ALLOCATIONS` becomes seed/fallback only.
- **MAE/conformal**: NOT tier inputs. Used separately for per-trade sizing (different layer).

### Thresholds

| Tier | Allocation | PF | WR | Resolved Trades |
|------|-----------|-----|-----|-----------------|
| T1 | 8% | ≥2.0 | ≥70% | ≥40 |
| T2 | 5% | ≥1.5 | ≥65% | ≥25 |
| T3 | 3% | ≥1.0 | ≥55% | ≥15 |
| T4 | 2% | <1.0 | — | <15 or new |
| Kill | 0% | <0.5 | — | ≥20, at T4 for ≥1 week |

### Rules
- **Demote**: 1 bad week → drop one tier. PF <0.3 with 20+ trades → emergency skip to T4.
- **Promote**: 2 consecutive passing weeks → suggested (human confirms).
- **Kill**: PF <0.5 after 20+ trades at T4 → disable trading, keep collecting signals.
- **Reinstate from kill**: 30 days of positive shadow signal data (paper PF ≥1.0, WR ≥55%) → reinstate at T4.
- **New city**: Starts T4. Needs 30 days data before promotion eligibility.

### Weekly Analysis Checklist (every Sunday)
1. Run `python -m scripts.auto_tier --dry-run` — review suggested changes
2. Check: any promotions pending? Review metrics, confirm or reject.
3. Check: any kills triggered? Verify P&L data is correct before accepting.
4. Verify `tier_audit_log` entries match expectations.
5. Monitor reinstated cities for 2 weeks after reinstatement.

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
