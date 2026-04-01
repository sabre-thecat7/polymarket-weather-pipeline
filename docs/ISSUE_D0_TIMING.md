# Issue: D-0 Signal Timing — Running Max (#67) + HRRR Watcher (#68)

> Created: 2026-04-01
> Status: ACTIVE — collecting data, gates deployed, hypothesis pending validation
> Gate 1 review: April 3
> Related: GO_LIVE_PLAYBOOK.md (Gate 1 Action Plan), STRATEGY_NEXT.md

---

## Problem Statement

D-0 signals fire throughout the day regardless of whether we have information advantage.
Before peak, the model is guessing. After peak, the market has priced the outcome.
The current system generates signals whenever NWP forecasts or market prices update —
no awareness of where we are relative to the daily temperature peak.

## Current D-0 Performance (824 trades, through 2026-03-31)

| Region | Lead | Trades | PF | P&L | Issue |
|--------|------|--------|-----|------|-------|
| APAC D-0 | 0 | 123 | 2.16 | +$271 | Profitable — timezone advantage |
| INTL D-1 | 24 | 368 | 1.53 | +$512 | Profitable — bulk of P&L |
| US D-1 | 24 | 207 | 1.65 | +$353 | Profitable |
| Europe D-0 | 0 | 32 | 1.06 | +$9 | Breakeven |
| **US D-0** | **0** | **94** | **0.48** | **-$154** | **Broken — loses at every h2p** |

## Root Cause Analysis

### US D-0 is negative at EVERY hours-to-peak bucket

Data from 94 resolved US D-0 trades:

| h2p Bucket | Trades | P&L | Avg | Note |
|-----------|--------|-----|-----|------|
| 15h (early AM) | 20 | -$57 | -$2.87 | Worst — pure guessing |
| 14h | 3 | -$15 | -$5.13 | |
| 8-13h (morning) | 15 | -$13 | -$0.87 | Breakeven-ish |
| 4-6h (approaching) | 10 | +$2 | +$0.20 | Only slight positive |
| 2-3h (near peak) | 23 | -$48 | -$2.09 | Max uncertainty |
| 0-1h (at peak) | 8 | -$10 | -$1.25 | |
| <0h (past peak) | 15 | -$8 | -$0.53 | Post-peak waste |

**This is NOT a timing problem — it's a model accuracy problem.**
US OLS MAE is 1-3°F on 2°F buckets. The model can't predict US temps accurately
enough to beat the market at any time of day.

### APAC D-0 is lotto-dependent

| h2p | Trades | P&L | Note |
|-----|--------|-----|------|
| 14h | 11 | +$228 | One big lotto winner (20.72 avg) |
| 7-9h | 30 | +$34 | Consistent small positive |
| 10-13h | 56 | +$4 | Breakeven |
| 15h | 25 | +$14 | Marginal |

Without the h2p=14 lotto winner, APAC D-0 is +$43 on 112 trades ($0.38 avg).
Still positive but thin edge.

### Europe D-0 is too small to assess

32 trades total. Early h2p (6-11h) is -$74. Afternoon (13-15h) is +$95.
Need 100+ trades for any conclusion.

## What Running Max (#67) and HRRR (#68) Do

```
#67 Running Max:
  - Tracks observed max temp via METAR for all 38 cities
  - Updates Redis pm:obs:{city} every 2-15 min
  - Narrows OLS posterior using actual observed temp (truncation + decay)
  - Applies to: ALL cities (US + INTL)

#68 HRRR Watcher:
  - Polls HRRR model every 20s during HH:35-55, 12-23 UTC
  - Detects forecast shifts >= 1.5F from cached value
  - Publishes hrrr_update event to regenerate signals with fresh data
  - Applies to: US only (11 CONUS cities)

Together (US only):
  - Running max = observed ground truth (narrows from below)
  - HRRR = updated forecast (shifts prediction from above)
  - Both independently trigger signal regeneration
```

## Running Max Analysis (39 resolved intraday trades)

### Overall: barely breakeven (+$3.56, PF 1.05)

| Region | Trades | P&L | Note |
|--------|--------|-----|------|
| INTL | 25 | +$14 | Running max alone works for INTL |
| US | 14 | -$11 | Running max + HRRR can't fix bad US model |

### Narrowing divergence is the signal

When narrowed_edge diverges from morning_edge:

| Comparison | Trades | P&L | Avg |
|-----------|--------|-----|-----|
| Agree (<2% diff) | 40 | -$32 | -$0.80 (duplicate waste) |
| Small diff (2-5%) | 31 | +$86 | +$2.78 (new info) |
| Diverged (5%+) | 85 | +$157 | +$1.85 (strong new info) |

**When narrowing adds new information (>2% divergence), trades are profitable (+$243).
When it doesn't (<2%), it's duplicating the morning signal at a worse time (-$32).**

### Best timing: local hour 12-15

| Local Hour | Trades | P&L |
|-----------|--------|-----|
| 12 | 11 | +$21 |
| 15 | 1 | +$23 |
| 5-6 | 4 | +$11 |
| 7 | 4 | -$14 |
| 20-21 | 4 | -$19 |

## HRRR Watcher Analysis

**Zero resolved positions.** Only 5 direct triggers + 33 shadow. The watcher is time-gated
(12-23 UTC, minute 35-55) and was restarted outside its active window.

Cannot evaluate until we have 3+ full US daytime cycles with continuous uptime.
Re-check April 3.

## Gates Deployed (2026-04-01)

### Gate A: Before noon local → BLOCK all D-0
- Blocks morning signals when running max has no data
- Saves: -$57 (US h2p 15 bucket alone)
- APAC unaffected — ET morning = APAC evening (already past noon local)

### Gate B: After 5 PM local → BLOCK US D-0 only
- Blocks post-peak US signals when market has priced the outcome
- Saves: -$8 on 15 post-peak US trades
- INTL exempt — APAC post-peak trades are profitable (market slow to resolve)

### Not yet deployed: narrowing divergence filter
- Only trade intraday when `abs(narrowed - morning) > 2%`
- Would save -$32 (duplicate trades) while keeping +$243 (diverged trades)
- Needs more data (39 trades is preliminary)

## Hypotheses to Validate (April 3 Gate 1)

### H1: US D-0 afternoon signals are better than morning
- **Test**: compare pre-noon vs post-noon US D-0 P&L after gate deployment
- **Pass**: post-noon PF > 1.0
- **Fail**: PF still < 1.0 → US D-0 is a model problem, not timing → kill entirely

### H2: Narrowing divergence > 2% predicts profitable intraday trades
- **Test**: track divergence on new intraday signals, compare P&L
- **Pass**: diverged trades PF > 1.5
- **Fail**: no improvement → running max doesn't add tradeable information

### H3: HRRR shifts improve D-0 accuracy for US cities
- **Test**: when HRRR shifts >= 1.5F, does the new prediction beat the old?
- **Pass**: HRRR-triggered signals have higher hit rate than regular
- **Fail**: HRRR shifts are noise → disable watcher, save API calls

### H4: INTL doesn't need a post-peak gate
- **Test**: INTL post-peak trades (h2p < 0) remain profitable
- **Pass**: PF > 1.5 → market inefficiency is real
- **Fail**: PF < 1.0 → add INTL post-peak gate

## Option 4 Analysis: US D-0 YES Lotto Only — REJECTED

| US D-0 Strategy | Trades | Wins | P&L | PF |
|----------------|--------|------|-----|-----|
| yes_lotto | 10 | **0** | **-$57** | 0.0 |
| yes_edge_5_10 | 6 | 1 | -$63 | 0.07 |
| no_expensive | 29 | 24 | -$7 | 0.76 |
| hold NO | 32 | 20 | -$7 | 0.90 |

Zero lotto wins on 10 US D-0 trades. Compare US D-1 lotto: 1 win on 22 trades, +$58.
Lotto math doesn't save US D-0. **Every US D-0 strategy is negative.**

## Why US D-0 Is Broken (model is fine, market is efficient)

GraphCast AND HRRR are already in the D-0 OLS regression (12 models for lead=0).
The model has every available NWP source. The problem is:

- D-0 weather is **observable**. Anyone sees METAR, hourly forecast, their phone.
- By noon, the day's trajectory is clear. Our ensemble doesn't beat common knowledge.
- On D-1, nobody knows tomorrow's high — that's where the ensemble has real edge.
- Same model, same accuracy: D-1 PF 1.65 (+$353), D-0 PF 0.48 (-$154).

## Recommendation: Kill US D-0 Entirely

Data supports full kill, not just gating:
- US D-0 negative at every h2p bucket, every exit strategy, every side
- US D-0 lotto: 0/10 wins
- US D-1 is +$353 — the same model works at D-1
- Noon gate reduces damage but doesn't fix it

## Case Study: Chicago 40-41°F YES (Apr 1) — Why D-1 Works and D-0 Doesn't

**D-1 entry (Mar 31, 7:57 AM ET):**
- Model predicted Chicago high 40-42°F. Market priced 40-41 bucket at 15¢ (15% likely).
- Signal placed via forecast_sync (D-1, regular NWP ensemble).
- Nobody knows tomorrow's high yet → model has information advantage.

**D-0 resolution (Apr 1):**
- Chicago temp climbed into 40s. Price rose 15¢ → 66.6¢.
- Trailing TP activated at 30¢ (2x entry). Sold 75% at 56.6¢ (peak pullback 15%).
- P&L: +$22.08 on $8.77 cost (277% ROI).

**Key insight:** Running max tracked the actual temperature in real-time for TP management,
but the TRADE was placed D-1 when the model had forecast edge. If this same signal had
been placed D-0 morning, the market would have already priced the 40°F trajectory from
overnight METAR data — no edge.

**The pattern:**
- D-1: model knows tomorrow's weather before the market → edge → PF 1.65
- D-0 morning: model and market both see same METAR/forecast → no edge → PF 0.48
- D-0 afternoon (running max): temp already near peak, market priced it → no edge

Running max role = **position management** (trailing TP), not signal generation for US.

## Open Questions

1. ~~Should US D-0 be killed entirely?~~ **YES — data is conclusive.**

2. Is APAC D-0 edge real or lotto-dependent? Remove one $228 winner and
   it's +$43 on 112 trades. Need more lotto outcomes to confirm.

3. For European cities in similar timezones to US (London UTC+1, Paris UTC+2),
   should they get the same post-peak gate as US? Currently INTL-exempt.

4. What's the optimal D-0 window? Data suggests h2p 4-9 is the sweet spot
   (approaching peak, running max informative). But US is negative even there.

5. Should intraday signals require narrowing divergence > 2% as a hard gate?
   Data supports it (+$243 vs -$32) but 156 matched pairs is preliminary.

## Timeline

- **Apr 1**: Gates A+B deployed. Collecting data.
- **Apr 3**: Gate 1 review — validate H1, H2. Decide: keep/kill US D-0.
- **Apr 6**: Gate 2 review — validate H3, H4. BBO analysis for execution quality.
- **Apr 13**: 14+ days data — enough for statistical confidence on all hypotheses.
