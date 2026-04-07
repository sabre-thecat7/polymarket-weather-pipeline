# Wave 7 Design — Execution Layer + Region Routing

> Status: #30-#33 BUILT, #34 VALIDATION RUNNING (started 2026-03-23), #31b PLANNED
> Created: 2026-03-20
> Last updated: 2026-03-23
> Pre-#30 blockers resolved. #31b (order book depth) added — execution algos run without book data.

---

## Overview

Wave 7 builds the V2 execution layer. V2 goes from generating signals to placing orders.
6 tasks: OMS (#30), execution algos (#31), order book depth (#31b), position management (#32), risk gate (#33), validation (#34).

---

## #30. Order Management System (OMS)

The core. Tracks every order through its lifecycle:

```
Signal → NEW → SENT → ACKED → PARTIAL → FILLED → RESOLVED
                 │       │
                 ▼       ▼
              REJECTED  CANCELLED
```

State definitions:
- **NEW**: Signal passed risk gate, order created
- **SENT**: `post_order()` called to CLOB API
- **ACKED**: CLOB responded with `order_id` — order is on the book
- **PARTIAL**: Some shares filled, order still open
- **FILLED**: All shares filled
- **RESOLVED**: Market settled (price ≥0.95 or ≤0.05), P&L computed
- **REJECTED**: Pre-flight or risk gate failed
- **CANCELLED**: Order removed from book (timeout, manual, or repricing)

**What it does:**
- Receives signals from signal engine
- Routes to correct model via Strategy G (OLS for US, XGB for INTL)
- Applies config gates (kill D-2, kill OLS expensive, forecast drift)
- Creates order with trace ID linking signal → order → fill → position
- Tracks state transitions via enum (not free-text)
- Handles partial fills

**Decisions:**

1. **Mode**: Single code path with a `mode` switch (`V2_TRADE_MODE=dry|live`). Dry mode runs the full pipeline (signal → risk gate → execution algo → order creation) but skips the final `post_order()` CLOB call. Same state machine, same logging, same trace chain. Not wasteful — the if/else is at the last step only. Both modes write to `v2_orders`.

2. **Schema**: New normalized tables (not extending V1 `order_log`):
   - `v2_orders` — order lifecycle with enum status, trace chain
   - `v2_fills` — individual fill events from CLOB notifications
   - `v2_positions` — aggregated positions with TP/SL levels
   - FK relationships: `v2_orders.signal_id → v2_signals.id`, `v2_fills.order_id → v2_orders.id`, `v2_positions.order_id → v2_orders.id`
   - V1 `order_log` becomes read-only historical data

---

## #31. Execution Algorithms

All 4 algorithms built (`v2/execution.py`). OMS routes via `select_algo()` in both
dry and live mode. Dry mode computes target price + logs selection without CLOB call.

> **Gap identified (2026-03-23)**: All algos execute without order book data. `book_depth` is always 0.
> IcebergOrder falls back to fixed 4-way split. Dry fills assume instant execution at target price
> with no spread impact. See #31b below for the fix.

| Algo | Threshold | When | Market Condition | Why |
|------|-----------|------|------------------|-----|
| **AggressiveTaker** | edge > 8% | D-0 intraday, high conviction | Price moving, strong edge — pay the ask now | Speed > price. Morning obs confirmed bucket, market hasn't repriced. Every second we wait, someone else takes liquidity. |
| **LimitWithEscalation** | edge 5-8% | Good edge, not urgent | Liquid book with decent spread | Try mid price (save half spread). Not filled in 60s → escalate to ask. Balances price improvement vs execution certainty. |
| **PassiveLimit** | edge 3-5% | Marginal edge | Any | Edge is small — paying full spread eats entire profit. Sit at bid+1tick, cancel after 5 min. Better to miss than overpay on 3% edge. |
| **IcebergOrder** | size > $200 | Large orders, any edge | Thin weather market books | $300 into $50 of depth moves price against us. Chunks ≤25% of visible depth, 30s delay between. Book replenishes between chunks. |

Selection priority: size > $200 → Iceberg (always). Then edge: >8% → Aggressive, >5% → Limit, else → Passive.

#### Complete V2 Trade + Position Pipeline

```
Signal Engine (forecast/station event)
  │
  ├─ Strategy G routing (OLS-US / XGB-INTL + shadow)
  ├─ Avoid-hours filter (11,15,17,23 ET)
  ├─ 7 noise filters (P1-P7)
  │
  ▼
Risk Gate (v2/risk_gate.py) — pre-trade checks
  ├─ Daily loss cap ($500)
  ├─ Max open positions (80)
  ├─ Bid/ask spread (>10% block, 5-10% half size)
  ├─ Stale data (>300s block)
  ├─ Ensemble spread sizing (continuous scale)
  │   → REJECT → v2_orders status=rejected
  │   → PASS (with size multiplier)
  │
  ▼
OMS (v2/oms.py) — order lifecycle
  ├─ Create v2_orders row (NEW)
  ├─ Read pm:depth:{token} from Redis (#31b)
  ├─ Select execution algo (select_algo) with book_depth
  ├─ Dry: algo.execute() → walk book → simulated fill price → FILLED
  ├─ Live: algo.execute(exchange) → depth-aware order → SENT → ACKED
  │
  ▼
Position Manager (v2/position_manager.py) — on FILLED
  ├─ Create v2_positions with exit strategy:
  │   ├─ YES edge 5-10%  → trailing TP (3x act, 15% pb, 75% take)
  │   ├─ YES lotto tail   → trailing TP (8x act, 15% pb, 75% take)
  │   ├─ NO core          → trailing TP (1.5x act, 15% pb, 75% take)
  │   └─ Everything else  → hold to binary resolution
  │
  ▼
Position Lifecycle Loop (every 5 min)
  │
  ├─ check_trailing_exits() — for trailing TP positions:
  │   ├─ Read current prices from Redis (pm:market:*)
  │   ├─ Check activation (price ≥ entry × multiplier)
  │   ├─ Track trail_peak (highest price since activation)
  │   ├─ Check pullback (price ≤ peak × (1 - 15%))
  │   └─ TRIGGER: sell 75% of shares at current price
  │       → remaining 25% converts to hold → resolves at binary outcome
  │
  └─ resolve_expired_positions() — for all open positions past market_date:
      ├─ Query WU actual temperature for city+date
      ├─ Compare actual to bucket boundaries
      ├─ Determine won/lost (YES: actual in bucket, NO: actual not in bucket)
      └─ Close position: P&L = (resolution_price × shares) - cost_basis
          → feeds effective_bankroll() for compounding
```

**Decisions:**

3. **Cancelled orders**: Yes, logged with status `CANCELLED` and reason (e.g., "timeout_5min", "repriced", "manual"). Cancelled orders are valuable data for fill rate analysis.

4. **Small edge**: 3-5% (MIN_EDGE to tier threshold). PassiveLimit for these — they're marginal signals where paying spread would kill the edge.

5. **Additional algo considered**: TWAP (time-weighted average price) for very large orders. Deferred — iceberg covers most cases. Add later if fill analysis shows market impact.

   **IcebergOrder — order book depth check**:

   Iceberg must size each chunk relative to visible liquidity, not just split evenly.
   Dropping a $50 chunk into a book with $20 of visible depth moves the price against us.

   ```
   1. READ: Get L2 order book from CLOB websocket (already streaming via v2/clob_ws.py)
   2. MEASURE: Sum visible liquidity at/near target price level
      - For BUY: sum ask-side depth within 2 ticks of target price
      - For SELL: sum bid-side depth within 2 ticks of target price
   3. SIZE: Each chunk <= 25% of visible liquidity at that level
      - e.g., $80 visible at ask → max chunk = $20
      - Minimum chunk = 5 shares ($5 at Polymarket minimum)
   4. PACE: Wait for book to replenish between chunks (configurable delay, default 30s)
   5. ADAPT: If liquidity dries up mid-execution, pause and wait. Resume when depth returns.
   ```

   Config:
   ```python
   ICEBERG_MAX_BOOK_PCT = 0.25     # Max chunk = 25% of visible depth
   ICEBERG_MIN_CHUNK_USD = 5.0     # Minimum chunk size (Polymarket 5 share minimum)
   ICEBERG_CHUNK_DELAY_S = 30      # Seconds between chunks
   ICEBERG_TRIGGER_USD = 200       # Orders above this use iceberg
   ```

6. **Tick size handling**: All execution algos must respect the market's minimum tick size.
   - Polymarket default: $0.01 (1 cent). Some markets may differ.
   - V1 had 47 order failures from `"invalid tick size (0.001), minimum is 0.01"`.
   - **Fetch**: Query tick size per market from CLOB API during market discovery (market collector).
   - **Store**: Add `min_tick` column to market snapshot data and Redis cache (`pm:market:{city}:{date}`).
   - **Round**: All order prices rounded to nearest valid tick *before* submission: `price = round(price / tick) * tick`
   - **Validate**: Risk gate rejects any order where price is not a multiple of tick size.
   - **Config**: `DEFAULT_TICK_SIZE = 0.01` fallback if API doesn't return tick size.

   ```python
   def round_to_tick(price: float, tick: float = 0.01) -> float:
       """Round price to nearest valid tick size."""
       return round(round(price / tick) * tick, 10)  # avoid float drift
   ```

   This applies to:
   - Entry prices (execution algos)
   - TP/SL exit prices (position manager)
   - Limit order prices (PassiveLimit, LimitWithEscalation)
   - Iceberg chunk prices

#### Modular Execution Algo Architecture

Entry algorithms are pluggable, matching the exit strategy pattern. The OMS selects
an algo based on signal properties (edge, size, urgency) but the algo interface is
generic — new algos can be added without modifying the OMS.

```python
class ExecutionAlgo(ABC):
    """Base interface for all execution algorithms."""

    @abstractmethod
    async def execute(self, order: Order, book: OrderBook) -> list[ClobOrder]:
        """Execute an order. Returns list of CLOB API calls to make."""
        pass

class AggressiveTaker(ExecutionAlgo):
    """Take best ask/bid immediately."""

class LimitWithEscalation(ExecutionAlgo):
    """Place limit at mid, escalate to ask after timeout."""

class PassiveLimit(ExecutionAlgo):
    """Place limit at bid+1 tick, cancel after timeout."""

class IcebergOrder(ExecutionAlgo):
    """Split into depth-aware chunks, drip-feed with pacing."""
```

The OMS routes to an algo via config-driven selection:

```python
def select_algo(signal) -> ExecutionAlgo:
    if signal.size_usd > ICEBERG_TRIGGER_USD:
        return IcebergOrder()
    if signal.edge > 0.08:
        return AggressiveTaker()
    if signal.edge > 0.05:
        return LimitWithEscalation(timeout_s=60)
    return PassiveLimit(timeout_s=300)
```

New algos (e.g., TWAP, sniper) added as subclasses. Selection logic is configurable.

---

## #31b. Order Book Depth Integration

> Status: PLANNED (post-#34 validation, pre-go-live)
> Added: 2026-03-23
> Rationale: Execution algos were built without order book data. IcebergOrder receives
> `book_depth=0` and falls back to fixed 4-way split. Dry fills assume instant execution
> at target price. On thin weather markets (~$50 visible depth), this assumption is wrong.
> Must be wired before live trading.

### The Problem

```
Current flow (no book data):

  Signal Engine → OMS → select_algo() → algo.execute()
                                              │
                                              ├─ DRY:  fill at target price (no spread sim)
                                              └─ LIVE: cross at ask (no depth check)

  clob_ws.py subscribes WITHOUT level=2
    → only extracts best_bid / best_ask
    → discards full book depth
    → writes top-of-book to Redis: pm:prices:{token}

  OMS passes book_depth=0 to all algos
    → IcebergOrder: fixed 4-way split (designed for 25% of visible depth)
    → AggressiveTaker: crosses at ask (doesn't know if $5 or $5K at that level)
    → Risk gate spread check: reads BBO only (no size-weighted spread)
```

### Target Architecture

```
Polymarket CLOB
  │
  ├─ WebSocket (primary, real-time)          REST (fallback, on-demand)
  │   wss://.../ws/market                    GET /book?token_id=X
  │   level=2, custom_feature_enabled=true   Full snapshot, no auth
  │                                          Known staleness issue (#180)
  │
  ▼
clob_ws.py
  │
  ├─ On connect: subscribe with level=2, initial_dump=true
  │              → receives full book snapshot (all bid/ask levels)
  │
  ├─ On 'book' event: rebuild in-memory book for token
  │
  ├─ On 'price_change' event: apply delta to in-memory book
  │   {price, size, side}  — size=0 means level removed
  │
  ├─ On 'best_bid_ask' event: fast BBO update (custom feature)
  │
  ├─ In-memory state: dict[token_id → {bids: {price: size}, asks: {price: size}}]
  │   ~200KB for 500 active tokens. Rebuilt on reconnect (every ~10 min).
  │
  └─ Write to Redis (on every update):
      pm:prices:{token}  → best_bid, best_ask, mid, spread, ts    (exists today)
      pm:depth:{token}   → depth_at_ask, depth_at_bid,             (NEW)
                            total_ask_depth_5tick, total_bid_depth_5tick,
                            levels, ts

         ┌──────────────────────────────┐
         │         Redis                │
         │                              │
         │  pm:prices:{token}           │ ◄── top-of-book (exists)
         │  pm:depth:{token}            │ ◄── L2 depth summary (new)
         └──────────────┬───────────────┘
                        │
                   read by OMS
                        │
                        ▼
  OMS.on_signal()
    ├─ dedup, risk gate, size cap         (unchanged)
    ├─ Read pm:depth:{token} from Redis   (NEW)
    ├─ Pass book_depth to select_algo()   (was always 0)
    └─ algo.execute(book_depth=real_depth)
                        │
                        ▼
  Execution Algos (what changes per algo):

    AggressiveTaker (edge >8%):
      Before: cross at ask
      After:  walk book to compute fill price at our size
              if book-walk slippage > 3% → log warning, reduce size

    LimitWithEscalation (edge 5-8%):
      Before: post at mid, escalate after 60s
      After:  check bid vs ask depth imbalance
              sellers dominate → escalate faster
              buyers dominate → stay passive longer

    PassiveLimit (edge 3-5%):
      Before: post at bid+1 tick, cancel after 5 min
      After:  check queue depth at bid — if >$500 ahead, skip
              (fill probability too low on thin weather markets)

    IcebergOrder (size >$200):
      Before: fixed 4-way split (book_depth=0 fallback)
      After:  chunk at 25% of visible depth at target level
              if total depth < 2× our size → switch to aggressive

    DRY MODE (all algos):
      Before: instant fill at target price
      After:  walk book snapshot → compute simulated_fill_price
              log target_price vs simulated_fill_price
              → calibrates our 2% slippage assumption with real data
              → #34 validation produces realistic P&L
```

### API Reference

| API | Type | Auth | Data | Use |
|-----|------|------|------|-----|
| `wss://.../ws/market` | WebSocket | None | Real-time book deltas (level=2) | Primary depth source. Subscribe per token. Heartbeat every 10s. |
| `GET /book?token_id=X` | REST | None | Full book snapshot (all levels) | Fallback when WS stale. Pre-trade sanity check for large orders. Known staleness issue. |
| `GET /price?token_id=X&side=BUY` | REST | None | Best executable price (neg-risk aware) | Already used. Source of truth for executable price. |
| `GET /spread?token_id=X` | REST | None | Current spread | Risk gate (currently reads from Redis BBO). |
| `POST /books` | REST | None | Bulk book snapshots | Batch depth check across portfolio. |

WebSocket subscription message:
```json
{
  "assets_ids": ["<token_id>", ...],
  "type": "market",
  "level": 2,
  "initial_dump": true,
  "custom_feature_enabled": true
}
```

Key events: `book` (snapshot), `price_change` (delta — size=0 means level removed),
`best_bid_ask` (fast BBO, requires custom_feature_enabled), `last_trade_price` (trade flow).
All prices/sizes are **strings**. Timestamps are Unix milliseconds. Connection drops every ~10 min
(server-side). Auto-reconnect with `initial_dump: true` rebuilds the book.

### Files to Change

| File | Change |
|------|--------|
| `v2/clob_ws.py` | Add `level: 2, custom_feature_enabled: true` to subscription. Maintain in-memory book dict. Compute depth summary. Write `pm:depth:{token}` to Redis on each update. |
| `v2/config.py` | Add `KEY_DEPTH = "pm:depth:{token_id}"`, `TTL_DEPTH = 120`. |
| `v2/oms.py` | Read `pm:depth:{token}` before algo dispatch. Pass `book_depth` (real value, not 0). |
| `v2/execution.py` | Each algo uses `book_depth` for sizing/routing. Add book-walk fill simulation for dry mode. |
| `dashboard_v2_api.py` | Add depth KPI (avg depth at fill level, spread distribution). |

### Build Order

1. **clob_ws.py**: L2 subscription + in-memory book + Redis depth keys
2. **oms.py**: Read depth from Redis, pass to algos
3. **execution.py**: Dry-mode fill simulation (walk book), algo-specific depth logic
4. **dashboard**: Depth and slippage KPIs
5. **Validation**: Compare simulated_fill_price vs target_price across #34 data

### Success Criteria

- IcebergOrder uses real `book_depth` (not fixed 4-way split)
- Dry fills include realistic spread impact (simulated_fill_price logged)
- Avg simulated slippage quantified (expect 1-3% on weather markets)
- No orders placed when visible depth < our order size (for live mode)

---

## #32. Position Management (TP/SL)

Event-driven, replaces V1's 30-min polling.

**Decisions:**

6. **Exit strategy by tier — HYBRID (hold + selective trailing TP):**

| Tier                 | Default            | Selective Trail TP                              | Emergency Exit |
| -------------------- | ------------------ | ----------------------------------------------- | -------------- |
| **Lotto (<10c)**     | Hold to resolution | YES + tail bucket (≤/≥) → trail 8x              | Yes            |
| **Core (10-50c)**    | Hold to resolution | NO core → trail 1.5x; YES edge 5-10% → trail 3x | Yes            |
| **Expensive (>50c)** | Hold to resolution | None                                            | Yes            |

- **Emergency exit**: Full exit when model probability drops below 5% for the held bucket.
- **Default**: Hold to binary resolution. Winners pay $1.00/share — any early exit leaves money on the table.
- **Selective trailing TP**: Applied ONLY to low-win-rate segments where spike-then-zero trades dominate.

### Exit Strategy Analysis (2026-03-21, corrected)

#### Why blanket trailing TP fails in binary markets

> **BUG NOTICE**: The original trailing TP analysis (2026-03-20) showed $154K trailing vs $51K hold.
> This was caused by a **timestamp bug**: `order_log.ts` is ET local time but `market_snapshots.fetch_ts`
> is UTC. String comparison (`fetch_ts >= order_ts`) included price snapshots from **before** the order
> was placed — the simulation saw market opening prices (50¢+) as post-entry spikes on 2¢ lotto entries.
> One trade alone (Tel Aviv, 0.1¢ entry, 145 pre-entry snapshots) generated $166K of phantom profit.

Corrected simulation (UTC-aligned, Strategy G, budget-filtered, 4 common dates, 312 orders):

```
Exit strategy matrix — all lose to hold:
  Strategy                P&L      ROI     PF   vs Hold
  HOLD (baseline)    $+27,126  +108.6%   2.86   baseline
  SL only            $+24,758   +99.1%   3.12   -$2,367
  Trail 2x + SL      $+12,830   +51.4%   2.48  -$14,296
  Trail 3x + SL      $+14,212   +56.9%   2.45  -$12,913
  Trail 5x + SL      $+17,158   +68.7%   2.56   -$9,968
  Trail 8x + SL      $+16,885   +67.6%   2.47  -$10,240
  Trail 5x (no SL)   $+19,308   +77.3%   2.40   -$7,818
```

**Why**: Binary resolution pays $1.00/share for winners. With real edge (43% WR, 3.85 W/L ratio),
winners carry all the P&L. Trailing TP sells 75% of winners at 15-50¢ instead of $1.00. The
"saves" from catching loser spikes never compensate:

```
Trail 2x: gave back $18,897 from winners, saved $5,712 from losers → net -$13,185
Trail 5x: gave back $10,433 from winners, saved $2,615 from losers → net  -$7,818
Trail 8x: gave back  $8,787 from winners, saved   $914 from losers → net  -$7,873
```

This is structural to binary markets — not a sample size issue.

#### Selective trailing TP — the hybrid approach

While blanket trailing TP fails, **specific low-win-rate segments** benefit from it.
Segment analysis across 28 combinations found 3 segments where trailing TP beats hold:

```
Segment                  N   WinR   Hold       Best TP    Delta
YES Edge 5-10%          27  29.6%  $  -556     trail 3x  +$1,413
YES Lotto + Tail (≤/≥)   6   0.0%  $  -291     trail 8x  +$  781
NO Core                 69  42.0%  $  +940     trail 1.5x +$  650
```

These segments have low win rates (0-42%) where spike-then-zero dominates. The remaining
215 orders (47% WR) stay at hold — untouched.

#### Hybrid results (hold + selective trail)

```
Strategy G + Hybrid Exit (4 common dates, 312 orders, $25K wagered):
  HOLD:    $+27,126  ROI +108.6%  PF 2.86  Sharpe 13.13  Kelly 27.7%
  HYBRID:  $+29,969  ROI +120.0%  PF 3.31  Sharpe 13.86  Kelly 33.3%
  Delta:   +$2,843 (+10.5%)

Segment contributions:
  YES Edge 5-10% → trail 3x:    Hold $-770 → Hybrid $+643   (Δ +$1,413, 8 TP fired)
  YES Lotto Tail → trail 8x:    Hold $-291 → Hybrid $+490   (Δ +$781, 3 TP fired)
  NO Core → trail 1.5x:         Hold $+940 → Hybrid $+1,590 (Δ +$650, 26 TP fired)
  Hold (rest, 215 orders):      $+27,246 unchanged

$1K bankroll simulation: $1,000 → $3,711 (hold) or $4,001 (hybrid) in 4 days
```

#### Recommended config

```python
# Hybrid exit — selective trailing on low-WR segments, hold everything else
EXIT_RULES = {
    # (activation_mult, pullback_pct, take_pct) or None for hold-to-resolution
    'yes_edge_5_10': (3.0, 0.15, 0.75),   # YES + edge 5-10% → trail 3x
    'yes_lotto_tail': (8.0, 0.15, 0.75),   # YES + lotto + tail bucket (≤/≥) → trail 8x
    'no_core': (1.5, 0.15, 0.75),           # NO + core tier → trail 1.5x
    'default': None,                         # everything else → hold to resolution
}
```

#### Modular Strategy Architecture

Exit strategies are **pluggable and composable**. Each position gets an exit strategy
assigned at creation based on segment classification, and strategies can be swapped
or combined without changing the position manager core.

```python
class ExitStrategy(ABC):
    """Base interface for all exit strategies."""

    @abstractmethod
    def should_exit(self, position, current_price) -> ExitSignal | None:
        """Check if position should exit. Returns None if no action."""
        pass

class HoldToResolution(ExitStrategy):
    """Default: hold to binary resolution ($1 or $0)."""

class TrailingTP(ExitStrategy):
    """Trailing take-profit: activate at Nx, sell on pullback."""

class StopLoss(ExitStrategy):
    """Stop loss: exit at X% below entry."""

class EmergencyExit(ExitStrategy):
    """Model-driven exit: exit when model probability drops below threshold."""

class CompositeExit(ExitStrategy):
    """Combine multiple strategies — first one to trigger wins."""
    def __init__(self, strategies: list[ExitStrategy]):
        self.strategies = strategies
```

Segment-based assignment:
- **YES + edge 5-10%**: `CompositeExit([TrailingTP(act=3x, pb=15%), EmergencyExit(5%)])`
- **YES + lotto + tail**: `CompositeExit([TrailingTP(act=8x, pb=15%), EmergencyExit(5%)])`
- **NO + core**: `CompositeExit([TrailingTP(act=1.5x, pb=15%), EmergencyExit(5%)])`
- **Everything else**: `CompositeExit([HoldToResolution(), EmergencyExit(5%)])`

New strategies added as subclasses. Segment classification is config-driven via `EXIT_RULES`.

#### Compounding Analysis (2026-03-22, 6 common dates, 518 orders)

Compounding reinvests daily profits into the next day's bankroll. This amplifies the
hybrid exit advantage because hybrid avoids drawdown days — keeping the compounding
base intact.

```
$10K starting bankroll, 6 days (Mar 16-21):

Strategy               Final Equity    Return    Sharpe    Max DD
Hold (flat)            $  36,821       +268%     9.77      $689
Hybrid (flat)          $  40,316       +303%     10.54     $0
Hold (compounding)     $  57,074       +471%     8.19      $4,027
Hybrid (compounding)   $  71,496       +615%     9.32      $0    ← best
```

**Why compounding favors hybrid**: Hold has two negative days (Mar 20: -$689 flat,
-$4,027 compounding). Hybrid has **zero drawdown days** — the selective trailing TP
catches the Mar 20 dip. When the base never shrinks, compounding amplifies every winner.

```
Compounding uplift:
  Hold:    flat $+26,821 → compound $+47,074 (+75.5% more)
  Hybrid:  flat $+30,316 → compound $+61,496 (+102.9% more)
```

Hybrid + compounding: $10K → $71K in 6 days. The compounding adds $31K to hybrid vs
$20K to hold — a 4x amplification of hybrid's flat-bankroll advantage.

#### Caveat

Results validated on 6 dates (up from 4) with 518 budget-filtered orders. Hybrid's
zero-drawdown property drives the compounding advantage — if future dates have more
drawdown days, the compounding gap narrows. The structural argument for hold in binary
markets remains; the selective trailing on low-WR segments is empirically validated but
the edge is modest in flat mode (+13% of P&L) and amplified primarily by compounding.

---

## #33. Pre-Trade Risk Gate

In-memory checks before every order (<1ms, all from Redis):

| Check                       | Action                               | Config                                       |
| --------------------------- | ------------------------------------ | -------------------------------------------- |
| Daily loss cap              | Hard block                           | `DAILY_LOSS_CAP` (adjustable, default -$500) |
| Max open positions          | Hard block                           | `MAX_OPEN_POSITIONS` (default 80)            |
| Per-city budget             | Hard block                           | `CITY_ALLOCATIONS × BANKROLL`                |
| Ensemble spread sizing      | Continuous scale (see below)         | `SPREAD_SWEET_SPOT`, `SPREAD_FLOOR`          |
| Bid/ask spread too wide     | Hard block when spread > 5% of price | `MAX_SPREAD_PCT` (default 0.05)              |
| Dedup (same bucket ordered) | Hard block                           | —                                            |
| Stale data (>30s)           | Hard block                           | `MAX_DATA_AGE_S` (default 30)                |
| Forecast drift D-1 gate     | Soft — prefer D-0, skip D-1          | `DRIFT_D1_GATE` (default 3.0°)               |
| NWP model range > threshold | Skip expensive tier                  | 15°F US / 8.3°C INTL (native units)          |

**Decisions:**

7. **Ensemble spread — continuous scale:**
```
spread <= 3°F   → 50% size
3-6°F           → linear ramp 50% → 100%
6-10°F          → 100% size (sweet spot)
10-15°F         → linear ramp 100% → 50%
spread > 15°F   → 50% size
```
Uses native units per city (°F for US, °C for INTL with thresholds scaled: 3°F ≈ 1.7°C, etc.).

8. **Forecast drift D-1 explanation**: D-1 performs well on average, but when the D-1→D-0 forecast shifts by >3°F for the same target date, it means models are revising fast. The D-1 signal is based on a forecast that's already outdated. We don't kill D-1 — we just prefer D-0 signals when drift is high. D-1 still fires when drift is small (<3°F).

9. **NWP model range threshold**: 15°F for US cities, 8.3°C for INTL (equivalent). Data confirms: expensive tier at >15°F model range has PF 0.66 (losing) vs PF 0.96 at <=15°F.

10. **Bid/ask spread**: Continuous scaling, not binary block:
    - Spread > 10% of price → hard block (no liquidity, market is dead)
    - Spread 5-10% → 50% size + PassiveLimit algo (wait for book to come to us)
    - Spread < 5% → full size, any algo
    This matches the thin weather market reality — complete blocking at 5% would miss too many opportunities.

---

## #34. Validation

1-week parallel V2 dry-run alongside V1.

**Go/no-go criteria (all must pass):**
- V2 dry-run orders match V1 within 1 signal per city-date
- V2 reacts faster (measure signal → order latency vs V1)
- Position management tracks correctly (TP/SL triggers match expected)
- Zero orphan orders or positions
- Redemption: winning positions redeem correctly via CTF. Losing resolved positions are marked resolved and their budget freed (no redemption attempt — tokens are worthless). Budget tracking must account for both.

---

## Build Order

```
Pre-#30 prep (signal schema + XGB in V2)                    ✅ DONE
  ↓
#30 OMS (state machine + Strategy G routing + v2_orders)     ✅ DONE
  ↓
#32+#33 Position management + Risk gate (built together)
  ├─ #33 Risk gate: pre-trade checks (loss cap, max positions, spread, stale data)
  └─ #32 Position mgmt: post-trade exits (hybrid TP, hold, emergency) + compounding
  ↓
#31 Execution algos (all 4: taker, limit+escalation, passive, iceberg)
  ↓
#34 Validation (1 week parallel dry-run)
```

**Why #32+#33 together**: The risk gate needs the effective bankroll to compute budget
caps. The effective bankroll comes from compounding (position exits → realized P&L →
bankroll grows). Building them separately means the risk gate uses a stale fixed bankroll
until #32 ships. Building together means the full loop works from day one:
signal → risk gate (uses effective bankroll) → order → position → exit → P&L → bankroll update.

**Compounding is optional**: `COMPOUNDING = True|False` in config. When False, bankroll
stays at `BANKROLL_START` regardless of P&L. When True, effective bankroll =
wallet USDC + unrealized positions. Both modes use the same risk gate — the only
difference is whether `effective_bankroll` grows or stays fixed.

### Pre-#30 Prep (prerequisites before OMS build)

Must be completed before #30 starts. Estimated: 1-2 days.

**1. v2_signals schema gaps** — add 4 columns the OMS needs:

| Column          | Purpose                                                     | Computation                    |
| --------------- | ----------------------------------------------------------- | ------------------------------ |
| `local_hour`    | Avoid-hours filter (11,15,17,23 ET)                         | `city_now.hour`                |
| `hours_to_peak` | INTL hours-to-peak gate (blocks -55% ROI afternoon signals) | `(mkt_date - city_now) / 3600` |
| `local_lead`    | Per-lead edge thresholds in city local time                 | `delta_hours` from city tz     |
| `signal_source` | Strategy G routing (OLS vs XGB)                             | `"ols"` or `"xgb"` string      |

The signal engine already has `now_local`, `tz`, and `target_dt` at lines 204-211 — the
data is there, just not logged. V1 has these on all 5 `execute_signal` call sites.

**2. XGBoost in V2 ModelServer** — largest gap:

- `v2/model_server.py` currently only loads `BayesianTempModel` (OLS)
- Need to add `XGBoostTempModel` loading + inference
- Strategy G routes: US cities → OLS, INTL cities → XGB
- Can wrap with `PredictionModel` interface from `MODEL_REFACTOR_PLAN.md` Phase 2
- XGB model code already exists in `models/xgboost_temp.py`

**3. Market metadata in signals** (soft, can be deferred to OMS):

- `clob_token_yes` — OMS needs token ID to place orders
- `condition_id` — for redemption pipeline
- Can be resolved by OMS joining against Redis market state instead of signal schema

---

## #35. Database Backup & Recovery

Added after DB corruption incident (2026-03-21): unclean shutdown during WAL write
left the DB in a malformed state. 3.3GB of 3.4GB recovered via `.recover`, but the
~100MB delta is unrecoverable data.

### Root Cause Analysis

The corruption happened during the 2026-03-20 20:23 → 20:25 reboot cycle:
1. Scheduler (PID) and V2 (PID) were both writing to the WAL-mode DB
2. System rebooted at 20:25 (per `last reboot` / `kern.boottime`)
3. WAL and SHM files were not flushed to disk before shutdown
4. On restart, the WAL/SHM files were missing — the DB was left in a partially-written state
5. `PRAGMA integrity_check` fails, `PRAGMA journal_mode` fails — the B-tree pages are corrupt

### Prevention: Automated Backups

```python
# Backup strategy — launchd cron, runs every 6 hours
# Uses SQLite Online Backup API (safe for WAL-mode concurrent readers)

import sqlite3, shutil, gzip, os
from datetime import datetime

DB_PATH = "data/weather_trading.db"
BACKUP_DIR = "data/backups"
MAX_BACKUPS = 28  # 7 days × 4/day

def backup_db():
    """Create a consistent backup using SQLite backup API."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = f"{BACKUP_DIR}/weather_trading_{ts}.db"

    # SQLite backup API — safe for concurrent WAL writers
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(backup_path)
    src.backup(dst)
    dst.close()
    src.close()

    # Compress (3.4GB → ~400MB with gzip)
    with open(backup_path, 'rb') as f_in:
        with gzip.open(f"{backup_path}.gz", 'wb') as f_out:
            shutil.copyfileobj(f_in, f_out)
    os.remove(backup_path)

    # Rotate — keep MAX_BACKUPS most recent
    backups = sorted(glob.glob(f"{BACKUP_DIR}/*.db.gz"))
    for old in backups[:-MAX_BACKUPS]:
        os.remove(old)
```

### Launchd Plist

```xml
<!-- ~/Library/LaunchAgents/com.polymarket.backup.plist -->
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.polymarket.backup</string>
    <key>ProgramArguments</key>
    <array>
        <string>/Users/sabre/polymarket/.venv/bin/python</string>
        <string>-m</string>
        <string>scripts.backup_db</string>
    </array>
    <key>StartInterval</key>
    <integer>21600</integer> <!-- every 6 hours -->
    <key>WorkingDirectory</key>
    <string>/Users/sabre/polymarket</string>
    <key>StandardOutPath</key>
    <string>/Users/sabre/polymarket/logs/backup.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/sabre/polymarket/logs/backup_error.log</string>
</dict>
</plist>
```

### Recovery Procedure

```bash
# 1. Stop all writers
launchctl stop com.polymarket.weather
launchctl stop com.polymarket.v2

# 2. Attempt repair first (preserves most recent data)
sqlite3 data/weather_trading.db ".recover" | sqlite3 data/weather_trading_recovered.db
sqlite3 data/weather_trading_recovered.db "PRAGMA integrity_check;"

# 3. If repair fails, restore from backup
gunzip data/backups/weather_trading_LATEST.db.gz
mv data/weather_trading.db data/weather_trading.db.corrupted
mv data/backups/weather_trading_LATEST.db data/weather_trading.db

# 4. Restart services
launchctl start com.polymarket.weather
launchctl start com.polymarket.v2
```

### WAL Hardening

Reduce corruption risk from unclean shutdowns:

```python
# In collectors/db.py get_db():
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA synchronous=NORMAL")     # already set — fsync on checkpoint
conn.execute("PRAGMA wal_autocheckpoint=100")  # checkpoint every 100 pages (vs default 1000)
conn.execute("PRAGMA busy_timeout=5000")       # wait 5s on lock instead of failing
```

Smaller `wal_autocheckpoint` means less data in the WAL at any given time — less exposure
to corruption if the WAL file is lost during a crash.

### Redis Stream Architecture (updated 2026-03-21)

Book streams (`pm:stream:book:{token_id}`) removed — zero consumers, 120MB dead weight.
Price data served via `pm:prices:{token_id}` hash keys (2-min TTL, written by CLOB websocket).

If Wave 7 execution layer needs order book tick history (e.g., iceberg pacing):
- Re-add in `v2/clob_ws.py` with `MAXLEN 100` (not 10,000)
- 100 entries at ~10s intervals = ~16 min of history, sufficient for pacing
- Memory: ~1.3MB total vs 120MB before

Sync bridge runs alongside collectors as safety net for forecast/ensemble TTL gaps.
Signal engine has per-cycle observability logging (forecast_miss, market_miss, budget_cap).
See `docs/REDIS_ISSUES_2026-03-21.md` for full analysis.

---

## Strategy G Config

```python
# Region routing
REGION_ROUTING = True              # OLS for US, XGB for INTL
OLS_MAX_PRICE = 0.50               # Kill OLS expensive
MAX_LEAD_HOURS = 36                # D-0 + D-1 only, no D-2

# Execution
V2_TRADE_MODE = "dry"              # dry | live
MAX_SPREAD_PCT = 0.05              # Block when bid/ask spread > 5% of price

# Exit strategy — hybrid (selective trailing TP on low-WR segments, hold rest)
EXIT_RULES = {
    'yes_edge_5_10': (3.0, 0.15, 0.75),   # YES + edge 5-10% → trail 3x
    'yes_lotto_tail': (8.0, 0.15, 0.75),   # YES + lotto + tail → trail 8x
    'no_core': (1.5, 0.15, 0.75),           # NO + core → trail 1.5x
    'default': None,                         # hold to resolution
}

# Bankroll — compounding optional (user toggle)
BANKROLL_START = 10_000            # Initial bankroll
COMPOUNDING = True                 # True: reinvest profits → bankroll grows
                                   # False: fixed bankroll, profits accumulate separately
# When True:  effective_bankroll = BANKROLL_START + realized_pnl
# When False: effective_bankroll = BANKROLL_START (always)
# Per-city budgets, portfolio cap, and Kelly sizing all scale with effective_bankroll

# Risk gate
DAILY_LOSS_CAP = -500              # Adjustable, flat dollar amount
MAX_OPEN_POSITIONS = 80
MAX_DATA_AGE_S = 30                # Stale data threshold
DRIFT_D1_GATE = 3.0                # °F — prefer D-0 when drift exceeds this

# Ensemble spread sizing (continuous scale, native units)
SPREAD_SWEET_SPOT = (6.0, 10.0)    # °F — full size in this range
SPREAD_FLOOR = 0.50                # Minimum sizing multiplier at extremes
SPREAD_RAMP_LOW = 3.0              # °F — start ramp up from floor
SPREAD_RAMP_HIGH = 15.0            # °F — start ramp down to floor

# NWP model range gate
NWP_RANGE_EXPENSIVE_GATE_F = 15.0  # °F — skip expensive when range exceeds
NWP_RANGE_EXPENSIVE_GATE_C = 8.3   # °C — same for international
```

---

## API Integration Status

All Polymarket APIs are already integrated in V1. The V2 OMS wraps these existing
functions in the async state machine — no new API work needed.

### Polymarket API Endpoints

```
┌─────────────────────────────────────────────────────────────────────────────┐
│  CLOB REST API — https://clob.polymarket.com                               │
│  SDK: py-clob-client (>=0.18)                                              │
│  Auth: API key + HMAC signature (macOS Keychain)                           │
│                                                                            │
│  POST /order          → place order (GTC/FOK)     [executor.py:675]        │
│  GET  /orders         → list open orders           [fills.py:88]           │
│  DELETE /order/{id}   → cancel order               [fills.py:reprice]      │
│  GET  /order/{id}     → order status + fills       [fills.py:check_fills]  │
│  GET  /book           → order book depth           [iceberg sizing]        │
│  GET  /tick-size      → min tick per market        [round_to_tick()]       │
└─────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────┐
│  CLOB WebSocket — wss://ws-subscriptions-clob.polymarket.com/ws/market     │
│                                                                            │
│  Market channel (BUILT):                                                   │
│    Subscribe to token_ids → real-time best_bid, best_ask, last_price       │
│    Code: v2/clob_ws.py → writes to pm:prices:{token_id} hash keys         │
│                                                                            │
│  User channel (NEEDED for V2 OMS):                                         │
│    Subscribe to our orders → fill events, cancellations, expirations       │
│    Replaces: polling get_orders() every 30 min                             │
│    Enables: real-time ACKED → PARTIAL → FILLED state transitions           │
└─────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────┐
│  Data API — https://data-api.polymarket.com                                │
│  No SDK — direct REST (trading/data_api.py)                                │
│                                                                            │
│  GET /positions       → token holdings + market value  [data_api.py:91]    │
│  GET /balance         → USDC wallet balance            [equity.py:43]      │
│  Used for: position reconciliation, equity tracking, redeemable detection  │
└─────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────┐
│  Gamma API — https://gamma-api.polymarket.com                              │
│  No SDK — direct REST                                                      │
│                                                                            │
│  GET /events          → market discovery (cities, dates, tokens)           │
│  Used for: market_snapshots collector, token discovery, condition_ids      │
│  Code: collectors/market_collector.py, v2/collectors/market.py             │
└─────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────┐
│  Builder Relayer — https://relayer-v2.polymarket.com                        │
│  SDK: py-builder-relayer-client (>=0.0.1)                                  │
│  Auth: Builder API key + secret + passphrase (macOS Keychain)              │
│                                                                            │
│  redeemPositions()    → convert winning tokens to USDC  [redeem.py:259]    │
│  CTF contract: 0x4D97DCd97eC945f40cF65F87097ACe5EA0476045                 │
│  Used for: settling resolved positions via proxy/Safe wallet               │
└─────────────────────────────────────────────────────────────────────────────┘
```

### V2 OMS Integration Plan

| API | V1 Code | Status | V2 Action |
|-----|---------|--------|-----------|
| **CLOB order placement** | `executor.py` — `post_order()` GTC + FOK | Working | Wrap in async `Exchange` adapter |
| **CLOB order status** | `fills.py` — `get_orders()`, `size_matched` | Working | Replace with WSS User Channel |
| **CLOB cancel/reprice** | `fills.py` — `reprice_stale_orders()` | Working | Reuse via `Exchange` adapter |
| **Data API positions** | `data_api.py` — `get_positions()`, balance | Working | Reuse for reconciliation |
| **CTF redemption** | `redeem.py` — `redeemPositions()` | Working | Wire into position manager |
| **CLOB WS market** | `v2/clob_ws.py` — price feed | Working | Already in V2 |
| **CLOB WS user** | Not built | — | Add fill subscription for OMS |
| **Gamma API** | `market_collector.py` — event/token discovery | Working | Already in V2 |

---

## Modular Trading Engine Architecture

The system is evolving from a weather-specific pipeline into a **general-purpose event
trading engine**. Each layer should be decoupled so new markets (Kalshi, sports, elections),
data sources (NWS, ECMWF direct, satellite), event types, and models can be plugged in
without touching other layers.

### Layer Separation

```
┌─────────────────────────────────────────────────────────────────┐
│  Layer 1: DATA COLLECTION                                       │
│  Interface: DataCollector(ABC)                                  │
│  ├─ WeatherForecastCollector (Open-Meteo NWP)                  │
│  ├─ StationObsCollector (Open-Meteo hourly)                    │
│  ├─ MarketCollector (Polymarket CLOB)                          │
│  ├─ KalshiMarketCollector (future)                             │
│  └─ NWSAlertCollector (future)                                 │
│  Contract: emits events to Redis Streams with schema envelope  │
└──────────────────────────┬──────────────────────────────────────┘
                           │ events (forecast_sync, station_sync, market_update)
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 2: PREDICTION MODELS                                     │
│  Interface: PredictionModel(ABC) — see MODEL_REFACTOR_PLAN.md  │
│  ├─ OLSModel (BayesianTemp wrapper)                            │
│  ├─ XGBoostRegionalModel("US") / XGBoostRegionalModel("INTL") │
│  ├─ EnsembleModel (weighted blend, future)                     │
│  └─ SportsPriceModel / ElectionModel (future)                  │
│  Contract: predict(event, target, lead) → PredictionResult     │
│  Router: ModelRouter selects model per region/event config      │
└──────────────────────────┬──────────────────────────────────────┘
                           │ PredictionResult (mean, std, bucket_probs)
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 3: SIGNAL GENERATION                                     │
│  Interface: SignalGenerator(ABC)                                │
│  ├─ WeatherSignalGenerator (bucket edge vs market price)       │
│  ├─ BinaryOutcomeGenerator (future — yes/no events)            │
│  └─ SpreadSignalGenerator (future — cross-market arb)          │
│  Contract: generate(prediction, market_state) → list[Signal]   │
│  Filters: composable pipeline (P1-P7 noise filters)            │
└──────────────────────────┬──────────────────────────────────────┘
                           │ Signal (side, size, edge, confidence)
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 4: RISK GATE                                             │
│  Interface: RiskCheck(ABC)                                      │
│  ├─ DailyLossCap, MaxPositions, CityBudget, Dedup, StaleData  │
│  ├─ SpreadGate, EnsembleSpreadSizing, ForecastDriftGate       │
│  └─ Custom per-market checks (future)                          │
│  Contract: check(signal, portfolio_state) → Approved | Rejected│
│  Composable: RiskGatePipeline([check1, check2, ...])           │
└──────────────────────────┬──────────────────────────────────────┘
                           │ approved Signal
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 5: ORDER MANAGEMENT (OMS)                                │
│  State machine: NEW → SENT → ACKED → PARTIAL → FILLED          │
│  Routes to execution algo, tracks lifecycle, links trace chain  │
│  Market-agnostic: speaks to Exchange adapter, not CLOB directly │
└──────────────────────────┬──────────────────────────────────────┘
                           │ Order
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 6: EXECUTION                                             │
│  Interface: ExecutionAlgo(ABC) — already designed above         │
│  ├─ AggressiveTaker, LimitWithEscalation, PassiveLimit, Iceberg│
│  Exchange adapter: Exchange(ABC) — abstracts CLOB API           │
│  ├─ PolymarketExchange (CLOB REST + WS)                        │
│  ├─ KalshiExchange (future)                                    │
│  └─ PaperExchange (simulation/backtest)                        │
│  Contract: place(order) → fill events                          │
└──────────────────────────┬──────────────────────────────────────┘
                           │ fill events
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 7: POSITION MANAGEMENT                                   │
│  Interface: ExitStrategy(ABC) — already designed above          │
│  ├─ TrailingTP, StopLoss, EmergencyExit, CompositeExit         │
│  Tracks positions, applies exit strategies, handles redemption  │
└──────────────────────────┬──────────────────────────────────────┘
                           │ exits / resolved positions
┌──────────────────────────▼──────────────────────────────────────┐
│  Layer 8: OBSERVABILITY                                         │
│  Metrics, dashboards, alerting, P&L tracking, equity curve      │
│  Pluggable sinks: SQLite, Redis, Prometheus (future)            │
└─────────────────────────────────────────────────────────────────┘
```

### Key Decoupling Principles

1. **Exchange adapter pattern**: OMS and execution algos never call Polymarket API directly.
   They call `Exchange.place_order()`, `Exchange.cancel_order()`, etc. New exchanges are
   new adapter classes, zero changes to OMS or algos.

2. **Event type abstraction**: Signals, predictions, and orders carry an `event_type` field
   (e.g., `weather_temp`, `election_winner`, `sports_score`). Each layer can branch on
   event type for type-specific logic while sharing the common pipeline.

3. **Config-driven routing**: Which model, which signal generator, which exchange, which
   exit strategy — all resolved from config per event type + region. No hardcoded if/else
   chains.

4. **Schema envelopes**: Data flowing between layers uses typed dataclasses with versioned
   schemas. Collectors emit `CollectorEvent(schema_version, event_type, payload)`.
   Models consume forecasts via `ForecastInput(schema_version, ...)`. This allows layers
   to evolve independently.

5. **Composable pipelines**: Risk checks, noise filters, and exit strategies are lists of
   pluggable components. Add/remove via config, not code changes.

### What's Already Modular (Wave 7 design)

- **Execution algos**: `ExecutionAlgo(ABC)` with 4 implementations + config-driven selection
- **Exit strategies**: `ExitStrategy(ABC)` with `CompositeExit` combinator
- **Models**: `PredictionModel(ABC)` interface + `ModelRouter` (MODEL_REFACTOR_PLAN.md)
- **Collectors**: `DataCollector(ABC)` base class in `v2/collectors/base.py`

### What Needs Decoupling (future work)

- **Exchange adapter**: Currently OMS will call Polymarket CLOB directly. Extract to `Exchange(ABC)`.
- **Signal generator**: Currently hardcoded weather bucket logic. Extract to `SignalGenerator(ABC)`.
- **Risk gate**: Already composable checks, but not yet an `ABC` with pluggable pipeline.
- **Event type routing**: Currently weather-only. Add `event_type` field to config + all dataclasses.
- **Multi-DB**: Currently single SQLite. Consider per-event-type DB or PostgreSQL for scaling.

---

## API Reference Links

- **CLOB API**: https://docs.polymarket.com/api-reference/introduction
  - Order placement, cancellation, status — V1 wraps via `py-clob-client`
- **WSS Market Channel**: https://docs.polymarket.com/api-reference/wss/market
  - Real-time price feed — already built in `v2/clob_ws.py`
- **WSS User Channel**: https://docs.polymarket.com/api-reference/wss/user
  - Fill notifications for our orders — needed for V2 OMS real-time fill detection
  - Currently polling `get_orders()` every 30 min; this WS channel enables event-driven fills
