# Trading Strategy Plan — March 2026

## Current Stage: Online Validation (Dry-Run)

All 6 US cities enabled for dry-run signal generation. AUTOEXEC_MODE=dry.
Collecting live market snapshots every 30 minutes for future real-price backtesting.

---

## Phase 1: Data Collection & Validation (Now → Late March)

**Goal**: Accumulate 2-3 weeks of market snapshot data for real-price backtesting.

**Actions**:
- Scheduler running: NWP forecasts (every 90 min), ensembles (every 6 hr), station obs (every 90 min), market snapshots (every 30 min)
- Monitor dry-run signals daily via Streamlit dashboard (`streamlit run dashboard.py`)
- Run `python -m scripts.backfill_market_history` weekly to capture newly resolved events before Gamma API purges them
- Review backtest dashboard (`streamlit run dashboard_backtest.py`) for model degradation

**Key metrics to watch**:
- D-0 hit rate should stay >50%
- MAE should stay <1.5°F on D-0
- Bias should stay within ±0.5°F

## Phase 2: Real-Price Backtest (Late March)

**Goal**: Validate model edge against actual Polymarket prices, not climatological proxy.

**Actions**:
- Build price-path backtest using accumulated market_snapshots data
- Compute real edge: model probability vs market-implied probability at time of signal
- Simulate TP/SL exits using actual intraday price movements
- Validate that simulated P&L is positive after accounting for bid-ask spread

**Go/No-Go criteria**:
- Model probability beats market price on >55% of trades
- Simulated ROI >20% after spreads
- Max drawdown <30% of bankroll

## Phase 3: Paper Trading → Live (Early April)

**Goal**: Transition from dry-run to live execution.

**Actions**:
- AUTOEXEC_MODE=live with $100 initial bankroll
- Start with D-0 signals only (highest accuracy)
- Add D-1 after 1 week if D-0 performance confirmed
- Keep D-2/D-3 off until late April

---

## Signal Prioritization

| Priority | Lead | Min Edge | Entry Condition |
|----------|------|----------|----------------|
| 1 (Primary) | D-0 | 8% | Always trade if edge met |
| 2 (Secondary) | D-1 | 8% | Trade if spread < 8°F |
| 3 (Selective) | D-2 | 10% | Only high-confidence (top_prob > 40%) |
| 4 (Rare) | D-3 | 15% | Only extreme mispricing |

## City Allocation

Based on backtest ROI and model accuracy:

| Tier | Cities | Bankroll Weight | Rationale |
|------|--------|----------------|-----------|
| Heavy | Dallas, Seattle | 25% each | Highest ROI, strong model fit |
| Standard | Chicago, NYC, Atlanta | 15% each | Good edge, higher volume |
| Light | Miami | 5% | Tight buckets, low edge |

## Position Sizing

- **Quarter-Kelly** with tier caps (unchanged)
- **Spread adjustment**: When ensemble spread > 8°F, cut size by 50%
- **Streak protection**: 3 consecutive SLs → 1 hour pause (existing)
- **Daily loss cap**: -$10 → stop for the day (existing)

## Exit Strategy

Core design is NOT hold-to-resolution. Active management:

| Exit Type | Trigger | Action |
|-----------|---------|--------|
| Take Profit | 60% of edge captured | Sell 75%, keep 25% runners |
| Stop Loss | 50% entry loss | Full exit |
| Trailing Stop | New high after +5¢ | Move SL to breakeven, trail at 5-10¢ |
| Time Exit | D-0 morning if not triggered | Close at market open price |

## YES vs NO Trade Mix

| Type | Expected Win Rate | Expected ROI | Role |
|------|------------------|-------------|------|
| YES | ~27% | High (+200%+) | Alpha generator, asymmetric payoff |
| NO | ~95%+ | Low (+5-10%) | Portfolio stabilizer, steady grind |

Target mix: ~35% YES / ~65% NO by trade count, roughly equal by dollar exposure.

---

## Risk Monitoring Checklist (Daily)

- [ ] Check pipeline health: `python -m scripts.health_check`
- [ ] Review dashboard for stale collectors
- [ ] Check model bias drift (rolling 7-day bias per city)
- [ ] Review open positions and P&L
- [ ] Check if ensemble spread is elevated (>8°F for any city)
- [ ] Run `python -m trading.executor --monitor` for TP/SL/trailing checks

## Key Dates

| Date | Milestone |
|------|-----------|
| Mar 10 | Dry-run enabled for all US cities |
| ~Mar 25 | Enough snapshot data for real-price backtest |
| ~Mar 28 | δ calibration reaches N≥30 (ensemble spread tuning) |
| ~Apr 1 | Go-live decision based on real-price backtest results |
| ~Apr 15 | Add D-1 signals if D-0 validated |
| ~May 1 | Consider international city expansion |
