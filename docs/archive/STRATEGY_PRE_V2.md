# Trading Strategy Plan — March 2026 (Updated March 16)

## Current Stage: Live Trading + Dry-Run Validation — 20 Cities Active

**Live pilot**: $3,000 bankroll, compounding, D-0 + D-1 only, 20 cities (Hong Kong excluded).
**Dry-run**: $10,000 bankroll, D-0/D-1/D-2, all 21 cities — data collection continues.
Collecting live market snapshots every 10 minutes.
HRRR morning play integrated into autoexec (8am-1pm ET, D-0 only).
D-0 fast loop runs every 5 min (live tracker confirmed outcomes).
Per-tier side policy active: T4 NO-only, T3 YES at half size.
International lotto NO filter active (0/7 win rate, structurally -EV on 1°C buckets).
Global 3% minimum edge filter (`MIN_EDGE = 0.03`) — signals with |edge| < 3% are dropped on all tiers.
Market consensus filter: blocks NO bets when market YES > 80% (model can't compete with intraday data).
XGBoost Model B available (`models/xgboost_temp.py`) — quantile regression alternative, confidence filter active.

### Execution Features (2026-03-16)
- **2% slippage tolerance**: GTC limit orders price 2% above market for thin weather market liquidity
- **Stale order repricing**: Orders drifted >5% or >3 ticks below best ask are cancelled and re-placed at current price + slippage (only if signal still has >3% edge)
- **Partial fill tracking**: Positions updated with actual filled shares/cost, order_log shows placed/partial/filled/cancelled
- **Portfolio budget cap**: Enforced globally across ALL dates (not per-date) — prevents overdeployment
- **Live/dry budget isolation**: Live mode only counts live positions, dry only counts dry orders

---

## Portfolio Configuration

| Parameter | Dry-Run | Live |
|-----------|---------|------|
| Bankroll | $10,000 | $3,000 (compounding) |
| Max exposure | 80% ($8,000) | 80% of effective equity |
| Max positions | 20 concurrent | 20 concurrent |
| Max signals/city/date | 8 | 8 |
| Daily loss cap | -$500 (fixed) | -8% of effective equity (dynamic) |
| SL cooldown | 3 consecutive SLs → 1hr pause | Same |
| Lead times | D-0 / D-1 / D-2 | D-0 / D-1 only |
| Excluded cities | None | Hong Kong |

## Per-Tier Side Policy

Tiers derived from CITY_ALLOCATIONS: T1 ≥8%, T2 ≥5%, T3 ≥3%, T4 <3%.

| Tier | YES Factor | NO Factor | YES Min Edge | Cities |
|------|-----------|-----------|-------------|--------|
| T1 | 1.0 (full) | 1.0 | Default | Shanghai (9%), London (10%), Paris (10%), Dallas (8%) |
| T2 | 1.0 (full) | 1.0 | Default | Hong Kong (6%), Toronto (6%), Chicago (6%), Munich (6%), Tel Aviv (6%), Miami (5%) |
| T3 | 0.5 (half) | 1.0 | 5% | NYC (3%), Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington (3% each) |
| T4 | 0.0 (blocked) | 1.0 | N/A | Buenos Aires (2%), Atlanta (1%), Seattle (1%), Singapore (2%) |

**Rationale**: T4 cities have <60% D-0 hit rate — model can't reliably pick the winning bucket. But it CAN reliably identify overpriced buckets (NO side wins 73-98%). T3 cities get smaller YES exposure with a higher edge bar. NYC moved from T4→T3 (allocation 2%→3%) — top P&L city (+$16K) despite low hit rate. Buenos Aires demoted from T2→T4 (2026-03-16): NWP models revise D-1→D-0 by 5-9°C, making D-1 bets unreliable. Dallas promoted from T2→T1: +$10,325 P&L, 28 trades.

**International lotto NO filter**: All international (°C) cities have lotto NO bets (entry <10¢) blocked. 0/7 win rate in dry-run — 1°C buckets are too tight, consensus bucket is right ~75% of the time. Lotto YES, core, and expensive bets unaffected.

## Signal Prioritization

| Priority | Lead | Min Edge (US) | Min Edge (Intl) | Entry Condition |
|----------|------|---------------|-----------------|----------------|
| 1 (Live Tracker) | D-0 | 3%+ | 3%+ | Confirmed by station obs, every 5 min, all cities with obs |
| 2 (HRRR Morning) | D-0 | 3% | N/A | 8am-1pm ET, tiered confidence, US cities only |
| 3 (Primary) | D-0 | 5% | 12% | Always trade if edge met |
| 4 (Secondary) | D-1 | 8% | 8% | Trade if spread < 8°F |
| 5 (Selective) | D-2 | 5% | 5% | Primary entry point, max mispricing |

**Global floor**: All priorities subject to `MIN_EDGE = 0.03` (3%) — signals below this threshold are dropped regardless of tier or lead time.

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
- **Per-position cap**: MAX_POSITION_PCT = 8% of bankroll
- **Loop budget**: 80% of bankroll per autoexec run (unified dry/live). All 20 active cities fire in 1 run.
- **Per-signal budget cap**: T1 25% of city budget (→4 signals), T2 30% (→3), T3 35% (→3), T4 50% (→2)
- **City ordering**: Allocation-weighted (T1 first), not alphabetical
- **Per-tier YES adjustment**: T3 at 50% size, T4 blocked
- **Spread adjustment**: When ensemble spread > 8°F, cut size by 50%

## City Allocation (Sum = 1.00)

| Tier | Cities | Allocation | Edge Source |
|------|--------|-----------|-------------|
| T1 | London (10%), Paris (10%), Shanghai (9%), Dallas (8%) | 37% | Deep ensemble, highest D-0 hit |
| T2 | Hong Kong (6%), Toronto (6%), Chicago (6%), Munich (6%), Tel Aviv (6%), Miami (5%) | 35% | Strong edge, both sides |
| T3 | NYC (3%), Lucknow, Ankara, Tokyo, Seoul, Sao Paulo, Wellington (3% each) | 22% | Selective YES at half size, full NO |
| T4 | Buenos Aires (2%), Singapore (2%), Atlanta (1%), Seattle (1%) | 6% | NO only |

## Exit Strategy

> **CORRECTED 2026-03-22**: Previous trailing TP analysis ($154K) was inflated by a timestamp
> bug (ET vs UTC comparison). Corrected simulation on 6 dates (518 orders) shows **hold to
> resolution is optimal** for binary weather markets. See `WAVE7_DESIGN.md` for full analysis.

**Default: Hold to binary resolution.** Winners pay $1.00/share. With real edge (43% WR,
3.85 W/L ratio), any early exit sells winners at a fraction of $1.00 and costs more than
it saves. Selective trailing TP applied only to 3 low-win-rate segments.

| Entry Tier | Default | Selective Trail TP | Emergency Exit |
|-----------|---------|-------------------|----------------|
| Lotto (< 10¢) | Hold to resolution | YES + tail bucket (≤/≥) → trail 8x | Model prob < 5% |
| Core (10-50¢) | Hold to resolution | NO core → trail 1.5x; YES edge 5-10% → trail 3x | Model prob < 5% |
| Expensive (> 50¢) | Hold to resolution | None | Model prob < 5% |

Hybrid exit adds +13% flat, +25% compounding vs pure hold. $10K → $71K with compounding
over 6 days. Zero drawdown days (vs hold's 2 negative days). See `WAVE7_DESIGN.md #32`.

## Potential Strategy Shifts (needs more data)

**Timing edge — hours-to-peak analysis (2026-03-23, 6 dates, city local time):**

Top 20 winning trades average 24.7 hours before peak. The edge is information asymmetry:
our model processes fresh NWP runs before the city's market participants reprice.

| H2P Window | % of Top 20 Winners | Why |
|------------|--------------------|----|
| 30-40h (D-1, overnight local) | 50% | Fresh NWP, market asleep in city timezone |
| 18-24h (D-1, evening local) | 20% | Placed evening before, stale market prices |
| 6-12h (D-0, morning local) | 15% | Morning obs confirming, market slow |
| 0-6h (D-0, near peak) | 15% | Late confirmation — high risk, occasional big win |

Optimal entry: **D-1 bets placed during city's overnight hours** (h2p 24-40h).
Worst entry: near peak (<6h) — market has absorbed the day's data, edge gone.
The h2p gate (INTL min 6h) correctly blocks the worst window.

**Entry timing by region (preliminary, needs 30+ days to confirm):**
- US cities: best at 0-4 ET (overnight, fresh NWP cycle from 00Z/06Z runs)
- Europe: best during US overnight = Europe morning (6-9 local)
- APAC: best during US afternoon = APAC overnight (0-4 local)
- This pattern follows NWP model update cycles (GFS 00/06/12/18Z, ECMWF 00/12Z)

**D-0 vs D-1 signal quality (2026-03-23 analysis, 6 dates):**
At equal sizing, D-1 has 12x the ROI and 10x the expectancy of D-0.

| Lead | ROI | Expectancy | Notes |
|------|-----|------------|-------|
| D-0 | +1.5% | $0.83/trade | XGB-INTL D-0 is -1.4% ROI (negative edge) |
| D-1 | +18.4% | $8.66/trade | Strong edge, market hasn't fully priced forecast |

OLS-US D-0 is still profitable (+75% ROI). The drag is XGB-INTL D-0 (-1.4%).
Consider: kill XGB-INTL D-0, keep OLS-US D-0 + all D-1. Needs 10+ resolved dates to confirm.
Currently monitoring — do not change until #34 validation provides more data.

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

### Phase 3: Live Trading Pilot (March 15) ✅
- $3,000 bankroll with full compounding (ahead of original April timeline)
- D-0 + D-1 signals, all 20 cities (Hong Kong excluded)
- Builder API + Relayer for gasless execution and redemption
- Dry-run continues in parallel at $10K for comparison
- Same tier policy, city allocations, and exit strategy as dry-run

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

Items flagged for review once we have sufficient sample size (currently 8 trading days, 233 resolved orders).

### Expensive Tier (>50¢) ROI
- **Current**: 96 orders, 78% win rate, **2.9% ROI**, profit factor 1.16
- **Compare**: Lotto 96% ROI (PF 2.03), Core 103% ROI (PF 2.66)
- **Note**: Acts as hedge — steady wins reduce variance. D-1 expensive NOs are profitable.
- **Action at 30 days**: If ROI < 5% and PF < 1.3, reduce expensive tier sizing or raise edge threshold.

### Atlanta Allocation — REDUCED (2026-03-15)
- **Action taken**: Allocation halved from 2% → 1%, extra 1% redistributed to NYC.
- **Current**: 34 trades, 32% win, -$3,308 P&L, -52% ROI. Bad at both D-0 (24% win) and D-1 (40% win).
- **Backtest hit rate**: 34.7% — below random for 2°F buckets. Model accuracy problem.
- **Action at 30 days**: If hit rate still < 40% and ROI negative, disable entirely.

### D-1 Edge Threshold — RAISED (2026-03-15)
- **Action taken**: D-1 min edge raised from 3% → 8%.
- **Reason**: D-1 net P&L was -$2,144 (PF 0.82). D-1 lotto was 0% win rate (-$3,206). D-1 core 16% win.
- **D-1 expensive NOs (76% win, +$351)** still pass — 8% filters out losing lottos/core.
- D-2 raised from 2% → 5% (unproven lead time).

### Kelly Cap for Overconfident Edge (20%+) — PENDING DATA
- **Observation** (2026-03-25, 86 closed): 20%+ edge signals deploy 54% of capital ($14K) but PF is only 2.92. The 10-20% edge bucket deploys 40% at PF 6.47 — twice the profit efficiency. Half-Kelly on a 30% edge sizes 2-3x bigger than a 10% edge signal.
- **Proposed fix**: Cap effective edge at 15% for Kelly computation (even when model says 30%). Sizing flattens across the 10%+ range — model can still generate the signal, we just don't let it bet proportionally more when it claims extreme edges, because those edges are inflated.
- **Status**: Awaiting more data. Need 30+ days of V2 data to confirm the pattern is structural, not a Mar 24 cold-bias anomaly. Re-assess when resolved orders > 300.
- **Action at 300 resolved**: If 20%+ PF < 10-20% PF consistently, implement `KELLY_EDGE_CAP = 0.15` in signal_engine.py sizing.

### Lotto Sizing Calibration
- **Current**: 69 orders, 2.9% win rate, 96.4% ROI (PF 2.03), 67.9x win/loss ratio
- **Thesis**: Asymmetric risk/reward — market underprices temperature tail risk. This IS the edge.
- **Action at 200+ lotto orders**: Validate win rate stabilization, check Kelly-optimal sizing at current bankroll.

### International D-0 Performance — MIN EDGE RAISED (2026-03-16)
- **Action taken**: International D-0 min edge raised from 5% → 12% (`INTL_EDGE_BY_LEAD` in autoexec.py).
- **Reason**: 26% win rate across all international D-0, -$3,597 P&L. 1°C bucket granularity + model overconfidence at low edges.
- **Simulation**: 12% threshold filters to 14 D-0 signals (vs ~50+ raw); 15% would filter to 7. 12% chosen as balance.
- **D-1 unchanged at 8%**: International D-1 is profitable (+$2,933).
- **Winners**: London (+$1,036), Wellington (+$3,071), Munich (+$56).
- **Losers**: Buenos Aires (-$1,580, now T4), Tel Aviv (-$735), Sao Paulo (-$703), Ankara (-$640).
- **Action at 30 days**: If international D-0 win rate improves above 40%, consider lowering threshold to 10%.

### Compounding Decision
- **Current**: Fixed $10K bankroll, no reinvestment
- **Simulation (8 days)**: Full compound $71K, 50% reinvest $52K, D-0 only compound $85K (best Sharpe 25.88)
- **Action at 30 days**: If non-lotto PF > 2.0 and max drawdown < 10%, consider 50% reinvestment as first step.

## Live Trading Pilot (Started March 15)

Production pilot running alongside dry-run. V1 autoexec handles both modes in the same scheduler loop.

| Parameter | Value |
|-----------|-------|
| Starting bankroll | $3,000 (`LIVE_BANKROLL_START`) |
| Compounding | Full — effective bankroll = min(wallet USDC, start + realized P&L) |
| Max lead | D-0 + D-1 only (24h, `LIVE_MAX_LEAD_HOURS=24`) |
| Excluded cities | Hong Kong (no live market) |
| Max exposure | 80% of effective equity |
| Daily loss cap | 8% of effective equity (dynamic, recalculated each cycle) |
| City allocations | Same as dry-run (`CITY_ALLOCATIONS`) |
| Signals per city | Same tier policy as dry-run |

**Execution path**: Builder API + Relayer for gasless order placement and redemption through proxy/Safe wallet. Credentials resolved via 3-layer lookup (env var, .env, macOS Keychain).

**Spread tracking**: `spread_log` table records bid/ask at order time. `fills.py` computes actual slippage (fill price vs mid) and writes back to `spread_log`.

**Redemption**: `trading/redeem.py` detects resolved winning positions, batches CTF `redeemPositions()` calls through Polymarket Relayer. Wired into autoexec live loop (runs after fill/resolution checks each cycle). Tracked in `redemption_log` table.

**Equity tracking**: `trading/equity.py` computes effective bankroll each cycle from wallet USDC balance + realized P&L. Logged to `live_equity_log` table. Dashboard shows equity curve.

**Isolation**: Live and dry orders coexist in `order_log` — dry orders have `status='dry_run'`, live orders have `status='placed'`/`'filled'`. `TradeConfig` dataclass in `autoexec.py` gives each mode its own bankroll, lead filter, budget, and loss cap.

**Scheduler**: `run_auto_execute_live()` gated by `LIVE_MODE=true` env var. Launchd plist sets this. Runs every 30 min alongside dry-run cycle.

---

## Key Dates

| Date | Milestone |
|------|-----------|
| Mar 12 | 21 cities enabled, tier policy active, δ calibrated for NYC ✅ |
| Mar 15 | Dashboard rebuilt, exit strategy analysis, model improvements ✅ |
| Mar 15 | V1/V2 validated (coefs match), intraday narrowing added to V2, D-1 threshold raised, Atlanta reduced, spot-check tool, compounding dashboard ✅ |
| Mar 15 | Live trading pilot launched: $3K bankroll, compounding, Builder API + Relayer, D-0/D-1 only ✅ |
| Mar 16 | Edge hardening: intl D-0 min edge 12%, Buenos Aires→T4, Dallas→T1, live tracker safety fixes ✅ |
| Mar 16 | Timezone audit (14 bugs fixed), XGBoost Model B, D-0 freshness fix, global 3% min edge, App Nap prevention ✅ |
| ~Mar 18 | V2 Phase 1 validation complete (#25, with intraday) |
| ~Mar 20 | V2 Phase 2: async collectors + smart polling (#26-29) |
| ~Apr 8 | 30 trading days — review watchlist items (expensive tier, Atlanta, compounding) |
| ~Apr 14 | V2 Phase 3: OMS + execution layer (#30-34) |
| ~Apr 21 | Go-live decision |
