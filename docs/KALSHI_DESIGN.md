# Kalshi Weather Market Integration — Design Document

> Status: PLANNING
> Created: 2026-03-24
> Updated: 2026-03-30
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

### Authentication (RSA-PSS, NOT HMAC)
- **Method**: RSA-PSS signed requests (SHA256 hash, MGF1 padding, DIGEST_LENGTH salt)
- **Sign string**: `str(timestamp_ms) + HTTP_METHOD + path` (strip query params before signing)
- **Headers**: 3 required on every request:
  - `KALSHI-ACCESS-KEY`: API Key ID (UUID format)
  - `KALSHI-ACCESS-TIMESTAMP`: current time in milliseconds since epoch
  - `KALSHI-ACCESS-SIGNATURE`: base64-encoded RSA-PSS signature of sign string
- **Key generation**: Account Settings > Profile > API Keys > "Create New API Key"
  - Generates RSA private key (PEM format) + Key ID
  - **Private key shown ONCE** — cannot be retrieved again
- **Key storage**: macOS Keychain (same pattern as Polymarket Builder creds)
- **Demo env**: `https://demo-api.kalshi.co/trade-api/v2` (paper trading, mock funds, separate creds)
- **Demo WS**: `wss://demo-api.kalshi.co/trade-api/ws/v2`
- **Production**: `https://api.elections.kalshi.com/trade-api/v2`
- **Production WS**: `wss://api.elections.kalshi.com/trade-api/ws/v2`
- **FIX 4.4**: available for low-latency institutional use

**Python signing implementation:**
```python
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
import base64, time

def sign_request(private_key, method: str, path: str) -> dict:
    timestamp = str(int(time.time() * 1000))
    msg = (timestamp + method + path.split('?')[0]).encode('utf-8')
    signature = private_key.sign(
        msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                     salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256()
    )
    return {
        "KALSHI-ACCESS-KEY": KEY_ID,
        "KALSHI-ACCESS-TIMESTAMP": timestamp,
        "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode('utf-8'),
    }
```

### REST Endpoints (Full Inventory)

**Market Data (public, no auth required):**

| Endpoint                                                | Method | Purpose                                                                                 |
| ------------------------------------------------------- | ------ | --------------------------------------------------------------------------------------- |
| `/events`                                               | GET    | List events (filter: `series_ticker`, `status`, `min_close_ts`)                         |
| `/events/multivariate`                                  | GET    | Multivariate combo events                                                               |
| `/events/{event_ticker}`                                | GET    | Single event + nested markets (`with_nested_markets=true`)                              |
| `/events/{event_ticker}/metadata`                       | GET    | Event metadata only                                                                     |
| `/markets`                                              | GET    | List markets (filter: `series_ticker`, `event_ticker`, `status`, `tickers`, timestamps) |
| `/markets/{ticker}`                                     | GET    | Single market (price, volume, status, strikes, rules)                                   |
| `/markets/{ticker}/orderbook`                           | GET    | Order book (`depth` param 0-100, 0=all levels)                                          |
| `/markets/trades`                                       | GET    | Public trades across markets                                                            |
| `/series/{series_ticker}`                               | GET    | Series metadata                                                                         |
| `/series/{series_ticker}/markets/{ticker}/candlesticks` | GET    | OHLC candles (1m, 60m, 1440m)                                                           |

**Portfolio (auth required):**

| Endpoint                                       | Method | Purpose                                  |
| ---------------------------------------------- | ------ | ---------------------------------------- |
| `/portfolio/orders`                            | POST   | Place order                              |
| `/portfolio/orders`                            | GET    | List orders (filter: `ticker`, `status`) |
| `/portfolio/orders/batched`                    | POST   | Batch create (max 20 per request)        |
| `/portfolio/orders/batched`                    | DELETE | Batch cancel                             |
| `/portfolio/orders/{order_id}`                 | GET    | Single order                             |
| `/portfolio/orders/{order_id}`                 | DELETE | Cancel order                             |
| `/portfolio/orders/{order_id}/amend`           | POST   | Amend price/quantity                     |
| `/portfolio/orders/{order_id}/decrease`        | POST   | Reduce quantity                          |
| `/portfolio/orders/{order_id}/queue_position`  | GET    | Queue position                           |
| `/portfolio/positions`                         | GET    | Current positions                        |
| `/portfolio/settlements`                       | GET    | Resolved positions + P&L                 |
| `/portfolio/balance`                           | GET    | Balance in cents                         |
| `/portfolio/fills`                             | GET    | Trade fills (matched orders)             |
| `/portfolio/summary/total_resting_order_value` | GET    | Total resting value (FCM only)           |
| `/portfolio/subaccounts`                       | POST   | Create subaccount (max 32)               |

**Other:**

| Endpoint              | Method   | Purpose                     |
| --------------------- | -------- | --------------------------- |
| `/exchange/status`    | GET      | Exchange operational status |
| `/exchange/schedule`  | GET      | Trading schedule            |
| `/api_keys`           | GET/POST | Manage API keys             |
| `/api_keys/generate`  | POST     | Auto-generate RSA key pair  |
| `/account/limits`     | GET      | Rate limit tier info        |
| `/historical/fills`   | GET      | Fills before cutoff         |
| `/historical/orders`  | GET      | Orders before cutoff        |
| `/historical/markets` | GET      | Archived markets            |

### WebSocket (Full Spec)

**Connection:**
- **URL**: `wss://api.elections.kalshi.com/trade-api/ws/v2` (prod)
- **Demo**: `wss://demo-api.kalshi.co/trade-api/ws/v2`
- **Auth**: RSA-PSS headers during WebSocket handshake (same 3 headers as REST)
  - Sign string: `timestamp + "GET" + "/trade-api/ws/v2"`
- **Keepalive**: Server sends Ping (`0x9`, body="heartbeat") every 10 sec; client must respond Pong (`0xA`)
- **Python `websockets` lib**: handles ping/pong automatically

**Channels (11 total):**

| Channel                         | Auth | Purpose                                             |
| ------------------------------- | ---- | --------------------------------------------------- |
| `orderbook_delta`               | yes  | Snapshot + incremental book updates                 |
| `ticker`                        | no   | Price/volume/OI updates (reactive, not interval)    |
| `trade`                         | no   | Public trade feed                                   |
| `fill`                          | yes  | User fill notifications                             |
| `user_orders`                   | yes  | Order status changes (resting/canceled/executed)    |
| `market_lifecycle_v2`           | no   | Market creation/activation/determination/settlement |
| `market_positions`              | yes  | Position changes                                    |
| `communications`                | yes  | RFQ/quote notifications                             |
| `order_group_updates`           | yes  | Order group state changes                           |
| `multivariate_market_lifecycle` | no   | Combo market lifecycle                              |
| `multivariate`                  | no   | Multivariate event lookups                          |

**Subscribe command:**
```json
{
  "id": 1,
  "cmd": "subscribe",
  "params": {
    "channels": ["orderbook_delta", "ticker"],
    "market_tickers": ["KXHIGHNY-26MAR30-B52"]
  }
}
```

**Orderbook snapshot message:**
```json
{
  "type": "orderbook_snapshot",
  "sid": 2,
  "seq": 2,
  "msg": {
    "market_ticker": "KXHIGHNY-26MAR30-B52",
    "market_id": "9b0f6b43-...",
    "yes_dollars_fp": [["0.0800", "300.00"], ["0.2200", "333.00"]],
    "no_dollars_fp": [["0.5400", "20.00"], ["0.5600", "146.00"]]
  }
}
```

**Orderbook delta message:**
```json
{
  "type": "orderbook_delta",
  "sid": 2, "seq": 3,
  "msg": {
    "market_ticker": "KXHIGHNY-26MAR30-B52",
    "price_dollars": "0.960",
    "delta_fp": "-54.00",
    "side": "yes",
    "client_order_id": "abc123",
    "ts": "2026-03-30T20:44:01Z"
  }
}
```

**Fill message:**
```json
{
  "type": "fill",
  "sid": 13,
  "msg": {
    "trade_id": "d91bc706-...",
    "order_id": "ee587a1c-...",
    "market_ticker": "KXHIGHNY-26MAR30-B52",
    "is_taker": true,
    "side": "yes",
    "yes_price_dollars": "0.750",
    "count_fp": "278.00",
    "action": "buy",
    "ts": 1711828997,
    "post_position_fp": "500.00",
    "purchased_side": "yes"
  }
}
```

**Market lifecycle message (settlement):**
```json
{
  "type": "market_lifecycle_v2",
  "msg": {
    "status": "settled",
    "result": "yes",
    "settlement_value": "1.0000",
    "settled_ts": 1711900800
  }
}
```

**Sequence numbers**: Track `seq` per `sid` to detect gaps. Re-subscribe on gap detection.

**Error codes**: 1-22 (e.g., 6=already subscribed, 8=unknown channel, 9=auth failure, 16=market not found)

### Rate Limits

| Tier     | Reads/sec | Writes/sec | Qualification                                     |
| -------- | --------- | ---------- | ------------------------------------------------- |
| Basic    | 20        | 10         | Auto on signup                                    |
| Advanced | 30        | 30         | Apply via typeform                                |
| Premier  | 100       | 100        | 3.75% of exchange volume/month + technical review |
| Prime    | 400       | 400        | 7.5% of exchange volume/month + technical review  |

**Write-limited endpoints only:** CreateOrder, CancelOrder, AmendOrder, DecreaseOrder, BatchCreate, BatchCancel.
Batch ops: each order = 1 tx, except BatchCancel where each cancel = 0.2 tx.
**Max open orders:** 200,000 per user.

### Fees

**Formula:** `fee = ceil(rate * C * P * (1 - P))` where C = contracts, P = price in dollars.

| Rate       | Taker | Maker  |
| ---------- | ----- | ------ |
| Multiplier | 0.07  | 0.0175 |

| Price      | Taker/contract | Maker/contract | % of stake  |
| ---------- | -------------- | -------------- | ----------- |
| 5¢ (lotto) | 0.33¢          | 0.08¢          | 6.7% / 1.7% |
| 10¢        | 0.63¢          | 0.16¢          | 6.3% / 1.6% |
| 25¢        | 1.31¢          | 0.33¢          | 5.3% / 1.3% |
| 50¢ (max)  | 1.75¢          | 0.44¢          | 3.5% / 0.9% |
| 75¢        | 1.31¢          | 0.33¢          | 1.8% / 0.4% |
| 90¢        | 0.63¢          | 0.16¢          | 0.7% / 0.2% |

**Key fee details:**
- Inverted U-shaped curve: max fee at 50¢, drops toward 1¢ and 99¢
- Settlement: FREE (auto-settled, no redemption needed unlike Polymarket CTF)
- Cancellation: FREE
- Rounding: sub-cent amounts accumulate, rebated at $0.01 thresholds
- Interest: 4% on deposited funds (significant edge over Polymarket's 0%)
- **Maker strategy critical**: 75% fee reduction vs taker. Use post_only=true.

**Deposit/withdrawal:**
- ACH: free
- Wire: free
- PayPal/Venmo: free
- Debit card: 2% processing fee
- Crypto: provider fees + gas

### Order Placement (Full Spec)

**Endpoint:** `POST /portfolio/orders`

**Required fields:**
- `ticker`: market identifier (e.g., `"KXHIGHNY-26MAR30-B52"`)
- `side`: `"yes"` or `"no"`
- `action`: `"buy"` or `"sell"`

**Optional fields:**
- `count` (int) or `count_fp` (string): contract quantity (whole contracts only, min 1)
- `yes_price` (int, 1-99 cents) or `yes_price_dollars` (string, up to 6 decimals)
- `no_price` (int) or `no_price_dollars` (string): alternative pricing
- `type`: implicit from params (limit if price specified, market otherwise)
- `time_in_force`: `"good_till_canceled"` (default), `"fill_or_kill"`, `"immediate_or_cancel"`
- `client_order_id`: UUID4 for deduplication (CRITICAL — always set this)
- `expiration_ts`: Unix ms for auto-cancel
- `post_only`: true = maker only (rejects if would cross)
- `reduce_only`: true = can only reduce existing position
- `buy_max_cost`: max cost in cents (forces FOK behavior)
- `self_trade_prevention_type`: `"taker_at_cross"` or `"maker"`
- `cancel_order_on_pause`: auto-cancel if exchange pauses
- `subaccount`: 0 (primary) or 1-32

**Example order:**
```python
order = {
    "ticker": "KXHIGHNY-26MAR30-B52",
    "action": "buy",
    "side": "yes",
    "count": 10,
    "type": "limit",
    "yes_price": 15,  # 15 cents
    "client_order_id": str(uuid.uuid4()),
    "post_only": True,  # maker fee only
}
response = post(private_key, KEY_ID, '/trade-api/v2/portfolio/orders', order)
# 201 = success, 409 = duplicate client_order_id
```

**Order response fields:**
- `order_id`, `status` (resting/canceled/executed), `fill_count_fp`, `remaining_count_fp`
- `taker_fees_dollars`, `maker_fees_dollars`, `taker_fill_cost_dollars`, `maker_fill_cost_dollars`
- `created_time`, `last_update_time`

**Amend:** `POST /portfolio/orders/{order_id}/amend` — change price and/or quantity
**Cancel:** `DELETE /portfolio/orders/{order_id}` — partially filled orders reduce to 0 remaining
**Batch:** `POST /portfolio/orders/batched` — max 20 orders, individual success/failure per order

### Orderbook Structure

Kalshi returns **only bids** (YES bids + NO bids). Asks are derived: YES ask = $1.00 - highest NO bid.

```
GET /markets/KXHIGHNY-26MAR30-B52/orderbook?depth=10

{
  "orderbook_fp": {
    "yes_dollars": [["0.0800", "300.00"], ["0.1500", "200.00"]],
    "no_dollars": [["0.7500", "150.00"], ["0.8000", "100.00"]]
  }
}
```
- Fixed-point strings (not floats): `"0.1500"` = $0.15
- Sorted ascending (best bid = last element)
- YES spread = (1.00 - highest_no_bid) - highest_yes_bid

### Pricing Format

**Three price level structures per market:**
- `linear_cent`: $0.01 ticks across $0.00-$1.00 (standard)
- `tapered_deci_cent`: $0.001 ticks below $0.10 and above $0.90; $0.01 between
- `deci_cent`: $0.001 ticks across full range

Check `market.price_level_structure` to know which applies. Weather markets likely `linear_cent`.

### SDKs

**Python (official):**
- Sync: `pip install kalshi_python_sync`
- Async: `pip install kalshi_python_async`
- **Deprecated**: `kalshi-python` (old package, do NOT use)

**TypeScript:** `npm install kalshi-typescript`

Both handle auth, signing, type-safe models, retries. New releases weekly (Tue/Wed).

### Position & Settlement Tracking

**Positions:** `GET /portfolio/positions`
- `position_fp`: contract count (negative=NO, positive=YES)
- `market_exposure_dollars`: position cost
- `realized_pnl_dollars`: locked-in P&L
- `fees_paid_dollars`: total fees

**Settlements:** `GET /portfolio/settlements`
- `market_result`: yes/no/scalar/void
- `revenue`: payout in cents (winners = 100 cents/contract)
- `yes_count_fp`, `no_count_fp`: contracts held at settlement
- `settled_time`: settlement timestamp

**Balance:** `GET /portfolio/balance`
- `balance`: available in cents (100000 = $1,000)
- `portfolio_value`: position value in cents

### Account & Regulatory

- **CFTC regulated**: Designated Contract Market (DCM)
- **Clearinghouse**: Kalshi Klear (approved DCO 2024)
- **KYC/AML**: Required for account creation
- **Account creation**: Web only (kalshi.com), then API keys via settings
- **No minimum deposit**
- **Position limit**: $25K per event
- **Subaccounts**: up to 32 per user (useful for strategy isolation)
- **Interest**: 4% on deposited funds
- **No crypto wallet needed**: pure USD, ACH/wire funding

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

### Series Tickers (confirmed 2026-04-01)

**Kalshi is US-only. No international markets.** All resolve via NWS CLI (°F).

```
Daily High Temp (20 cities):
  KXHIGHNY, KXHIGHMIA, KXHIGHLAX, KXHIGHAUS, KXHIGHCHI,
  KXHIGHPHX, KXHIGHSFO, KXHIGHATL, KXHIGHPHIL, KXHIGHDC,
  KXHIGHDEN, KXHIGHSEA, KXHIGHTHOU, KXHIGHTMIN, KXHIGHTBOS,
  KXHIGHTLV, KXHIGHTOKC, KXHIGHTNOLA, KXHIGHTDAL, KXHIGHTSATX

Daily Low Temp (7 cities — future opportunity, not priority):
  KXLOWTCHI, KXLOWTNYC, KXLOWTAUS, KXLOWTDEN, KXLOWTPHIL,
  KXLOWTMIA, KXLOWTLAX
```

### Complete City × Station Mapping (20 high temp cities)

| # | City | Ticker | Station | Station Name | Resolves | Poly Station | Divergence Risk |
|---|------|--------|---------|-------------|----------|-------------|----------------|
| 1 | NYC | KXHIGHNY | KNYC | Central Park | °F NWS | KLGA | **HIGH** (2-3°F) |
| 2 | Miami | KXHIGHMIA | KMIA | Miami Intl | °F NWS | KMIA | None (same) |
| 3 | Los Angeles | KXHIGHLAX | KLAX | LAX Airport | °F NWS | KLAX | None (same) |
| 4 | Austin | KXHIGHAUS | KAUS | Austin-Bergstrom | °F NWS | KAUS | None (same) |
| 5 | Chicago | KXHIGHCHI | KMDW | Midway Airport | °F NWS | KORD | **MEDIUM** (1-2°F) |
| 6 | Phoenix | KXHIGHPHX | KPHX | Sky Harbor Intl | °F NWS | — | New city |
| 7 | San Francisco | KXHIGHSFO | KSFO | SFO Airport | °F NWS | KSFO | None (same) |
| 8 | Atlanta | KXHIGHATL | KATL | Hartsfield-Jackson | °F NWS | KATL | None (same) |
| 9 | Philadelphia | KXHIGHPHIL | KPHL | PHL Airport | °F NWS | — | New city |
| 10 | Washington DC | KXHIGHDC | KDCA | Reagan National | °F NWS | — | New city |
| 11 | Denver | KXHIGHDEN | KDEN | Denver Intl | °F NWS | KDEN | None (same) |
| 12 | Seattle | KXHIGHSEA | KSEA | Sea-Tac Intl | °F NWS | KSEA | None (same) |
| 13 | Houston | KXHIGHTHOU | KHOU | Hobby Airport | °F NWS | KIAH | **MEDIUM** (different airport) |
| 14 | Minneapolis | KXHIGHTMIN | KMSP | MSP Airport | °F NWS | — | New city |
| 15 | Boston | KXHIGHTBOS | KBOS | Logan Intl | °F NWS | — | New city |
| 16 | Las Vegas | KXHIGHTLV | KLAS | Harry Reid Intl | °F NWS | — | New city |
| 17 | Oklahoma City | KXHIGHTOKC | KOKC | Will Rogers World | °F NWS | — | New city |
| 18 | New Orleans | KXHIGHTNOLA | KMSY | Louis Armstrong | °F NWS | — | New city |
| 19 | Dallas | KXHIGHTDAL | KDFW | DFW Airport | °F NWS | KDAL | **MEDIUM** (different airport) |
| 20 | San Antonio | KXHIGHTSATX | KSAT | San Antonio Intl | °F NWS | — | New city |

### Station Overlap Summary

| Category | Cities | Count | Model Strategy |
|----------|--------|-------|---------------|
| **Same station** (Poly = Kalshi) | Miami, LA, Austin, SF, Atlanta, Denver, Seattle | 7 | Same model, just swap resolution source |
| **Different station** (divergence risk) | NYC, Chicago, Dallas, Houston | 4 | Need NWS-trained model + divergence study |
| **Kalshi-only** (new cities) | Phoenix, Philadelphia, DC, Minneapolis, Boston, Las Vegas, OKC, New Orleans, San Antonio | 9 | Need full onboarding (NWP backfill + NWS model) |

### NWS Data Collection Architecture (updated 2026-04-07)

**LIVE: NWS CLI collector** (`collectors/nws_cli_collector.py`)
- Fetches official daily max/min from `api.weather.gov/products?type=CLI`
- This is what Kalshi actually resolves against
- Published ~4-5 PM local per NWS office
- Runs every 6h in V2 trainer loop
- 18/20 cities collected on first run (Apr 6 data)
- Stores in `nws_cli_daily` table (weather.db)

**LIVE: METAR hourly obs** (13 Kalshi stations added to V2 station collector)
- KNYC, KMDW, KHOU (different stations from Polymarket)
- KPHX, KPHL, KDCA, KMSP, KBOS, KLAS, KOKC, KMSY, KSAT (Kalshi-only)
- Real-time hourly temps for intraday monitoring

**LIVE: ERA5 climatology** (65 years, 9 Kalshi-only cities backfilled 2026-04-07)
- 214K rows across 9 cities, stored as `{ICAO}_ERA5` in station_daily
- Enables climatological prior for OLS model training on Kalshi cities

**Historical: NCEI GHCND** (`nws_daily` table)
- 92 days backfill (Jan-Apr 2026), 20 stations
- Same data as CLI but 5-7 day lag — kept for training, not daily collection
- NCEI daily collection DROPPED from V2 (replaced by CLI)

**Moscow (Polymarket)**: Same weather.gov/wrh/timeseries system.
UUWW is the only non-US station. Collect alongside Kalshi stations.

### Bracket Structure (6 per event, mutually exclusive)

```
Example: NYC March 25, center=50°F
  B45: below 45°F          (≤44)   — edge bracket (unbounded below)
  B47: 45-47°F             (45-46) — center bracket (2°F)
  B49: 47-49°F             (47-48) — center bracket (2°F)
  B51: 49-51°F             (49-50) — center bracket (2°F)
  B53: 51-53°F             (51-52) — center bracket (2°F)
  A53: above 53°F          (≥53)   — edge bracket (unbounded above)
```

**Key properties:**
- 4 center brackets x 2°F + 2 edge brackets (below/above)
- Center point shifts daily based on NWS forecast
- US cities: °F, 2°F brackets (same granularity as Polymarket)
- International: °C, 1°C brackets
- `mutually_exclusive: true` on event — exactly one bracket resolves YES
- Market `strike_type`: `"between"` for center, `"greater"`/`"less"` for edges
- `floor_strike` and `cap_strike` fields define bracket boundaries precisely
- Market `rules_primary` contains plain-language resolution description

**Ticker suffix decoding:**
- `B45` = "below 45" (or "between X and Y" for center brackets)
- `A53` = "above 53"
- Suffix is part of market ticker, NOT event ticker

**Polymarket comparison:**
- Polymarket: ~9 variable-width buckets per city-date
- Kalshi: exactly 6 brackets per city-date (simpler but wider)
- Our model must sum fine-grained probs into 6 Kalshi brackets

### Market Timing

- **Launch**: Markets open at 10:00 AM local time, D-1 (next day's weather)
- **Close**: Close time set per event (typically morning of D-0)
- **Settlement**: NWS CLI published next morning → market determined → settled
  - `settlement_timer_seconds` field tells delay between determination and settlement
  - `market_lifecycle_v2` WebSocket fires `determined` then `settled` events
- **DST**: NWS records temps 1:00 AM to 12:59 AM local time during DST
  (NOT midnight-to-midnight — shifted by 1 hour)
- **Settlement delays**: Rare, when high temp is inconsistent with METAR or when
  final NWS CLI is lower than preliminary report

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

|            | NWS CLI (Kalshi)                                         | WU (Polymarket)                 |
| ---------- | -------------------------------------------------------- | ------------------------------- |
| Source     | NWS Climatological Report                                | Weather Underground API         |
| Station    | City-specific (e.g., Central Park KNYC for NYC)          | Airport (e.g., KLGA for NYC)    |
| Timing     | Published next morning by local NWS office               | Hourly updates, ~45 min lag     |
| API        | `api.weather.gov/products/types/CLI`                     | `api.weather.com/v1/location`   |
| Historical | NCEI archive                                             | Our `wu_daily` table (90+ days) |
| Divergence | **Can vary 1-2°F from WU — different station, rounding** | —                               |

### Known Station Pairs (overlapping cities)

| City    | Kalshi (NWS CLI)    | Polymarket (WU)   | Expected divergence                      |
| ------- | ------------------- | ----------------- | ---------------------------------------- |
| NYC     | Central Park (KNYC) | LaGuardia (KLGA)  | 1-3°F (urban heat island)                |
| Chicago | Midway (KMDW)       | O'Hare (KORD)     | 1-2°F (different airports, ~15 mi apart) |
| Miami   | Miami Intl (KMIA)   | Miami Intl (KMIA) | Low                                      |
| Dallas  | DFW (KDFW)          | DFW (KDFW)        | Low                                      |
| Atlanta | Hartsfield (KATL)   | Hartsfield (KATL) | Low (verify)                             |
| Seattle | SeaTac (KSEA)       | SeaTac (KSEA)     | Low (verify)                             |
| London  | Heathrow (EGLL)     | Heathrow (EGLL)   | Low                                      |
| Tokyo   | NRT/Narita area     | NRT/Narita area   | Low (verify)                             |

**Highest-risk cities:**
- NYC: Central Park vs LaGuardia can differ by 2-3°F (urban heat island, elevation)
- Chicago: Midway vs O'Hare — different microclimates, ~15 mi apart, 1-2°F typical delta
- **Wave K1 resolution study will quantify these precisely**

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

| Category           | Count | Cities                                                                                                                                                                                                                              |
| ------------------ | ----- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Both exchanges** | 21    | All current Polymarket cities                                                                                                                                                                                                       |
| **Kalshi-only US** | 20    | Austin*, Boston, Charlotte, Denver*, Detroit, Houston*, Jacksonville, Las Vegas, Los Angeles*, Minneapolis, Nashville, New Orleans, Oklahoma City, Philadelphia, Phoenix, San Antonio, San Francisco*, Tampa, Washington DC, Aurora |
| **Total Kalshi**   | 44    | 29 US + 15 INTL                                                                                                                                                                                                                     |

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

| Concern            | Polymarket (current)          | Kalshi (new)                                   |
| ------------------ | ----------------------------- | ---------------------------------------------- |
| Regulation         | Unregulated (crypto)          | CFTC-regulated DCM                             |
| Wallet             | Crypto (Rabby, proxy/Safe)    | USD bank account (ACH/wire)                    |
| Order signing      | EIP-712 typed data            | RSA-PSS (SHA256)                               |
| Auth headers       | POLY_API_KEY + signature      | 3 headers (key, timestamp, signature)          |
| Redemption         | CTF contract call via Relayer | Auto-settled (no action needed)                |
| Interest           | 0% on deposited funds         | 4% on deposited funds                          |
| Resolution source  | WU API (hourly, ~45 min lag)  | NWS CLI (next morning)                         |
| Resolution station | Airport (KLGA for NYC)        | City-specific (Central Park for NYC)           |
| Bracket count      | Variable (~9 per city-date)   | Fixed (6 per city-date)                        |
| Bracket width      | Variable (2°F typical)        | 2°F center + unbounded edges                   |
| Fees               | None (free trading)           | Taker 7%, Maker 1.75% of P(1-P)                |
| Min size           | 5 shares                      | 1 contract                                     |
| Max open orders    | Unlimited                     | 200,000                                        |
| Position limit     | None                          | $25K per event                                 |
| Batch orders       | Not available                 | Max 20 per batch                               |
| Order amend        | Cancel + replace              | Native amend endpoint                          |
| Order types        | GTC only                      | GTC, FOK, IOC, post_only, reduce_only          |
| Price format       | Cents (integer)               | Fixed-point dollars (string, up to 6 decimals) |
| Orderbook          | Full book (bids + asks)       | Bids only (asks derived: 1.00 - no_bid)        |
| WebSocket          | CLOB WS (different protocol)  | Standard WS with JSON commands                 |
| Subpenny pricing   | No                            | Yes (tapered_deci_cent markets: $0.001 ticks)  |
| Subaccounts        | No                            | Up to 32 per user                              |
| Demo env           | No                            | Full demo at demo-api.kalshi.co                |
| SDK                | py-clob-client (custom)       | kalshi_python_sync / kalshi_python_async       |
| DST handling       | Market timezone per city      | "Local Standard Time" — 1hr offset during DST  |
| Market launch      | Variable                      | 10 AM local D-1                                |
| Cities             | 21 (+ 10 new)                 | 44 (29 US + 15 INTL)                           |

---

## 8. Open Questions

### Resolved by deep research (2026-03-30)
1. ~~**Auth method**~~: RSA-PSS with SHA256 (NOT HMAC). Sign `timestamp+method+path`. 3 headers.
2. ~~**Demo env**~~: `demo-api.kalshi.co` — separate creds, mock funds, full API parity.
3. ~~**Rate limits**~~: Basic 20r/10w, Advanced 30/30, Premier 100/100, Prime 400/400.
4. ~~**Fees**~~: Taker `ceil(0.07*C*P*(1-P))`, Maker `ceil(0.0175*C*P*(1-P))`. Settlement free.
5. ~~**Order types**~~: GTC, FOK, IOC, post_only, reduce_only. Native amend. Batch (max 20).
6. ~~**WebSocket channels**~~: 11 channels. orderbook_delta (snapshot+delta), ticker, trade,
   fill, user_orders, market_lifecycle_v2, market_positions, + 4 more.
7. ~~**SDK**~~: `kalshi_python_sync` / `kalshi_python_async`. Official, weekly releases.
8. ~~**Subpenny pricing**~~: Some markets support $0.001 ticks (`tapered_deci_cent`).
9. ~~**Bracket structure**~~: 6 brackets (4 center x 2°F + 2 edge), `mutually_exclusive=true`.
10. ~~**Market timing**~~: Launch 10 AM local D-1. Settle next morning after NWS CLI.

### Still open
1. **NWS CLI parsing**: CLI products are semi-structured text, not JSON. Need robust parser.
   Example: `HIGHEST TEMPERATURE...........48` — regex extraction.
2. **Chicago station**: Confirmed Midway (KMDW) for Kalshi vs O'Hare (KORD) for Polymarket.
   Need to quantify divergence in K1.
3. **DST handling**: Kalshi uses "Local Standard Time" — during DST, NWS records temps
   1:00 AM to 12:59 AM (shifted 1hr). Verify this matches our model's day boundary.
4. **NWS CLI backfill depth**: NCEI has years of data. 90 days minimum, 1 year ideal.
5. **International resolution**: NWS only covers US. Kalshi INTL cities likely use different
   source — CFTC filing references "NWS Daily Climate Report" but this is US-only.
   Need to check Kalshi rules for London, Tokyo, etc.
6. **Position limits**: $25K/event confirmed. With 44 cities x daily, unlikely to hit.
   But verify per-market (bracket) limits.
7. **Price level structure**: Which structure do weather markets use? Likely `linear_cent`
   ($0.01 ticks) but verify via API.
8. **Subaccount strategy**: Use subaccount 1 for Kalshi dry-run, subaccount 2 for live?
   Or separate by exchange? 32 max available.
9. **Historical data cutoff**: Kalshi archives old data. Need to check cutoff timing
   and use `/historical/*` endpoints for backfill.
10. **Kalshi-only US cities**: 20 cities without Polymarket overlap. Which have enough
    liquidity to trade? Need K2 liquidity analysis.
11. **Fee waivers**: `fee_waiver_expiration_time` field exists on markets. Some weather
    markets may have temporary fee waivers — monitor this.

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

---

## 10. Technical Integration Architecture

### API Client Design (`kalshi/client.py`)

```python
class KalshiClient:
    """Kalshi REST + WebSocket client with RSA-PSS auth."""

    def __init__(self, key_id: str, private_key_path: str, demo: bool = True):
        self.key_id = key_id
        self.base_url = (
            "https://demo-api.kalshi.co/trade-api/v2" if demo
            else "https://api.elections.kalshi.com/trade-api/v2"
        )
        self.ws_url = (
            "wss://demo-api.kalshi.co/trade-api/ws/v2" if demo
            else "wss://api.elections.kalshi.com/trade-api/ws/v2"
        )
        self._load_key(private_key_path)

    # Market data (public)
    def get_events(self, series_ticker: str, status: str = "open") -> list[dict]: ...
    def get_markets(self, series_ticker: str = None, event_ticker: str = None,
                    status: str = "open", limit: int = 1000) -> list[dict]: ...
    def get_market(self, ticker: str) -> dict: ...
    def get_orderbook(self, ticker: str, depth: int = 0) -> dict: ...
    def get_trades(self, ticker: str = None, limit: int = 100) -> list[dict]: ...
    def get_series(self, series_ticker: str) -> dict: ...

    # Portfolio (authenticated)
    def get_balance(self, subaccount: int = 0) -> dict: ...  # cents
    def get_positions(self, event_ticker: str = None) -> list[dict]: ...
    def get_fills(self, ticker: str = None, limit: int = 200) -> list[dict]: ...
    def get_settlements(self, event_ticker: str = None) -> list[dict]: ...
    def get_orders(self, ticker: str = None, status: str = None) -> list[dict]: ...

    # Trading (authenticated)
    def place_order(self, ticker: str, side: str, action: str,
                    count: int, price_cents: int = None,
                    post_only: bool = True) -> dict: ...
    def amend_order(self, order_id: str, price_cents: int = None,
                    count: int = None) -> dict: ...
    def cancel_order(self, order_id: str) -> dict: ...
    def batch_create(self, orders: list[dict]) -> list[dict]: ...  # max 20
    def batch_cancel(self, order_ids: list[str]) -> list[dict]: ...

    # WebSocket
    async def connect_ws(self) -> websockets.WebSocketClientProtocol: ...
    async def subscribe(self, ws, channels: list[str],
                        market_tickers: list[str] = None) -> int: ...
```

### Key Differences in Client Implementation

**vs Polymarket CLOB client:**
1. **Auth**: RSA-PSS signature vs EIP-712 typed data. Simpler (no web3/crypto deps).
2. **Pricing**: Fixed-point dollar strings vs integer cents. Parse with `Decimal`.
3. **Orderbook**: Bids-only response. Derive asks: `yes_ask = 1.00 - best_no_bid`.
4. **Settlement**: Auto — no CTF redemption step. Just poll `/portfolio/settlements`.
5. **Fills**: Server-side tracking via `/portfolio/fills`. No need for on-chain monitoring.
6. **Order ID**: Server assigns `order_id`. Client provides `client_order_id` for dedup.
7. **Subaccounts**: Can isolate dry-run vs live in separate subaccounts (1-32).

### WebSocket Integration Points

For our system, we need 4 WebSocket channels:

1. **`orderbook_delta`** — maintain local book for spread analysis + order routing
   - Subscribe per weather market ticker
   - Track `seq` numbers for gap detection
   - Re-subscribe on seq gap

2. **`ticker`** — price/volume updates for dashboard + signal freshness
   - Subscribe to all weather series tickers
   - Reactive updates (no polling needed)

3. **`fill`** — trade confirmation for position tracking
   - Subscribe globally (all markets)
   - Update `v2_orders` on fill events
   - Track `is_taker` for fee analysis

4. **`market_lifecycle_v2`** — settlement detection for P&L resolution
   - Subscribe globally
   - Watch for `determined` + `settled` events
   - Auto-resolve positions on settlement

### Market Discovery Flow

```
1. GET /markets?series_ticker=KXHIGHNY&status=open
   → Returns all open NYC temperature markets

2. For each market:
   - Parse ticker: KXHIGHNY-26MAR30-B52
   - Extract: city=NYC, date=2026-03-30, bracket=below_52
   - Read floor_strike, cap_strike for exact boundaries
   - Read rules_primary for confirmation

3. GET /markets/{ticker}/orderbook?depth=10
   → Book depth for spread/liquidity analysis

4. Map to our model output:
   kalshi_prob = sum(model_probs[b] for b in our_buckets if in_kalshi_bracket(b))
```

### Fee Impact on Edge Thresholds

**Current Polymarket**: 0% fee → MIN_EDGE = 3% works directly.

**Kalshi taker**: At 10¢ price, fee = 0.63¢/contract = 6.3% of stake.
- Need edge > 6.3% just to break even on taker orders at lotto prices
- At 50¢, fee = 3.5% — more manageable

**Kalshi maker**: At 10¢ price, fee = 0.16¢/contract = 1.6% of stake.
- Need edge > 1.6% — better than Polymarket's implied spread cost
- **Maker-only strategy is critical** for lotto bets

**Recommendation**: Different MIN_EDGE per exchange:
- Polymarket: keep MIN_EDGE = 3%
- Kalshi maker: MIN_EDGE = 3% (fee is only 1.6% at worst)
- Kalshi taker: MIN_EDGE = 8% for lotto (<20¢), 5% for core (20-80¢)

### Model Architecture for Kalshi

Both OLS and XGBoost need Kalshi-specific variants trained on NWS actuals:

```python
# Model Registry entries (v2/model_registry.py)
# Polymarket (existing — trained on WU actuals)
ModelConfig(name="ols", variant="ols_base", region="US", exchange="polymarket")
ModelConfig(name="xgb", variant="xgb_base", region="US", exchange="polymarket")

# Kalshi (new — trained on NWS actuals)
ModelConfig(name="ols", variant="ols_nws", region="US", exchange="kalshi")
ModelConfig(name="xgb", variant="xgb_nws", region="US", exchange="kalshi")
```

**What's shared** (same for both exchanges):
- NWP forecast inputs (GFS, ECMWF, HRRR, etc.)
- XGB 34 features (atmospheric, forecast drift, rolling bias)
- OLS regression architecture (per-city, per-lead)
- Conformal/CQR calibration pipeline
- Signal engine logic (edge calculation, tier policy, sizing)

**What differs** (per exchange):
- Training target: WU `max_temp` (Polymarket) vs NWS CLI `max_temp` (Kalshi)
- Resolution source for dry P&L: WU (Poly) vs NWS (Kalshi)
- Bucket mapping: Polymarket 2°F buckets vs Kalshi 6-bracket structure

**Implementation**: Add `resolution_source` parameter to both model classes:
```python
BayesianTempModel(city="NYC", use_wu=True)    # Polymarket
BayesianTempModel(city="NYC", use_nws=True)   # Kalshi
XGBoostTempModel(region="us", use_wu=True)    # Polymarket
XGBoostTempModel(region="us", use_nws=True)   # Kalshi
```

Same model class, different training actuals. The `nws_daily` table provides the Kalshi
training targets, mirroring `wu_daily` schema.

### Data Model Changes

```sql
-- Add exchange column to existing tables
ALTER TABLE v2_orders ADD COLUMN exchange TEXT DEFAULT 'polymarket';
ALTER TABLE v2_positions ADD COLUMN exchange TEXT DEFAULT 'polymarket';

-- Kalshi-specific snapshot table (cleaner than shared market_snapshots)
CREATE TABLE kalshi_snapshots (
    id INTEGER PRIMARY KEY,
    market_ticker TEXT NOT NULL,        -- KXHIGHNY-26MAR30-B52
    event_ticker TEXT NOT NULL,         -- KXHIGHNY-26MAR30
    series_ticker TEXT NOT NULL,        -- KXHIGHNY
    city TEXT NOT NULL,
    target_date TEXT NOT NULL,
    bracket_lo REAL,                    -- NULL for edge-below
    bracket_hi REAL,                    -- NULL for edge-above
    yes_bid REAL,
    yes_ask REAL,
    no_bid REAL,
    no_ask REAL,
    last_price REAL,
    volume INTEGER,
    open_interest INTEGER,
    fetch_ts TEXT NOT NULL,
    UNIQUE(market_ticker, fetch_ts)
);

-- NWS daily actuals (for resolution comparison + model training)
CREATE TABLE nws_daily (
    id INTEGER PRIMARY KEY,
    city TEXT NOT NULL,
    date TEXT NOT NULL,
    max_temp REAL NOT NULL,             -- °F for US, °C for INTL
    station TEXT NOT NULL,              -- e.g., 'KNYC'
    product_id TEXT,                    -- NWS CLI product ID
    fetch_ts TEXT NOT NULL,
    UNIQUE(city, date)
);
```

### Potential Blockers

1. **NWS CLI unreliability**: CLI products are published by local NWS offices on varying
   schedules. Some offices publish by 7 AM, others by 11 AM. Need robust retry logic.

2. **International resolution source unknown**: NWS CLI is US-only. Kalshi INTL cities
   must use something else. If we cannot determine the source programmatically, we cannot
   build a resolution comparison for INTL cities.

3. **Rate limit at Basic tier**: 20 reads/sec with 44 cities x 6 brackets = 264 markets.
   Fetching orderbooks for all: 264/20 = ~13 seconds per sweep. Apply for Advanced tier.

4. **Fixed-point parsing**: All prices/counts are strings (`"0.1500"`, `"300.00"`).
   Must use `Decimal` not `float` to avoid precision bugs. Different from Polymarket's
   integer cents.

5. **Subpenny pricing**: If weather markets use `tapered_deci_cent`, our 1-cent price
   grid assumption breaks. Need to check `price_level_structure` per market and adapt
   order pricing logic.

 Here's the session summary for continuity:                                                                                                                                                                                
                                                                                                                                                                                                                          
  Session Summary (Mar 27-30, 2026)                                                                                                                                                                                         
                                                                                                                                                                                                                            
  Built: #68 HRRR Watcher, #67 Running Max, #74 BBO Logger, #75-77 Execution Routing (limit-first, trail bid, TP at bid), V2 METAR batch (37 cities), Open-Meteo current weather (INTL), Safety fallback TP (hold removed), 
  Istanbul + Mexico City onboarded, Conformal calibration fixed, Dashboard realistic P&L metrics.                                                                                                                           
                                                                                                                                                                                                                            
  Fixed: 30 bugs across 13 audit rounds.                                                                                                                                                                                    
   
  Performance: $352 realistic P&L on $2,500 (14.1% return, 7 days). Dry fiction is $973 — 64% haircut from slippage.                                                                                                        
                                                                                                                                                                                                                          
  Kalshi Research: Complete (961-line design doc). Station divergence study done — NYC/Chicago need separate NWS model. Same-station cities (Miami, Atlanta, Seattle, Dallas) ready in 1-2 weeks.                           
                                                                                                                                                                                                                          
  Key docs created/updated:                                                                                                                                                                                                 
  - docs/GO_LIVE_PLAYBOOK.md — 21 pre-live checks across 3 gates                                                                                                                                                          
  - docs/FUTURE_VERTICALS.md — expansion plan + pre-build playbook                                                                                                                                                          
  - docs/SESSION_2026-03-27_30.md — all 30 bugs with file:line                                                                                                                                                            
  - docs/KALSHI_DESIGN.md — full API research (961 lines)                                                                                                                                                                   
  - docs/CHANGELOG.md — detailed tabular format for Mar 29-30                                                                                                                                                               
  - docs/STRATEGY_NEXT.md — live execution reality section                                                                                                                                                                  
  - docs/TODO.md — pre-live items #74-79                                                                                                                                                                                    
                                                                                                                                                                                                                            
  What's next: Wait for data (BBO history, #67/#68 dual logs, post-fix execution). April 3: Gate 1 review. April 6: Gate 2 (BBO analysis). April 7: Go live ($500, 5 cities).                                               
                                                                                                                                                                                                                            
  15 supervised tasks running: signal_engine, model_reload, heartbeat, position_lifecycle, 4 collectors, hrrr_watcher, sync_bridge, trainer, clob_ws, ws_refresh, exit_monitor, bbo_logger.   