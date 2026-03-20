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

## Implementation Status — ALL COMPLETE (2026-03-15)

### Step 1: Empirical Decay Curve — DONE
- **File**: `models/decay_curve.py`
- Sigmoid α(h) for 3 climate types (continental, subtropical, maritime)
- `get_decay_alpha(hour: int, city: str, minute: int = 0) -> float`

### Step 2: Posterior Narrowing — DONE
- **File**: `models/bayesian_temp.py:narrow_posterior()`
- Truncation + decay posterior update, handles °F and °C natively
- 22 tests in `tests/test_intraday.py`

### Step 3: Signal Generation — DONE
- **File**: `models/signals.py:generate_intraday_signals()`
- Returns signals with `is_truncated`, `is_floor` flags per bucket
- Event-driven: only fires when running max changes (via `scheduler.py:run_metar_intraday()`)

### Step 4: Position Management Wiring (#45) — DONE
- **File**: `scheduler.py`
- `_check_exit_condition()`: YES+truncated→exit, NO+floor(prob>threshold)→exit
- `_manage_dryrun_exits()`: logs to `order_log` with `status='intraday_exit'`
- `_manage_live_exits()`: records via `PositionManager.record_exit(exit_type='intraday')`
- Cooldown: in-memory set + DB-level dedup
- 15 tests (9 exit condition + 4 dry-run management + 2 WU cross-check)

### Step 5: Exit Simulation & Validation — DONE
- **File**: `scripts/sim_intraday_exits.py`
- Replays resolved D-0 orders hour-by-hour against actual station observations
- At each hour: recompute narrowed posterior, check exit conditions, get market price
- Compares exit P&L vs hold-to-resolution P&L

## Exit Simulation Results (34 D-0 orders, 2026-03-15)

| Exit Type | Orders | Saved | Net P&L Impact |
|-----------|--------|-------|----------------|
| YES_truncated | 14 | 14/14 (100%) | **+$423** |
| NO_floor (0.40) | 11 | 4/11 (36%) | **-$4,058** |
| NO_floor (0.60) | 9 | 3/9 (33%) | **-$3,982** |
| NO_floor (0.70) | 8 | 3/8 (38%) | **-$3,420** |
| NO_floor (0.80) | 8 | 3/8 (38%) | **-$3,420** |

**Overall: HOLD beats EXIT by $3,634** ($9,379 hold vs $5,745 with exits at 0.40)

### Key Finding
- **YES_truncated is always +EV** — exits guaranteed losers early, recovers residual market value
- **NO_floor is net -EV at every threshold tested** — Dallas NO 80-81 (-$3,636) dominates: running max entered bucket mid-day but temp kept rising, NO would have won big
- The model is too confident when max enters the bucket (decay curve says "done rising" but sometimes it's not)

### Decision
- `config.INTRADAY_NO_FLOOR_EXIT = False` — NO_floor exits disabled
- YES_truncated exits remain active
- Re-evaluate when 30+ NO_floor trigger events accumulated
- Dashboard tracks intraday exits and calibration status

## Risk & Considerations

- **NO_floor overconfidence**: Decay curve α(h) drops too fast for some climate types. When running max enters a bucket at hour 12-14, α says ~35% chance of further rise, but actual data shows it rises past the bucket ~60% of the time for cheap NO positions (which are in wide/high buckets).
- **Sample size**: Only 34 D-0 orders with hourly obs, 11 NO_floor triggers. Need 30+ to reach statistical significance.
- **Market latency**: Market is faster than us 6/11 times. Floor bucket lag (~2.4h avg) is the one real edge window.
- **Stale prior blending**: If morning NWP posterior was wrong, narrowing can't fix a bad prior — it just narrows around it.
