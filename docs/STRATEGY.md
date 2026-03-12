# Trading Strategy Plan — March 2026 (Updated)

## Current Stage: Online Validation (Dry-Run) — 18 Cities Active

All 18 cities enabled for dry-run signal generation. AUTOEXEC_MODE=dry.
$10,000 bankroll. Collecting live market snapshots every 3 minutes.
HRRR morning play integrated into autoexec (8am-1pm ET, D-0 only).
D-0 fast loop runs every 5 min (live tracker confirmed outcomes).
Regional NWP models added for 6 international cities.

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

## Signal Prioritization

| Priority | Lead | Min Edge | Entry Condition |
|----------|------|----------|----------------|
| 1 (Live Tracker) | D-0 | 1%+ | Confirmed by station obs, every 5 min, all cities with obs |
| 2 (HRRR Morning) | D-0 | 3% | 8am-1pm ET, tiered confidence, all cities |
| 3 (Primary) | D-0 | 8% | Always trade if edge met |
| 4 (Secondary) | D-1 | 5% | Trade if spread < 8°F |
| 5 (Selective) | D-2 | 3% | Primary entry point, max mispricing |
| 6 (Rare) | D-3 | — | Not currently traded |

## HRRR Morning Play (D-0 Alpha Strategy)

Exploits HRRR 12z model release (~10am ET) before markets adjust.

| Tier | Min Confidence | Max Entry Price | Max Size |
|------|---------------|----------------|----------|
| ULTRA | ≥90% | 60¢ | $500 |
| HIGH | 70-90% | 40¢ | $400 |
| MEDIUM | 60-70% | 30¢ | $300 |
| LOW | 50-60% | 20¢ | $200 |

**Risk limits**: $1,500/day total, $500/city, 12 concurrent positions, no entries after 1pm ET.
**Skip signal** if top two buckets within 10% probability (unclear).

## Position Sizing

- **Half-Kelly** with tier caps (based on entry cost, not yes_price):
  - Lotto (cost < 10¢): max 3% bankroll ($300)
  - Core (cost 10-50¢): max 8% bankroll ($800)
  - Expensive (cost > 50¢): max 6% bankroll ($600)
- **Global budget cap**: 40% of bankroll ($4,000) per autoexec cycle across all cities
- **Spread adjustment**: When ensemble spread > 8°F, cut size by 50%

## City Allocation

### US Cities (HRRR + NBM advantage)
| Tier | Cities | D-0 MAE | D-0 R² | Edge Source |
|------|--------|---------|--------|-------------|
| Alpha | Dallas, Chicago | 0.69-0.86°F | 0.99+ | HRRR morning play |
| Strong | Miami, Atlanta, Seattle | 0.96-1.16°F | 0.93-0.97 | HRRR + ensemble |
| Standard | NYC | 1.64°F | 0.93 | Ensemble, higher vol |

### International Cities (9-10 model ensemble)
| Tier | Cities | D-0 MAE | Edge Source |
|------|--------|---------|-------------|
| Alpha | London, Paris, Lucknow | 0.35-0.47°F | Deep ensemble |
| Strong | Tel Aviv, Wellington, Ankara | 0.58-0.79°F | Stable climate |
| Standard | Toronto, Munich, Seoul, Tokyo | 0.78-0.92°F | Moderate edge |
| Monitor | Buenos Aires, Sao Paulo | 0.75-1.04°F | Higher variance |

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
| NO (main) | ~87% | +90% ROI | Portfolio backbone, steady grind |
| YES (HRRR) | ~50-70% | High (+200%+) | D-0 alpha, high conviction |
| YES (other) | ~27% | Variable | Asymmetric payoff, smaller size |

NO side dominates total P&L through volume. HRRR morning YES targets the winning bucket at D-0 with near-perfect model confidence. Non-HRRR YES trades are smaller lotto-style bets.

---

## Phases

### Phase 1: Dry-Run Validation (Now → Late March)
- All 18 cities in dry-run
- Monitor model accuracy per city, flag degradation
- Accumulate market snapshots at 3-min intervals for real-price backtest
- HRRR morning play generating dry-run orders daily (8am-1pm ET)
- D-0 fast loop (live tracker) running every 5 min for confirmed outcomes
- International hourly obs collected via Open-Meteo for live tracker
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
- Add D-1 after 2 weeks if D-0 confirmed

### Phase 4: Scale (Mid April+)
- Add D-1/D-2 signals for cities with proven edge
- Consider websocket price monitor for real-time HRRR triggers
- Evaluate increasing bankroll based on realized Sharpe ratio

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

## Key Dates

| Date | Milestone |
|------|-----------|
| Mar 10 | All 18 cities enabled, $10k bankroll, HRRR morning play active |
| ~Mar 25 | Enough snapshot data for real-price backtest |
| ~Mar 28 | δ calibration reaches N≥30 |
| ~Apr 1 | Go-live decision |
| ~Apr 15 | Add D-1 signals, international cities live |
| ~May 1 | Websocket price monitor, scale assessment |
