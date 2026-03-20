# Wave 7 Design — Execution Layer + Region Routing

> Status: DESIGN PHASE — questions need answers before user stories
> Created: 2026-03-20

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

**What it does:**
- Receives signals from signal engine
- Routes to correct model via Strategy G (OLS for US, XGB for INTL)
- Applies config gates (kill D-2, kill OLS expensive, forecast drift)
- Creates order with trace ID linking signal → order → fill → position
- Tracks state transitions
- Handles partial fills

**Questions:**

1. Should V2 OMS start in **dry-run mode only** (log what it *would* order, don't hit CLOB), then flip to live after validation? Or build both paths from the start?

2. The trace chain `signal_id → order_id → fill_id → position_id` — should this be a **new table** or extend the existing `order_log`?

---

## #31. Execution Algorithms

Different order types for different situations:

| Algo | When | How |
|------|------|-----|
| **AggressiveTaker** | D-0 intraday, high edge | Market order, take best ask |
| **LimitWithEscalation** | Large edge, not urgent | Limit at mid, escalate to ask after N seconds |
| **PassiveLimit** | Small edge | Limit at bid+1 tick, cancel if not filled in 5 min |
| **IcebergOrder** | Large size (>$200) | Split into chunks, drip-feed |

**Questions:**

3. Do we need all 4 from day one, or start with just **AggressiveTaker** (simplest) and add the others later?

---

## #32. Position Management (TP/SL)

Event-driven, replaces V1's 30-min polling:
- On fill → create position with TP/SL levels in Redis
- On price tick (from CLOB websocket) → check TP/SL
- TP: sell 75% when edge hits 60%
- SL: full exit at 30% loss (core) or 50% loss (expensive)
- Lotto: no TP/SL, hold to resolution

**Questions:**

4. V1 exit strategy analysis showed **hold beats TP/SL by $12K** (lotto winners get cut early by TP/SL). Should we keep the same TP/SL logic or simplify? Options:
   - A) Same as V1 (lotto no TP/SL, core SL 30%, expensive SL 50%, TP at 60% edge)
   - B) Simplified (SL only, no TP — let winners ride to resolution)
   - C) Tier-dependent (lottos hold, core/expensive get SL only)

---

## #33. Pre-Trade Risk Gate

In-memory checks before every order (<1ms, all from Redis):

| Check | Action |
|-------|--------|
| Daily loss cap (-$500) | Hard block |
| Max open positions | Hard block |
| Per-city budget | Hard block |
| Ensemble spread sizing (6-10°F sweet spot) | Reduce size to 50% outside sweet spot |
| Spread check (bid/ask too wide) | Hard block |
| Dedup (same bucket already ordered) | Hard block |
| Stale data (<30s freshness) | Hard block |
| Forecast drift D-1 gate (\|drift\| > 3°F) | Prefer D-0, skip D-1 |
| NWP model range > 15°F | Skip expensive tier |

**Questions:**

5. Should the risk gate be a **hard block** (reject order entirely) or **soft** (log warning + reduce size)? The table above shows my recommendation per check — some hard, some soft. Does this look right?

6. The ensemble spread sizing — should this be binary (full size vs 50%) or a **continuous scale** (e.g., linear interpolation from 50% at spread=2°F to 100% at spread=6°F)?

---

## #34. Validation

1-week parallel V2 dry-run alongside V1. Compare order decisions.

**Questions:**

7. What's the go/no-go criteria? Suggestions:
   - V2 dry-run orders match V1 within 1 signal per city-date
   - V2 reacts faster (measure latency: signal timestamp vs V1 signal timestamp)
   - Position management tracks correctly (TP/SL triggers match expected)
   - Zero orphan orders or positions

---

## Build Order (proposed)

```
#30 OMS (state machine + Strategy G routing) — foundation, everything depends on this
  ↓
#33 Risk gate — must exist before OMS can place orders
  ↓
#31 Execution algos — how orders are placed (start with AggressiveTaker)
  ↓
#32 Position management — TP/SL after fills
  ↓
#34 Validation — 1 week parallel run
```

---

## Strategy G Config (from STRATEGY_ANALYSIS_2026-03-20.md)

```python
REGION_ROUTING = True              # OLS for US, XGB for INTL
OLS_MAX_PRICE = 0.50               # Kill OLS expensive
XGB_ENABLED_REGIONS = ["INTL"]     # XGB for international cities
MAX_LEAD_HOURS = 36                # D-0 + D-1 only, no D-2
ENSEMBLE_SPREAD_SWEET_SPOT = (6, 10)  # Full size in this range (°F)
ENSEMBLE_SPREAD_REDUCE = 0.5          # 50% size outside sweet spot
FORECAST_DRIFT_D1_GATE = 3.0         # Prefer D-0 when |drift| > 3°F
```
