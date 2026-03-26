# Kalshi Weather Market Integration — Design Document

> Status: PLANNING
> Created: 2026-03-24
> Updated: 2026-03-25
> Depends on: V2 dry-run validation (#34), go-live stable on Polymarket
> Blocker: Resolution source study (Wave 1) must complete before any trading

---

## 1. Overview

Kalshi is a CFTC-regulated exchange with 44 weather cities (29 US + 15 INTL).
All 21 Polymarket cities are on Kalshi + 23 Kalshi-only cities.
Same NWP models work — different resolution source (NWS CLI vs WU).

**Why Kalshi:**
- Real limit orders (solves our slippage problem)
- Maker rebates (75% fee discount — 0.16¢ at 10¢ vs Polymarket's free but wider spreads)
- USD settlement (no crypto wallet, no gas, no CTF redemption)
- 4% interest on deposited funds
- 20 additional US cities we don't currently have

**Critical risk:** Different resolution source. NWS CLI and WU disagree by >2°F on ~17%
of US city-dates. Model trained on WU is miscalibrated for Kalshi. Resolution study is
the gate — everything else is blocked until we quantify this.

---

## 2. Kalshi API Reference

### Authentication
- **Method**: RSA-PSS signed requests
- **Sign**: `timestamp + method + path` with private key PEM
- **Headers**: Key ID + signature
- **Key storage**: macOS Keychain (same pattern as Polymarket Builder creds)
- **Demo env**: `https://demo-api.kalshi.co/trade-api/v2` (paper trading)
- **Production**: `https://api.elections.kalshi.com/trade-api/v2`
- **FIX 4.4**: available for low-latency institutional use

### REST Endpoints

| Endpoint | Method | Purpose |
|---|---|---|
| `/events` | GET | List weather events (filter by `series_ticker`) |
| `/events/{event_ticker}` | GET | Single event details |
| `/markets` | GET | List markets/brackets within event |
| `/markets/{ticker}` | GET | Single market details (price, volume, status) |
| `/markets/{ticker}/orderbook` | GET | Order book depth (bids/asks) |
| `/portfolio/orders` | POST | Place order |
| `/portfolio/orders` | GET | List open orders |
| `/portfolio/orders/{order_id}` | DELETE | Cancel order |
| `/portfolio/positions` | GET | Current positions |
| `/portfolio/settlements` | GET | Resolved positions + P&L |

### WebSocket
- **URL**: `wss://api.elections.kalshi.com/trade-api/ws/v2`
- **Channels**: orderbook_delta, trade, ticker, fill
- **Auth**: Same RSA-PSS (send auth message after connect)

### Rate Limits

| Tier | Reads/sec | Writes/sec | Cost |
|---|---|---|---|
| Basic | 20 | 10 | Free |
| Advanced | 30 | 30 | Free (apply) |
| Premier | 100 | 100 | Apply |

### Fees

| Price | Taker | Maker | Formula |
|---|---|---|---|
| 5¢ (lotto) | ~0.33¢ | ~0.08¢ | `roundup(rate × C × P × (1-P))` |
| 10¢ | ~0.63¢ | ~0.16¢ | taker rate=0.07, maker=0.0175 |
| 50¢ (max) | ~1.75¢ | ~0.44¢ | |

Settlement: free. Interest: 4% on deposited funds.

---

## 3. Weather Contract Structure

### Ticker Format
```
KXHIGHNY-26MAR25-B45
│       │  │        │
│       │  │        └── Bracket: below 45°F
│       │  └── Date: March 25, 2026
│       └── City code: NY = NYC
└── Series: KXHIGH = daily high temp
```

### Series Tickers (known)
```
KXHIGHNY (NYC), KXHIGHCHI (Chicago), KXHIGHMIA (Miami), KXHIGHATL (Atlanta),
KXHIGHSEA (Seattle), KXHIGHDAL (Dallas), KXHIGHLON (London), KXHIGHTOK (Tokyo),
KXHIGHSEO (Seoul), KXHIGHBA (Buenos Aires), KXHIGHSIN (Singapore),
KXHIGHTOR (Toronto), KXHIGHSP (Sao Paulo), KXHIGHMUN (Munich), ...
```

### Bracket Structure (6 per event)
```
Example: NYC March 25, center=50°F
  B45: below 45°F          (≤44)
  B47: 45-47°F             (45-46)
  B49: 47-49°F             (47-48)
  B51: 49-51°F             (49-50)
  B53: 51-53°F             (51-52)
  A53: above 53°F          (≥53)
```
- 4 center brackets × 2°F + 2 edge brackets (below/above)
- Center point shifts daily based on forecast
- US cities: °F, 2°F brackets (same granularity as Polymarket)
- International: °C, 1°C brackets

### Mapping to Our Model Output
Our model produces bucket probabilities for arbitrary boundaries. Kalshi's 6 brackets
are a subset — just sum our model probabilities for the matching ranges:
```python
kalshi_prob["B45"] = sum(model_probs[b] for b in our_buckets if b.hi <= 45)
kalshi_prob["B49"] = model_probs.get("47-48", 0) + model_probs.get("48-49", 0)
```

---

## 4. Resolution Source: NWS CLI vs WU

### Comparison

| | NWS CLI (Kalshi) | WU (Polymarket) |
|---|---|---|
| Source | NWS Climatological Report | Weather Underground API |
| Station | City-specific (e.g., Central Park KNYC for NYC) | Airport (e.g., KLGA for NYC) |
| Timing | Published next morning by local NWS office | Hourly updates, ~45 min lag |
| API | `api.weather.gov/products/types/CLI` | `api.weather.com/v1/location` |
| Historical | NCEI archive | Our `wu_daily` table (90+ days) |
| Divergence | **Can vary 1-2°F from WU — different station, rounding** | — |

### Known Station Pairs (overlapping cities)

| City | Kalshi (NWS CLI) | Polymarket (WU) | Expected divergence |
|---|---|---|---|
| NYC | Central Park (KNYC) | LaGuardia (KLGA) | 1-3°F (urban heat island) |
| Chicago | O'Hare (KORD) | O'Hare (KORD) | Low (same station likely) |
| Miami | Miami Intl (KMIA) | Miami Intl (KMIA) | Low |
| Dallas | DFW (KDFW) | DFW (KDFW) | Low |
| London | Heathrow (EGLL) | Heathrow (EGLL) | Low |

**NYC is the highest-risk city** — Central Park vs LaGuardia can differ by 2-3°F,
especially on calm clear days (urban heat island effect at Central Park).

### Impact on Trading

**Not a pure arbitrage.** Same weather, but different thermometers:
- Buying YES 48°F on Kalshi AND NO 48°F on Polymarket is NOT risk-free
- If NWS says 48°F and WU says 47°F → Kalshi wins, Polymarket loses
- If NWS says 47°F and WU says 48°F → opposite result
- This is **basis risk**, not arbitrage

**Cross-exchange routing IS safe** when:
- Both exchanges use the same station (most cities outside NYC)
- The actual temp is far from any bucket boundary (center of bucket)
- Our model has high confidence (tight posterior, ensemble agreement)

---

## 5. City Overlap

| Category | Count | Cities |
|---|---|---|
| **Both exchanges** | 21 | All current Polymarket cities |
| **Kalshi-only US** | 20 | Austin*, Boston, Charlotte, Denver*, Detroit, Houston*, Jacksonville, Las Vegas, Los Angeles*, Minneapolis, Nashville, New Orleans, Oklahoma City, Philadelphia, Phoenix, San Antonio, San Francisco*, Tampa, Washington DC, Aurora |
| **Total Kalshi** | 44 | 29 US + 15 INTL |

*Already in our system (Polymarket new cities added Mar 24)

---

## 6. Wave Plan

### Wave K1: Resolution Source Study (BLOCKER — 1 week)

**Goal:** Quantify WU vs NWS CLI divergence. This gates everything else.

- [ ] **NWS CLI collector** — `collectors/nws_cli_collector.py`
  - Fetch daily CLI products from `api.weather.gov/products/types/CLI`
  - Parse max temp from CLI text format
  - Store in `nws_daily` table (city, date, max_temp, station, product_id)
  - Schedule: daily 10:00 UTC (CLI published by local NWS offices each morning)

- [ ] **NWS CLI backfill** — `scripts/backfill_nws_cli.py`
  - NCEI historical archive for 90+ days
  - All 14 overlapping cities + 5 Kalshi-only cities we already collect NWP for

- [ ] **Resolution comparison** — `scripts/compare_resolution_sources.py`
  - Join `wu_daily` × `nws_daily` on city + date
  - Output: per-city divergence stats (mean delta, std, % bucket disagreements)
  - Decision matrix:
    - <1% bucket disagree → share model, route to best price
    - 1-5% disagree, systematic → shared model + NWS bias correction
    - 1-5% disagree, random → separate NWS-trained model
    - >5% disagree → fully independent pipeline

**Output:** Go/no-go decision per city for shared model vs separate model.

### Wave K2: Kalshi Market Data (1 week, can parallel K1)

**Goal:** Collect Kalshi prices, understand liquidity, map brackets.

- [ ] **Kalshi API client** — `kalshi/client.py`
  - RSA-PSS auth (key in macOS Keychain)
  - REST methods: get_events, get_markets, get_orderbook, place_order
  - Rate limit handling (20r/10w basic)
  - Demo env first, production later

- [ ] **Kalshi market collector** — `collectors/kalshi_market_collector.py`
  - Discover weather events via series_ticker
  - Fetch bracket prices every 10 min (same cadence as Polymarket snapshots)
  - Store in `market_snapshots` with `exchange='kalshi'` column
  - Or separate `kalshi_snapshots` table (cleaner isolation)

- [ ] **Bracket mapper** — `kalshi/bracket_mapper.py`
  - Map Kalshi 6-bracket tickers → our (lo, hi) boundary format
  - Parse ticker: `KXHIGHNY-26MAR25-B45` → city=NYC, date=2026-03-25, hi=45
  - Map to model bucket probabilities (sum our fine-grained probs)

- [ ] **Liquidity analysis** — compare Kalshi vs Polymarket
  - Spread width per bracket
  - Book depth (how much $ at best bid/ask)
  - Volume per city-date
  - Output: which cities/brackets are tradeable on Kalshi

**Output:** Kalshi price data flowing, bracket mapping working, liquidity profile per city.

### Wave K3: Model Training + Validation (1 week, after K1)

**Goal:** NWS-calibrated models for Kalshi cities where resolution diverges.

- [ ] **NWS training target** — modify `BayesianTempModel` to accept `use_nws=True`
  - Same pattern as existing `use_wu=True` (joins against `nws_daily` instead of `wu_daily`)
  - Pre-regression debiasing recalculated against NWS actuals
  - Rolling bias computed against NWS actuals

- [ ] **Walk-forward backtest** — NWS-trained models on historical data
  - Compare: WU-trained MAE vs NWS-trained MAE (for Kalshi resolution)
  - Per-city hit rate comparison
  - Identify cities where NWS model has edge advantage

- [ ] **XGB NWS variant** — same features, NWS training target
  - `days_since_equinox` and `bias_drift` already in feature set (reusable)
  - Just retrain with NWS actuals as y target

**Output:** NWS-calibrated models with validated hit rates per city.

### Wave K4: Exchange Abstraction + Dry-Run (1-2 weeks, after K2+K3)

**Goal:** Trade on both exchanges from the same signal engine.

- [ ] **Exchange interface** — `exchanges/base.py`
  ```python
  class Exchange(ABC):
      def get_markets(city, date) -> list[Bracket]
      def get_orderbook(ticker) -> OrderBook
      def place_order(ticker, side, price, size) -> Order
      def cancel_order(order_id)
      def get_positions() -> list[Position]
      def get_settlements() -> list[Settlement]
  ```

- [ ] **Polymarket adapter** — `exchanges/polymarket.py`
  - Wraps existing `v2/exchange.py` code
  - Maps current CLOB interface to Exchange ABC

- [ ] **Kalshi adapter** — `exchanges/kalshi.py`
  - Implements Exchange ABC using `kalshi/client.py`
  - Bracket ↔ model bucket mapping via `kalshi/bracket_mapper.py`

- [ ] **Exchange router** — `v2/exchange_router.py`
  - Per-city-date: pick exchange with better edge (after fees)
  - Fee-adjusted edge: `kalshi_edge - kalshi_fee` vs `poly_edge`
  - For shared-model cities: route to best price
  - For separate-model cities: each exchange gets its own model's signal

- [ ] **DB schema** — add `exchange` column to:
  - `v2_orders` (default 'polymarket')
  - `v2_positions` (default 'polymarket')
  - Budget enforcement across both exchanges (combined exposure)

- [ ] **Kalshi dry-run** — run alongside Polymarket
  - Same signal engine, two exchange paths
  - Compare: fill quality, edge realization, slippage
  - Track NWS resolution outcomes vs model predictions

**Output:** Dual-exchange dry-run with independent P&L tracking.

### Wave K5: Cross-Market Analysis + Go-Live (2 weeks, after K4)

**Goal:** Validate dual-exchange strategy, go live on Kalshi.

- [ ] **Price divergence analysis** — on 14+ overlapping cities
  - When do Kalshi and Polymarket disagree on bracket pricing?
  - Is divergence predictable? (time of day, lead time, bucket position)
  - Size the opportunity: how much edge is gained by routing to best price?

- [ ] **Cross-exchange risk** — quantify basis risk on overlapping positions
  - Track: positions where we hold both exchanges on same city-date
  - Scenario: what happens when WU and NWS disagree on that specific date?

- [ ] **Kalshi go-live**
  - Fund account
  - Start with 5 highest-edge cities at small size
  - Maker orders only (75% fee discount)
  - Independent daily loss cap for Kalshi

**Output:** Live Kalshi trading with cross-exchange monitoring.

---

## 7. Key Differences from Polymarket Integration

| Concern | Polymarket (current) | Kalshi (new) |
|---|---|---|
| Wallet | Crypto (Rabby, proxy/Safe) | USD bank account |
| Order signing | EIP-712 typed data | RSA-PSS |
| Redemption | CTF contract call via Relayer | Auto-settled (no action needed) |
| Resolution delay | WU hourly (~45 min lag) | NWS CLI next morning |
| Bracket count | Variable (~9) | Fixed (6) |
| Fees | None | Taker 0.07, Maker 0.0175 |
| Min size | 5 shares | 1 contract |
| Position limit | None | $25K/event |
| DST handling | Market timezone per city | "Local Standard Time" — verify |

---

## 8. Open Questions

1. **NWS CLI parsing**: CLI products are semi-structured text, not JSON. Need robust parser.
   Example: `HIGHEST TEMPERATURE...........48` — regex extraction.
2. **NWS station mapping**: Which NWS CLI station does Kalshi use per city? Confirm from
   Kalshi rules/docs or support.
3. **DST handling**: Kalshi uses "Local Standard Time" — during DST, this differs from
   local clock time. Need to verify measurement window matches our model's day boundary.
4. **Demo env fidelity**: Does demo API match production behavior? Test before building
   production integration.
5. **NWS CLI backfill depth**: NCEI may have years of data. How far back is useful for
   model training? 90 days minimum, 1 year ideal.
6. **International resolution**: Does Kalshi use NWS CLI for international cities too?
   NWS only covers US. INTL cities may use a different source — need to check.
7. **Position limits**: $25K/event. With 35 cities × daily events, unlikely to hit this.
   But verify per-market (bracket) limits too.

---

## 9. Timeline

Kalshi integration starts AFTER V2 go-live. Waves can partially overlap:

```
Wave K1 (resolution study):    Week 1      ████████
Wave K2 (market data):         Week 1-2    ████████████████
Wave K3 (model training):      Week 2-3            ████████████████  (blocked by K1)
Wave K4 (exchange abstraction): Week 3-4                    ████████████████
Wave K5 (go-live):             Week 5-6                                ████████████████
```

**Earliest Kalshi live: ~5-6 weeks after start** (assuming K1 resolution study passes).
If K1 shows >5% bucket disagreement on most cities, re-evaluate whether Kalshi is worth
the fully independent pipeline cost.
