# Running Max Guard Margin Optimization Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Find the optimal GUARD_EV_MARGIN and supporting parameters that maximize PF on resolved NO positions by sweeping margin, min_entry, and floor_hour across historical data.

**Architecture:** Extend the existing `scripts/backtest_running_max.py` with a parameter grid sweep that computes PF, Sharpe, fire count, and per-date stability for each combo. The existing backtest already replays hourly station obs, computes p_bucket_hit, looks up BBO/snapshot prices, and computes EV. We add the sweep loop and a structured output table, then use the results to update `v2/config.py`.

**Tech Stack:** Python, SQLite (trading.db, weather.db, market_ts.db), scipy.stats, existing ExceedanceModel

---

### Task 1: Add parameter grid sweep to backtest script

**Files:**
- Modify: `scripts/backtest_running_max.py`

The existing script already replays all positions and computes per-position guard decisions. The key change: extract the per-position replay into a reusable function, then sweep parameters in an outer loop.

- [ ] **Step 1: Extract per-position replay into a function**

Refactor the inner loop of `run_backtest()` (lines 225-381) into a standalone function:

```python
def _replay_position(
    pos_row, model, conn_w, conn_t, conn_mts,
    ev_margin: float, min_entry: float, floor_hour: int,
) -> dict:
    """Replay one position with given guard parameters.
    
    Returns dict with: id, city, date, bucket, entry_price, actual_pnl,
    guard_pnl, guard_fired, was_winner, fire_hour, fire_p_hit, 
    fire_exit_ev, fire_hold_ev, shares.
    """
    (pos_id, city, mdate, bucket, side, entry_price,
     actual_pnl, exit_strat, shares, cost_basis) = pos_row

    cfg = CITIES.get(city, {})
    tz_name = cfg.get("tz", "UTC")
    station = cfg.get("primary_station", "")
    is_c = cfg.get("temperature_unit", "fahrenheit") == "celsius"
    temp_col = "temp_c" if is_c else "temp_f"

    base = {
        "id": pos_id, "city": city, "date": mdate, "bucket": bucket,
        "entry_price": entry_price, "actual_pnl": actual_pnl,
        "guard_pnl": actual_pnl, "guard_fired": False,
        "was_winner": actual_pnl > 0, "fire_hour": None,
        "fire_p_hit": None, "fire_exit_ev": None, "fire_hold_ev": None,
        "shares": shares or (cost_basis / max(entry_price, 0.01)),
    }

    if not station or entry_price < min_entry:
        base["excluded"] = True
        return base

    bounds = parse_bucket_bounds(bucket, city)
    if bounds is None:
        base["excluded"] = True
        return base

    bucket_lo, bucket_hi = bounds
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        base["excluded"] = True
        return base

    guard_start = max(model.guard_start_hour(city), floor_hour)

    obs_rows = conn_w.execute(
        f"""SELECT obs_time, {temp_col} as temp FROM station_obs_hourly
            WHERE station=? AND {temp_col} IS NOT NULL
            AND date(obs_time) BETWEEN date(?, '-1 day') AND date(?, '+1 day')
            ORDER BY obs_time""",
        (station, mdate, mdate),
    ).fetchall()

    if not obs_rows:
        base["excluded"] = True
        return base

    running_max = float("-inf")
    for obs_time_str, temp in obs_rows:
        try:
            if "T" in str(obs_time_str):
                dt = datetime.fromisoformat(str(obs_time_str).replace("Z", "+00:00"))
            else:
                dt = datetime.strptime(str(obs_time_str), "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
            local_dt = dt.astimezone(tz)
            if local_dt.strftime("%Y-%m-%d") != mdate:
                continue

            local_hour = local_dt.hour
            running_max = max(running_max, temp)

            if local_hour < guard_start or base["guard_fired"]:
                continue

            p_hit = model.p_bucket_hit(running_max, bucket_lo, bucket_hi, city, local_hour)

            bbo = _get_bbo_at_hour(conn_t, city, bucket, mdate, local_hour, tz)
            if bbo is None:
                bbo = _get_snapshot_at_hour(conn_mts, city, bucket, mdate, local_hour, tz)
            if bbo is None:
                continue

            exit_ev, hold_ev = _compute_evs(p_hit, entry_price, bbo["yes_ask"], side)

            if exit_ev > hold_ev + ev_margin:
                base["guard_fired"] = True
                base["fire_hour"] = local_hour
                base["fire_p_hit"] = p_hit
                base["fire_exit_ev"] = exit_ev
                base["fire_hold_ev"] = hold_ev
                base["guard_pnl"] = exit_ev * base["shares"]
        except Exception:
            continue

    return base
```

- [ ] **Step 2: Run existing tests to verify refactor didn't break anything**

Run: `.venv/bin/python -m scripts.backtest_running_max 2>&1 | head -30`
Expected: Same output as before (the function extraction shouldn't change behavior)

- [ ] **Step 3: Commit refactor**

```bash
git add scripts/backtest_running_max.py
git commit -m "refactor: extract _replay_position from backtest_running_max for param sweep"
```

---

### Task 2: Build parameter grid sweep function

**Files:**
- Modify: `scripts/backtest_running_max.py`

- [ ] **Step 1: Add the sweep function**

Add after `_replay_position`:

```python
def run_param_sweep(city_filter: str | None = None):
    """Sweep guard parameters and output PF/Sharpe/fire_rate grid."""
    import numpy as np

    model = ExceedanceModel.from_db()
    conn_t = get_conn("trading")
    conn_w = get_conn("weather")
    conn_mts = get_conn("market")

    # Load positions once
    query = """
        SELECT p.id, p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.pnl, p.exit_strategy, p.shares, p.cost_basis
        FROM v2_positions p
        WHERE p.status='closed' AND p.mode='dry' AND p.side='NO'
          AND p.pnl IS NOT NULL AND p.market_date >= '2026-04-07'
    """
    params = []
    if city_filter:
        query += " AND p.city=?"
        params.append(city_filter)
    query += " ORDER BY p.market_date"

    positions = conn_t.execute(query, params).fetchall()
    logger.info("Post-epoch NO positions: %d", len(positions))

    # Parameter grid
    margins = [0.0, 0.005, 0.01, 0.015, 0.02, 0.025, 0.03]
    min_entries = [0.50, 0.60, 0.70]
    floor_hours = [12, 14, 15]

    print("\n" + "=" * 120)
    print("RUNNING MAX GUARD — PARAMETER GRID SWEEP")
    print("=" * 120)
    print(f"\nPositions: {len(positions)} post-epoch NO")
    print(f"Margins: {margins}")
    print(f"Min entries: {min_entries}")
    print(f"Floor hours: {floor_hours}")
    print(f"Total combos: {len(margins) * len(min_entries) * len(floor_hours)}")

    print(f"\n{'Margin':>8s} {'MinEnt':>7s} {'Floor':>6s} | {'Fires':>6s} {'Rate':>6s} | "
          f"{'Hold PnL':>10s} {'Guard PnL':>10s} {'Delta':>10s} | "
          f"{'Hold PF':>8s} {'Guard PF':>8s} {'ΔPF':>7s} | "
          f"{'Sharpe':>7s} {'Stab%':>6s} {'Dates':>5s}")
    print("-" * 120)

    best_pf = 0
    best_params = None
    all_results = []

    for margin in margins:
        for min_entry in min_entries:
            for floor_hour in floor_hours:
                results = []
                for pos in positions:
                    r = _replay_position(
                        pos, model, conn_w, conn_t, conn_mts,
                        ev_margin=margin, min_entry=min_entry, floor_hour=floor_hour,
                    )
                    results.append(r)

                eligible = [r for r in results if not r.get("excluded")]
                fired = [r for r in eligible if r["guard_fired"]]
                fire_rate = len(fired) / max(len(eligible), 1) * 100

                # Hold metrics (baseline)
                hold_pnls = [r["actual_pnl"] for r in eligible]
                hold_gw = sum(p for p in hold_pnls if p > 0)
                hold_gl = sum(abs(p) for p in hold_pnls if p < 0)
                hold_pf = hold_gw / hold_gl if hold_gl > 0 else 0

                # Guard metrics
                guard_pnls = [r["guard_pnl"] for r in eligible]
                guard_gw = sum(p for p in guard_pnls if p > 0)
                guard_gl = sum(abs(p) for p in guard_pnls if p < 0)
                guard_pf = guard_gw / guard_gl if guard_gl > 0 else 0

                hold_total = sum(hold_pnls)
                guard_total = sum(guard_pnls)
                delta = guard_total - hold_total

                # Daily Sharpe
                daily = {}
                for r in eligible:
                    daily.setdefault(r["date"], 0)
                    daily[r["date"]] += r["guard_pnl"]
                dv = list(daily.values())
                sharpe = (np.mean(dv) / np.std(dv, ddof=1)) * np.sqrt(365) if len(dv) > 1 and np.std(dv, ddof=1) > 0 else 0

                # Per-date stability
                active_dates = {}
                for r in eligible:
                    d = r["date"]
                    if d not in active_dates:
                        active_dates[d] = {"actual": 0, "guard": 0, "fires": 0}
                    active_dates[d]["actual"] += r["actual_pnl"]
                    active_dates[d]["guard"] += r["guard_pnl"]
                    if r["guard_fired"]:
                        active_dates[d]["fires"] += 1

                fire_dates = {d: v for d, v in active_dates.items() if v["fires"] > 0}
                positive_dates = sum(1 for v in fire_dates.values() if v["guard"] - v["actual"] > 0)
                stability = positive_dates / max(len(fire_dates), 1) * 100

                marker = " <<<" if guard_pf > best_pf and len(fired) >= 5 else ""
                print(f"{margin:8.3f} {min_entry:7.2f} {floor_hour:6d} | "
                      f"{len(fired):6d} {fire_rate:5.1f}% | "
                      f"${hold_total:9,.0f} ${guard_total:9,.0f} ${delta:+9,.0f} | "
                      f"{hold_pf:8.2f} {guard_pf:8.2f} {guard_pf-hold_pf:+7.2f} | "
                      f"{sharpe:7.2f} {stability:5.0f}% {len(fire_dates):5d}{marker}")

                if guard_pf > best_pf and len(fired) >= 5:
                    best_pf = guard_pf
                    best_params = (margin, min_entry, floor_hour, len(fired), guard_total, guard_pf, sharpe, stability)

                all_results.append({
                    "margin": margin, "min_entry": min_entry, "floor_hour": floor_hour,
                    "fires": len(fired), "fire_rate": fire_rate,
                    "hold_pf": hold_pf, "guard_pf": guard_pf, "delta": delta,
                    "sharpe": sharpe, "stability": stability,
                })

    conn_t.close()
    conn_w.close()
    conn_mts.close()

    if best_params:
        m, me, fh, fires, pnl, pf, sh, stab = best_params
        print(f"\n{'=' * 120}")
        print(f"BEST: margin={m:.3f}, min_entry={me:.2f}, floor_hour={fh}")
        print(f"  Fires: {fires}, Guard PF: {pf:.2f}, Sharpe: {sh:.2f}, Stability: {stab:.0f}%")
        print(f"  Guard P&L: ${pnl:,.0f}")

    return all_results
```

- [ ] **Step 2: Add CLI entry point for sweep**

Update the `main()` / `if __name__` block at the bottom of the file:

```python
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Running max guard backtest")
    parser.add_argument("--city", type=str, help="Filter to single city")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--sweep", action="store_true", help="Run parameter grid sweep")
    args = parser.parse_args()

    if args.sweep:
        run_param_sweep(city_filter=args.city)
    else:
        run_backtest(city_filter=args.city, verbose=args.verbose)
```

- [ ] **Step 3: Run the sweep**

Run: `.venv/bin/python -m scripts.backtest_running_max --sweep 2>&1`
Expected: Grid table with 63 rows (7 margins × 3 min_entries × 3 floor_hours), BEST line at end

- [ ] **Step 4: Commit sweep**

```bash
git add scripts/backtest_running_max.py
git commit -m "feat: add parameter grid sweep to running max guard backtest"
```

---

### Task 3: Analyze results and update config

**Files:**
- Modify: `v2/config.py` (only if sweep results clearly improve PF)
- Create: `reports/guard_param_sweep_<timestamp>.md` (sweep artifact)

- [ ] **Step 1: Save sweep output to a report file**

Run: `.venv/bin/python -m scripts.backtest_running_max --sweep 2>&1 | tee reports/guard_param_sweep_$(date +%Y%m%d_%H%M%S).md`

- [ ] **Step 2: Evaluate the best parameters**

Check the output grid for:
1. Which margin maximizes guard PF with ≥5 fires?
2. Does the optimal margin have ≥70% per-date stability?
3. Is the guard P&L improvement > $100 (meaningful on a $2.5K book)?
4. Does lowering margin increase false positives (exiting winners) unacceptably?

Decision criteria from the plan:
- Net $ delta positive
- Benefit/cost > 2.0
- Positive on ≥70% of active dates
- FPR < 30%

- [ ] **Step 3: If results are clear, update GUARD_EV_MARGIN in config**

In `v2/config.py`, find:
```python
GUARD_EV_MARGIN = _env_float("V2_GUARD_EV_MARGIN", 0.03)
```

Update the default to the optimal value from the sweep. Add a comment with the evidence:
```python
# Optimized via param sweep on 708 post-epoch NO positions (Apr 17).
# Previous: 0.03 (too high — only 3 fires in 6 OOS days).
# Sweep result: margin=X gives PF Y, Z fires, W% stability.
GUARD_EV_MARGIN = _env_float("V2_GUARD_EV_MARGIN", <optimal_value>)
```

- [ ] **Step 4: Restart V2 if config changed**

```bash
launchctl kickstart -k "gui/$(id -u)/com.polymarket.v2"
sleep 5 && pgrep -f "v2.main" | wc -l
```
Expected: 1 process

- [ ] **Step 5: Commit config update + report**

```bash
git add v2/config.py reports/guard_param_sweep_*.md
git commit -m "feat: optimize GUARD_EV_MARGIN from sweep (X → Y, PF Z)"
```

---

### Task 4: Verify guard fires increase in live shadow

**Files:** None (monitoring only)

- [ ] **Step 1: Check guard shadow counters after 1 signal cycle**

```bash
.venv/bin/python -c "
import sqlite3
db = sqlite3.connect('data/trading.db')
rows = db.execute('SELECT * FROM guard_shadow_counters ORDER BY counter_date DESC LIMIT 3').fetchall()
for r in rows: print(r)
db.close()
"
```
Expected: More guard_fires than the previous 3 total

- [ ] **Step 2: Check guard_shadow_events for new fires**

```bash
.venv/bin/python -c "
import sqlite3
db = sqlite3.connect('data/trading.db')
rows = db.execute('SELECT id, city, market_date, bucket, p_hit, exit_ev, hold_ev FROM guard_shadow_events ORDER BY id DESC LIMIT 10').fetchall()
for r in rows: print(r)
db.close()
"
```
Expected: New events with the optimized margin

---

## Risk Assessment

| Risk | Severity | Mitigation |
|------|----------|------------|
| Optimal margin too low → excessive false positives | HIGH | Require ≥70% date stability AND benefit/cost > 2.0 |
| Guard fires on winners that would have paid $1 | HIGH | Check FPR stays < 30% |
| Overfitting to 11-day sample | MEDIUM | Track OOS performance after deployment |
| Market price data missing at guard hours | LOW | Existing BBO→snapshot fallback handles this |
| Config change breaks live positions | LOW | Guard is still shadow-only (GUARD_SHADOW=True) |
