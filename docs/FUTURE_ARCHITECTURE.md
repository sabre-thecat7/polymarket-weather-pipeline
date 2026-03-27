# Future Architecture — Plugin-Based Trading Engine

> Status: VISION — reference for post-Wave 8 refactor
> Created: 2026-03-20
> Not actionable until weather trading is live and profitable.

---

## Current State

Purpose-built weather temperature trading system for Polymarket. The signal pipeline
(models, collectors, features) is weather-specific. The execution infrastructure (OMS,
risk gate, CLOB gateway, event bus) is generic and reusable.

## Target State

A plugin-based trading engine that supports any binary outcome market on Polymarket
or Kalshi. Each market type is a self-contained plugin. The core engine handles
execution, risk, and infrastructure.

```
Trading Engine (generic)
├── Market Plugin: Weather Temperature
│   ├── Data collectors (NWP, station, ensemble)
│   ├── Model (Bayesian OLS + XGBoost)
│   ├── Signal generator (bucket probabilities)
│   └── Config (cities, models, allocations)
│
├── Market Plugin: Sports (future)
│   ├── Data collectors (odds APIs, injury feeds)
│   ├── Model (ELO, regression, whatever)
│   ├── Signal generator (win probabilities)
│   └── Config (teams, leagues)
│
├── Market Plugin: Crypto Price (future)
│   ├── Data collectors (exchange feeds)
│   ├── Model (volatility, mean reversion)
│   ├── Signal generator (price range probabilities)
│   └── Config (assets, exchanges)
│
└── Core Engine (shared)
    ├── OMS (order state machine)
    ├── Execution algos (taker, limit, iceberg)
    ├── Risk gate (position limits, loss caps)
    ├── Position management (TP/SL, trailing)
    ├── CLOB gateway (Polymarket/Kalshi API)
    ├── Event bus (Redis Streams)
    ├── Data storage (SQLite + Redis)
    └── Observability (logging, metrics, alerts)
```

## Plugin Interface

Each market plugin implements:

```python
class MarketPlugin(ABC):
    """Interface for market-specific trading logic."""

    @property
    def name(self) -> str:
        """Plugin name (e.g., 'weather', 'sports', 'crypto')."""

    def get_collectors(self) -> list[AsyncCollector]:
        """Return data collectors for this market type."""

    def get_model(self) -> Model:
        """Return the prediction model."""

    def generate_signals(self, data) -> list[Signal]:
        """Generate trading signals from collected data."""

    def get_config(self) -> dict:
        """Return market-specific config (assets, allocations, etc.)."""

    def get_market_filter(self) -> callable:
        """Return a filter to identify this plugin's markets on the exchange."""
```

## What's Already Generic (reusable today)

- `v2/collectors/base.py` — AsyncCollector with dual-write, fingerprint dedup
- `v2/event_bus.py` — Redis Streams pub/sub
- `v2/main.py` — Task supervisor with auto-restart
- `v2/clob_ws.py` — CLOB websocket price feed
- `v2/collectors/market.py` — Polymarket event discovery (change tag filter for other markets)
- `utils.py` — Parsing helpers, HTTP retry
- `trading/data_api.py` — Polymarket Data API client
- `trading/redeem.py` — CTF redemption
- `trading/equity.py` — Bankroll tracking
- Wave 7 OMS, risk gate, execution algos, position management — all market-agnostic

## What Needs Abstraction (during refactor)

- Extract `SignalPlugin` interface from current weather-specific code
- Move weather code into `plugins/weather/` directory
- Core engine imports plugins dynamically based on config
- Each plugin registers its own collectors, models, and signal generators
- OMS, risk gate, execution algos don't know what market they're trading

## Multi-Exchange Refactor Plan (pre-Kalshi)

When adding Kalshi (or any second exchange), these components need isolation:

| Component | Current | Needed |
|-----------|---------|--------|
| `v2_orders` | No exchange column | Add `exchange` column or use mode isolation (`kalshi-dry`) |
| `v2_positions` | No exchange column | Same as above |
| Bankroll | Single pool per mode | Per-exchange bankroll (separate wallets) |
| Budget tracking | Single `_load_deployed_capital` | Per-exchange deployed capital |
| Market collector | Polymarket Gamma API only | Add Kalshi market collector |
| Resolution source | WU (Polymarket) | WU + NWS (Kalshi uses NWS) |
| Prediction model | OLS/XGB trained on WU actuals | Add NWS-calibrated variant for Kalshi |
| Exchange adapter | `v2/exchange.py` (Polymarket CLOB) | Add `v2/kalshi_exchange.py` (Kalshi REST) |
| Dashboard | Single exchange | Exchange filter on all endpoints |

**Quick path (mode isolation)**: Use `kalshi-dry`/`kalshi-live` modes. Existing mode system isolates everything. Zero schema changes. Works immediately.

**Clean path (exchange column)**: Add `exchange` column to `v2_orders`/`v2_positions`. Migration + update queries. Better long-term but more effort.

**Recommendation**: Start with mode isolation. Migrate to exchange column when running 3+ exchanges.

## Precipitation Extension Plan

Minimal changes needed — same exchange, same infrastructure:

| Component | Change |
|-----------|--------|
| Prediction model | Retrain OLS/XGB with `precipitation_sum` as target (already collected as feature) |
| Model Registry | Add `precip-ols`, `precip-xgb` variants |
| Market discovery | New Polymarket tag for precipitation markets |
| Bucket parsing | New format ("0-0.5 in", "≥1 in") in `_check_bucket_match` |
| Signal engine | Route precip signals through separate model variants |
| Everything else | Unchanged — OMS, risk gate, TP, ExitMonitor all market-agnostic |

## When to Refactor

After Wave 8 (observability + deployment) is complete and weather trading is live
and profitable. Don't abstract prematurely — build the concrete system first,
extract patterns when adding the second market type.

## Potential Market Plugins

| Market | Data Sources | Model Approach | Edge Source |
|--------|-------------|---------------|-------------|
| Weather Temperature | NWP forecasts, station obs, ensemble | OLS + XGBoost + Bayesian | Multi-model ensemble, resolution source matching |
| Sports | Odds APIs, injury reports, team stats | ELO, logistic regression | Injury news speed, line movement |
| Crypto Price | Exchange feeds, on-chain data | Volatility models, mean reversion | Cross-exchange arb, funding rate |
| Elections/Politics | Polling data, prediction markets | Polling aggregation, sentiment | Poll aggregation speed |
| Economics (CPI, GDP) | Fed data, nowcasting models | Econometric models | Nowcasting accuracy |

## Exchange Support

| Exchange | Status | API |
|----------|--------|-----|
| Polymarket | Active — weather trading live | CLOB REST + WebSocket + CTF |
| Kalshi | Researched (see docs/archive/KALSHI.md) | REST API, NWS CLI resolution |
| Future exchanges | — | Plugin per exchange's API |
