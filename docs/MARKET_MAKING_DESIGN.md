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

The model's `bucket_probs` from OLS (or XGB for INTL) provide a fair-value probability for each bucket. This is the anchor for quote placement.

```
fair_value = bucket_probs[bucket]   # e.g., 0.35 for "60-61°F"
```

For symmetric MM (no model edge), use the market mid as fair value:
```
fair_value = (best_bid + best_ask) / 2
```

For leaned MM (model has edge), use the model price:
```
lean_factor = 0.5  # blend 50% model, 50% market (configurable)
fair_value = lean_factor * model_prob + (1 - lean_factor) * market_mid
```

### 3.2 Spread Calculation

The minimum profitable spread must cover:
1. **Adverse selection cost** -- fills that lose money because informed traders crossed our quote
2. **Binary resolution risk** -- one side resolves to $0, the other to $1
3. **Fees** -- Polymarket: ~0% (maker rewards offset), Kalshi: 1.6% maker at 10 cents

**Minimum spread formula**:
```
min_spread = max(
    2 * adverse_selection_estimate,   # from BBO analysis (April 6)
    0.04,                              # 4 cents absolute floor
    0.10 * fair_value                  # 10% of fair value (relative floor)
)
```

The 4-cent absolute floor ensures profitability after any fee. The 10% relative floor scales with price -- wider on cheap buckets, tighter on expensive ones.

**Quote prices**:
```
bid = round_to_tick(fair_value - spread / 2)
ask = round_to_tick(fair_value + spread / 2)
```

For leaned quotes, shift the midpoint:
```
lean_shift = (model_prob - market_mid) * lean_factor
bid = round_to_tick(fair_value + lean_shift - spread / 2)
ask = round_to_tick(fair_value + lean_shift + spread / 2)
```

This biases the bid toward the model's predicted bucket (more eager to accumulate inventory on the side the model favors).

### 3.3 Quote Size

Base size is Kelly-scaled, then adjusted by model confidence (conformal width):

```
# Kelly fraction for MM (lower than directional -- smaller edge, higher frequency)
kelly = spread / (2 * fair_value * (1 - fair_value))   # simplified binary Kelly
mm_size = min(kelly * mm_bankroll * 0.25, MAX_QUOTE_USD)  # quarter-Kelly

# Conformal scaling: narrower prediction interval → bigger quotes (more confident)
from v2.conformal import ConformalOLSWrapper
conformal_width = wrapper.predict_conformal(base_pred).width  # degrees
width_scalar = 1.0 / max(conformal_width / BASELINE_WIDTH, 0.5)
mm_size *= clamp(width_scalar, 0.5, 2.0)
```

**Size limits**:

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| `MAX_QUOTE_USD` | $15 | 3% of $500 bankroll per quote |
| `MIN_QUOTE_USD` | $5 | Polymarket minimum (5 shares) |
| `MAX_CITY_EXPOSURE` | $50 | 10% of bankroll per city |
| `MAX_BUCKET_EXPOSURE` | $30 | 6% of bankroll per bucket (both sides combined) |

---

## 4. Inventory Management

### 4.1 The Binary Market Problem

Traditional MM delta-hedges inventory in the underlying. Weather markets are binary -- there is no underlying to hedge. Every fill creates naked directional exposure that resolves to $0 or $1.

This means inventory management is survival-critical. Unchecked inventory = unhedged directional bet.

### 4.2 Inventory Limits

| Parameter | Value | Action When Breached |
|-----------|-------|---------------------|
| `MAX_NET_SHARES_PER_BUCKET` | 50 shares | Pull quote on overweight side |
| `MAX_NET_USD_PER_BUCKET` | $25 | Pull quote on overweight side |
| `MAX_INVENTORY_CITY` | $50 (net) | Pull all quotes for this city |
| `MAX_INVENTORY_TOTAL` | $200 (net) | Pull all MM quotes globally |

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

MM fills feed into the same V2 `position_manager.py` with trailing TP:

| MM Fill Scenario | Treatment |
|-----------------|-----------|
| MM fill aligns with directional signal | Tag as `mm_aligned`. Use directional trailing TP rules (3x for YES, 1.5x for NO). Let it ride. |
| MM fill opposes directional signal | Tag as `mm_opposing`. Tighter TP (1.3x activation). Close on any profit. |
| MM fill, no directional signal exists | Tag as `mm_neutral`. Hold to binary resolution. Spread was the edge. |

Position table adds `origin` column: `"directional"` or `"mm"` for P&L separation.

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

| Time Window (city-local) | Quote Width | Rationale |
|--------------------------|------------|-----------|
| 00:00-06:00 | Standard spread | Low info flow, low volume |
| 06:00-10:00 | Standard spread | Morning forecasts updating, moderate info |
| 10:00-14:00 | 1.5x spread | Peak temperature hours -- METAR updates are most informative |
| 14:00-17:00 | 2x spread | Near-resolution, highest adverse selection risk |
| 17:00-23:59 | Standard spread (D+1 markets) | Tomorrow's markets, low immediate info risk |

Cross-reference with V1 timing analysis: avoid hours 11, 15, 17, 23 ET (PF < 1.0 for directional). MM may still be profitable at these hours because spread > adverse selection cost.

### 5.3 Conformal Width as Defense

Widen spread when the model is uncertain:

```python
base_spread = compute_min_spread(fair_value)
conformal_width = conformal_result.width  # degrees of uncertainty

# Wider conformal = wider quotes (uncertain → charge more for liquidity)
uncertainty_mult = max(1.0, conformal_width / BASELINE_WIDTH)
posted_spread = base_spread * uncertainty_mult
```

BASELINE_WIDTH is calibrated per city from BBO analysis (e.g., 3 degrees F for US, 1.5 degrees C for INTL).

---

## 6. Bucket Selection

Not every bucket is worth quoting. The QuoteManager selects buckets based on:

### 6.1 Include Criteria

| Criterion | Threshold | Why |
|-----------|-----------|-----|
| Spread > min profitable | spread > 4 cents | Must exceed fee + adverse selection |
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

### 7.1 Polymarket

| Item | Cost |
|------|------|
| Trading fee | 0% (no maker or taker fee) |
| Maker rewards | Positive rebate (amount varies by market, paid in USDC) |
| Gas / CTF | Handled by proxy wallet (negligible for limit orders) |

Polymarket's maker rewards program pays liquidity providers for resting orders that get filled. The exact formula is not published, but it is proportional to fill volume and time-on-book. This is *additional* revenue on top of spread capture.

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

MM has its own risk budget, independent from directional:

| Parameter | MM Book | Directional Book |
|-----------|---------|-----------------|
| Bankroll | $2,000 (dynamic, compounding) | $2,500 |
| Daily loss cap | -$200 (10%) | -$500 |
| Max positions | 264 (44 cities × 6 buckets) | 350 |
| Max exposure | 80% ($1,600) | 80% ($2,000) |
| Per-bucket net | $25 | — |
| Per-city gross | $100 | Per-city allocation |
| Quote width | MAX(3c, spread × 0.65) | — |

### 8.2 Daily P&L Circuit Breaker

```python
MM_DAILY_LOSS_CAP = -50  # USD, per rolling 24h

def check_mm_daily_pnl() -> bool:
    """Returns True if MM is allowed to continue quoting."""
    realized = sum_mm_realized_pnl_last_24h()
    unrealized = sum_mm_unrealized_pnl()  # mark-to-market at best_bid
    total = realized + unrealized
    if total < MM_DAILY_LOSS_CAP:
        pull_all_mm_quotes()
        log.warning("MM circuit breaker: daily P&L $%.0f < $%.0f cap", total, MM_DAILY_LOSS_CAP)
        return False
    return True
```

### 8.3 Correlation Risk

A cold front hitting the US East Coast affects NYC, Atlanta, Miami, and others simultaneously. If we are long YES on high-temperature buckets across 5 cities, a cold front creates correlated losses.

**Mitigations**:
- `MAX_INVENTORY_TOTAL` = $200 caps total net exposure across all cities
- Regional inventory caps: max $100 net exposure per climate region (US East, US West, Asia, Europe, etc.)
- Weather event detection: if NWP models for 3+ cities in the same region revise by >2 degrees in the same direction, pull all MM quotes for that region

### 8.4 Stale Quote Risk

If the model re-prices but quotes are not updated, we get adversely selected. The QuoteManager must:
- Cancel and replace quotes within 500ms of model re-pricing
- Cancel all quotes on WebSocket disconnect (already handled by clob_ws reconnection logic)
- Heartbeat check: if no quote update for 5 minutes, pull all quotes and re-evaluate

---

## 9. Infrastructure Requirements

### 9.1 Reuse from V2

| Component | File | Reuse |
|-----------|------|-------|
| OMS | `v2/oms.py` | Add `order_type` field: `"directional"`, `"mm_bid"`, `"mm_ask"`. Same state machine, same dedup (scoped to order_type). |
| Execution | `v2/execution.py` | MM always uses `PassiveLimit` (we are the resting order). No AggressiveTaker or IcebergOrder for MM. |
| Position Manager | `v2/position_manager.py` | Add `origin` column to v2_positions. MM positions use same trailing TP with segment overrides. |
| Exchange | `v2/exchange.py` | Same `place_order()`, `cancel_order()`, `amend_order()` API. |
| Risk Gate | `v2/risk_gate.py` | Add MM-specific checks (inventory limits, daily P&L cap). Reuse spread check, stale data check. |
| BBO Logger | `v2/bbo_logger.py` | Already collecting. Feeds spread analysis and real-time quote decisions. |
| Conformal | `v2/conformal.py` | Conformal width drives quote sizing and spread width. |
| Bankroll | `v2/bankroll.py` | New `effective_bankroll(mode="mm")` that reads MM-specific equity. |

### 9.2 New Components

#### QuoteManager (`v2/quote_manager.py`)

Core MM service. Runs as an async loop alongside the directional signal engine.

```python
class QuoteManager:
    """Posts, cancels, and amends two-sided quotes on selected buckets."""

    def __init__(self, oms: OMS, model_server, bbo_feed, conformal):
        self.oms = oms
        self.model = model_server       # provides bucket_probs
        self.bbo = bbo_feed             # real-time BBO from clob_ws
        self.conformal = conformal      # ConformalOLSWrapper
        self.inventory = InventoryTracker()
        self.active_quotes = {}         # {(city, bucket, side): order_id}

    async def run(self, interval_s=30):
        """Main loop: re-evaluate quotes every interval."""
        while True:
            for city in MM_CITIES:
                buckets = self.select_buckets(city)
                for bucket in buckets:
                    fair_value = self.compute_fair_value(city, bucket)
                    spread = self.compute_spread(city, bucket, fair_value)
                    size = self.compute_size(city, bucket, fair_value, spread)

                    bid_price = round_to_tick(fair_value - spread / 2)
                    ask_price = round_to_tick(fair_value + spread / 2)

                    await self.update_quote(city, bucket, "bid", bid_price, size)
                    await self.update_quote(city, bucket, "ask", ask_price, size)

            await asyncio.sleep(interval_s)

    async def update_quote(self, city, bucket, side, price, size):
        """Amend existing quote or place new one. Cancel if inventory exceeded."""
        key = (city, bucket, side)

        # Inventory check
        if not self.inventory.can_quote(city, bucket, side):
            if key in self.active_quotes:
                await self.cancel_quote(key)
            return

        if key in self.active_quotes:
            # Amend if price changed by >= 1 tick
            await self.amend_or_keep(key, price, size)
        else:
            await self.place_quote(key, price, size)
```

#### InventoryTracker (`v2/inventory_tracker.py`)

Tracks net position per bucket and per city for MM orders only.

```python
class InventoryTracker:
    """Net inventory per (city, bucket) and per city, scoped to MM orders."""

    def __init__(self, db_path: str = config.DB_PATH):
        self.db_path = db_path

    def net_shares(self, city: str, bucket: str) -> float:
        """Net shares: positive = long YES, negative = long NO."""
        # Query v2_positions WHERE origin='mm' AND city=? AND bucket=? AND status='open'
        ...

    def net_usd(self, city: str) -> float:
        """Net USD exposure for a city across all MM buckets."""
        ...

    def can_quote(self, city: str, bucket: str, side: str) -> bool:
        """Check if we can post a new quote on this side without exceeding limits."""
        net = self.net_shares(city, bucket)
        if side == "bid" and net > MAX_NET_SHARES_PER_BUCKET:
            return False  # Already too long, don't buy more
        if side == "ask" and net < -MAX_NET_SHARES_PER_BUCKET:
            return False  # Already too short, don't sell more
        if abs(self.net_usd(city)) > MAX_INVENTORY_CITY:
            return False
        return True
```

### 9.3 Schema Changes

```sql
-- v2_orders: add order_type column
ALTER TABLE v2_orders ADD COLUMN order_type TEXT DEFAULT 'directional';
-- Values: 'directional', 'mm_bid', 'mm_ask'

-- v2_positions: add origin column
ALTER TABLE v2_positions ADD COLUMN origin TEXT DEFAULT 'directional';
-- Values: 'directional', 'mm'

-- New table: mm_quote_log (audit trail for quote lifecycle)
CREATE TABLE IF NOT EXISTS mm_quote_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,           -- 'bid' or 'ask'
    fair_value REAL NOT NULL,
    posted_price REAL NOT NULL,
    spread REAL NOT NULL,
    size_usd REAL NOT NULL,
    conformal_width REAL,
    inventory_net REAL,          -- net shares at post time
    action TEXT NOT NULL,        -- 'post', 'amend', 'cancel', 'fill', 'pulled'
    reason TEXT,                 -- 'inventory_limit', 'metar_update', 'circuit_breaker', etc.
    clob_order_id TEXT,
    mode TEXT NOT NULL DEFAULT 'dry'
);
CREATE INDEX IF NOT EXISTS idx_mm_quote_city_ts ON mm_quote_log(city, ts);

-- New table: mm_pnl_daily (daily MM P&L rollup)
CREATE TABLE IF NOT EXISTS mm_pnl_daily (
    date TEXT PRIMARY KEY,
    realized_pnl REAL,
    unrealized_pnl REAL,
    spread_captured REAL,        -- sum of (ask_fill - bid_fill) on matched pairs
    fills_bid INTEGER,
    fills_ask INTEGER,
    fills_matched INTEGER,       -- pairs where both bid and ask filled
    adverse_selection_cost REAL,  -- P&L on fills during info events
    maker_rewards REAL,
    net_pnl REAL
);
```

### 9.4 Latency Requirements

| Operation | Target | Current | Gap |
|-----------|--------|---------|-----|
| Quote update after model re-price | <500ms | N/A (new) | Build QuoteManager |
| Quote pull after METAR event | <1s | N/A (new) | Wire METAR feed to QuoteManager |
| Quote pull on WS disconnect | <100ms | Handled by clob_ws | Reuse |
| BBO feed to QuoteManager | <100ms | ~30s (BBO logger sampling) | Add real-time callback path |

The BBO logger currently samples every 30s. For MM, we need the raw tick feed in memory (which clob_ws already maintains in `self.books`). The QuoteManager reads from `books` directly, not from SQLite.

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

### Wave MM2: QuoteManager Dry-Run (Target: April 13) — COMPLETE

**Build**:
1. `v2/quote_manager.py` -- core quoting logic
2. `v2/inventory_tracker.py` -- inventory tracking
3. Schema migrations (order_type, origin columns)
4. Wire into `v2/main.py` alongside directional engine

**Dry-run mode**:
- QuoteManager computes quotes but does NOT post to CLOB
- Simulates fills when BBO crosses our theoretical quote price
- Logs all theoretical quotes to `mm_quote_log`
- Tracks theoretical P&L in `mm_pnl_daily`

**Validation** (run for 7 days):
- Are theoretical fills occurring? (need >10/day to be meaningful)
- Theoretical spread capture per fill
- Theoretical daily P&L (target >$5/day)
- Inventory patterns: does inventory stay within limits?

**Implementation deviations from original design (MM1+MM2)**:
- Separate `MMOrderManager` instead of shared OMS with `order_type` column
- Separate `mm_positions` table instead of `origin` column on `v2_positions`
- Reusable analytics engine (`v2/analytics.py`) instead of inline dashboard queries
- 44 cities from day 1 (not phased 5-city rollout)
- $2,000 bankroll (not $500)

### Wave MM3: Adverse Selection + Inventory Logic (Target: April 20)

**Build**:
1. METAR event detection -> QuoteManager pull trigger
2. Forecast revision detection -> QuoteManager pull trigger
3. Time-of-day spread scheduling
4. Conformal width integration for dynamic spread
5. Inventory limit enforcement with quote pulling
6. Regional correlation caps
7. Daily P&L circuit breaker

**Validation** (run for 7 days alongside Wave MM2):
- Compare P&L with and without adverse selection defense
- Measure: how often do we pull quotes? For how long?
- Measure: does pulling during METAR events save money?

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

Add "Market Making" tab to `dashboard_v2.py`:
- Real-time quotes: active quotes per city/bucket with fill status
- Inventory heatmap: net exposure per city (color-coded by limit proximity)
- P&L chart: daily MM P&L (realized + unrealized)
- Spread analysis: posted spread vs realized spread vs market spread
- Adverse selection: P&L on fills near info events (flagged)

---

## 12. Interaction with Directional Strategy

### 12.1 Shared Infrastructure

Both strategies share the same V2 pipeline: OMS -> execution -> position_manager -> resolution. They are distinguished by `order_type` and `origin` columns.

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

```python
# In OMS.on_signal():
if signal["order_type"] in ("mm_bid", "mm_ask"):
    bankroll = effective_bankroll(mode="mm")
    risk_gate = mm_risk_gate
else:
    bankroll = effective_bankroll(mode=self.mode)  # dry or live
    risk_gate = directional_risk_gate
```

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
