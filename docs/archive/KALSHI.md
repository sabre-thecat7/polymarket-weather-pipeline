# Kalshi Expansion Plan

> Status: Research phase | Target: After V2 go-live

## Exchange Overview

- **CFTC-regulated** designated contract market (DCM), USD-settled, KYC required
- **API**: REST (`https://api.elections.kalshi.com/trade-api/v2`) + WebSocket (`wss://...`)
- **Auth**: RSA-PSS signed requests (Key ID + private key PEM, sign timestamp+method+path)
- **Demo env**: `https://demo-api.kalshi.co/trade-api/v2` (paper trading available)
- **Rate limits**: Basic 20r/10w per sec, Advanced 30/30 (apply free), Premier 100/100
- **FIX 4.4** supported for low-latency institutional use

## Weather Contracts

- **44 cities**: 29 US + 15 international
- **6 brackets per event**: 4 × 2°F center brackets + 2 edge brackets (below X, above Y)
- **Ticker format**: `KXHIGHNY-26MAR15-B45` (series + date + bracket)
- **Series tickers**: `KXHIGHNY` (NYC), `KXHIGHCHI` (Chicago), `KXHIGHMIA` (Miami), etc.
- **Resolution**: NWS Climatological Report (CLI) — NOT Weather Underground
- **Measurement window**: 12:00 AM - 11:59 PM Local Standard Time (shifts during DST)

## City Overlap

**All 21 Polymarket cities are on Kalshi.** Plus 23 additional cities:

| Category | Cities |
|----------|--------|
| **Both exchanges (21)** | NYC, Chicago, Miami, Atlanta, Seattle, Dallas, London, Tokyo, Seoul, Buenos Aires, Singapore, Toronto, Sao Paulo, Munich, Ankara, Hong Kong, Lucknow, Paris, Shanghai, Tel Aviv, Wellington |
| **Kalshi only — US (20)** | Austin, Boston, Charlotte, Denver, Detroit, Houston, Jacksonville, Las Vegas, Los Angeles, Minneapolis, Nashville, New Orleans, Oklahoma City, Philadelphia, Phoenix, San Antonio, San Francisco, Tampa, Washington DC, Aurora |

## Fees

| | Taker | Maker |
|---|---|---|
| **Formula** | `roundup(0.07 × C × P × (1-P))` | `roundup(0.0175 × C × P × (1-P))` |
| **At 5¢ (lotto)** | ~0.33¢ | ~0.08¢ |
| **At 10¢** | ~0.63¢ | ~0.16¢ |
| **At 50¢ (max)** | ~1.75¢ | ~0.44¢ |

- **Settlement**: free
- **Interest**: 4% on deposited funds (advantage over Polymarket)
- Maker fee is 75% less — limit orders strongly incentivized

## Key Differences from Polymarket

| | Kalshi | Polymarket |
|---|---|---|
| Resolution | NWS CLI | Weather Underground |
| Fees | Yes (taker/maker) | None |
| Currency | USD | USDC |
| Brackets | 6 fixed | Variable (typically 9) |
| Auth | RSA-PSS signed | Open API |
| Min order | 1 contract | 5 shares |
| Position limit | $25K/event | None |
| US legal | Yes (CFTC regulated) | Restricted |

## Critical: Resolution Source Difference

**Kalshi resolves off NWS CLI. Polymarket resolves off Weather Underground.**

- NYC: Kalshi uses Central Park (KNYC), Polymarket uses LaGuardia (KLGA)
- WU and NWS disagree by >2°F on ~17% of US city-dates
- Need separate NWS-trained models for Kalshi
- When WU and NWS disagree → potential cross-exchange arbitrage

### NWS CLI Details
- Published daily by local NWS forecast offices (next morning)
- Available via NWS API: `api.weather.gov/products/types/CLI`
- Historical data via NCEI (National Centers for Environmental Information)
- Need to build NWS CLI collector and backfill historical data for model training

## Architecture Plan

### What's reusable (no changes needed)
- NWP collectors (same weather data feeds)
- Bayesian model core (same math, different training target)
- Signal generation logic (same edge calculation)
- Risk management framework (Kelly, per-city budgets, daily loss cap)

### What needs exchange-specific code
- Market data adapter (Kalshi API vs Gamma API)
- Order execution (RSA-PSS auth, different order format)
- Resolution tracking (NWS CLI collector vs WU collector)
- Model training target (NWS observed temps vs WU temps)
- Bucket mapping (6 brackets vs variable 9)

### Architecture pattern: Exchange abstraction layer

```
Exchange (interface)
├── get_markets(city, date) → list of brackets with prices
├── get_orderbook(ticker) → bids/asks
├── place_order(ticker, side, price, size) → order_id
├── get_positions() → open positions
└── get_resolution(city, date) → actual temp + source

PolymarketExchange (implements Exchange)
├── Uses Gamma API + CLOB websocket
├── Resolves via WU API
└── Variable bracket count

KalshiExchange (implements Exchange)
├── Uses Kalshi REST + WebSocket
├── Resolves via NWS CLI
└── Fixed 6 brackets
```

Signal engine becomes exchange-agnostic: takes model output + market prices from any exchange.

## Implementation Phases

### Phase 1: Data Collection & Research
- [ ] Build NWS CLI collector (daily scrape from `api.weather.gov`)
- [ ] Backfill NWS CLI historical data (90+ days, all overlapping cities)
- [ ] Compare NWS vs WU temps — quantify disagreement frequency and magnitude
- [ ] Sign up for Kalshi, get API key, test demo environment
- [ ] Pull Kalshi market data — understand bracket structure, liquidity, spreads

### Phase 2: Model Training
- [ ] Train NWS-calibrated models (same architecture, different training target)
- [ ] Walk-forward backtest NWS-trained models
- [ ] Compare hit rates: WU-trained (Polymarket) vs NWS-trained (Kalshi)
- [ ] Identify cities where NWS models have stronger/weaker edge

### Phase 3: Exchange Abstraction
- [ ] Build `Exchange` interface
- [ ] Implement `KalshiExchange` (auth, market data, order placement)
- [ ] Wire signal engine to support multiple exchanges per city
- [ ] Dry-run on Kalshi demo environment

### Phase 4: Dual-Exchange Trading
- [ ] Deploy Kalshi dry-run alongside Polymarket
- [ ] Monitor for cross-exchange arbitrage opportunities
- [ ] Validate P&L independently on each exchange
- [ ] Go live on Kalshi (start with highest-edge overlapping cities)

## Timeline

Kalshi integration happens AFTER V2 go-live (Wave 9, ~Apr 21). Estimated:
- Phase 1: 1 week (data collection)
- Phase 2: 1 week (model training)
- Phase 3: 1-2 weeks (exchange abstraction)
- Phase 4: 2 weeks (dual dry-run validation)

Target Kalshi live: ~May 25
