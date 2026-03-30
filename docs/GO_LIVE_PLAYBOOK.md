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
| 3 | Conformal calibration correct | INTL widths 1-5°C, US 2-8°F | No 30°+ widths |
| 4 | 5-10% edge bucket | Still negative after 14 days? | If yes: raise MIN_EDGE to 10% |
| 5 | OLS D-0 YES | Still <15% WR? | If yes: disable |
| 6 | London/Miami/Munich | Still negative? | If yes: demote to T4 or kill |

### Gate 2: Execution Quality (April 6)

| # | Check | Method | Pass Criteria |
|---|-------|--------|---------------|
| 7 | Post-fix slippage | Compare pre-fix 22% vs post-fix | Post-fix < 15% avg |
| 8 | YES limit fills | % of YES orders filling at signal | > 50% |
| 9 | BBO spread analysis | 7 days of bbo_history data | Understand spread per city/bucket |
| 10 | Realistic P&L positive | After all adjustments | > $0 for 7-day post-fix window |
| 11 | TP exit at bid | Simulate TP sells at actual best_bid | TP P&L still positive at bid |

### Gate 3: Live Infrastructure (April 7)

| # | Check | Method | Pass Criteria |
|---|-------|--------|---------------|
| 12 | Stale order cleanup on restart | Cancel orphaned ACKED orders | Implemented and tested |
| 13 | WebSocket user channel (#36) | Instant fill detection | Nice-to-have (can poll initially) |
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
