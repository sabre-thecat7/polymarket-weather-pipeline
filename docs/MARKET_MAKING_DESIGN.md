# Market Making Design — Polymarket Weather Markets

> **Status**: BUILT — dry-run active since 2026-04-07
> **Created**: 2026-03-30 | **Updated**: 2026-04-07
> **Depends on**: BBO history (3M rows analyzed), V2 dry-run validation (#34)
> **Bankroll**: $2,000 separate from directional ($2,500), dynamic/compounding
> **Target**: Validate dry-run through Apr 14, live after 7-day validation
>
> **Key decisions (Apr 7)**:
> - Informed/hybrid MM — isotonic-calibrated `bucket_probs` as fair value, NOT symmetric
> - Separate `MMOrderManager` (own state machine, own tables), shares `Exchange` + `RiskGate`
> - 0% maker fee + 25% taker rebate → quote ALL 44 cities, quote tight (65% of spread)
> - `post_only=true` always (5% taker fee destroys edge)
> - Dir signal on same bucket → lean MM quotes harder (no duplicate positions)
> - 30s requote cycle + event-driven immediate (BBO >1c, model reprice, METAR alert)
> - 3-layer risk: inventory limits → adverse selection defense → time-aware sizing
> - Separate MM dashboard

---

## Hybrid MM + Directional Edge (2026-04-06 BBO Analysis)

### Market Structure
- 44 cities, avg 10 buckets per city-date = ~400 quotable markets
- We trade 3.4 buckets directionally (edge signals), 6.6 sit idle (66%)
- Avg spread: US 2.4c median, INTL 4.4c median
- Tight markets (<3c): NYC, London, Chicago, Sao Paulo (16 cities)
- Wide markets (>6c): Busan, Panama City, Amsterdam, Helsinki

### Three Modes Per Bucket
1. **MM only** (no edge, ~7 buckets): symmetric bid/ask, earn spread
2. **Edge + leaned MM** (~3 buckets): lean toward signal, earn spread + directional
3. **No quote** (spread too thin or no depth): skip

### Revenue Estimates (38 cities)
| Scenario | Fill% | Size | Daily | Monthly | Annual |
|----------|-------|------|-------|---------|--------|
| Conservative | 10% | $5 | $8 | $226 | $2.7K |
| Moderate | 15% | $10 | $45 | $1,354 | $16.5K |
| Aggressive | 25% | $15 | $226 | $6,768 | $82K |

### Spread vs Edge (our positions)
| Segment | Avg Edge | Avg Spread | Edge Eaten |
|---------|----------|-----------|-----------|
| NO expensive | 16.1% | 4.3c | 27% |
| YES lotto | 12.5% | 5.2c | 41% |
| YES edge 5%+ | 15.2% | 4.9c | 32% |

### Best Entry Time
- Tightest spreads: 18:00-19:00 ET (4.0c avg)
- Widest spreads: 3:00-4:00 ET (6.3c avg)

### Architecture (modular, no model dependency)
- MM engine is a standalone module -- reads BBO from WebSocket, quotes independently
- Does NOT depend on signal engine, OLS, or XGB models
- Only input: current BBO + optional fair value from model (for leaned quotes)
- Separate position tracking from directional positions
- Separate P&L attribution (MM revenue vs directional edge)

---

## 1. Executive Summary

The directional strategy has a 64% haircut from dry P&L to realistic P&L, almost entirely from slippage. On $5,900 wagered over 7 days, $1,510 was lost to entry/exit slippage (25.6%). Market making eliminates this problem: instead of crossing the spread, we *are* the spread.

**Revenue model**: Post resting bids and asks on temperature buckets. When both sides fill, capture the spread minus fees. When only one side fills, the position resolves binary ($0 or $1) -- managed by the same trailing TP that handles directional positions.

**Why weather markets are good for MM**:
- Spreads are wide (5-20% typical on mid-price buckets) due to thin liquidity
- Polymarket offers maker rewards (rebates for providing liquidity)
- Markets resolve daily -- inventory auto-clears every 24h
- Model provides fair-value opinion on every bucket (informed quoting, not blind)
- 38 cities x ~10 active buckets each = ~380 quoting opportunities per day
- Mid-price buckets (10-50 cents) have the widest spreads and are exactly where our directional strategy underperforms

**Conservative target**: $10-50/day on $500 bankroll (2-10% daily). This is a spread-capture business, not a directional bet.

---

## 2. Strategy Overview

### Two Operating Modes

| Mode | When | What |
|------|------|------|
| **Symmetric MM** | Model has no strong opinion (edge <3%) | Quote both sides around market mid, earn pure spread |
| **Leaned MM** | Model has opinion (edge 3-10%) | Shift quotes toward model fair value, earn spread + directional lean |

In both modes we post resting limit orders (maker orders). We never cross the spread unless closing an inventory position that exceeds limits.

### Three Segments

| Segment | Bucket Price | Spread Characteristic | MM Strategy |
|---------|-------------|----------------------|-------------|
| **Lotto** | <10 cents | Wide (5-15 cents), low volume | Wide quotes, small size, high margin per fill. Let directional handle these -- MM only if spread >10 cents. |
| **Core** | 10-50 cents | Widest (8-20 cents), medium volume | **Primary MM target.** Directional strategy loses here but spreads are fattest. Quote both sides aggressively. |
| **Expensive** | >50 cents | Tighter (3-8 cents), higher volume | Tighter quotes, larger size, lower margin per fill but higher turnover. Complement directional NO strategy. |

### Why Core is the Sweet Spot

The directional strategy's P&L by segment after slippage (from STRATEGY_NEXT.md):

| Segment | Directional P&L | Note |
|---------|----------------|------|
| YES lotto (<10 cents) | +$224 | **Winner** -- keep directional |
| YES core (10-50 cents) | -$88 | **Loser** -- replace with MM |
| NO cheap (<30 cents) | +$100 | **Winner** -- keep directional |
| NO mid (30-60 cents) | +$10 | **Thin** -- supplement with MM |
| NO expensive (>60 cents) | -$40 | **Loser** -- replace with MM |

MM turns the two losing segments into revenue generators by earning the spread instead of paying it.

---

## 3. Quote Placement Logic

### 3.1 Fair Value Estimation

Isotonic-calibrated `bucket_probs` from `ModelServer.predict()` are the **primary** fair value source. The blend with market mid is a fallback only when calibration has insufficient data.

**Primary (calibration has >= 50 samples)**:
```python
fair_value = calibrated_prob   # clamped to [0.01, 0.99]
method = "calibrated"
```

**Fallback (calibration has < 50 samples)**:
```python
# 70% calibrated + 30% market (ISOTONIC_BLEND_WEIGHT = 0.70 in mm_config.py)
fair_value = 0.70 * calibrated_prob + 0.30 * market_mid
method = "blended"
```

**No model available**:
```python
fair_value = market_mid
method = "market"
```

See `mm_engine.py:compute_fair_value()` for implementation. Constants: `ISOTONIC_MIN_SAMPLES=50`, `ISOTONIC_BLEND_WEIGHT=0.70` in `mm_config.py`.

### 3.2 Spread Calculation

The minimum profitable spread must cover:
1. **Adverse selection cost** -- fills that lose money because informed traders crossed our quote
2. **Binary resolution risk** -- one side resolves to $0, the other to $1
3. **Fees** -- Polymarket: ~0% (maker rewards offset), Kalshi: 1.6% maker at 10 cents

**Actual spread formula** (from `mm_engine.py:compute_spread()`):
```python
# Base: fraction of market spread, floored at 3c
base = max(QUOTE_WIDTH_FLOOR, market_spread * QUOTE_WIDTH_RATIO)  # max(0.03, spread * 0.65)
# Cap at market spread (before TOD — want to improve best bid/ask)
base = min(base, market_spread)
# TOD multiplier: applied AFTER market cap
spread = base * get_tod_multiplier(local_hour)
# Final floor enforcement
spread = max(spread, QUOTE_WIDTH_FLOOR)
```

Constants: `QUOTE_WIDTH_FLOOR=0.03` (3c), `QUOTE_WIDTH_RATIO=0.65`, `MIN_SPREAD_TO_QUOTE=0.03` (skip if market spread < 3c).

**Quote prices**:
```python
bid = round(max(fair_value - spread / 2, 0.01), 2)
ask = round(min(fair_value + spread / 2, 0.99), 2)
```

**Directional signal lean**: When a directional signal fires on the same bucket, the fair value is shifted toward the signal direction. The lean factor is 30% of the directional edge (`DIR_LEAN_FACTOR = 0.3`). Signals expire after 6 hours.

```python
fair_value = fair_value + dir_edge * 0.3   # 30% of directional edge shifts FV
fair_value = clamp(fair_value, 0.01, 0.99)
```

**Three quote modes** (tagged for analytics, classified by `classify_quote_mode()` in `mm_engine.py`):

| Mode | Condition | Behavior |
|------|-----------|----------|
| `symmetric` | \|edge\| < 3% | Balanced bid/ask around fair value |
| `lean_mild` | \|edge\| >= 3% and < 5% | Slight quote lean toward model signal |
| `lean_strong` | \|edge\| >= 5% | Strong lean toward model signal |

Constants: `LEAN_MILD_EDGE=0.03`, `LEAN_STRONG_EDGE=0.05` in `mm_config.py`.

### 3.3 Quote Size

Base size is quarter-Kelly (from `mm_engine.py:compute_size()`):

```python
# Kelly for binary MM: spread / (2 * p * (1-p))
kelly = spread / (2 * fair_value * (1 - fair_value))
size = kelly * mm_bankroll * MM_KELLY_FRACTION       # 0.25 = quarter-Kelly
size = clamp(size, MIN_QUOTE_USD, MAX_QUOTE_USD)     # [$5, $15]
```

Note: Conformal width integration for dynamic sizing is deferred (not yet implemented).

**Size limits** (from `mm_config.py`):

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| `MAX_QUOTE_USD` | $15 | Per-quote cap |
| `MIN_QUOTE_USD` | $5 | Polymarket minimum (5 shares) |
| `MM_KELLY_FRACTION` | 0.25 | Quarter-Kelly for MM sizing |
| `MAX_NET_PER_BUCKET_USD` | $25 | Per-bucket net exposure |
| `MAX_GROSS_PER_CITY_USD` | $100 | Per-city gross exposure |
| `MAX_QUOTABLE_BUCKETS` | 6 | Max buckets to quote per city |

---

## 4. Inventory Management

### 4.1 The Binary Market Problem

Traditional MM delta-hedges inventory in the underlying. Weather markets are binary -- there is no underlying to hedge. Every fill creates naked directional exposure that resolves to $0 or $1.

This means inventory management is survival-critical. Unchecked inventory = unhedged directional bet.

### 4.2 Inventory Limits

Enforced by `InventoryTracker` in `v2/mm_oms.py`. Constants from `mm_config.py`:

| Parameter | Value | Action When Breached |
|-----------|-------|---------------------|
| `MAX_NET_PER_BUCKET_USD` | $25 | Pull quote on overweight side |
| `MAX_GROSS_PER_CITY_USD` | $100 | Pull all quotes for this city |
| Portfolio cap | MM bankroll (dynamic) | Pull all MM quotes globally |

**When inventory exceeds limit on one side**:
1. Pull the quote on that side (stop accumulating)
2. Keep the opposite quote live (let it reduce inventory)
3. If inventory is >2x limit, post aggressive opposite quote at market mid (actively unwind)

### 4.3 Natural Inventory Decay

Weather markets resolve daily. Every position either goes to $1 or $0 at resolution time (~midnight ET for next-day high). This means:

- **D-1 markets**: Inventory held for ~24h max before binary resolution
- **D-0 markets**: Inventory held for <12h before resolution
- No need to close out positions before expiry -- let them resolve

This is a massive advantage over equity/crypto MM where inventory can persist indefinitely.

### 4.4 Interaction with Directional Book

**Actual implementation (Apr 7)**: MM positions are tracked in `mm_positions` (separate table, NOT shared with directional `v2_positions`). No `origin` column needed. P&L is naturally separated by table.

| MM Fill Scenario | Treatment |
|-----------------|-----------|
| MM fill aligns with directional signal | Position in `mm_positions`. Directional signal leans the MM quotes (via `on_directional_signal()`). |
| MM fill, no directional signal | Position held to binary resolution. Spread was the edge. |
| Both sides fill (round-trip) | FIFO matched in `mm_dry_sim.py:match_round_trips()`. Spread P&L booked immediately. |
| Single-side fill | Resolves via `dry_resolver.py` with `positions_table="mm_positions"`. |

---

## 5. Adverse Selection Defense

Weather markets have real information flow. METAR station reports update every 1-2 minutes, and forecast models update several times per day. An informed participant could see a METAR jump before our model re-prices, picking off our stale quotes.

### 5.1 Quote Pulling Triggers

| Event | Detection | Action | Resume |
|-------|-----------|--------|--------|
| METAR temperature jump (>2 degrees F in 30 min) | Intraday METAR feed | Pull all quotes for that city | After model re-prices (5-10 min) |
| NWP forecast revision | `fetch_ts` change in `nwp_forecasts` | Pull all D-0 quotes for affected cities | After `predict_from_db()` runs |
| High volatility (price moved >5 cents in 5 min) | BBO logger delta detection | Widen spread by 2x for 10 min | Auto-revert after cooldown |
| Exchange halt / WebSocket disconnect | clob_ws connection state | Pull all quotes immediately | After reconnection + book rebuild |

### 5.2 Time-of-Day Scheduling

Information asymmetry is not constant. Resolution happens when the daily high temperature is recorded, typically between 12:00-17:00 local time for each city.

TOD multiplier is applied AFTER the market spread cap (so widening works during peak hours). From `mm_config.py:TOD_SCHEDULE`:

| Time Window (city-local) | Multiplier | Rationale |
|--------------------------|-----------|-----------|
| 00:00-10:00 | 1.0x | Overnight/morning: standard |
| 10:00-14:00 | 1.5x | Peak temperature hours: widen 50% |
| 14:00-17:00 | 2.0x | Near-resolution: widen 100% |
| 17:00-24:00 | 1.0x | Next-day markets: standard |

Cross-reference with V1 timing analysis: avoid hours 11, 15, 17, 23 ET (PF < 1.0 for directional). MM may still be profitable at these hours because spread > adverse selection cost.

### 5.3 Conformal Width as Defense (DEFERRED)

**Not yet implemented.** Design intent: widen spread when the model is uncertain. Deferred to post-validation along with conformal sizing. Current spread is determined solely by market spread x ratio + TOD multiplier.

---

## 6. Bucket Selection

Not every bucket is worth quoting. The QuoteEngine selects buckets based on:

### 6.1 Include Criteria

| Criterion | Threshold | Why |
|-----------|-----------|-----|
| Spread > min profitable | spread > 3 cents (`MIN_SPREAD_TO_QUOTE`) | Must exceed fee + adverse selection |
| Fair value opinion exists | bucket_probs available | Need anchor for quotes |
| Market is active | Volume > 0 in last 4h (from BBO data) | Dead markets = no fills |
| Price in range | 5 cents < price < 95 cents | Extremes have no liquidity |

### 6.2 Exclude Criteria

| Criterion | Threshold | Why |
|-----------|-----------|-----|
| Near-resolved | Price > 97 cents or < 2 cents | Binary outcome already known, no spread to earn |
| No book depth | 0 bids AND 0 asks | No counterparties |
| Low-volume city | <5 trades/day (from BBO data) | Inventory won't turn over |
| Model disagrees strongly | abs(model - market) > 20% | This is a directional trade, not MM |

### 6.3 Priority Ranking

Score each eligible bucket and quote the top N (constrained by capital):

```python
score = spread_width * volume_estimate * (1 / conformal_width)
```

Higher spread, higher volume, and higher model confidence all increase attractiveness.

**Priority order**: Core (10-50 cents) first, then Expensive (50-90 cents), then Lotto (<10 cents) only if spread > 10 cents.

---

## 7. Fee Structure

### 7.1 Polymarket (Weather Markets, April 2026)

| Item | Value |
|------|-------|
| Maker fee | 0% (`MAKER_FEE = 0.0`) |
| Taker fee | 5% (`TAKER_FEE = 0.05`) |
| Taker rebate to maker | 25% of taker fee (`TAKER_REBATE_PCT = 0.25`) |
| `POST_ONLY` | Always true (never cross the spread) |
| Gas / CTF | Handled by proxy wallet (negligible for limit orders) |

**Rebate formula** (per fill, in `analytics.py:compute_pnl_decomposition()`):
```python
taker_fee = shares * TAKER_FEE * price * (1 - price)
rebate = taker_fee * TAKER_REBATE_PCT
```

Official Polymarket formula: `fee = C * feeRate * p * (1-p)`.
Source: docs.polymarket.com/trading/fees

**Net cost to MM on Polymarket: negative (we get paid to provide liquidity).**

### 7.2 Kalshi (Future Integration)

From KALSHI_DESIGN.md, maker fees follow `ceil(0.0175 * C * P * (1 - P))`:

| Price | Maker Fee/Contract | % of Stake |
|-------|-------------------|------------|
| 5 cents | 0.08 cents | 1.7% |
| 10 cents | 0.16 cents | 1.6% |
| 25 cents | 0.33 cents | 1.3% |
| 50 cents | 0.44 cents | 0.9% |
| 75 cents | 0.33 cents | 0.4% |
| 90 cents | 0.16 cents | 0.2% |

With `post_only=true`, all fills are maker fills. The `post_only` flag rejects the order if it would cross the spread (i.e., immediately execute as taker).

**Minimum spread for Kalshi MM profitability** (both sides must fill, both pay maker fee):

```
min_spread_kalshi = 2 * maker_fee_per_contract / price
```

| Price | Min Spread (Kalshi) | Min Spread (Polymarket) |
|-------|--------------------|-----------------------|
| 10 cents | 3.2 cents (32%) | 0 cents (maker rewards) |
| 25 cents | 2.6 cents (10.4%) | 0 cents |
| 50 cents | 1.8 cents (3.6%) | 0 cents |

Polymarket is strictly better for MM fees. Kalshi MM only makes sense on buckets where the Kalshi spread is wider than 2x the maker fee AND the Polymarket book is already tight.

---

## 8. Risk Management

### 8.1 Separate MM Book

MM has its own risk budget, independent from directional. All values from `mm_config.py`:

| Parameter | MM Book | Directional Book |
|-----------|---------|-----------------|
| Bankroll | $2,000 (dynamic, compounding) | $5,000 |
| Daily loss cap | -10% of bankroll ($200) | -$500 |
| Max open quotes | 528 (44 cities x 6 buckets x 2 sides) | 350 positions |
| Per-bucket net | $25 | -- |
| Per-city gross | $100 | Per-city allocation |
| Portfolio cap | MM bankroll (dynamic) | 80% of directional bankroll |
| Quote width | MAX(3c, spread x 0.65) | -- |
| Circuit breaker | Fail-closed (blocks on check failure) | -- |

### 8.2 Daily P&L Circuit Breaker

Implemented in `mm_loop.py:_check_daily_loss()`. Circuit breaker is **fail-closed**: if the check itself fails (DB error, etc.), quoting is blocked.

```python
DAILY_LOSS_CAP_PCT = 0.10  # -10% of MM bankroll (mm_config.py)

def _check_daily_loss(self) -> bool:
    """Returns True if MM can continue. False if loss cap breached."""
    realized = sum_mm_realized_pnl_today()     # closed mm_positions today
    bankroll = effective_mm_bankroll()
    cap = -bankroll * DAILY_LOSS_CAP_PCT       # e.g., -$200 on $2K
    if realized < cap:
        return False  # triggers pull_all + circuit_broken flag
    return True
```

When triggered, all quotes are pulled via `oms.pull_all(reason="circuit_breaker")`. The loop checks every 5 minutes if the circuit can resume (via `_check_circuit_resume()`).

### 8.3 Correlation Risk

A cold front hitting the US East Coast affects NYC, Atlanta, Miami, and others simultaneously. If we are long YES on high-temperature buckets across 5 cities, a cold front creates correlated losses.

**Mitigations**:
- Portfolio cap = MM bankroll (dynamic, from `mm_bankroll.py`) caps total gross exposure
- Regional inventory caps: max $100 net exposure per climate region (US East, US West, Asia, Europe, etc.)
- Weather event detection: if NWP models for 3+ cities in the same region revise by >2 degrees in the same direction, pull all MM quotes for that region

### 8.4 Stale Quote Risk

If the model re-prices but quotes are not updated, we get adversely selected. The MMLoop must:
- Cancel and replace quotes within 500ms of model re-pricing
- Cancel all quotes on WebSocket disconnect (already handled by clob_ws reconnection logic)
- Heartbeat check: if no quote update for 5 minutes, pull all quotes and re-evaluate

---

## 9. Infrastructure Requirements

### 9.1 Reuse from V2 (Updated Apr 7 — reflects actual implementation)

| Component | File | How Used |
|-----------|------|----------|
| Exchange | `v2/exchange.py` | Shared — MM uses `place_order()`, `cancel_order()` for live mode |
| Risk Gate | `v2/risk_gate.py` | Shared — `MMOrderManager.post_quote()` calls `risk_gate.check()` if available |
| BBO Logger | `v2/bbo_logger.py` | Already collecting. Feeds spread analysis and real-time quote decisions. |
| Dry Resolver | `v2/dry_resolver.py` | Extended with `positions_table`/`orders_table` params for `mm_positions`/`mm_orders` |

**NOT shared** (separate MM implementations):

| Component | File | Why Separate |
|-----------|------|-------------|
| Order Manager | `v2/mm_oms.py` (`MMOrderManager`) | Own state machine, own tables, own dedup — avoids cross-contamination with directional |
| Bankroll | `v2/mm_bankroll.py` | `effective_mm_bankroll()` — separate capital, separate compounding |
| Inventory | `v2/mm_oms.py` (`InventoryTracker`) | Per-bucket/city/portfolio limits specific to MM |

### 9.2 Actual Components (Built Apr 7)

#### QuoteEngine (`v2/mm_engine.py`)

Computes informed quotes. Does NOT post quotes directly -- hands parameters to `MMOrderManager`.

```python
class QuoteEngine:
    def __init__(self, model_server=None):
        self.model_server = model_server
        self._dir_signals = {}   # {(city, bucket): (edge, timestamp)}

    def compute_quotes(self, city, market_date, buckets, bbo, mm_bankroll, forecasts=None, lead_hours=24):
        # For each bucket: compute fair_value -> spread -> size -> bid/ask prices
        # Returns list of quote dicts ready for MMOrderManager.post_quote()
```

Key module-level functions: `compute_fair_value()`, `compute_spread()`, `compute_size()`, `classify_quote_mode()`, `get_tod_multiplier()`.

#### MMOrderManager (`v2/mm_oms.py`)

Separate OMS for MM with its own state machine and tables.

```python
class MMOrderManager:
    def __init__(self, exchange=None, risk_gate=None, mode="dry", books=None):
        self.inventory = InventoryTracker(mode=mode)
        self._active = {}   # {(city, bucket, quote_side): order_id}

    async def post_quote(self, quote) -> dict | None   # post new quote (dedup + inventory check)
    async def cancel_quote(city, bucket, quote_side)    # cancel active quote
    async def on_fill(order_id, fill_price, fill_shares, context)  # handle fill -> position + fill_log
    async def pull_all(reason)                           # circuit breaker: cancel all quotes
```

#### InventoryTracker (`v2/mm_oms.py`)

Embedded in mm_oms.py. Reads from `mm_positions` table.

```python
class InventoryTracker:
    def net_per_bucket(city, bucket) -> float   # net USD, positive = long YES
    def gross_per_city(city) -> float           # gross USD across all buckets
    def gross_total() -> float                  # total gross across all cities
    def can_quote(city, bucket, quote_side) -> (bool, reason)  # 3-level check
```

### 9.3 Schema (Actual — `v2/mm_schema.py`)

**Separate mm_* tables** (NOT shared with directional via order_type/origin columns):

| Table | Purpose | Key Columns |
|-------|---------|-------------|
| `mm_orders` | Quote lifecycle | city, bucket, quote_side, price, fair_value, model_edge, quote_mode, status |
| `mm_positions` | Inventory tracking | order_id, entry_price, shares, cost_basis, exit_type (rt_match/binary_resolution) |
| `mm_fill_log` | Full context snapshot per fill | 27 columns: BBO, fair_value, model_edge, metar_age, inventory state |
| `mm_quote_log` | Audit trail | action (post/cancel/pull/fill), reason, price, inventory_net |
| `mm_pnl_daily` | Daily rollup | spread_pnl, inventory_pnl, rebate_income, adverse_selection_cost, fill metrics |

11 indexes total. All tables in `trading.db` alongside directional tables.

### 9.4 Latency Requirements

| Operation | Target | Current | Gap |
|-----------|--------|---------|-----|
| Quote update after model re-price | <500ms | N/A (new) | QuoteEngine + MMLoop built |
| Quote pull after METAR event | <1s | N/A (new) | MMLoop event listener built |
| Quote pull on WS disconnect | <100ms | Handled by clob_ws | Reuse |
| BBO feed to MMLoop | <100ms | 30s (requote cycle) | MMLoop reads from Redis via `_get_city_bbo()` |

The MMLoop reads BBO from Redis (populated by WebSocket). The 30s requote cycle handles quote refresh; event-driven requotes via Redis streams handle urgent updates.

---

## 10. Implementation Waves

### Wave MM1: BBO Analysis (Target: April 6) — COMPLETE

**Prerequisite**: 7 days of BBO data (Mar 30 - April 6).

**Deliverables**:
1. Jupyter notebook: `notebooks/bbo_spread_analysis.ipynb`
   - Spread distribution by city (mean, median, p10, p90)
   - Spread distribution by bucket price tier (lotto/core/expensive)
   - Spread by time of day (hourly buckets)
   - Volume proxy: number of BBO changes per bucket per day
   - Estimate adverse selection: spread widening around METAR events
2. Parameter calibration from data:
   - `min_spread` per city tier
   - `BASELINE_WIDTH` for conformal scaling
   - Target bucket list (which city/bucket combinations are worth quoting)
   - Volume-weighted estimate of daily spread capture at various quote sizes

**Decision gate**: If median spread < 4 cents on >50% of target buckets, MM is not viable. Pivot to Kalshi where spreads may be wider.

### Wave MM2: MM Engine Build (Target: April 7) — COMPLETE

Built as 7 stories (71 tests, 10 new files, ~5,000 lines). 4-agent audit with 18 fixes.

**Actual file list**:
- `v2/mm_schema.py` — 5 tables + 11 indexes
- `v2/mm_config.py` — all constants, inventory limits, fee structure, TOD schedule
- `v2/mm_bankroll.py` — `effective_mm_bankroll()`, compounding, $200 floor
- `v2/mm_engine.py` — `QuoteEngine`, `compute_fair_value()`, `compute_spread()`, `classify_quote_mode()`
- `v2/mm_oms.py` — `MMOrderManager`, `InventoryTracker`, state machine
- `v2/mm_loop.py` — `MMLoop`, 30s requote cycle, adverse selection defense, circuit breaker
- `v2/mm_dry_sim.py` — `MMDrySimulator`, BBO fill simulation, FIFO RT matching
- `v2/analytics.py` — reusable P&L decomposition, fill metrics, model quality, slicer
- `mm_dashboard_api.py` — FastAPI on port 8071, 9 endpoints, kill metrics
- Wired into `v2/main.py` as 16th async task

**Design deviations from original plan**:
- Separate `MMOrderManager` instead of shared OMS with `order_type` column
- Separate `mm_positions` table instead of `origin` column on `v2_positions`
- Reusable analytics engine (`v2/analytics.py`) instead of inline dashboard queries
- 44 cities from day 1 (not phased 5-city rollout)
- $2,000 bankroll (not $500)

### Wave MM3: Adverse Selection + Inventory Logic — MERGED INTO MM2

All originally planned MM3 items were built as part of the MM2 build:
- METAR surprise pull (>2F), price spike widening (>5c/5min) — `mm_loop.py`
- TOD spread scheduling — `mm_engine.py:get_tod_multiplier()` + `mm_config.py:TOD_SCHEDULE`
- Inventory limit enforcement with quote pulling — `mm_oms.py:InventoryTracker.can_quote()`
- Daily P&L circuit breaker (fail-closed) — `mm_loop.py:_check_daily_loss()`

**Not yet built** (deferred to post-validation):
- Conformal width integration for dynamic spread
- Regional correlation caps

### Wave MM4: Live MM on 5 Cities ($500 Bankroll) (Target: April 27)

**Cities** (selected for highest spread and volume from Wave MM1 analysis):
- Candidates: NYC, Chicago, Dallas, Shanghai, Hong Kong (adjust based on BBO data)
- All 5 must have proven spread capture in Wave MM2 dry-run

**Config**:

| Setting | Value |
|---------|-------|
| Bankroll | $500 (separate wallet or subaccount) |
| Max exposure | $400 (80%) |
| Per-city max | $50 |
| Per-bucket max | $30 |
| Daily loss cap | -$50 |
| Quote interval | 30s |
| Markets | D-1 only (more time for spread capture, less info asymmetry) |

**Kill criteria** (after 7 days):
- Daily P&L < -$20 on 3+ days -> kill
- Adverse selection cost > 50% of spread capture -> kill
- Fill rate < 5% of posted quotes -> kill (no counterparties)

**Scale criteria** (after 14 days):
- Net P&L positive
- Adverse selection cost < 30% of spread capture
- Fill rate > 10% of posted quotes
- Inventory within limits 95% of the time

---

## 11. Success Metrics

### 11.1 Primary Metrics

| Metric | Definition | Target |
|--------|-----------|--------|
| Spread capture rate | Fills where both bid and ask filled / total fills | >20% |
| Realized spread | Avg (ask fill price - bid fill price) on matched pairs | >3 cents |
| Adverse selection cost | P&L on fills within 5 min of METAR/forecast events | < 30% of spread capture |
| Daily P&L | Net realized + unrealized MM P&L | $10-50/day |
| Fill rate | Fills / quotes posted per day | >10% |
| Inventory breach rate | % of time any inventory limit is breached | <5% |

### 11.2 Comparison Metrics

| Metric | MM Only | Directional Only | Combined |
|--------|---------|------------------|----------|
| Daily P&L | Target: $10-50 | Current: ~$30 | $40-80 |
| Sharpe (daily) | Target: >1.0 | Current: 2.27 | Higher (uncorrelated) |
| Max drawdown | Target: <$100 | Current: $547 | Lower (diversified) |
| Slippage cost | $0 (we are liquidity) | $1,510/week | $0-500/week |

The key value proposition is the slippage elimination. Even if MM P&L is zero, the directional strategy improves by $1,500+/week in reduced slippage when our quotes are at the top of the book.

### 11.3 Dashboard

Implemented as separate `mm_dashboard_api.py` (FastAPI, port 8071, dark theme):
- Summary page: Tier 1 kill metrics (fill rate, RT%, adverse selection, daily P&L, lean vs symmetric)
- P&L decomposition chart: spread + inventory + rebates - adverse selection
- Fills by dimension: city, tier, hour, quote mode (all via `analytics.py`)
- Inventory grid: current net per city/bucket, limit utilization
- Model quality: calibration curve on MM fills, edge vs outcome

---

## 12. Interaction with Directional Strategy

### 12.1 Shared Infrastructure

Both strategies share Exchange and RiskGate. They use **separate** order managers (`OMS` for directional, `MMOrderManager` for MM) and **separate** tables (`v2_orders`/`v2_positions` vs `mm_orders`/`mm_positions`). No `order_type` or `origin` columns needed — complete table isolation.

### 12.2 Position Coordination (Revised Apr 7)

**Core rule**: Directional signal on a bucket → lean MM quotes in signal direction. NO duplicate positions (dir + MM) on same bucket/side.

| Scenario | Treatment |
|----------|-----------|
| **Dir signal fires on MM bucket** | Lean MM quotes toward signal. MM position IS the directional position for that bucket. No separate OMS order. |
| **Dir wants more size than MM cap** | Excess size goes through OMS as pure directional (separate position). |
| **MM fills both sides (round-trip)** | Book spread as realized P&L. Positions cancel out. |
| **MM single-side fill, no signal** | Hold to binary resolution. Spread was the edge. |
| **MM single-side fill, model-informed** | Lean gives us favorable inventory. EV = calibrated_prob - entry_price. |

### 12.3 Budget Isolation

MM and directional have separate order managers and bankroll functions:
- **Directional**: `v2/bankroll.py:effective_bankroll()` reads from directional equity
- **MM**: `v2/mm_bankroll.py:effective_mm_bankroll()` reads from MM equity

Daily loss caps, position limits, and bankroll are fully independent. A bad day for MM does not affect directional capacity, and vice versa.

---

## 13. Cross-City Signals & Regime Detection (Week 2 Enhancement)

Not in v1 dry-run. Documented here for Week 2 build after fill rate validation.

### 13.1 Spatial Correlation (Neighbor Alert)

Weather fronts propagate geographically. Cold front in Philly → NYC gets it 2-6h later.
Our model treats each city independently — this is a blind spot for MM adverse selection.

**v1 implementation**: Group cities by region. If any city in group shows METAR surprise >2°F
above/below model expectation, widen all quotes in that group for 10 min.

| Region | Cities |
|--------|--------|
| US Northeast | NYC, (future: Philadelphia, Boston) |
| US South | Miami, Atlanta, Dallas, Houston, Austin |
| US West | Seattle, SF, LA, Denver |
| Europe West | London, Paris, Amsterdam, Munich, Milan, Madrid |
| Europe East | Warsaw, Istanbul, Ankara, Moscow, Helsinki |
| East Asia | Tokyo, Seoul, Busan, Shanghai, Beijing, Chengdu, Chongqing, Taipei, Shenzhen, Wuhan, HK |
| Southeast Asia | Singapore, Jakarta, KL |
| South America | Sao Paulo, Buenos Aires, Mexico City, Panama City |
| Other | Wellington, Lucknow, Tel Aviv |

### 13.2 Forecast Bust Propagation

When GFS busts on Chicago (forecast error >3°F), it likely busts on nearby US cities too.
Same NWP model, same synoptic pattern driving the error.

**v1 implementation**: Track per-model forecast error at resolution. If model X busts on 2+
cities in same region → flag model X as unreliable for that region → widen MM quotes on
all cities using that model as primary predictor.

### 13.3 Synoptic Regime Detection

Polar vortex, heat dome, jet stream position affect entire regions simultaneously.
If 5+ cities bust in same direction (all too warm or all too cold) → regime shift.

**v1 implementation**: After daily resolution, count cities with same-sign error. If >5 in
same region → "regime alert" → widen all quotes in that region by 1.5x next day.

**v2 (future)**: Explicit regime feature for XGB — rolling count of same-sign errors by
region as a training feature. Regime state affects sizing and spread width dynamically.

### 13.4 Data Sources (already in system)

- `station_obs_hourly` — METAR for all 44 cities, updated every 1-2 min
- `nwp_forecasts` — same NWP models for nearby cities, can detect correlated busts
- `v2_signals` — edge direction on one city may predict neighbor
- `wu_daily` — resolution actuals for forecast error tracking

### 12.4 P&L Tracking

```sql
-- Directional P&L
SELECT SUM(pnl) FROM v2_positions WHERE origin='directional' AND exit_ts > ?;

-- MM P&L
SELECT SUM(pnl) FROM v2_positions WHERE origin='mm' AND exit_ts > ?;

-- Combined
SELECT SUM(pnl) FROM v2_positions WHERE exit_ts > ?;
```

Dashboard shows all three views.

---

## 13. Appendix

### A. Data Requirements for Wave MM1

| Data Source | Table | Collection Start | Minimum Needed |
|------------|-------|-----------------|---------------|
| BBO history | `bbo_history` | Mar 30, 2026 | 7 days (168h) |
| Market snapshots | `market_snapshots` | Nov 2025 | Already have months |
| NWP forecasts | `nwp_forecasts` | Jan 2026 | Already have months |
| METAR intraday | `metar_observations` | Mar 2026 | 30 days for event analysis |

### B. BBO Analysis Queries (for Wave MM1)

```sql
-- Average spread by city
SELECT city, AVG(spread) as avg_spread, COUNT(*) as samples
FROM bbo_history
WHERE ts > datetime('now', '-7 days') AND spread > 0
GROUP BY city ORDER BY avg_spread DESC;

-- Spread by price tier
SELECT
  CASE
    WHEN mid < 0.10 THEN 'lotto'
    WHEN mid < 0.50 THEN 'core'
    ELSE 'expensive'
  END as tier,
  AVG(spread) as avg_spread,
  COUNT(*) as samples
FROM bbo_history
WHERE ts > datetime('now', '-7 days') AND spread > 0 AND mid IS NOT NULL
GROUP BY tier;

-- Spread by hour of day
SELECT strftime('%H', ts) as hour, AVG(spread) as avg_spread
FROM bbo_history
WHERE ts > datetime('now', '-7 days') AND spread > 0
GROUP BY hour ORDER BY hour;

-- Volume proxy: BBO changes per bucket per day
SELECT city, bucket, date(ts) as day, COUNT(*) as changes
FROM bbo_history
WHERE ts > datetime('now', '-7 days')
GROUP BY city, bucket, day
ORDER BY changes DESC;
```

### C. Theoretical P&L Model

Assume from V1 market snapshot data:
- Average spread on core buckets: 8 cents (conservative estimate, validate in Wave MM1)
- Fill rate: 15% of posted quotes (both sides)
- Matched pair rate: 20% of fills
- Average hold P&L on unmatched fills: -1 cent (slight adverse selection)

```
Daily quotes posted: 380 buckets * 2 sides = 760 quotes
Daily fills: 760 * 15% = 114 fills
Matched pairs: 114 * 20% / 2 = ~11 matched pairs
Matched P&L: 11 * 8 cents = $0.88
Unmatched fills: 114 - 22 = 92
Unmatched P&L: 92 * (-1 cent) = -$0.92
Maker rewards: ~$0.50 (estimate)
Daily P&L: $0.88 - $0.92 + $0.50 = +$0.46
```

This conservative model shows near-breakeven on pure spread. The real value comes from:
1. **Slippage elimination**: $1,500/week saved on directional fills
2. **Leaned quotes**: Model edge shifts net P&L positive on unmatched fills
3. **Lotto resolution**: Unmatched YES fills on the right bucket pay $1 vs 5-cent entry

The $10-50/day target assumes leaned quoting adds 5-10 cents of directional edge per unmatched fill, which is consistent with the model's demonstrated 3-10% edge on selected buckets.

### D. Risk Scenarios

| Scenario | Loss Estimate | Mitigation |
|----------|--------------|------------|
| Cold front hits 5 US cities, all long YES | -$100 (max city exposure * 5) | Regional cap $100, circuit breaker at -$50 |
| Model miscalibrated, all fills are wrong side | -$50/day (circuit breaker) | Daily loss cap kills MM after 1 bad day |
| Adversarial trader picks off stale quotes | -$10/event | METAR pull, forecast pull, 500ms update latency |
| Exchange outage, quotes stuck | $0 (quotes auto-cancel on disconnect) | WS disconnect handler already in clob_ws |
| Lotto bucket unexpectedly wins, short YES | -$30 per bucket (MAX_BUCKET_EXPOSURE) | Position limit, trailing TP on MM positions |

### E. Glossary

| Term | Definition |
|------|-----------|
| BBO | Best Bid and Offer -- the top-of-book prices |
| Spread | ask - bid (what we earn per round-trip) |
| Adverse selection | Informed traders picking off stale quotes |
| Inventory | Net directional exposure from unmatched fills |
| Matched pair | Both the bid and ask on the same bucket fill (pure spread capture) |
| Maker reward | Polymarket rebate for providing resting liquidity |
| Lean | Shifting the quote midpoint toward model's prediction |
| Conformal width | Model uncertainty interval (narrower = more confident) |
| Circuit breaker | Auto-pull all quotes when daily loss exceeds threshold |
