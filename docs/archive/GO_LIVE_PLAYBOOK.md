# Go-Live Playbook — Polymarket Weather Trading

> **Status**: PRE-LIVE. Collecting BBO data + validating execution fixes.
> **Target**: Phase 2 live pilot April 7-17 ($500, 5 cities)
> **Last updated**: 2026-03-30

---

## Current State

| Component | Status |
|-----------|--------|
| Signal quality | PROVEN (2x random, 37 cities, OLS+XGB) |
| Trailing TP | PROVEN (191 activations, 100% WR) |
| Execution routing | DEPLOYED (#75-77: limit-first, trail bid) |
| BBO history | COLLECTING (#74: need 7 days for spread analysis) |
| Realistic P&L | $289 (vs $913 dry fiction) — 11.6% return |
| Audit | 13 rounds, 30 bugs fixed, 0 open |
| Cities | 37 (35 original + Istanbul + Mexico City) |

## What BBO Data Gives Us

BBO = Best Bid / Best Offer — the real prices on the order book.

```
Without BBO (dry-run fiction):
  Buy at mid 70¢, sell at mid 70¢ → P&L looks great

With BBO (reality):
  Buy at ask 80¢, sell at bid 60¢ → P&L is 20¢ worse per trade
```

We started collecting BBO on Mar 30. After 7 days (April 6) we can:
1. Backtest TP exits at actual bid prices (not mid fiction)
2. Measure per-city/per-bucket spread patterns
3. Design market making quotes based on real spread data
4. Validate that limit-first execution actually improves fill quality

---

## Pre-Live Checklist (all must pass before real money)

### Gate 1: Data Validation (April 3)

| # | Check | Method | Pass Criteria |
|---|-------|--------|---------------|
| 1 | #67 running max improves D-0 | Compare narrowed_edge vs original_edge | Narrowed ROI > original for post-13:00 |
| 2 | #68 HRRR triggers produce value | HRRR signal P&L vs regular signals | HRRR signals ≥ 0 P&L |
| 3 | Conformal OLS calibration | INTL widths 1-5°C, US 2-8°F | No 30°+ widths, all 37 cities calibrated |
| 4 | Conformal OLS: does width predict outcome? | Group closed trades by conformal width bucket, compare WR and P&L | Narrow width = higher WR (if not, conformal adds no value) |
| 5 | Conformal OLS: sizing multiplier value | Simulate: scale Kelly by 1/width. Compare P&L vs flat sizing | Conformal-scaled P&L > flat P&L |
| 6 | XGB CQR calibration | INTL adjustments 0.3-0.8, US adjustments 1.0-3.0 | Adjustments in expected range, not extreme |
| 7 | XGB CQR: tighter intervals = better predictions? | Group by q90-q10 spread, compare WR | Tight spread = higher WR |
| 8 | Conformal/CQR promotion decision | If checks 4-5 and 7 pass: promote to primary sizing | Data-driven: only promote if measurably better than flat |
| 9 | 5-10% edge bucket | Still negative after 14 days? | If yes: raise MIN_EDGE to 10% |
| 10 | OLS D-0 YES | Still <15% WR? | If yes: disable |
| 11 | London/Miami/Munich | Still negative? | If yes: demote to T4 or kill |

### Gate 1 — EXECUTED (2026-04-01, statistically validated)

**KILLED (deployed in code):**

| Cut | Trades | P&L Saved | p-value | How |
|-----|--------|-----------|---------|-----|
| US D-0 (all signals) | 94 | +$154 | 0.017 | signal_engine: block US lead<12h |
| yes_edge_5_10 | 18 | +$157 | 0.003 | Legacy — no new positions assigned |
| London/Miami/LA | 76 | +$314 | <0.0001 | Auto-tier killed |

**WATCH LIST (not statistically significant, monitoring):**

| Item | Trades | P&L | p-value | Status |
|------|--------|-----|---------|--------|
| no_expensive <10% edge | 115 | +$0.01 avg | 0.978 | Neutral. May go -EV with 5% taker fee. Monitor. |
| yes_edge_5_plus | 38 | -$0.20 avg | 0.944 | Neutral. High variance (lotto-like). Keep. |
| Europe D-0 | 33 | +$10 | — | Too few trades. Noon gate active. Monitor. |

**After cuts: 621 trades, PF 2.32, +$1,821. Rest excluding top 10: +$418 (vs -$12 before cuts).**

**#67 Running Max — role clarified:**
- NOT a signal generator for US (US D-0 killed entirely)
- INTL intraday: 25 trades, +$14 (running max alone works for INTL D-0)
- Primary role: position management (trailing TP monitors real-time temp)
- Diverged signals (>2% from morning): +$243 — edge exists when new info arrives
- See `docs/ISSUE_D0_TIMING.md` for full analysis

**#68 HRRR Watcher:**
- Zero resolved trades. Cannot evaluate.
- Still collecting shadow signals for future validation.
- See `docs/ISSUE_D0_TIMING.md`

---

### Gate 2 (April 6) — Validate + Decide

| Decision | Data Needed | What We're Looking For |
|----------|-------------|----------------------|
| Promote CQR medium to active sizing | 186 NO trades (close) | Medium band PF >2.0, still outperforms? |
| BBO spread analysis | 7 days BBO (ready Apr 6) | Spread per city/bucket/hour/price tier |
| **AdaptiveLimit backtest** | **7 days BBO** | **Simulated fill rate with adaptive repricing** |
| no_expensive <10% with fee impact | Fee data from live | Does 5% taker make it -EV? |
| HRRR watcher validation | 3+ daytime cycles | Improve D-0 or noise? |
| Conformal OLS sizing | Need 14+ dates | Defer to Apr 13 |

### BBO Backtest Plan (April 6)

Using 7 days of BBO history (collecting since Mar 30), simulate AdaptiveLimit
fill behavior on every historical signal:

```
For each v2_signal where an order was placed:
  1. Get signal_time, signal_price, model_fair_value, side, bucket
  2. Replay BBO snapshots from signal_time forward (every 3 min)
  3. At each snapshot:
     - Would our limit at signal_price have filled? (ask <= signal_price?)
     - If not, would a reprice at ask-1tick have edge? (ask-1tick < fair_value - MIN_EDGE?)
     - Track time_to_fill, final_fill_price, partial_fill_%
  4. Compute weighted avg cost if multi-fill
  5. Compare: AdaptiveLimit fill_rate vs current instant-fill assumption
```

**Output per price tier:**

| Metric | Lotto (<10¢) | Core (10-50¢) | Expensive (>50¢) |
|--------|-------------|---------------|------------------|
| Fill rate at signal price | ?% | ?% | ?% |
| Fill rate with 1 reprice | ?% | ?% | ?% |
| Avg time to fill | ?h | ?h | ?h |
| Avg slippage (fill - signal) | ?¢ | ?¢ | ?¢ |
| % needing reprice | ?% | ?% | ?% |

This tells us:
1. Can we expect >75% fill rate as maker? (breakeven vs taker)
2. How much repricing is needed? (complexity of AdaptiveLimit)
3. Which price tiers are hardest to fill? (where MM adds most value)
4. Optimal reprice interval (5 min? 15 min? 30 min?)

**Implementation**: `scripts/backtest_adaptive_limit.py` — reads v2_signals +
bbo_history, replays fill simulation. Run on Apr 6 with full 7 days.

### April 6 (Sunday) — Final Gate + Live Shadow Deploy

**Analysis:**
1. Auto-tier first live Sunday run (confirm T1/T2 promotions)
2. Review 5 days of post-cut dry-run performance
3. BBO backtest → run `scripts/backtest_adaptive_limit.py` on 7 days data
4. AdaptiveLimit decision: backtest shows >75% fill rate? → build
5. Gate 2 decisions: CQR promotion, HRRR validation, no_expensive fee impact
6. DB maintenance: run archive, verify retention, VACUUM

**Build live mode infrastructure:**
7. Add `mode` column to `tier_overrides` — separate dry/live allocations
8. Seed 5 live city rows (20% each: Shanghai, HK, Dallas, Toronto, Tel Aviv)
9. Thread `mode` through `get_tier()`, `get_allocation()`, `evaluate()`
10. Test: dry-run unaffected, live reads only 5 cities

**Live Shadow Deploy (evening Apr 6):**
11. Deploy V2 in live mode with `trade_enabled=False` for ALL cities
12. Verify: CLOB auth, wallet signing, WebSocket connection, API keys
13. Signals generate and log in live mode but NO orders placed
14. Monitor for errors overnight — if clean, proceed to Apr 7

**Live-only allocation config:**
- Only 5 cities enabled for live: Shanghai, HK, Dallas, Toronto, Tel Aviv
- Live CITY_ALLOCATIONS: each city gets 20% ($80/city at $400 deployed)
- Dry-run continues separately on all 38 cities (mode isolation)

### April 7 (Monday) — Go Live ($500, 5 Cities)

**Morning (8 AM ET):**
1. Verify live shadow ran clean overnight (no auth errors, no crashes)
2. Flip `trade_enabled=True` for 5 live cities
3. First live signals fire for INTL D-0 (APAC afternoon) + all D-1

**Config:**

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| Bankroll | $500 | Small enough to learn, big enough for signal |
| Max exposure | $400 (80%) | 20% cash reserve |
| Cities | Shanghai, Hong Kong, Dallas, Toronto, Tel Aviv | Top 5 by PF (T1+T2) |
| Per-city budget | $80 (20% each) | 5-city live allocation, not 38-city |
| Leads | D-1 only for US (Dallas). D-0+D-1 for INTL. | US D-0 killed |
| Execution | Maker-only (PassiveLimit or AdaptiveLimit) | 0% fee + 25% rebate |
| Edge | 10%+ for no_expensive, 3% for others | <10% no_expensive is neutral |
| Strategies | yes_lotto, no_expensive 10%+, hold, safety, yes_edge_5_plus | yes_edge_5_10 killed |
| Auto-tier | Active (Sunday evaluation) | Demotions auto, promotions confirmed |
| Dry-run | Continues on all 38 cities in parallel | Mode isolation |

### Ongoing

| Cadence | Action |
|---------|--------|
| Weekly (Sunday) | Auto-tier evaluation + confirm promotions |
| Weekly | Review ISSUE_D0_TIMING.md — running max/HRRR data |
| Apr 13 | CQR promotion, conformal sizing backtest, MM Wave 2 |
| Apr 17 | Scale decision ($2K, 10 cities) + Kalshi K1/K2 |
| Apr 27 | MM Wave 4 live ($500 separate bankroll) |

### Gate 2: Execution Quality (April 6)

| # | Check | Method | Pass Criteria |
|---|-------|--------|---------------|
| 12 | Post-fix slippage | Compare pre-fix 22% vs post-fix | Post-fix < 15% avg |
| 13 | YES limit fills | % of YES orders filling at signal | > 50% |
| 14 | BBO spread analysis | 7 days of bbo_history data | Understand spread per city/bucket/hour |
| 15 | Realistic P&L positive | After all adjustments | > $0 for 7-day post-fix window |
| 16 | TP exit at bid | Simulate TP sells at actual best_bid from BBO | TP P&L still positive at bid |
| 17 | ExitMonitor SPREAD_GUARD | Review: 20¢ blocks all checks. Lower to 30¢ or 40¢? | ExitMonitor should do >0 checks/day |

### Gate 3: Live Infrastructure (April 7)

| # | Check | Method | Pass Criteria |
|---|-------|--------|---------------|
| 18 | Stale order cleanup on restart | Cancel orphaned ACKED orders | Implemented and tested |
| 19 | WebSocket user channel (#36) | Instant fill detection | Nice-to-have (can poll initially) |
| 14 | Redemption working | `python -m trading.redeem --execute` | 60 pending positions redeemed |
| 15 | CITY_ALLOCATIONS sum = 1.00 | Rebalance 37 cities | Sum within 0.01 of 1.00 |
| 16 | Live bankroll config | $500 starting, 5 cities | Config set and tested |

---

## Phase 2: Live Pilot ($500, 5 Cities, April 7-17)

### Config

| Setting | Value |
|---------|-------|
| Bankroll | $500 |
| Cities | NYC, Dallas, Hong Kong, Shanghai, Toronto |
| Why these 5 | NYC+Dallas (US, HRRR), HK+Shanghai (INTL XGB stars), Toronto (consistent) |
| MAX_EXPOSURE | 80% ($400 deployed) |
| D-0/D-1 split | 30/70 |
| Execution | PassiveLimit all orders (YES 15%, NO 5% tolerance) |
| TP | Trail best_bid, sell via LimitWithEscalation |

### Success Criteria (10 days)

| Metric | Target | Kill Threshold |
|--------|--------|---------------|
| Fill rate | > 60% of signals fill | < 30% |
| Slippage | < 10% avg | > 20% |
| P&L | Positive (any amount) | < -$100 |
| TP exits | ≥ 1 successful live TP sell | 0 after 10 days |
| Reconciliation | DB matches Polymarket Data API | > $5 discrepancy |
| No orphan orders | 0 ACKED orders without fills | Any |

### Daily Monitoring

| Time | Check |
|------|-------|
| 08:00 ET | WU resolved? Orders for today placing? |
| 12:00 ET | D-0 signals firing? HRRR watcher active? |
| 16:00 ET | TP activations? Running max updating? |
| 20:00 ET | Reconcile: DB positions vs Data API |
| 22:00 ET | D-1 orders for tomorrow placing? Budget check. |

---

## Phase 3: Scale (April 17+)

If Phase 2 passes all criteria:

| Step | Bankroll | Cities | What |
|------|----------|--------|------|
| Scale 1 | $2,000 | 10 cities | Add 5 more cities, verify budget caps hold |
| Scale 2 | $5,000 | 20 cities | Add remaining US + top INTL |
| Scale 3 | $10,000 | 37 cities | Full deployment |
| Kalshi | Split across 2 exchanges | Same-station cities only | Parallel trading |

---

## Phase 4: Market Making (May)

**Prerequisite**: 7+ days BBO data, live experience with order book depth.

Market making adds consistent spread income on top of directional lotto strategy:
- Post bid/ask on buckets where model agrees with market (earn spread)
- Take directional bets on buckets where model disagrees (earn edge)
- Maker rewards from Polymarket (bonus income)
- Eliminates slippage problem entirely (we ARE the liquidity)

See `docs/FUTURE_VERTICALS.md` for detailed MM design.

---

## Lotto YES Fill Strategy (CRITICAL for Live P&L)

**Problem**: YES lottos (<10¢) drive 80% of dry-run YES P&L (+$853 from 5 winners, 7.5% WR,
15-40× payoffs). But lotto books are thin — simulated fills show 10-100% slippage. In live,
many won't fill at all. Without lotto winners, the system loses its outsized returns.

**Dry-run lotto stats** (67 trades):
- 5 winners: +$853 (avg +$171 each, entered at 2.5-7.5¢)
- 62 losers: -$549 (avg -$9 each)
- Net: **+$304** — but only if fills happen

**Evidence from BBO data**: Lotto buckets (2-8¢) show 5K-33K shares traded daily for
top cities (NYC, Shanghai, Dallas, Wellington). Volume exists — it's just spread over
hours, not available instantly at one price.

### Phase 2 Lotto Strategy (Apr 7-17)

| Rule | Rationale |
|------|-----------|
| **PassiveLimit only** — post at signal price, wait | No market-taking on thin books. Let the order sit. |
| **D-0 only** — no D-1 lotto orders | D-0 books have 5-10× more volume than D-1 |
| **Volume gate** — only if bucket volume > 5,000 shares | Skip illiquid buckets entirely |
| **Spread entry** — split into 3-5 small orders across price levels | e.g., 5×50 shares at 2.5¢/3¢/3.5¢/4¢/4.5¢ instead of 250 at 3¢ |
| **Accept 30-50% fill rate** — asymmetric payoff covers it | Even at 30% fills, expected value is positive |
| **Max $5 per lotto order** — small bets, many shots | Risk $5 to win $100. Need 1 in 20 to break even. |

### Adaptive Limit Execution — All Orders (design needed, pre-live)

Problem: ALL weather books are thin, not just lottos. A single limit order
may fill 0-50%. Volume comes in waves. Price moves as forecasts update.
We need adaptive execution that fills gradually while staying below our
edge ceiling.

**Core principle: edge ceiling**

For every order at every moment: `fill_price < model_fair_value - MIN_EDGE`.
If the market price moves up and we still have edge → fill more at the new price.
If edge evaporates at the new price → stop filling, hold partial position.
This applies to lottos, NO expensive, core — everything.

**Proposed: AdaptiveLimit algo (replaces PassiveLimit/LimitWithEscalation)**

```
1. INITIAL: post limit at signal price, 100% of target size (maker, 0% fee)

2. MONITOR (every 5 min for first hour, then every 15 min):
   a. Check fill status (partial? full? nothing?)
   b. Re-check model edge: our_prob vs current mkt_prob
   c. Check book depth (real volume or spoofed?)

3. IF partially filled:
   - Update weighted avg cost = total_cost / total_shares
   - TP activation recalculated on avg cost (not first fill)
   - If edge still exists → leave remaining order, or reprice

4. IF unfilled AND price moved:
   - Price moved TOWARD us (cheaper): leave limit, will fill eventually
   - Price moved AWAY (more expensive):
     * Recalculate: does model still have edge at ask - 1 tick?
     * If YES → cancel old order, repost at ask - 1 tick (still maker)
     * If NO → cancel, accept partial fill or no fill

5. IF unfilled after timeout:
   - Lotto (<10¢): wait 4h, reprice once, cancel after 6h
   - NO expensive (>50¢): wait 1h, reprice twice, cancel after 3h
   - Core (10-50¢): wait 2h, reprice once, cancel after 4h

6. ANTI-SPOOFING:
   - Track L2 book depth via WebSocket
   - If bid depth drops >50% within 1 min of our order → flag
   - Don't reprice toward spoofed levels
   - BBO history (collecting since Mar 30) will reveal spoof patterns
```

**Volume-aware timing:**
- Thin overnight → post early, wide limit, patient
- 8-12 AM ET → volume increasing, tighten limits
- 12-4 PM ET → peak volume, most aggressive repricing
- After resolution → cancel unfilled orders

**Average cost → TP management:**
position_manager already tracks cost_basis and shares. Partial fills update
cost_basis correctly. TP activation uses `cost_basis / shares` (weighted avg).
Multi-fill sequence: buy 50@3¢ + 50@5¢ = avg 4¢ → TP activates at 32¢ (8× avg).

**What this replaces:**
- PassiveLimit (post and wait 5 min) → too short, cancels good orders
- LimitWithEscalation (escalate to mid after 60s) → too aggressive, may cross ask
- IcebergOrder (chunk by depth) → good for large orders, but doesn't adapt to price

**Implementation**: single `AdaptiveLimit` algo in v2/execution.py. Manages
the full lifecycle: initial post → monitor → reprice → partial fill tracking.
Requires: WebSocket book data, model re-evaluation, position partial fill updates.

**Status**: design. Build as part of fee-aware execution strategy (pre-live or Phase 2).

### Phase 4 Lotto Strategy (May — Market Making)

Post bids at 2-3¢ on lotto buckets where model has edge. If someone sells to you,
you've filled a lotto position while earning maker rewards. If price rises to 5¢,
you're up 67% before resolution. This converts the fill problem into a spread-earning
opportunity. See `docs/MARKET_MAKING_DESIGN.md`.

### Success Metrics

| Metric | Target | Kill |
|--------|--------|------|
| Lotto fill rate | > 30% | < 10% after 10 days |
| Avg fill slippage | < 30% of signal price | > 50% |
| Lotto P&L (10 days) | > -$20 (net, including unfilled opportunity cost) | < -$50 |
| At least 1 lotto winner | Yes | 0 winners + < 30% fill rate → suspend |

### Open Questions (resolve during Phase 2)

- [ ] Does posting limit orders at 3¢ actually fill within 6 hours?
- [ ] Is spread-entry (multiple price levels) better than single limit?
- [ ] Do filled lottos have similar WR to dry-run lottos?
- [ ] What's the optimal time-of-day to post lotto orders? (morning vs afternoon)
- [ ] Should we cancel unfilled lotto orders after 4 hours and re-price?

---

## Risk Management for Live

| Risk | Mitigation |
|------|-----------|
| Slippage eats all profit | Limit-first execution (#75) |
| TP sells at bad price | Trail best_bid (#76), sell via limit (#77) |
| Model wrong → losing streak | Daily loss cap (20% of bankroll), per-city caps |
| Exchange down | Graceful degradation — positions hold to binary resolution |
| Stale orders on restart | Cancel-all-open on V2 startup (to build) |
| Wrong resolution (WU API fails) | Fallback to METAR running max → market price resolution |
| Bug in live code | 13 audit rounds, 30 bugs fixed. Safety fallback TP. |

---

## Kalshi Integration (Parallel Track)

| Item | Status | Notes |
|------|--------|-------|
| API research | DONE | 961-line design doc |
| Station divergence study | DONE | NYC/Chicago need separate model |
| NWS data collection | TODO (start now) | 30-day lead time |
| Same-station cities | Ready in 1-2 weeks | Miami, Atlanta, Seattle, Dallas |
| NYC/Chicago on Kalshi | 6+ weeks | Need NWS-trained model |
| WebSocket integration | 2 days | 11 channels, SDK available |
| Cross-exchange arb | NOT VIABLE for divergent cities | 52% bucket mismatch |
