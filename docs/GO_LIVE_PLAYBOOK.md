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

### Gate 1 Action Plan (from 2026-03-31 analysis)

**Ready to act (Apr 3):**
1. Kill `yes_edge_5_10` — 18 trades, -$157, 11% WR, PF 0.07. No ambiguity.
2. Kill `no_expensive` at <10% edge — 82 trades at 8-10% = -$24, PF 0.82. Fee makes it worse.
3. **US D-0 = intraday only** — block morning D-0 signals for US cities. Wait until
   running max + HRRR have data (after 12 PM local), then allow signals. Saves -$154
   from bad morning predictions while preserving the intraday edge (+$243 on diverged signals).

**US D-0 Restructure (implement Apr 3):**

The morning US D-0 forecast is the problem (MAE 1-3°F on 2°F buckets = coin flip). The
intraday tools (#67 running max, #68 HRRR watcher) can't fix a bad starting prediction.
The fix: don't trade US D-0 until intraday data narrows the uncertainty.

```
BEFORE (broken, PF 0.48, -$154):
  6 AM → OLS morning forecast → signal → order → loses money

AFTER (proposed):
  6 AM → OLS morning forecast → LOG ONLY (shadow, no order)
  12 PM+ → Running max narrows posterior, HRRR updates forecast
  IF narrowed edge diverges >2% from morning AND local_hour >= 12:
    → signal → order (this is where the +$243 edge comes from)
```

Implementation: in signal_engine.py, add a gate for US cities at lead=0:
- Before 12 PM local: log signal but skip OMS dispatch
- After 12 PM local: only dispatch if `abs(narrowed - morning) > 2%`
- INTL D-0 unchanged (already PF 1.73, working fine)

Evidence:
- US D-0 overall: 94 trades, PF 0.48, -$154 (morning signals dominate)
- US intraday only: 14 trades, -$11 (small sample, mixed)
- INTL intraday only: 25 trades, +$14 (running max works for INTL)
- Diverged intraday signals (all regions): +$243 on 116 trades
- Agreed intraday signals: -$32 on 40 trades (duplicate waste)
- Local hour 12-15: +$44. Before 10 AM: -$40.

**#67 Running Max — Initial Analysis (39 resolved trades):**
- INTL intraday: 25 trades, 76% WR, +$14 (running max alone, no HRRR — works)
- US intraday: 14 trades, 57% WR, -$11 (running max + HRRR — US D-0 model is the problem)
- Diverged >2% from morning: +$243 on 116 signals (new info = profitable)
- Agreed <2% with morning: -$32 on 40 signals (duplicate = waste)
- Best window: local hour 12-15 (+$44), outside is -$40
- Status: 39 trades is preliminary. Need 100+ for confidence. Re-check Apr 6.

**#68 HRRR Watcher — Initial Analysis:**
- Zero resolved positions from hrrr_update triggers. Only 5 direct + 33 shadow signals.
- Watcher is time-gated (12-23 UTC, minute 35-55 only). Stats before restart: 655 polls, 20 triggers.
- After V2 restart at 23:59 UTC, watcher correctly slept (outside active window).
- Verdict: no data to evaluate. Need US daytime cycles (8 AM - 7 PM ET) to generate triggers.
- Re-check Apr 3 after 3+ full daytime cycles.

**Kill switches (from current data):**
- 5-10% edge bucket still negative → raise MIN_EDGE to 10% for no_expensive ✓
- US D-0 PF 0.48 → disable or require 15%+ edge ✓
- yes_edge_5_10 PF 0.07 → kill entirely ✓
- London/Miami/LA auto-killed by AT2 ✓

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
