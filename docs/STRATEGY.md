# Trading Strategy Plan — March 2026 (Updated March 12)

## Current Stage: Online Validation (Dry-Run) — 21 Cities Active

All 21 cities enabled for dry-run signal generation. AUTOEXEC_MODE=dry.
$10,000 bankroll. Collecting live market snapshots every 10 minutes.
HRRR morning play integrated into autoexec (8am-1pm ET, D-0 only).
D-0 fast loop runs every 5 min (live tracker confirmed outcomes).
Regional NWP models added for 7 international cities.
Per-tier side policy active: T4 NO-only, T3 YES at half size.

---

## Portfolio Configuration

| Parameter | Value |
|-----------|-------|
| Bankroll | $10,000 |
| Max exposure (40%) | $4,000 deployed at once |
| Max positions | 20 concurrent |
| Max signals/city/date | 5 |
| Daily loss cap | -$500 → stop trading |
| SL cooldown | 3 consecutive SLs → 1hr pause |

## Per-Tier Side Policy

Tiers derived from CITY_ALLOCATIONS: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3%.

| Tier | YES Factor | NO Factor | YES Min Edge | Cities |
|------|-----------|-----------|-------------|--------|
| T1 | 1.0 (full) | 1.0 | Default | Shanghai, London, Paris |
| T2 | 1.0 (full) | 1.0 | Default | Dallas, Buenos Aires, Hong Kong, Toronto, Chicago, Munich, Tel Aviv, Miami |
| T3 | 0.5 (half) | 1.0 | 12% | Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington |
| T4 | 0.0 (blocked) | 1.0 | N/A | NYC, Atlanta, Seattle, Singapore |

**Rationale**: T4 cities have <60% D-0 hit rate — model can't reliably pick the winning bucket. But it CAN reliably identify overpriced buckets (NO side wins 73-98%). T3 cities get smaller YES exposure with a higher edge bar.

## Signal Prioritization

| Priority | Lead | Min Edge | Entry Condition |
|----------|------|----------|----------------|
| 1 (Live Tracker) | D-0 | 1%+ | Confirmed by station obs, every 5 min, all cities with obs |
| 2 (HRRR Morning) | D-0 | 3% | 8am-1pm ET, tiered confidence, US cities |
| 3 (Primary) | D-0 | 8% | Always trade if edge met |
| 4 (Secondary) | D-1 | 5% | Trade if spread < 8°F |
| 5 (Selective) | D-2 | 3% | Primary entry point, max mispricing |

## HRRR Morning Play (D-0 Alpha Strategy)

Exploits HRRR 12z model release (~10am ET) before markets adjust.

| Tier | Min Confidence | Max Entry Price | Max Size |
|------|---------------|----------------|----------|
| ULTRA | ≥90% | 60¢ | $500 |
| HIGH | 70-90% | 40¢ | $400 |
| MEDIUM | 60-70% | 30¢ | $300 |
| LOW | 50-60% | 20¢ | $200 |

**Risk limits**: $1,500/day total, $500/city, 12 concurrent positions, no entries after 1pm ET.

## Position Sizing

- **Half-Kelly** with tier caps (based on entry cost, not yes_price):
  - Lotto (cost < 10¢): max 3% bankroll ($300)
  - Core (cost 10-50¢): max 8% bankroll ($800)
  - Expensive (cost > 50¢): max 6% bankroll ($600)
- **Per-position cap**: MAX_POSITION_PCT = 8% ($800)
- **Global budget cap**: 50% dry-run ($5,000) / 25% live ($2,500) per autoexec cycle
- **City ordering**: Allocation-weighted (T1 first), not alphabetical
- **Per-tier YES adjustment**: T3 at 50% size, T4 blocked
- **Spread adjustment**: When ensemble spread > 8°F, cut size by 50%

## City Allocation (Sum = 1.00)

| Tier | Cities | Allocation | Edge Source |
|------|--------|-----------|-------------|
| T1 | Shanghai (8%), London (9%), Paris (9%) | 26% | Deep ensemble, highest D-0 hit |
| T2 | Dallas (7%), Buenos Aires (6%), Hong Kong (6%), Toronto (6%), Chicago (6%), Munich (6%), Tel Aviv (6%), Miami (5%) | 48% | Strong edge, both sides |
| T3 | Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington (3% each) | 18% | Selective YES at half size, full NO |
| T4 | NYC, Atlanta, Seattle, Singapore (2% each) | 8% | NO only |

## Exit Strategy

Core design is NOT hold-to-resolution. Active management:

| Entry Tier | Take Profit | Stop Loss | Notes |
|-----------|-------------|-----------|-------|
| Lotto (< 10¢) | None (0.0) | None (0.0) | Let asymmetric payoff ride; any SL kills 10-30x winners |
| Core (10-50¢) | 60% edge → sell 75% | 30% entry loss → full exit | Core risk-managed positions |
| Expensive (> 50¢) | 60% edge → sell 75% | 50% entry loss → full exit | Tighter SL for costly positions |
| Trailing Stop | New high after +5¢ | Move SL to breakeven, trail at 5-10¢ | All tiers except lotto |
| Time Exit | D-0 morning if not triggered | Close at market open price | All tiers |

## YES vs NO Trade Mix

| Type | Expected Win Rate | Expected ROI | Role |
|------|------------------|-------------|------|
| NO (main) | ~73-87% | +90% ROI | Portfolio backbone, steady grind |
| YES (HRRR D-0) | ~50-70% | High (+200%+) | D-0 alpha, high conviction |
| YES (T1/T2) | ~27% | Variable | Asymmetric payoff, smaller size |
| YES (T3) | ~20% | Variable | Half size, 12% min edge, selective |
| YES (T4) | Blocked | — | Eliminated — not profitable |

---

## Phases

### Phase 1: Dry-Run Validation (Now → Late March)
- All 21 cities in dry-run with tier policy active
- Monitor model accuracy per city, flag degradation
- Accumulate market snapshots at 10-min intervals for real-price backtest
- Auto-resolve dry orders each autoexec cycle
- δ calibration converging (NYC done, US cities ~2 weeks)
- Key metrics: D-0 MAE < 1.5°F, Brier < 0.55, bias within ±0.5°F

### Phase 2: Real-Price Backtest (Late March)
- Build price-path backtest using accumulated snapshots
- Simulate TP/SL exits with actual intraday prices
- Validate edge after bid-ask spread
- Go/No-Go: model beats market on >55% of trades, ROI >20% after spreads

### Phase 3: Go Live (Early April)
- AUTOEXEC_MODE=live with $10,000 bankroll
- Start with D-0 signals + HRRR morning play only
- US cities first (HRRR advantage), international after 1 week
- T4 cities NO-only from day 1
- Add D-1 after 2 weeks if D-0 confirmed

### Phase 4: Scale (Mid April+)
- Add D-1/D-2 signals for cities with proven edge
- Websocket price monitor for real-time HRRR triggers
- Evaluate increasing bankroll based on realized Sharpe ratio
- Promote T3→T2 or T4→T3 cities if data supports it

---

## Risk Monitoring Checklist (Daily)

- [ ] Pipeline health: `python -m scripts.health_check`
- [ ] Dashboard for stale collectors: `streamlit run dashboard.py`
- [ ] Model bias drift (rolling 7-day per city, flag if |bias| > 0.5°F)
- [ ] Open positions and P&L: `python -m trading.executor --positions`
- [ ] Risk status: `python -m trading.executor --risk`
- [ ] Ensemble spread check (>8°F → reduce sizing)
- [ ] TP/SL monitor: `python -m trading.executor --monitor`
- [ ] Dry-run P&L: `python -m trading.dry_pnl --resolve`

## Watchlist — Review at 30+ Trading Days (~Apr 8)

Items flagged for review once we have sufficient sample size (currently 7 trading days, 203 resolved orders).

### Expensive Tier (>50¢) ROI
- **Current**: 81 orders, $21,563 wagered, $1,009 P&L, **4.7% ROI**, profit factor 1.27
- **Compare**: Lotto 456% ROI (PF 6.21), Core 103% ROI (PF 2.55)
- **Question**: Is expensive tier worth the capital? Could reallocate to core/lotto for higher returns.
- **Action at 30 days**: If ROI < 10% and PF < 1.5, reduce expensive tier sizing or raise edge threshold.

### Atlanta Allocation
- **Current**: T4 (2% allocation, NO-only), edge analysis shows 34.7% hit rate, -52% ROI
- **Question**: Is Atlanta a structural loser or just variance? 7 days is too few to tell.
- **Action at 30 days**: If hit rate < 40% and ROI still negative, consider disabling or moving to monitor-only.

### Lotto Sizing Calibration
- **Current**: 3% of bankroll per lotto, 6.2% win rate on 65 orders, ~12x avg payout
- **Thesis**: Asymmetric risk/reward — market underprices temperature tail risk. This IS the edge.
- **Action at 200+ lotto orders**: Validate win rate stabilization, check Kelly-optimal sizing at current bankroll.

### Compounding Decision
- **Current**: Fixed $10K bankroll, no reinvestment
- **Simulation (7 days)**: Full compound would be $242K (vs $66K fixed), 50% reinvest $133K
- **Action at 30 days**: If non-lotto PF > 2.0 and max drawdown < 10%, consider 50% reinvestment as first step.

## Key Dates

| Date | Milestone |
|------|-----------|
| Mar 12 | 21 cities enabled, tier policy active, δ calibrated for NYC ✅ |
| Mar 15 | Dashboard rebuilt, exit strategy analysis, model improvements ✅ |
| ~Mar 17 | V2 Phase 1 validation complete (#25) |
| ~Mar 20 | V2 Phase 2: async collectors + smart polling (#26-29) |
| ~Apr 8 | 30 trading days — review watchlist items (expensive tier, Atlanta, compounding) |
| ~Apr 14 | V2 Phase 3: OMS + execution layer (#30-34) |
| ~Apr 21 | Go-live decision |
