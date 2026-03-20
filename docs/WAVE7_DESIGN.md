# Wave 7 Design — Execution Layer + Region Routing

> Status: DESIGN FINALIZED — ready for user story decomposition
> Created: 2026-03-20
> Last updated: 2026-03-20

---

## Overview

Wave 7 builds the V2 execution layer. V2 goes from generating signals to placing orders.
5 tasks: OMS (#30), execution algos (#31), position management (#32), risk gate (#33), validation (#34).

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

All 4 algorithms from day one (dry-run validates them before live scaling).

| Algo                    | When                    | How                                                | Edge Threshold           |
| ----------------------- | ----------------------- | -------------------------------------------------- | ------------------------ |
| **AggressiveTaker**     | D-0 intraday, high edge | Take best ask immediately                          | edge > 8%                |
| **LimitWithEscalation** | Large edge, not urgent  | Limit at mid, escalate to ask after 60s            | edge 5-8%                |
| **PassiveLimit**        | Small edge              | Limit at bid+1 tick, cancel if not filled in 5 min | edge 3-5%                |
| **IcebergOrder**        | Large size (>$200)      | Split into chunks, drip-feed over N minutes        | any edge, size-triggered |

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

## #32. Position Management (TP/SL)

Event-driven, replaces V1's 30-min polling.

**Decisions:**

6. **Exit strategy by tier:**

| Tier | Profit Taking | Stop Loss | Emergency Exit |
|------|--------------|-----------|----------------|
| **Lotto (<10c)** | Trailing TP (activate 2x, sell 75% on 15% pullback) | None — hold to resolution | Yes |
| **Core (10-50c)** | Trailing TP (activate 2x, sell 75% on 15% pullback) | 30% of entry | Yes |
| **Expensive (>50c)** | Trailing TP (activate 2x, sell 75% on 15% pullback) | 50% of entry | Yes |

- **Emergency exit**: Full exit when new information makes a bucket "dead" — weather revision or NWS alert causes model probability to drop below 5% for the held bucket. Exit at any price.
- **Trailing TP**: Once price reaches activation multiplier, track peak. When price drops pullback% from peak, sell take%. Remaining rides to resolution.

### Profit-Taking Analysis (2026-03-20, 4.4M market snapshots)

#### Fixed TP vs Hold (baseline comparison)

Previous simulation using resolution-only outcomes showed hold winning. But actual intraday
price paths tell a different story — **80% of positions that spike to 4x+ later resolve as
losses.** The price spikes when partial intraday data looks favorable (morning obs match the
bucket), then the final temperature lands in a different bucket and the position goes to zero.

```
Fixed TP (take 50% at Nx):
  Mult │        P&L    vs Hold  TP Fired  Save Rate
  HOLD │ $   47,059   baseline
  3.0x │ $   48,132 $   +1,072      280       79%
  4.0x │ $   56,512 $   +9,452      227       81%
  5.0x │ $   61,767 $  +14,708      190       81%
  8.0x │ $   78,137 $  +31,077      138       83%
```

"Save Rate" = percentage of TP triggers where the position later resolved as a loss.

#### Trailing TP vs Fixed TP (the breakthrough)

Trailing TP **crushes** both hold and fixed TP. It rides the momentum up, only exits on
actual reversal — capturing much more of each spike.

```
Strategy comparison (entries >= 1 cent, corrected for penny dust):
  HOLD                              $   50,745   baseline
  Best Fixed (8x take 75%)         $   76,958   +$26K vs hold
  Best Trailing (2x act, 15% pb)   $  154,499   +$104K vs hold
```

Trailing TP is **3x hold** and **2x fixed TP.**

Note: Earlier simulation showed $390K — inflated by sub-penny entries (0.1c) with
1000x multipliers. Corrected by filtering entries >= 1 cent (403 of 445 orders).

#### How trailing TP works

```
1. ACTIVATE: Price reaches 2x entry (e.g., bought at 5c, price hits 10c)
2. TRACK: Record peak price as it climbs (10c → 20c → 35c → 50c)
3. PULLBACK: Price drops 15% from peak (50c → 42.5c)
4. SELL: Place sell order for 75% of shares at market
5. RIDE: Remaining 25% holds to resolution
```

Example: Lotto bought at 5c. Price path: 5c → 10c (activate) → 50c (peak) → 42.5c (sell 75%).
- Trailing TP captures: 75% × (42.5c - 5c) = 28.1c per share
- Fixed TP at 5x: 75% × (25c - 5c) = 15c per share (sold at 25c, missed the 50c peak)
- Hold to resolution if lost: $0

#### Sensitivity analysis (corrected, entries >= 1 cent)

```
Pullback % (activation 2x, take 75%):
  15% pullback: $154,499  ← best P&L, recommended
  20% pullback: $144,752
  30% pullback: $125,256
  40% pullback: $303,633  (uncorrected — use filtered numbers)

Take % (activation 2x, 15% pullback):
  50% take: $119,914
  75% take: $154,499  ← recommended

Activation level (15% pullback, 75% take):
  2x activation: $154,499  ← best (catches more spikes)
  3x activation: $143,654
  5x activation: $136,590
```

#### Head-to-head at same activation (corrected)

```
  Activation │  Fixed 50%    Fixed 75%  │  Trail15% 75%  Trail20% 75%
          3x │ $   46,413 $    44,248  │ $   143,654 $   135,058
          5x │ $   56,951 $    60,055  │ $   136,590 $   128,996
          8x │ $   68,220 $    76,958  │ $   (same)  $   (same)
```

Trailing beats fixed by 2-3x at every activation level.

#### Recommended config

```python
# Trailing TP (all tiers — activation barely matters, pullback does the work)
TP_ACTIVATION_MULT = 2.0       # Start tracking peak after 2x entry
TP_PULLBACK_PCT = 0.15          # Sell when price drops 15% from peak
TP_TAKE_PCT = 0.75              # Sell 75% of position
# Remaining 25% rides to resolution
```

Same config for all tiers. The trailing mechanism naturally adapts:
- Lottos spike to 10-20x → trailing captures at 8.5-17x (after 15% pullback)
- Core spikes to 2-4x → trailing captures at 1.7-3.4x (smaller but still profitable)
- If a position never reaches 2x, trailing never activates → holds to resolution (same as no TP)

#### Modular Strategy Architecture

Exit strategies must be **pluggable and composable**. Each position gets an exit strategy
assigned at creation, and strategies can be swapped or combined without changing the
position manager core.

```python
class ExitStrategy(ABC):
    """Base interface for all exit strategies."""

    @abstractmethod
    def should_exit(self, position, current_price) -> ExitSignal | None:
        """Check if position should exit. Returns None if no action."""
        pass

class TrailingTP(ExitStrategy):
    """Trailing take-profit: activate at Nx, sell on pullback."""

class FixedTP(ExitStrategy):
    """Fixed take-profit: sell at exactly Nx."""

class StopLoss(ExitStrategy):
    """Stop loss: exit at X% below entry."""

class EmergencyExit(ExitStrategy):
    """Model-driven exit: exit when model probability drops below threshold."""

class CompositeExit(ExitStrategy):
    """Combine multiple strategies — first one to trigger wins."""
    def __init__(self, strategies: list[ExitStrategy]):
        self.strategies = strategies
```

Each tier gets a composite:
- **Lotto**: `CompositeExit([TrailingTP(act=2x, pb=15%), EmergencyExit(threshold=5%)])`
- **Core**: `CompositeExit([TrailingTP(act=2x, pb=15%), StopLoss(pct=30%), EmergencyExit(threshold=5%)])`
- **Expensive**: `CompositeExit([TrailingTP(act=2x, pb=15%), StopLoss(pct=50%), EmergencyExit(threshold=5%)])`

New strategies (e.g., time-based exit, volatility-adjusted SL) can be added as new
`ExitStrategy` subclasses without modifying existing code. Strategy assignment is
config-driven, not hardcoded.

#### Caveat

Simulated on 4.4M snapshots with perfect execution. Real-world will be lower due to:
- Slippage on sell orders (thin books during price drops)
- Execution delay (price may drop further between signal and fill)
- Snapshot interval (10 min) — real peaks/pullbacks happen between snapshots

Conservative expectation: real-world gains will be ~50-70% of simulated due to slippage
and execution delay. Even at 50%, trailing TP at ~$77K beats hold at $51K by 1.5x.
Can always switch to 20% pullback if 15% triggers too often on noise.

**Why this works**: Weather markets have a unique intraday price pattern — morning obs
create momentum spikes that often reverse at resolution. The spike happens when partial
data favors a bucket, but the final high temperature is uncertain until late afternoon.
Trailing TP rides the spike up and exits on the reversal, capturing real gains that
evaporate if you hold to resolution.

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
#30 OMS (state machine + Strategy G routing + v2_orders schema)
  ↓
#33 Risk gate (all checks, continuous spread sizing)
  ↓
#31 Execution algos (all 4: taker, limit+escalation, passive, iceberg)
  ↓
#32 Position management (trailing profit, SL, emergency exit)
  ↓
#34 Validation (1 week parallel dry-run)
```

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

# Trailing TP
TP_ACTIVATION_MULT = 2.0           # Start tracking peak after 2x entry
TP_PULLBACK_PCT = 0.15             # Sell when price drops 15% from peak
TP_TAKE_PCT = 0.75                 # Sell 75% of position, 25% rides to resolution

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

## API Documentation Needed

The following API docs are needed to build the execution layer. Please provide links or paste documentation into this section:

1. **Polymarket CLOB REST API** — for order placement, cancellation, and status
   - `POST /order` — place a new order (params: token_id, side, size, price, order_type)
   - `DELETE /order/{id}` — cancel an order
   - `GET /order/{id}` — check order status
   - `GET /orders` — list open orders
   - Authentication: API key + signature

2. **Polymarket CLOB Notifications/WebSocket** — for fill detection
   - How to subscribe to fill events for our orders
   - Notification payload format (fill_id, shares_filled, price, timestamp)
   - Already partially built in `v2/clob_ws.py` (price feed), needs order fill subscription

3. **Polymarket Data API** — for position reconciliation
   - `GET /positions` — current token holdings
   - `GET /balance` — USDC wallet balance
   - Already wrapped in `trading/data_api.py`

4. **CTF Redemption API** — for settling winning positions
   - `redeemPositions()` via Builder Relayer
   - Already wrapped in `trading/redeem.py`
   - Need: how to detect resolved markets (tokens[].winner field)

> **Paste API docs, SDK examples, or links below this line:**

---
