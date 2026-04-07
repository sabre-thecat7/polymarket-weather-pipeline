# Strategy & Go-Live Playbook

> Last updated: 2026-04-06

---

## Current Strategy (Strategy G + Hold-to-Binary)

| Component | Setting | Status |
|---|---|---|
| Routing | OLS for US, XGB for INTL | Live |
| XGB filter | Top 8 per city-date by \|edge\|, min 3% edge | Live |
| Trailing TP | 3 segments: yes_edge_5_10 (3x), yes_lotto_tail (8x), no_core (1.5x) | Live |
| Price resolution | Close winners at >=97% market price | Live |
| H2P cap | 36 hours max | Live |
| SL | **REMOVED** — every SL variant negative on 5.5M snapshots | Removed |
| Budget | 80% portfolio cap, 30/70 D-0/D-1 split, per-lead position caps (D-0: 150, D-1: 200) | Live |

### Live Execution Rules

| Rule | Config |
|------|--------|
| ALL orders via PassiveLimit | `select_algo()` override |
| YES: accept fills <=15% above signal | Limit price = signal x 1.15 |
| NO: accept fills <=5% above signal | Limit price = signal x 1.05 |
| Trail best_bid, not mid | `trail_peak` source change |
| TP sell via LimitWithEscalation | TP exit routing |
| Log BBO history | WebSocket -> SQLite |

### What Survives Live Slippage

| Segment | Survives? |
|---------|-----------|
| YES lotto (<10c) | YES |
| YES core (10-50c) | Breakeven (need data) |
| NO cheap (<30c) | YES (with TP) |
| NO mid (30-60c) | Thin |
| NO expensive (>60c) | NO |

### D-0 / D-1 Budget Split

| Control | Value |
|---|---|
| D-0 budget | 40% of max_portfolio (`signal_engine.py:D0_BUDGET_PCT`) |
| D-1 budget | 60% of max_portfolio (`signal_engine.py:D1_BUDGET_PCT`) |
| D-0 position cap | 150 |
| D-1 position cap | 120 |

D-1 has 2x ROI vs D-0 in both V1 (56.5% vs 25.9%) and V2 (8.9% vs 3.5%). D-0 mostly fills scraps that D-1 left behind (14% utilization vs 94% for D-1).

### Trailing TP Coverage Gaps — CONFIRMED, IMPLEMENT 3x

V1 simulation (821 orders, 18 dates): TP 3x = +$74,716 vs Hold = +$19,573. TP 3x has zero downside (only triggers on positions that already ran 3x).

| Metric | HOLD | TP 3x |
|--------|------|-------|
| P&L | +$19,966 | +$77,850 |
| Profit Factor | 1.74 | 8.57 |
| Max Drawdown | $4,486 | $547 |
| Win Rate | 51.8% | 72.1% |
| Without top 5 trades | -$1,501 | +$41,569 |

Implementation plan:
1. Expand `yes_edge_5_10` to `yes_edge_5_plus` (remove 10% ceiling)
2. Expand `yes_lotto_tail` to `yes_lotto` (remove tail-only restriction)
3. Add `no_expensive` segment: NO + entry >50c -> 1.5x activation

### Entry Timing Gates (live)

| Gate | Threshold | Effect |
|---|---|---|
| h2p > 36 | Block | Eliminates -$9.5/trade zone |
| INTL h2p < 6 | Block | Eliminates near-peak INTL |
| Avoid hours ET | 11, 15, 17, 23 | Blocks PF < 1.0 hours |

Sweet spot: 30-36h H2P = +$54.6/trade avg.

---

## Auto-Tier Rules (AT2)

Weekly evaluation (Sunday). 30-day rolling window. Demotions auto-applied; promotions require human confirmation.

### Thresholds

| Tier | Allocation | PF | WR | Resolved Trades |
|------|-----------|-----|-----|-----------------|
| T1 | 8% | >=2.0 | >=70% | >=40 |
| T2 | 5% | >=1.5 | >=65% | >=25 |
| T3 | 3% | >=1.0 | >=55% | >=15 |
| T4 | 2% | <1.0 | -- | <15 or new |
| Kill | 0% | <0.5 | -- | >=20, at T4 for >=1 week |

### Rules
- **Demote**: 1 bad week -> drop one tier. PF <0.3 with 20+ trades -> emergency skip to T4.
- **Promote**: 2 consecutive passing weeks -> suggested (human confirms).
- **Kill**: PF <0.5 after 20+ trades at T4 -> disable trading, keep collecting signals.
- **Reinstate from kill**: 30 days positive shadow signal data (paper PF >=1.0, WR >=55%) -> reinstate at T4.
- **New city**: Starts T4. Needs 30 days data before promotion eligibility.

### Weekly Checklist (every Sunday)
1. Run `python -m scripts.auto_tier --dry-run` -- review suggested changes
2. Confirm or reject pending promotions
3. Verify kills have correct P&L data before accepting
4. Check `tier_audit_log` entries
5. Monitor reinstated cities for 2 weeks after reinstatement

---

## Pending Strategy Items

### Slippage-Aware Algo Routing

Route by book slippage FIRST, then by execution strategy:
```
slippage <=2%  -> AggressiveTaker    (spread is tight, pay it)
slippage 2-4%  -> LimitWithEscalation (try mid, escalate if needed)
slippage 4-10% -> PassiveLimit        (post at target, wait for fill)
slippage >10%  -> SKIP                (no liquidity, edge is illusory)
```

Status: Collecting data.

### Regional XGB Split

US regional clearly better (+2-11% HR improvement). INTL flat. `train_cities` parameter already added. Wire into weekly retrain: produce XGB-US + XGB-INTL separately.

### Contrarian Conviction Signal

When models disagree (all OLS=YES vs XGB=NO), boost primary model 1.5x. OLS wins 54% of US disagreements (PF 14.61), XGB wins 52% of INTL (PF 7.69). Waiting on regional XGB split.

### Kelly Cap for Overconfident Edge (20%+)

20%+ edge signals deploy 54% of capital at PF 2.92. The 10-20% bucket is 2x more capital-efficient (PF 6.47). If pattern holds at 300+ resolved orders, implement `KELLY_EDGE_CAP = 0.15`.

### Conformal / CQR

Shadow mode since 2026-03-24. OLS conformal width predicts WR (tight <1.5 = 81.3% WR vs wide 6+ = 73.2%). CQR medium band (0.5-1.0 adj) = 80.6% WR, +$419 P&L. CQR tight band overconfident (-$71). Conformal useless for lottos. Need 10+ resolved shadow dates (target Apr 6). Promotion steps: trade filter -> Kelly sizing by width -> CQR medium-band filter -> per-city conformal for top cities.

### Seasonal Bias Correction

- **Adaptive bias window (Option A)**: DEPLOYED. 7d/21d adaptive replaces fixed 14d.
- **Equinox feature for XGB (Option B)**: KEPT. Replaces `day_of_year` with hemisphere-aware `days_since_equinox`.
- **Equinox feature for OLS**: DEFERRED. Coefficient ~0 with 100-day single-season data. Revisit June 2026 with 6+ months coverage.

### #67 Running Max + #68 HRRR Watcher

BUILT, COLLECTING DATA. Running max is NOT a signal generator for US (US D-0 killed). Primary role: position management (trailing TP monitors real-time temp). HRRR: zero resolved trades yet, still collecting shadow signals.

---

## Rejected Strategies

| Strategy | Why Rejected |
|---|---|
| Stop-loss (any %) | 5.5M snapshots: SL 30% = -$23K vs hold +$51K. Binary markets dip through SL before resolving. Deep SL (80%) also failed in practice: 77% of triggers would have been winners. |
| TP on Strategy G trade mix | Hold +$56K vs TP +$51K on lead-filtered Strategy G. TP slightly hurts this specific NO-side grind mix. Trailing TP kept for the 3 low-WR segments. |
| Agreement-as-confidence | PF 1.0 on agreements -- no edge |
| Only trade agreements | P&L drops 90% ($13K -> $1.4K) |
| Skip disagreements | PF drops from 1.80 to 1.07 |
| Kill OLS D-0 (US) | 7-date artifact. 16-date data: PF 3.01, +$11K. Profitable. |

---

## Go-Live Gates

### Current State

| Component | Status |
|-----------|--------|
| Signal quality | PROVEN (2x random, 37 cities, OLS+XGB) |
| Trailing TP | PROVEN (191 activations, 100% WR) |
| Execution routing | DEPLOYED (#75-77: limit-first, trail bid) |
| BBO history | COLLECTING (#74: need 7 days for spread analysis) |
| Realistic P&L | $289 (vs $913 dry fiction) -- 11.6% return |
| Audit | 13 rounds, 30 bugs fixed, 0 open |
| Cities | 37 (35 original + Istanbul + Mexico City) |

### Gate 1: Data Validation -- PASSED (2026-04-01)

Statistically validated. Cuts deployed in code:

| Cut | Trades | P&L Saved | p-value |
|-----|--------|-----------|---------|
| US D-0 (all signals) | 94 | +$154 | 0.017 |
| yes_edge_5_10 | 18 | +$157 | 0.003 |
| London/Miami/LA | 76 | +$314 | <0.0001 |

Watch list (not statistically significant): no_expensive <10% edge (neutral, p=0.978), yes_edge_5_plus (neutral, p=0.944), Europe D-0 (too few trades).

After cuts: 621 trades, PF 2.32, +$1,821. Rest excluding top 10: +$418 (vs -$12 before).

### Gate 2: Execution Quality (April 6)

| # | Check | Pass Criteria |
|---|-------|---------------|
| 12 | Post-fix slippage | Post-fix < 15% avg |
| 13 | YES limit fills | > 50% filling at signal |
| 14 | BBO spread analysis | 7 days data analyzed |
| 15 | Realistic P&L positive | > $0 for 7-day post-fix window |
| 16 | TP exit at bid | TP P&L still positive at actual best_bid |
| 17 | ExitMonitor SPREAD_GUARD | ExitMonitor does >0 checks/day |

Also on April 6: CQR promotion decision, BBO backtest (AdaptiveLimit fill simulation on 7 days data), HRRR validation, no_expensive fee impact.

### Gate 3: Live Infrastructure (April 7)

| # | Check | Pass Criteria |
|---|-------|---------------|
| 18 | Stale order cleanup on restart | Implemented and tested |
| 19 | WebSocket user channel (#36) | Nice-to-have (can poll initially) |
| 14 | Redemption working | 60 pending positions redeemed |
| 15 | CITY_ALLOCATIONS sum = 1.00 | Sum within 0.01 of 1.00 |
| 16 | Live bankroll config | $500 starting, 5 cities set and tested |

---

## Go-Live Checklist

### Phase 2: Live Pilot ($500, 5 Cities, April 7-17)

**Config:**

| Setting | Value |
|---------|-------|
| Bankroll | $500 |
| Cities | NYC, Dallas, Hong Kong, Shanghai, Toronto |
| MAX_EXPOSURE | 80% ($400 deployed) |
| D-0/D-1 split | 30/70 |
| Execution | PassiveLimit all orders (YES 15%, NO 5% tolerance) |
| TP | Trail best_bid, sell via LimitWithEscalation |
| Per-city budget | $80 (20% each, 5-city live allocation) |
| Leads | D-1 only for US (Dallas). D-0+D-1 for INTL. |
| Edge | 10%+ for no_expensive, 3% for others |
| Auto-tier | Active (Sunday evaluation) |
| Dry-run | Continues on all 38 cities in parallel |

**Success Criteria (10 days):**

| Metric | Target | Kill Threshold |
|--------|--------|---------------|
| Fill rate | > 60% of signals fill | < 30% |
| Slippage | < 10% avg | > 20% |
| P&L | Positive (any amount) | < -$100 |
| TP exits | >= 1 successful live TP sell | 0 after 10 days |
| Reconciliation | DB matches Polymarket Data API | > $5 discrepancy |
| No orphan orders | 0 ACKED orders without fills | Any |

**Daily Monitoring:**

| Time | Check |
|------|-------|
| 08:00 ET | WU resolved? Orders for today placing? |
| 12:00 ET | D-0 signals firing? HRRR watcher active? |
| 16:00 ET | TP activations? Running max updating? |
| 20:00 ET | Reconcile: DB positions vs Data API |
| 22:00 ET | D-1 orders for tomorrow placing? Budget check. |

### Lotto YES Fill Strategy (Phase 2)

| Rule | Rationale |
|------|-----------|
| PassiveLimit only | No market-taking on thin books |
| D-0 only | D-0 books have 5-10x more volume than D-1 |
| Volume gate > 5,000 shares | Skip illiquid buckets |
| Spread entry (3-5 small orders) | e.g., 5x50 shares across price levels |
| Accept 30-50% fill rate | Asymmetric payoff covers it |
| Max $5 per lotto order | Risk $5 to win $100 |

### Risk Management

| Risk | Mitigation |
|------|-----------|
| Slippage eats all profit | Limit-first execution (#75) |
| TP sells at bad price | Trail best_bid (#76), sell via limit (#77) |
| Model wrong / losing streak | Daily loss cap (20% of bankroll), per-city caps |
| Exchange down | Positions hold to binary resolution |
| Stale orders on restart | Cancel-all-open on V2 startup |
| Wrong resolution (WU API fails) | Fallback to METAR running max -> market price |
| Bug in live code | 13 audit rounds, 30 bugs fixed |

---

## Timeline

### April 6 (Sunday) -- Final Gate + Live Shadow Deploy

1. Auto-tier first live Sunday run (confirm T1/T2 promotions)
2. Review 5 days of post-cut dry-run performance
3. BBO backtest -> run `scripts/backtest_adaptive_limit.py` on 7 days data
4. AdaptiveLimit decision: backtest shows >75% fill rate? -> build
5. Gate 2 decisions: CQR promotion, HRRR validation, no_expensive fee impact
6. DB maintenance: run archive, verify retention, VACUUM
7. Deploy V2 in live mode with `trade_enabled=False` for ALL cities
8. Verify: CLOB auth, wallet signing, WebSocket connection, API keys
9. Monitor for errors overnight -- if clean, proceed to Apr 7

### April 7 (Monday) -- Go Live ($500, 5 Cities)

**Morning (8 AM ET):**
1. Verify live shadow ran clean overnight
2. Flip `trade_enabled=True` for 5 live cities
3. First live signals fire for INTL D-0 (APAC afternoon) + all D-1

### Phase 3: Scale (April 17+)

| Step | Bankroll | Cities |
|------|----------|--------|
| Scale 1 | $2,000 | 10 cities |
| Scale 2 | $5,000 | 20 cities |
| Scale 3 | $10,000 | 37 cities |
| Kalshi | Split across 2 exchanges | Same-station cities only |

### Phase 4: Market Making (May)

Post bid/ask on buckets where model agrees with market (earn spread). Take directional bets where model disagrees (earn edge). Maker rewards from Polymarket. See `docs/FUTURE_VERTICALS.md`.

### Ongoing Cadence

| Cadence | Action |
|---------|--------|
| Weekly (Sunday) | Auto-tier evaluation + confirm promotions |
| Weekly | Review ISSUE_D0_TIMING.md -- running max/HRRR data |
| Apr 13 | CQR promotion, conformal sizing backtest |
| Apr 17 | Scale decision ($2K, 10 cities) + Kalshi K1/K2 |
| Apr 27 | MM Wave 4 live ($500 separate bankroll) |

---

## Kalshi Integration (Parallel Track)

| Item | Status |
|------|--------|
| API research | DONE (961-line design doc) |
| Station divergence study | DONE (NYC/Chicago need separate model) |
| NWS data collection | TODO (30-day lead time) |
| Same-station cities | Ready in 1-2 weeks (Miami, Atlanta, Seattle, Dallas) |
| NYC/Chicago on Kalshi | 6+ weeks (need NWS-trained model) |
| Cross-exchange arb | NOT VIABLE for divergent cities (52% bucket mismatch) |
