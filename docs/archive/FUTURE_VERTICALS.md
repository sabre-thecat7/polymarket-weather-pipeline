# Future Verticals — Prediction Market Expansion Plan

> **Status**: Planning. Current focus: weather on Polymarket (live) + Kalshi (next).
> **Last updated**: 2026-03-29
> **Principle**: Build models first, trade later. Models are cheap, edge is expensive to find later.

---

## Current State

- **Active**: Weather on Polymarket (37 cities, V2 dry-run, +$1,039 / 7 days)
- **Next**: Kalshi weather integration (#72 in TODO, design doc exists)
- **After**: Hyperliquid prediction markets (when launched)
- **Infrastructure**: Market-agnostic below the model layer (OMS, risk gate, trailing TP, ExitMonitor, execution algos)

## Architecture Leverage

What transfers to every new vertical (zero rebuild):

```
Data Collectors (pluggable per vertical)     ← NEW per vertical
    |
Model Layer (OLS, XGB, or domain-specific)   ← NEW per vertical
    |
Signal Engine (edge, bucket probs, sizing)   ← REUSE (config-driven)
    |
OMS (state machine, dedup, risk gate)        ← REUSE
    |
Execution (4 algos, slippage routing)        ← REUSE
    |
Position Manager (trailing TP, resolution)   ← REUSE
    |
ExitMonitor (real-time WebSocket)            ← REUSE
    |
Exchange Adapters (Poly, Kalshi, HL)         ← REUSE per exchange
```

Adding a new vertical = new collectors + new model. That's ~20% of the codebase.
Adding a new exchange = new adapter. That's ~5% of the codebase.

---

## Pre-Build Playbook

For any vertical we want to be ready for before the market matures:

### Phase 1: Data Collection (cost: $0, time: 1-2 days)
- Set up collectors for public data sources (APIs, scrapers)
- Store in SQLite alongside existing data
- Run on the V2 scheduler (same launchd infrastructure)
- Target: 90+ days of history before trading

### Phase 2: Model Development (cost: $0, time: 1-2 weeks)
- OLS baseline (same framework as weather)
- Walk-forward backtest on historical data
- Key question: can we predict better than naive/consensus?
- If yes: proceed to Phase 3. If no: park and revisit when more data.

### Phase 3: Shadow Mode (cost: $0, requires market to exist)
- Generate signals, log to DB, don't trade
- Compare predictions vs market prices → measure edge
- Run for 14+ days to establish statistical significance
- Same shadow infrastructure as XGB/conformal (v2_signals.variant column)

### Phase 4: Live Trading (cost: capital at risk)
- Same OMS, risk gate, trailing TP — plug in via Model Registry
- Start at T4 allocation (2%), scale with validated edge
- Per-vertical risk isolation (separate budget, loss caps)
- 30-day evaluation before scaling

---

## Tier 1: Weather-Adjacent (our existing data moat)

### Energy Prices (oil, gas, power)
- **Edge**: Temperature drives energy demand. We already predict temperature.
- **Data**: EIA API (weekly inventory), NOAA degree-day forecasts, power grid demand
- **Model**: Temperature forecast → heating/cooling degree days → demand → price impact
- **Markets**: Kalshi has crude oil range markets. More coming.
- **Effort**: 2-3 weeks (add demand model on top of existing weather)
- **Pre-build**: Phase 1 (collect EIA + degree-day data now)

### Agricultural Commodities
- **Edge**: Weather → crop yields. Frost/heat events destroy crops.
- **Data**: USDA crop progress, NOAA growing degree days, soil moisture (ERA5)
- **Model**: Weather anomaly at key growth stages → yield impact → price
- **Markets**: Limited on prediction markets today. Growing.
- **Effort**: 3-4 weeks
- **Pre-build**: Phase 1 (collect USDA data, we already have weather)

### Flight Delays
- **Edge**: We have METAR data for 47 airports. Weather is #1 cause of delays.
- **Data**: FAA ASPM (Airport System Performance Metrics), our existing METAR
- **Model**: Ceiling + visibility + wind + precip → delay probability
- **Markets**: Doesn't exist yet. Clear consumer demand.
- **Effort**: 1-2 weeks (most data already collected)
- **Pre-build**: Phase 2 (build model on existing METAR data)

---

## Tier 2: Economic Data (quantitative, public data)

### Housing Prices
- **Edge**: Slow-moving (monthly), data-rich, regional variation (like weather cities)
- **Data**: Zillow API (weekly), Case-Shiller (monthly), FRED (mortgage rates, permits, starts)
- **Model**: Regional ensemble — mortgage rates + inventory + employment + permits → price direction
- **Analogy**: Same as weather cities. "Will Miami home prices rise >2%?" = bucket prediction.
- **Markets**: Some on Polymarket, Kalshi exploring.
- **Effort**: 3-4 weeks
- **Pre-build**: Phase 1 (collect Zillow + FRED now — free APIs, years of history)

### Inflation / CPI
- **Edge**: Leading indicators (gas prices, rent indices, used cars) update before CPI release
- **Data**: BLS (historical), Truflation (real-time), Cleveland Fed Nowcast, gas prices (AAA)
- **Model**: Nowcast ensemble → CPI bucket prediction
- **Markets**: Kalshi has live CPI markets.
- **Effort**: 4-6 weeks
- **Pre-build**: Phase 1 (collect Truflation, gas prices, Cleveland Fed Nowcast)

### Jobs (Non-Farm Payrolls)
- **Edge**: Weekly initial claims, ADP, Indeed job postings lead NFP by days
- **Data**: BLS, ADP, Indeed Hiring Lab, conference board
- **Model**: Leading indicators → NFP range prediction
- **Markets**: Kalshi has live NFP markets.
- **Effort**: 4-6 weeks
- **Pre-build**: Phase 1 (collect ADP + Indeed data)

### Fed Rate Decisions
- **Edge**: Fed funds futures + dot plot analysis + speech NLP
- **Data**: CME FedWatch, FRED, Fed speeches
- **Model**: Futures-implied probability vs prediction market price
- **Markets**: Kalshi + Polymarket both have rate decision markets
- **Effort**: 2-3 weeks (data is clean, model is simpler)
- **Pre-build**: Phase 1 (collect CME FedWatch data)

---

## Tier 3: High Volume (needs separate model expertise)

### Crypto Price Ranges
- **Edge**: On-chain flow, exchange order book imbalance, volatility models
- **Data**: CoinGecko/CoinMarketCap, Glassnode, exchange APIs
- **Model**: Volatility regime → range prediction
- **Markets**: $2-10M/day on Polymarket. Highest volume.
- **Effort**: 6-8 weeks (domain-specific model)
- **Risk**: Crowded — quant firms already active
- **Pre-build**: Phase 1 (collect on-chain + exchange data)

### Sports
- **Edge**: Statistical models, injury data, real-time game state
- **Data**: ESPN API, injury reports, historical stats
- **Model**: Sport-specific (baseball models differ from basketball)
- **Markets**: $5-20M/day. Largest volume on prediction markets.
- **Effort**: 6-8 weeks per sport
- **Risk**: Most competitive vertical. DraftKings/FanDuel sophisticates.
- **Pre-build**: Phase 2 (build models on historical data now)

---

## Revenue Projections by Vertical Stack

### At $25K Total Bankroll

| Stack | Verticals | Monthly (base) | Annual |
|-------|-----------|----------------|--------|
| Weather only (Poly) | 1 | $4,000 | $48K |
| Weather (Poly + Kalshi) | 1 × 2 exchanges | $8,000 | $97K |
| Weather + Energy | 2 × 2 exchanges | $12,000 | $144K |
| Weather + Energy + Econ | 3 × 2 exchanges | $18,000 | $216K |
| Full stack (5 verticals × 3 exchanges) | 5 × 3 | $30,000 | $360K |

### At $100K Total Bankroll

| Stack | Monthly (base) | Annual |
|-------|----------------|--------|
| Weather (3 exchanges) | $15,000 | $180K |
| + Energy | $22,000 | $264K |
| + Econ (CPI + NFP + rates) | $35,000 | $420K |
| + Crypto or Sports | $50,000 | $600K |

---

## Exchange Roadmap

| Exchange | Status | Integration Effort | Notes |
|----------|--------|-------------------|-------|
| **Polymarket** | LIVE (V2 dry-run) | Done | CLOB WebSocket, REST, neg-risk |
| **Kalshi** | DESIGN (#72) | 3-5 days | REST API, CFTC-regulated, different resolution |
| **Hyperliquid** | MONITOR | TBD | On-chain, no custody risk, perps-style |
| **Drift** | WATCH | TBD | Solana-based prediction markets |
| **Hedgehog** | WATCH | TBD | Early stage |

---

## Competitive Moat

What makes our edge durable (3-5 years before crowded):

1. **Weather domain expertise**: 37-city NWP ensemble with per-model per-lead bias correction. Nobody else is doing this at this scale on prediction markets.

2. **Multi-source resolution**: WU (Polymarket) + NWS (Kalshi) + METAR (observations). We understand all three and how they disagree.

3. **Infrastructure compound**: Every new vertical leverages the same OMS, risk gate, TP, ExitMonitor. Marginal cost of a new vertical drops with each one we add.

4. **Data collection moat**: 90+ days of NWP, ERA5, WU, METAR data already in the DB. New competitors start from zero.

5. **Operational discipline**: 9 audit rounds, 28 bugs fixed, 501 tests passing. Production-grade system, not a script.

---

## Priority Order

1. **NOW**: Weather on Polymarket — go live, validate with real money
2. **NEXT**: Kalshi weather integration (#72) — same models, second exchange
3. **Q2**: Energy prices — lowest-hanging weather-adjacent vertical
4. **Q2-Q3**: Hyperliquid (when launched) — third exchange for weather
5. **Q3**: Economic data (CPI/NFP/rates on Kalshi) — Phase 1 data collection starts now
6. **Q3-Q4**: Housing — Phase 1 data collection starts now
7. **Q4+**: Sports/crypto — only if prediction market volume justifies

The order optimizes for: leverage existing infrastructure > proven edge > market liquidity.
