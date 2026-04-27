# V1 Architecture — Polymarket Weather Trading System

> Updated: 2026-03-17 | Status: Production (live + dry-run)
> Live pilot: $4K compounding, 20 cities, D-0/D-1
> Dry-run: $10K fixed bankroll, 21 cities, D-0/D-1/D-2

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         SCHEDULER (scheduler.py)                            │
│                    APScheduler + launchd KeepAlive                          │
│                                                                             │
│  ┌─────────────┐  ┌─────────────┐  ┌──────────────┐  ┌──────────────────┐  │
│  │  Forecast    │  │  Ensemble   │  │   Station    │  │     Market       │  │
│  │  Collector   │  │  Collector  │  │  Collector   │  │   Collector      │  │
│  │  (60 min)    │  │  (6 hr)     │  │  (60 min)    │  │   (30 min)       │  │
│  └──────┬───────┘  └──────┬──────┘  └──────┬───────┘  └───────┬──────────┘  │
│         │                 │                │                  │              │
│         └────────────┬────┴────────────────┴──────────────────┘              │
│                      ▼                                                      │
│              ┌───────────────┐                                              │
│              │   SQLite DB   │ ~/polymarket/data/weather_trading.db          │
│              │  (canonical)  │ 1.7 GB, WAL mode                            │
│              └───────┬───────┘                                              │
│                      │                                                      │
│  ┌───────────────────▼────────────────────────────────────────────────────┐  │
│  │                    AUTOEXEC (trading/autoexec.py)                      │  │
│  │                 Unified dry + live, every 30 min                       │  │
│  │                                                                        │  │
│  │  ┌────────────┐   ┌──────────────┐   ┌──────────────┐                 │  │
│  │  │  Bayesian  │   │   Signals    │   │   Executor   │                 │  │
│  │  │  Temp Model│──▶│  Generator   │──▶│  (CLOB API)  │                 │  │
│  │  │  (OLS)     │   │  (Kelly +    │   │              │                 │  │
│  │  │            │   │   Tiers)     │   │  DRY: DB     │                 │  │
│  │  └────────────┘   └──────────────┘   │  LIVE: CLOB  │                 │  │
│  │                                       └──────┬───────┘                 │  │
│  │  ┌────────────┐   ┌──────────────┐          │                         │  │
│  │  │  XGBoost   │   │   Shadow     │          │                         │  │
│  │  │  Model B   │──▶│   Logger     │          │                         │  │
│  │  │ (parallel) │   │  (no trade)  │          │                         │  │
│  │  └────────────┘   └──────────────┘          │                         │  │
│  └─────────────────────────────────────────────┼─────────────────────────┘  │
│                                                │                            │
│  ┌─────────────────────────────────────────────▼─────────────────────────┐  │
│  │                    LIVE TRADING LAYER                                  │  │
│  │                                                                        │  │
│  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌────────────┐   │  │
│  │  │ Risk Monitor│  │   Equity    │  │  Redemption │  │    TP      │   │  │
│  │  │ (Data API)  │  │ (Data API)  │  │ (Data API + │  │  Tracking  │   │  │
│  │  │ TP/SL check │  │ Compounding │  │  Relayer)   │  │  (DB only) │   │  │
│  │  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘  └─────┬──────┘   │  │
│  │         │                │                │               │           │  │
│  │         └────────────────┴────────────────┴───────────────┘           │  │
│  │                          │                                             │  │
│  │                ┌─────────▼──────────┐                                  │  │
│  │                │ Polymarket Data API │  Source of truth (live)          │  │
│  │                │ (no auth, read-only)│  Positions, P&L, Value          │  │
│  │                └────────────────────┘                                  │  │
│  └────────────────────────────────────────────────────────────────────────┘  │
│                                                                             │
│  ┌────────────────────────────────────────────────────────────────────────┐  │
│  │                    V2 (parallel, event-driven)                         │  │
│  │  Redis Streams + CLOB WebSocket + ModelServer + SignalEngine           │  │
│  │  (validation in progress, not yet executing)                           │  │
│  └────────────────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## Data Flow Diagram

```
                    COLLECTION LAYER
                    ================

Open-Meteo API ──────────┐
(11 NWP models)          │
(GFS, ECMWF, NBM,       ├──▶ nwp_forecasts table
 HRRR, ICON, GEM,       │    (city, model, valid_date, high_f/high_c, lead_hours)
 UKMO, JMA, KMA,        │
 CMA, Arpege,           │
 GraphCast)              │
                         │
Open-Meteo Ensemble ─────┤──▶ ensemble_forecasts table
(GFS/ECMWF 51-member)   │    (city, high_mean, high_std, high_spread)
                         │
IEM ASOS / METAR / NWS ─┤──▶ station_obs_hourly table
(real-time station obs)  │    (station, obs_time, temp_f/temp_c)
                         │
WU API (daily) ──────────┤──▶ wu_daily / station_daily table
(resolution source)      │    (station, date, max_temp_f/max_temp_c)
                         │
Gamma API ───────────────┘──▶ market_snapshots table
(temperature events,          (condition_id, city, market_date, bucket_label,
 tag_id=84)                    yes_price, no_price, volume, clob_token_yes/no)


                    MODEL LAYER
                    ===========

nwp_forecasts ──────┐
ensemble_forecasts ──┤──▶ BayesianTempModel.predict_from_db()
station_daily ───────┤    │
wu_daily ────────────┘    │  Per-lead OLS regression (D-0, D-1, D-2)
                          │  Pre-regression debiasing
                          │  Rolling bias correction
                          │  Ensemble spread via delta calibration
                          │
                          ▼
                    posterior_mean, posterior_std
                          │
                          ▼
                    generate_signals()
                    │  For each bucket:
                    │  1. P(temp in bucket) from CDF
                    │  2. Edge = our_prob - mkt_prob
                    │  3. Kelly fraction (half-Kelly)
                    │  4. Tier-based side policy
                    │  5. Budget caps
                    │
                    ▼
              List of {side, bucket, size_usd, edge, our_prob, mkt_prob}


                    EXECUTION LAYER (per mode)
                    ==========================

                    ┌────────────────────────────────┐
                    │         DRY-RUN MODE           │
                    │                                │
                    │  Signal ──▶ DB dedup check     │
                    │         ──▶ Log to order_log   │
                    │              (status=dry_run)  │
                    │         ──▶ Auto-resolve via   │
                    │              WU API / Polymarket│
                    └────────────────────────────────┘

                    ┌────────────────────────────────────────────┐
                    │              LIVE MODE                      │
                    │                                            │
                    │  Signal ──▶ Data API dedup (position?)     │
                    │         ──▶ CLOB /price (live pricing)     │
                    │         ──▶ Re-check edge at live price    │
                    │         ──▶ Build + sign GTC limit order   │
                    │         ──▶ Post to CLOB                  │
                    │         ──▶ Log to order_log + tp_tracking │
                    │                                            │
                    │  Risk ───▶ Data API /positions             │
                    │         ──▶ Check TP (3x entry, sell 50%) │
                    │         ──▶ Check SL (30-50% loss)        │
                    │         ──▶ Daily loss cap (8% equity)    │
                    │                                            │
                    │  Equity ─▶ Data API /value + wallet USDC  │
                    │         ──▶ Compounding bankroll           │
                    │         ──▶ Log to live_equity_log         │
                    │                                            │
                    │  Redeem ─▶ Data API /positions?redeemable  │
                    │         ──▶ CLOB /markets (winner check)  │
                    │         ──▶ CTF redeemPositions (Relayer)  │
                    └────────────────────────────────────────────┘
```

---

## Polymarket API Reference

### 1. Data API (https://data-api.polymarket.com)

**Auth**: None (wallet address in query string)
**Wallet**: configured at runtime via query string or environment

| Endpoint | Method | Purpose | Used In |
|----------|--------|---------|---------|
| `/positions?user={wallet}&limit=500&sizeThreshold=0.01` | GET | Open positions with size, avgPrice, currentValue, cashPnl, curPrice, redeemable | `data_api.py`, `executor.py` (dedup), `risk.py` (TP/SL), `equity.py`, `redeem.py` |
| `/closed-positions?user={wallet}&limit=500` | GET | Settled positions with realizedPnl, avgPrice, timestamp | `data_api.py`, `risk.py` (daily loss) |
| `/value?user={wallet}` | GET | Total portfolio value (single number). Returns `[{user, value}]` | `data_api.py`, `equity.py` |
| `/activity?user={wallet}&start={ISO_ts}` | GET | Trade activity filtered by timestamp | `data_api.py` |

**Response shape** (`/positions`):
```json
{
  "conditionId": "0xabc...",
  "title": "Will the high temperature in NYC be 56-57°F on March 17?",
  "outcome": "Yes",
  "size": 43.3,
  "avgPrice": 0.11,
  "curPrice": 0.19,
  "currentValue": 8.23,
  "cashPnl": 3.47,
  "initialValue": 4.76,
  "percentPnl": 72.9,
  "redeemable": false,
  "endDate": "2026-03-17T00:00:00Z"
}
```

### 2. CLOB REST API (https://clob.polymarket.com)

**Auth**: py-clob-client SDK (private key + API creds, signature_type=2)

| Endpoint | Method | Purpose | Used In |
|----------|--------|---------|---------|
| `/price?token_id={id}&side=BUY` | GET | Best executable price (neg-risk aware). **Primary live pricing source.** | `executor.py:_get_clob_live_price()` |
| `/midpoint?token_id={id}` | GET | Midpoint price (fallback if `/price` fails) | `executor.py:_get_clob_live_price()` |
| `/order-book/{token_id}` | GET | Full order book (bids/asks). **Note**: raw books show penny stubs for neg-risk markets — use `/price` instead. | `executor.py` (spread logging) |
| `/markets/{conditionId}` | GET | Market metadata + resolution. `tokens[].winner` is the on-chain resolution gate. | `redeem.py` (redemption gate) |
| SDK: `client.post_order(order, GTC)` | POST | Place GTC limit order on CLOB | `executor.py` |
| SDK: `client.cancel(order_id)` | DELETE | Cancel single order | `fills.py`, `risk.py` |
| SDK: `client.get_order(order_id)` | GET | Get order status (`size_matched`, `original_size`). Returns `None` for fully matched. | `fills.py` |
| SDK: `client.get_balance_allowance()` | GET | Wallet USDC balance (6 decimal places) | `equity.py` |

**Key insight — neg-risk pricing**:
Weather markets are neg-risk. Raw order books (`/order-book`) show penny bids ($0.01) and 99¢ asks ($0.99) — these are stubs, not real liquidity. Real prices come from cross-matching across YES/NO books. Always use `/price?side=BUY` for executable prices.

**Order placement flow**:
```python
client = ClobClient(CLOB_URL, key=private_key, chain_id=137,
                    signature_type=2, funder=proxy_wallet)
client.set_api_creds(client.create_or_derive_api_creds())

order = client.create_order(OrderArgs(
    token_id=token_id,
    price=round(price, 2),
    size=shares,
    side=BUY,
    fee_rate_bps=0,
))
result = client.post_order(order, OrderType.GTC)
```

### 3. CLOB WebSocket (wss://ws-subscriptions-clob.polymarket.com/ws/market)

**Auth**: None | **Used in**: `v2/clob_ws.py` (V2 only)

| Message | Direction | Purpose |
|---------|-----------|---------|
| `{type: "market", assets_ids: [...]}` | Client→Server | Subscribe to token price feeds (max 50/msg) |
| `[{market, asset_id, bids, asks, timestamp}]` | Server→Client | Initial book snapshot (list) |
| `{market, price_changes: [{asset_id, price, best_bid, best_ask, side, size}]}` | Server→Client | Incremental price updates (dict) |

- Auto-reconnect with exponential backoff (1s → 60s)
- Ping/pong heartbeat every 30s
- Prices cached in Redis with 2-min TTL

### 4. Gamma API (https://gamma-api.polymarket.com)

**Auth**: None

| Endpoint | Method | Purpose | Used In |
|----------|--------|---------|---------|
| `/events?tag_id=84&active=true&closed=false&limit=50` | GET | Discover temperature market events | `collectors/market_collector.py` |

Returns event titles, market questions (bucket labels), condition IDs, CLOB token IDs, prices, volumes. Weather tag = 84. Paginated (50/page, max 10 pages).

### 5. Relayer API (https://relayer-v2.polymarket.com)

**Auth**: Builder API credentials (key/secret/passphrase)

| Operation | Purpose | Used In |
|-----------|---------|---------|
| `RelayClient.execute(transactions)` | Submit batch CTF redemption via proxy wallet | `redeem.py` |
| `RelayClient.poll_until_state(tx_id)` | Poll until transaction confirmed | `redeem.py` |

CTF contract: `0x4D97DCd97eC945f40cF65F87097ACe5EA0476045`
USDC collateral: `0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174`
Gasless execution through Safe proxy wallet.

### 6. External Weather APIs

| API | Base URL | Purpose | Rate Limit |
|-----|----------|---------|------------|
| Open-Meteo | `https://api.open-meteo.com/v1` | NWP forecasts (11 models) | 201/burst, 10K/day |
| Open-Meteo Historical | `https://historical-forecast-api.open-meteo.com/v1` | NWP backfill | Same |
| Weather Underground | `https://api.weather.com/v2` | Resolution source (matches Polymarket) | Key-based |
| IEM ASOS | `https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py` | Real-time station obs | None documented |
| NWS | `https://api.weather.gov` | Station obs (backup) | None documented |

---

## Database Schema (Key Tables)

| Table | Purpose | Key Columns |
|-------|---------|-------------|
| `nwp_forecasts` | NWP model predictions | city, model, valid_date, high_f, high_c, lead_hours, fetch_ts |
| `ensemble_forecasts` | Ensemble spread data | city, model, valid_date, high_mean_f/c, high_std_f/c, high_spread_f/c |
| `station_obs_hourly` | Real-time observations | station, obs_time, temp_f, temp_c, source |
| `station_daily` | Daily max/min temps | station, date, max_temp_f, max_temp_c, source |
| `market_snapshots` | Polymarket prices | condition_id, city, market_date, bucket_label, yes_price, no_price, clob_token_yes/no |
| `order_log` | All orders (dry + live) | market_date, bucket, side, price, size_usd, status, city, edge, order_id |
| `tp_tracking` | Take-profit state (live) | condition_id, original_size, tp_taken_at, tp_sell_order_id |
| `spread_log` | Bid/ask at order time | order_id, bid, ask, spread, fill_price |
| `live_equity_log` | Equity snapshots | wallet_balance, effective_bankroll, total_equity, n_open_positions |
| `calibration_state` | Model fit state | city, coefficients, residual_std, delta, per_lead_state |
| `collector_log` | Collection audit trail | collector, ts, status, rows_inserted, message |

---

## File Map

```
polymarket/
├── config.py                    # 21 cities, allocations, bankroll, secrets
├── scheduler.py                 # APScheduler: collectors + autoexec (30 min)
│
├── collectors/
│   ├── db.py                    # SQLite schema, open_db(), get_db()
│   ├── forecast_collector.py    # Open-Meteo NWP (11 models)
│   ├── ensemble_collector.py    # Open-Meteo ensemble spreads
│   ├── station_collector.py     # IEM/METAR/NWS station obs
│   ├── market_collector.py      # Gamma API → market_snapshots
│   └── wu_collector.py          # WU API daily temps (resolution source)
│
├── models/
│   ├── bayesian_temp.py         # OLS regression + Bayesian posterior
│   ├── xgboost_temp.py          # XGBoost Model B (shadow mode)
│   ├── signals.py               # Signal generation: edge, Kelly, tiers
│   ├── live_tracker.py          # Intraday posterior narrowing
│   └── comparison.py            # Model comparison utilities
│
├── trading/
│   ├── executor.py              # Order placement (dry DB / live CLOB)
│   ├── autoexec.py              # Unified dry+live execution loop
│   ├── data_api.py              # DataAPIClient (live source of truth)
│   ├── risk.py                  # RiskMonitor (TP/SL) + RiskLimits
│   ├── equity.py                # Compounding bankroll, equity snapshots
│   ├── redeem.py                # CTF redemption via Relayer
│   ├── positions.py             # PositionManager (dry-run only)
│   ├── fills.py                 # Fill tracking (dry-run only)
│   ├── reconcile.py             # CLOB reconciliation (diagnostic only)
│   └── dry_pnl.py               # Dry-run P&L resolution (WU/Polymarket)
│
├── v2/                          # V2 async event-driven (parallel)
│   ├── main.py                  # Async event loop + task supervisor
│   ├── signal_engine.py         # Event-driven signals (Redis Streams)
│   ├── clob_ws.py               # CLOB WebSocket price feed
│   ├── event_bus.py             # Redis Streams pub/sub
│   ├── redis_client.py          # Redis hydration + async client
│   ├── sync_bridge.py           # SQLite→Redis sync (60s)
│   ├── model_server.py          # In-memory model predictions (<10ms)
│   └── model_trainer.py         # Background fitting (6h interval)
│
├── scripts/
│   ├── health_check.py          # Pipeline health (collectors, DB, Redis, Data API)
│   ├── daily_summary.py         # D-0 resolved + new orders by city
│   ├── backtester.py            # Walk-forward backtest
│   ├── agents/                  # Operational agents
│   │   ├── health_ops.py        # Health + dry/live P&L reporting
│   │   ├── code_audit.py        # Static analysis + Data API checks
│   │   ├── edge_analysis.py     # Backtest + live edge calibration
│   │   └── integration_test.py  # Schema + data flow + Data API tests
│   └── ...                      # backfill, sim, compare scripts
│
├── dashboard_v2.py              # Dash/Plotly dashboard (port 8060)
├── polymarket_dashboard.html    # Standalone live portfolio dashboard
├── serve_dashboard.py           # FastAPI server (port 8062)
└── docs/
    ├── ARCHITECTURE_V1.md       # This file
    ├── ARCHITECTURE_V2.md       # V2 async architecture
    ├── CHANGELOG.md             # Change history
    ├── TODO.md                  # Wave/phase roadmap
    ├── STRATEGY.md              # Trading strategy
    └── ANALYSIS.md              # Performance analysis
```

---

## Dual-Mode Architecture

The system runs **two isolated execution modes** simultaneously:

| Aspect | Dry-Run | Live |
|--------|---------|------|
| Bankroll | $10K fixed | $4K compounding |
| Position tracking | SQLite `positions` table | Polymarket Data API |
| Order placement | Log to `order_log` (status=dry_run) | GTC limit on CLOB |
| Pricing | Market snapshot (10-min) | CLOB `/price` (real-time) |
| Dedup | DB positions + order_log | Data API + order_log |
| Resolution | WU API + Polymarket fallback | UMA Oracle (on-chain) |
| Risk monitor | DB exits table | Data API positions |
| Equity | Fixed $10K | Wallet USDC + position value |
| Fill tracking | N/A (binary resolution) | Data API reflects fills |
| Redemption | N/A | CTF via Relayer |
| Lead time | D-0/D-1/D-2 | D-0/D-1 only |
| Cities | 21 (incl. Hong Kong) | 20 (excl. Hong Kong) |

Both modes share: model fitting, signal generation, tier/side policy, edge thresholds, budget caps.

---

## Key Design Decisions

1. **Data API as source of truth (live)**: Eliminated 6 tightly-coupled DB modules (positions, exits, fills, reconcile) that caused 3 sync incidents in one week. Data API always reflects CLOB reality.

2. **CLOB `/price` for live pricing**: Raw order books show penny stubs on neg-risk markets. The `/price` endpoint returns real executable prices accounting for cross-matching.

3. **WU API for dry-run resolution**: Weather Underground matches Polymarket's resolution source. Station data disagrees ~30% of the time (different measurement methodology).

4. **Half-Kelly sizing**: Full Kelly is too aggressive for binary weather markets with concentrated P&L (top 5 trades = 94% of profit).

5. **Lotto NO thesis**: YES side has 15% win rate but 95% ROI — the strategy's alpha comes from cheap YES bets on unlikely outcomes that occasionally pay 10-20x.

6. **V2 parallel operation**: V2 runs alongside V1 for validation. Same models, event-driven instead of polling. Will replace V1 execution after Wave 7 validation.
