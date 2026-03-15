# Intraday Posterior Narrowing

## Problem Statement

Our Bayesian model runs once in the morning using NWP forecasts and produces a **static** probability distribution over temperature buckets for the day. KLGA posts actual temperatures every 15 minutes — each observation narrows uncertainty about the daily high. The market prices this in throughout the day. We don't.

**Result**: We miss intraday edges where our static model disagrees with reality, and we hold stale positions that should be adjusted.

## Key Physical Constraint

Daily high temperature can only increase. If at hour `h` the running maximum observed temperature is `M(h)`, then:

```
T_high ≥ M(h)    ∀h
```

This is not a statistical assumption — it's a physical law. Any bucket below `M(h)` has **zero** probability.

## Mathematics

### 1. Prior (Morning NWP Posterior)

From `bayesian_temp.py`, the morning model produces a distribution over temperature buckets:

```
π₀(bᵢ) = P(T_high ∈ bᵢ | NWP forecasts)

where bucket bᵢ = [Tᵢ, Tᵢ₊₁)   e.g. [72°F, 74°F)
Σ π₀(bᵢ) = 1
```

This is our prior for the day.

### 2. Observation at Hour h

At hour `h`, we observe running max `M(h)` from KLGA. We want to compute the updated posterior:

```
P(T_high ∈ bᵢ | M(h), hour = h)
```

### 3. Hard Floor Truncation

Any bucket entirely below `M(h)` gets zeroed:

```
If upper(bᵢ) ≤ M(h):
    π_h(bᵢ) = 0
```

### 4. Time-of-Day Decay Function α(h)

The critical question: **what's the probability the daily high hasn't been reached yet?**

```
α(h) = P(T_high > M(h) | hour = h)
```

This is an empirical function built from historical KLGA data:

| Hour (ET) | α(h)  | Reasoning                                |
|-----------|--------|------------------------------------------|
| 8 AM      | ~0.95  | Day just started, 15-20°F rise possible  |
| 10 AM     | ~0.85  | Still warming                            |
| 12 PM     | ~0.65  | Approaching peak, 5-10°F possible        |
| 2 PM      | ~0.35  | Near typical peak                        |
| 3 PM      | ~0.15  | Most days peak by now, 1-2°F remaining   |
| 5 PM      | ~0.03  | Cooling, running max ≈ daily high        |

### 5. Posterior Update Formula

Define `Z` as the normalization constant over eligible (non-truncated) buckets:

```
Z = Σ π₀(bⱼ)    for all j where upper(bⱼ) > M(h)
```

**Floor bucket** (the bucket containing `M(h)`):

```
π_h(b_floor) = (1 - α(h)) + α(h) · π₀(b_floor) / Z
```

- `(1 - α(h))` = probability the high has already been reached (stays in floor bucket)
- `α(h) · π₀(b_floor) / Z` = residual prior mass if temp is still rising

**Buckets above the floor**:

```
π_h(bᵢ) = α(h) · π₀(bᵢ) / Z    for upper(bᵢ) > M(h), bᵢ ≠ b_floor
```

**Buckets below the floor**:

```
π_h(bᵢ) = 0    for upper(bᵢ) ≤ M(h)
```

**Verification**: Sum = 0 + (1-α) + α·Z/Z = (1-α) + α = 1 ✓

### 6. Conditional Uplift Refinement (Phase 2)

Condition α on the gap between running max and the morning forecast mean:

```
δ = M(h) - μ_forecast

α(h, δ) = P(T_high > M(h) | hour = h, δ)
```

- If `M(h)` already **above** forecast mean (δ > 0) → less room to rise → lower α
- If `M(h)` still **below** forecast mean (δ < 0) → forecast expects more warming → higher α

### 7. Edge Recalculation

With updated `π_h(bᵢ)`, recalculate edge against market:

```
edge_i(h) = π_h(bᵢ) - market_price(bᵢ)
```

**Where we catch edges**:
- **YES** for floor bucket → market underpricing it (our posterior is 77%, market is 40%)
- **NO** for truncated buckets → market still overpricing them (our posterior is 0%, market has residual)

## Worked Example

**Morning**: NYC D-0, forecast mean 74°F, model posterior:

```
70-72: 15%    72-74: 30%    74-76: 35%    76-78: 15%    78-80: 5%
```

**2 PM**: KLGA running max = 73°F, α(14:00) = 0.35

**Step 1 — Truncate**: 70-72 → 0% (entirely below 73°F)

**Step 2 — Identify floor bucket**: 72-74 (contains M = 73°F)

**Step 3 — Compute Z**:

```
Z = π₀(72-74) + π₀(74-76) + π₀(76-78) + π₀(78-80)
  = 0.30 + 0.35 + 0.15 + 0.05
  = 0.85
```

**Step 4 — Updated posterior**:

```
70-72:  0.0%                                              (truncated)
72-74:  (1 - 0.35) + 0.35 × 0.30/0.85 = 0.65 + 0.124 = 77.4%
74-76:  0.35 × 0.35/0.85                                = 14.4%
76-78:  0.35 × 0.15/0.85                                =  6.2%
78-80:  0.35 × 0.05/0.85                                =  2.1%
                                                    Sum  = 100.1% ✓ (rounding)
```

**Edge**: If market prices 72-74 at 40¢, our edge = 77.4% - 40% = **37.4%** on YES.

## Existing Infrastructure

Everything we need is already collecting:

| Component | What It Does | Location |
|-----------|-------------|----------|
| Station collector | KLGA temps every 15 min (IEM + NWS APIs) | `collectors/station_collector.py` |
| `station_obs_hourly` table | 388+ obs/day, historical archive | SQLite DB |
| V2 sync bridge | station_collector → Redis every 60s | `v2/sync_bridge.py` |
| Redis stores | `max_so_far`, `latest_temp`, `latest_time` per city | `v2/redis_client.py` |
| `live_tracker.py` | `get_live_obs()` returns running max | `models/live_tracker.py` |
| V2 event bus | `station_sync` event triggers signal re-evaluation | `v2/event_bus.py` |
| Market snapshots | Token prices every 10 min | `market_snapshots` table |

## Architecture

```
                    ┌──────────────────────────────────────────────┐
                    │              Intraday Loop                   │
                    │                                              │
  KLGA obs ────────►│  Running Max    Posterior     Edge    Signal  │
  (every 15 min)    │  Tracker ──────► Update ─────► Calc ──► Emit │
                    │    M(h)            ↑            ↑            │
                    │                    │            │            │
                    │              Decay Model    Market           │
                    │              α(h) from      Snapshots        │
                    │              historical     (10 min)         │
                    │              KLGA data                       │
                    └──────────────────────────────────────────────┘

  Data flow:
  station_collector → sync_bridge → Redis pm:obs:{city}
                                        ↓
                                  signal_engine (on station_sync event)
                                        ↓
                                  narrow_posterior(prior, M(h), hour)
                                        ↓
                                  edge recalc → order if threshold met
```

## Build Plan

### Step 1: Empirical Decay Curve (`models/decay_curve.py`)

**Goal**: Build α(h) from historical data.

**Data source**: `station_obs_hourly` table — 3,084+ KLGA records.

**Method**:
1. Query all KLGA daily records with actual daily highs
2. For each day, compute running max at each hour
3. At each hour, check: did the final daily high exceed the running max at that hour?
4. α(h) = fraction of days where daily high > running max at hour h
5. Smooth with isotonic regression or fit a sigmoid

**Output**: `get_decay_alpha(hour: int, city: str) -> float`

**Validation**: Plot α(h) curve, verify monotonically decreasing, sanity check against known weather patterns.

### Step 2: Posterior Narrowing (`models/bayesian_temp.py`)

**Goal**: New method to update morning posterior with intraday observations.

**Function signature**:
```python
def narrow_posterior(
    prior_probs: dict[str, float],   # bucket_label → probability
    max_so_far: float,                # running max temp (°F or °C)
    hour: int,                        # current hour (ET)
    city: str,                        # for city-specific decay
) -> dict[str, float]:               # updated bucket_label → probability
```

**Implementation**:
1. Parse bucket boundaries from labels
2. Truncate buckets below `max_so_far`
3. Identify floor bucket
4. Get α(hour, city) from decay curve
5. Apply posterior update formula
6. Return normalized probabilities

**Tests**: Unit test with worked example above. Edge cases: max_so_far above all buckets, max_so_far below all buckets, α = 0 (late day), α = 1 (early morning).

### Step 3: Wire into V2 Signal Engine (`v2/signal_engine.py`)

**Goal**: Re-evaluate edges on each station update.

**Changes**:
1. On `station_sync` event, fetch running max from Redis
2. Load morning prior (cached from last NWP run)
3. Call `narrow_posterior()` with current max and hour
4. Recalculate edges: `edge = posterior_prob - market_price`
5. If edge exceeds threshold → emit signal
6. Throttle: max 1 re-evaluation per 15 min per city

### Step 4: Backtest Validation

**Goal**: Prove the narrowed posterior outperforms static morning predictions.

**Method**:
1. For each resolved market date with intraday KLGA data:
   - Replay hourly observations
   - At each hour, compute narrowed posterior
   - Compare to actual outcome: did narrowed posterior assign higher probability to correct bucket?
2. Metrics:
   - Hit rate improvement vs static model
   - Average edge captured vs market at each hour
   - Brier score reduction

**Success criteria**: Narrowed posterior hit rate > static model hit rate by ≥5% on D-0.

## Risk & Considerations

- **Overfitting α(h)**: Limited KLGA history (3,084 records ≈ ~130 days). Use cross-validation.
- **City generalization**: α(h) trained on KLGA (NYC). Other cities have different diurnal patterns. Start NYC-only, extend with per-city training data.
- **Market latency**: If market reprices faster than our 15-min update cycle, edges vanish before we trade. Monitor fill rates.
- **Stale prior blending**: If morning NWP posterior was wrong (e.g., forecast busted), narrowing can't fix a bad prior — it just narrows around it. Consider fallback to uniform prior if forecast error exceeds threshold.
