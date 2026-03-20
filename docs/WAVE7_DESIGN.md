# Wave 7 Design — Execution Layer + Region Routing

> Status: DESIGN REFINED — ready for user story decomposition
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

---

## #32. Position Management (TP/SL)

Event-driven, replaces V1's 30-min polling.

**Decisions:**

6. **Exit strategy by tier:**

| Tier                 | Profit Taking                        | Stop Loss                 | Emergency Exit |
| -------------------- | ------------------------------------ | ------------------------- | -------------- |
| **Lotto (<10c)**     | Take 50% at 5x (configurable)       | None — hold to resolution | Yes            |
| **Core (10-50c)**    | Take 50% at 3x                      | 30% of entry              | Yes            |
| **Expensive (>50c)** | Take 50% at 3x                      | 50% of entry              | Yes            |

- **Emergency exit**: Full exit when new information makes a bucket "dead" — weather revision or NWS alert causes model probability to drop below 5% for the held bucket. Exit at any price to stop burning money.
- **Profit-taking**: Take a percentage of position when intraday price reaches Nx entry cost. Remaining rides to resolution.

### Profit-Taking Analysis (2026-03-20, actual market snapshot price paths)

**Key finding: profit-taking on actual price paths BEATS hold by 2x.**

Previous simulation using resolution-only outcomes showed hold winning. But actual intraday
price paths tell a different story — **80% of positions that spike to 4x+ later resolve as
losses.** The price spikes when partial intraday data looks favorable (morning obs match the
bucket), then the final temperature lands in a different bucket and the position goes to zero.

**Simulation results (Strategy G, take 50% at Nx):**

```
  Mult │        P&L    vs Hold  TP Fired  Save Rate
  HOLD │ $   47,059   baseline
  2.0x │ $   42,451 $   -4,609      363       80%
  3.0x │ $   48,132 $   +1,072      280       79%    ← breakeven
  4.0x │ $   56,512 $   +9,452      227       81%    ← sweet spot
  5.0x │ $   61,767 $  +14,708      190       81%
  8.0x │ $   78,137 $  +31,077      138       83%
 10.0x │ $   80,484 $  +33,424      112       85%
 20.0x │ $   95,964 $  +48,904       63       86%
```

"Save Rate" = percentage of TP triggers where the position later resolved as a loss.
At 4x, 185 out of 227 triggers saved us from a total loss. Only 42 cut a winner early.

**Take percentage analysis (actual paths):**

```
  Mult │ Take25%   Take50%   Take75%
  3.0x │ $47,596   $48,132   $48,668
  4.0x │ $51,786   $56,512   $61,238
  5.0x │ $54,413   $61,767   $69,121
  8.0x │ $62,598   $78,137   $93,675
```

Higher take % is better because most spikes are temporary. Taking 75% at 8x yields
$93,675 — double the hold P&L. But higher multipliers trigger less often (138 vs 280).

**Recommended defaults:**

```python
LOTTO_TP_MULTIPLIER = 5.0      # Take profit at 5x entry
LOTTO_TP_TAKE_PCT = 0.50       # Sell 50% of position
CORE_TP_MULTIPLIER = 3.0       # Lower threshold for core (smaller swings)
CORE_TP_TAKE_PCT = 0.50
EXPENSIVE_TP_MULTIPLIER = 3.0
EXPENSIVE_TP_TAKE_PCT = 0.50
```

Conservative start (50% at 3-5x). Can tune up to 75% take or higher multipliers
based on live performance. All configurable per tier.

**Why this works**: Weather markets have a unique price pattern — intraday obs create
momentum spikes that often reverse at resolution. The spike happens when partial data
favors a bucket, but the final high temperature is uncertain until late afternoon.
Profit-taking captures the spike; holding risks the reversal.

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
LOTTO_PROFIT_TAKE_MULTIPLIER = 4   # Take 50% at 4x (configurable 2-8x)
TRAILING_PROFIT_PULLBACK = 0.20    # Exit on 20% pullback from peak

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
