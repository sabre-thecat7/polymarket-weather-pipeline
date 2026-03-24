# Kalshi Weather Market Integration — Design Document

> Status: PLANNING
> Created: 2026-03-24
> Depends on: V2 dry-run validation (#34), go-live stable on Polymarket
> Target: Start API integration Apr 7, dry-run Apr 14, cross-market analysis Apr 21

---

## 1. Overview

Kalshi is a CFTC-regulated exchange with 44 weather cities (29 US + 15 INTL).
14 cities overlap with Polymarket. Same NWP models work — different resolution source (NWS CLI vs WU).

**Value proposition:**
- **Cross-market arbitrage**: same city, different exchange prices → trade the spread
- **More cities**: 30 Kalshi-only cities (20 US cities we don't have)
- **Maker rebates**: 75% fee discount for limit orders (aligns with our limit order strategy)
- **USD settlement**: no USDC conversion needed

---

## 2. Architecture

### What's Reusable (no changes needed)

| Component | Notes |
|---|---|
| NWP collectors | Same weather data, same models |
| OLS model core | Same math, different training target |
| XGB model core | Same features, different training target |
| Signal engine | Exchange-agnostic (takes model output + market prices) |
| Risk management | Same budget/position limits |
| Trailing TP | Same price-based exit strategy |
| Dashboard framework | Add Kalshi tab |

### What Needs Exchange-Specific Code

| Component | Kalshi-Specific | Effort |
|---|---|---|
| **Market collector** | Kalshi API `GET /events` + `GET /markets` → discover weather contracts | 1 day |
| **Price feed** | Kalshi WebSocket (orderbook + trades) → Redis `pm:prices:kalshi:{token}` | 1 day |
| **Order execution** | RSA-PSS auth, `POST /orders`, different order format | 1 day |
| **Resolution collector** | NWS CLI API → `nws_daily` table (parallel to `wu_daily`) | 1 day |
| **Model training target** | Train against NWS CLI temps (not WU) for Kalshi cities | 4 hours |
| **Bucket mapping** | 6 fixed brackets → map to model bucket probabilities | 2 hours |
| **Exchange adapter** | `KalshiExchange` implementing `Exchange` ABC | 4 hours |

**Total effort: ~5 days**

### Exchange Abstraction

```
Signal Engine (exchange-agnostic)
  │
  ├─ Polymarket path:
  │   Model trained on WU temps → signal → PolymarketExchange → CLOB order
  │
  └─ Kalshi path:
      Model trained on NWS CLI temps → signal → KalshiExchange → Kalshi order

Both paths share: NWP forecasts, OLS/XGB models, risk gate, position manager
Difference: resolution source, market prices, order format, auth
```

---

## 3. Kalshi API Details

### Authentication
- RSA-PSS signed requests (not simple API key)
- Sign: `timestamp + method + path` with private key PEM
- Key ID + signature in headers
- Demo env available for paper trading: `https://demo-api.kalshi.co/trade-api/v2`

### Key Endpoints

| Endpoint | Method | Purpose |
|---|---|---|
| `/events` | GET | List weather events (filter by series_ticker) |
| `/markets` | GET | List markets within event (brackets/buckets) |
| `/markets/{ticker}/orderbook` | GET | Order book depth |
| `/portfolio/orders` | POST | Place order |
| `/portfolio/positions` | GET | Current positions |
| `/portfolio/settlements` | GET | Resolved positions |

### WebSocket
- `wss://api.elections.kalshi.com/trade-api/ws/v2`
- Channels: orderbook updates, trade feed, portfolio updates
- Auth required (same RSA-PSS)

### Rate Limits
- Basic: 20 reads + 10 writes per second
- Advanced (free): 30/30
- Premier (apply): 100/100

### Fees
- Taker: `ceil(0.07 × contracts × price × (1-price))` → max ~1.75¢ at 50¢
- Maker: `ceil(0.0175 × contracts × price × (1-price))` → 75% discount
- At 10¢ lotto: ~0.63¢ taker, ~0.16¢ maker
- **Maker fee is negligible** — aligns perfectly with our limit order strategy

---

## 4. Resolution: NWS CLI vs WU

| | NWS CLI (Kalshi) | WU (Polymarket) |
|---|---|---|
| Source | NWS Climatological Report | Weather Underground API |
| Station | City-specific (e.g., Central Park KNYC for NYC) | Airport (e.g., KLGA for NYC) |
| Timing | Published next morning by local NWS office | Updated hourly, ~45 min lag |
| API | `api.weather.gov/products/types/CLI` | `api.weather.com/v1/location` |
| Difference | Can vary 1-2°F from WU (different station, rounding) | — |

**Impact**: Need separate model training targets. An OLS model trained on WU temps
may misprice Kalshi markets because NWS CLI reports from a different station.
Must backfill NWS CLI historical data and train Kalshi-specific models.

---

## 5. Cross-Market Arbitrage

### When Prices Diverge

Same city, same date, same weather — but different prices on Polymarket vs Kalshi.
If our model says P(48-49°F NYC) = 15%, Polymarket says 12%, Kalshi says 10%:
- **Polymarket edge**: 3% → trade on Polymarket
- **Kalshi edge**: 5% → trade on Kalshi (bigger edge)
- **Arb**: if prices diverge enough, buy on one, sell on other

### Arb Constraints
- Different resolution sources (WU vs NWS CLI) → not pure arb (outcomes can differ by 1-2°F)
- Different bucket boundaries (Kalshi 6 fixed vs Polymarket variable)
- Settlement timing differs
- True arb only on buckets where WU and NWS CLI agree (center buckets, not edges)

### Strategy
1. Compute edge against both exchanges independently
2. Route to the exchange with higher edge (after fees)
3. Flag potential arb when same bucket has edge on both exchanges in opposite directions
4. Track resolution disagreements (WU vs NWS CLI) to quantify arb risk

---

## 6. City Overlap & Expansion

### 14 Overlapping Cities (day 1)

NYC, Chicago, Miami, Atlanta, Seattle, Dallas, London, Tokyo, Seoul,
Buenos Aires, Singapore, Toronto, Sao Paulo, Munich

### Kalshi-Only US Cities (phase 2)

Austin, Boston, Charlotte, Denver, Detroit, Houston, Jacksonville, Las Vegas,
Los Angeles, Minneapolis, Nashville, New Orleans, Oklahoma City, Philadelphia,
Phoenix, San Antonio, San Francisco, Tampa, Washington DC, Aurora

*Note: Austin, Denver, Houston, LA, SF already in our system (Polymarket new cities).*

### ALL 21 Polymarket Cities Are on Kalshi

Ankara, Hong Kong, Lucknow, Paris, Shanghai, Tel Aviv, Wellington — all available.
Full portfolio can trade on both exchanges.

---

## 7. Implementation Plan

### Phase 1: API Integration (Apr 7-10)
- [ ] Set up RSA-PSS auth with demo env
- [ ] Build `KalshiExchange` adapter (market discovery, order book, order placement)
- [ ] Build NWS CLI collector (daily, backfill historical)
- [ ] Bucket mapping (6 Kalshi brackets → model probabilities)

### Phase 2: Dry-Run (Apr 10-14)
- [ ] Kalshi dry-run alongside Polymarket (same signal engine, two exchange paths)
- [ ] Compare: edge quality on overlapping cities (which exchange is more mispriced?)
- [ ] Track: slippage on Kalshi books (are they thinner or thicker than Polymarket?)
- [ ] Track: NWS CLI vs WU resolution disagreements

### Phase 3: Cross-Market Analysis (Apr 14-21)
- [ ] Price divergence analysis on 14 overlapping cities
- [ ] Arb opportunity sizing (frequency, magnitude, risk)
- [ ] Decide: trade Kalshi standalone, or route to best exchange, or arb?

### Phase 4: Kalshi Go-Live (Apr 21+)
- [ ] Fund Kalshi account
- [ ] Start with 5 highest-edge cities at small size
- [ ] Use maker orders exclusively (75% fee discount + limit order strategy)

---

## 8. Open Questions

1. **RSA key management**: Where to store Kalshi private key? Keychain like Polymarket creds?
2. **Position limits**: Kalshi caps at $25K/event. Does this constrain us?
3. **DST handling**: Kalshi measures "Local Standard Time" — need to verify our timezone handling matches
4. **Demo env**: Should we prototype on demo first? (No real money, but API behavior may differ)
5. **NWS CLI backfill**: How far back can we get historical CLI data? Need 90+ days for model training.
6. **Bucket mapping**: Kalshi has 6 brackets vs Polymarket's ~9. Our model outputs probabilities for each — just sum/split as needed?
