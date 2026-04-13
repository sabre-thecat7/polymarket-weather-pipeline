# Phase: PF 1.5 — Running Max Guard + Sizing + Risk (Pillars 1,3,4,7)
Mode: tight
Started: 2026-04-11
Last updated: 2026-04-13
Status: Stories 1-3, 5, 6 done. Story 4 blocked on shadow data. Story 7 CRITICAL.

Plan: ~/.claude/plans/gleaming-hugging-ripple.md
Previous phase (Limit Order Lifecycle) archived — all 3 stories done.
Branch: feat/running-max-guard (5 commits, 3 audit rounds)

---

## Story 1: Exceedance Model
Status: done

As the trading system, I want a per-city empirical model of
`delta = WU_daily_max - running_max_at_hour` so that the running max guard
can compute `P(WU_max ∈ [bucket_lo, bucket_hi])` for any open NO position.

Acceptance criteria:
- [ ] Per-city, per-hour-bucket (3h intervals) delta distribution as sorted arrays
- [ ] `p_bucket_hit(rm, lo, hi, city, hour)` returns calibrated probability
- [ ] Per-city `guard_start_hour` derived from when delta std < 1 bucket width
- [ ] °F/°C regime fallback for cities with <20 city-dates
- [ ] Precompute on import, daily refresh mechanism
- [ ] Data: `station_obs_hourly` (temp_f/temp_c) + `wu_daily` from weather.db
- [ ] Unit tests: p_bucket_hit math, edge cases, °F/°C handling

Error handling:
- Missing station data → WARNING + skip city
- City not in CITIES config → skip with log
- <5 samples in cell → regime-level pooled distribution + WARNING

### Chunks:
- [x] Chunk 1: Data extraction — verified (0.5s build, 44 cities)
- [x] Chunk 2: `ExceedanceModel` class — v2/running_max_model.py — verified
- [x] Chunk 3: 20 unit tests — tests/test_running_max_model.py — all pass

E2e tests: not applicable (research/model component)
Docs updated: no (update after Story 3)

---

## Story 2: False Positive Backtest
Status: done
Note: Gate 3 at 67% (8/12 active dates) — below 70% threshold for live.
Deploying to SHADOW. Promotion bar unchanged: next OOS sample must clear 70%.
Frozen spec: entry>=60c, floor>=12h, EV margin=0.030, full exits only.

As a quant, I want to validate the running max guard on ALL resolved V2 NO
positions so that I know the guard's net dollar delta is positive before deploying.

Acceptance criteria:
- [ ] Replay running_max at each hour for every resolved NO position
- [ ] At each hour >= guard_start_hour: compute exit_ev vs hold_ev
- [ ] Liquidation value: bbo_history (YES best_bid for YES, 1-best_ask for NO) — primary
- [ ] Fallback: market_snapshots.yes_price with 2% slippage haircut, labeled approximate
- [ ] Report: net $ delta, benefit/cost, per-date stability (% dates positive)
- [ ] Breakdown: city, hour, entry price tier, region
- [ ] Gate check printed: PASS/FAIL with reasons
- [ ] If gate fails: print diagnostic, do NOT proceed to Story 3

Gate (ordered):
1. Net dollar delta positive
2. Benefit/cost > 2.0
3. Positive delta on >= 70% of resolved dates
4. FPR < 30% (secondary)

EV comparison (side-aware):
```
# NO position (holding NO token, YES book visible):
exit_ev = (1 - yes_best_ask) - exit_slippage    # sell NO at ~(1-ask)
hold_ev = (1 - p_hit) × (1 - entry_price) - p_hit × entry_price
```
Fire when: exit_ev > hold_ev

Error handling:
- Position with no station obs → skip + WARNING, report count
- Position with unparseable bucket → skip + WARNING
- No bbo_history → fallback market_snapshots + slippage + label as approximate

### Chunks:
- [x] Chunk 1: Replay engine — verified (1,401 positions, bbo_history primary)
- [x] Chunk 2: EV trigger + report — scripts/backtest_running_max.py — verified
      Results: +$330 delta, b/c 3.91, 67% active-date stability, 6.1% book FPR

E2e tests: not applicable (one-time validation script)
Docs updated: no

---

## Story 3: Wire Guard into ExitMonitor (shadow mode)
Status: done (shadow deployed, Chunk 3 deferred until OOS validation)
Note: S2 gate at 67% active-date — deploying to shadow per quant decision.

As the V2 execution system, I want ExitMonitor to check open NO positions
against the running max guard so that positions heading toward loss are
identified and logged (shadow) or exited (live).

Acceptance criteria:
- [ ] ExitMonitor reads `pm:obs:{city}` from Redis for max_so_far + latest_time
- [ ] For each open NO position: p_bucket_hit → exit_ev vs hold_ev
- [ ] Live EV: WebSocket best_bid/best_ask from ExitMonitor (primary). Side-aware:
      YES → yes_best_bid, NO → 1 - yes_best_ask. Redis fallback only if WS missing
      AND Redis ts < 5min.
- [ ] Guard fires → logs full context (city, bucket, rm, p_hit, exit_ev, hold_ev, hour)
- [ ] GUARD_SHADOW=True default — log only, no sells
- [ ] GUARD_SHADOW=False → dedicated guard exit path (NOT ad-hoc TP sell path)
- [ ] Guard only after city-specific guard_start_hour
- [ ] Does NOT affect YES positions or hold-strategy positions

Dedicated guard exit path (first-class order/fill accounting):
- New: `execute_guard_exit(position_id, reason_context)` in position_manager.py
- Creates v2_orders row: side='SELL', algo=LimitWithEscalation
- Records: exit_reason='guard_exit', guard context (p_hit, exit_ev, hold_ev)
- Full fill tracking via existing fill_monitor (not fire-and-forget)
- Does NOT reuse TP sell path (pos_mgr:427 has known tracking gap)

Config: GUARD_SHADOW, GUARD_START_HOURS (dict), GUARD_EXIT_SLIPPAGE

Error handling:
- Redis obs missing/stale (>2h) → WARNING + skip
- Bucket parse failure → WARNING + skip position
- Guard check crash → catch ERROR + continue other positions
- Exchange/sell failure → log ERROR + retry next cycle (don't mark DB closed on fail)

### Chunks:
- [x] Chunk 1: Config — v2/config.py: GUARD_SHADOW, GUARD_MIN_ENTRY_PRICE,
      GUARD_FLOOR_HOUR, GUARD_EV_MARGIN, GUARD_EXIT_SLIPPAGE, GUARD_OBS_MAX_AGE_S — verified
- [x] Chunk 2: Guard logic — check_running_max_guard() in position_manager.py.
      Reads Redis obs, calls exceedance model, computes exit_ev vs hold_ev,
      side-aware liquidation (1-yes_ask for NO). — verified
- [x] Chunk 2b: Guard slot in exit_monitor.py _exit_worker. Runs after price
      resolution for NO positions. ExceedanceModel loaded in main.py on startup. — verified
- [x] Chunk 2c: Stats logging — guard_checks/guard_fires/guard_exits in _stats_loop. — verified
- [ ] Chunk 3: Dedicated guard exit — execute_guard_exit() (DEFERRED: shadow mode first,
      build when OOS data clears 70% active-date gate)
- [x] Chunk 4: Tests — 3 guard tests + 111 V2 tests passing — verified

E2e tests: manual verify (logs after V2 restart with shadow mode)
Docs updated: yes (ARCHITECTURE_V2.md, TODO.md, STRATEGY_AND_GO_LIVE.md)

---

## Story 4: XGB as Fitted Guard Feature
Status: blocked (Story 2 gate PASS + Story 3 shadow validated for 5+ days)

Deferred — build only if exceedance-only guard passes gate and produces
positive $ delta in shadow mode for 5+ resolved dates.

---

## Story 5: H16 Minimum Order Size Enforcement
Status: done

As the V2 execution system, I want OMS to enforce Polymarket's limit-order
minimum size after all sizing adjustments so that undersized orders are
rejected locally instead of failing at the exchange.

Acceptance criteria:
- [x] OMS recomputes rounded price + shares after all risk-gate sizing
- [x] Orders below the market minimum are rejected before exchange placement
- [x] Fallback minimum is 5 shares, with optional signal-provided override
- [x] Rejected orders persist actual post-sizing shares in `v2_orders`
- [x] Unit tests cover below-minimum, exact-boundary, and override cases

Error handling:
- Invalid `min_order_size` override → WARNING + 5-share fallback
- Invalid rounded price → ERROR + local reject
- Below-minimum orders → INFO log with city/bucket/side and required notional

### Chunks:
- [x] Chunk 1: OMS minimum-size helper — verified
- [x] Chunk 2: Post-risk-gate local reject path — verified
- [x] Chunk 3: OMS boundary tests — verified (24 passed in `tests/test_oms.py`)

E2e tests: not run (unit validation only)
Docs updated: yes

---

## Story 6: U9 Canonical MtM Helper for Risk Gate
Status: done
Note: Scope is intentionally limited to the live MtM / loss-cap path in `v2/risk_gate.py`.
This story does NOT change `dashboard_v2_api.py`, `v2/position_manager.py`,
`v2/dry_resolver.py`, or `v2/exit_monitor.py`. Those market-snapshot access cleanups
move to a follow-up story after U9.

As the V2 system, I want a canonical MtM pricing helper with explicit market-tier access
so that live daily loss checks do not depend on fragile ATTACH-based cross-tier reads.

Acceptance criteria:
- [x] Add `v2/mtm.py` with `get_snapshot_price(condition_id, token_id, conn=None) -> float | None`
      using explicit `get_conn("market")` when no market connection is provided
- [x] Add `v2/mtm.py` `compute_unrealized(side, shares, cost_basis, yes_price) -> float`
      as the single YES/NO MtM formula
- [x] `v2/risk_gate.py` daily-loss path uses `mtm.get_snapshot_price()` and
      `mtm.compute_unrealized()` with an explicit market-tier connection
- [x] Existing stale snapshot warning behavior is preserved using explicit market-tier reads
- [x] No `market_snapshots` query in the daily-loss path relies on `get_conn("trading")`
      ATTACH behavior
- [x] New unit tests cover snapshot hit, missing snapshot, connection failure,
      YES math, and NO math
- [x] Risk-gate tests cover daily-loss handling when snapshot prices are present and absent
- [x] No changes in this story to `dashboard_v2_api.py`, `v2/position_manager.py`,
      `v2/dry_resolver.py`, or `v2/exit_monitor.py`

Error handling:
- `get_conn("market")` failure -> WARNING + return `None`
- No snapshot found -> return `None`; caller preserves existing skip / fail-open behavior
- Stale snapshot (>15 min) -> WARNING in risk gate, same as current behavior

### Chunks:
- [x] Chunk 1: Add `v2/mtm.py` helper + direct unit tests — verified (10 tests)
- [x] Chunk 2: Wire `v2/risk_gate.py` daily-loss path to explicit market-tier reads — verified
- [x] Chunk 3: Extend risk-gate tests for snapshot present/absent and YES/NO math — verified (5 tests)
- [x] Chunk 4: Verify targeted V2 tests (87 pass) + follow-up: resolver/pos_mgr/exit_monitor cleanup

Follow-up story (not started): Wire `v2/position_manager.py`, `v2/dry_resolver.py`,
`v2/exit_monitor.py` to use `v2/mtm.py` instead of inline ATTACH-dependent queries.

E2e tests: not required (unit + targeted integration)
Docs updated: yes (STORIES.md)

---

## Story 7: V2 Lock File Race + SQLite Connection Leak (CRITICAL)
Status: open
Priority: P0 — live orders reach CLOB but crash-loop cancels before fill
Found: 2026-04-13 audit

As the V2 system, I want single-instance enforcement and bounded SQLite
connections so that orders placed on the CLOB are always recorded locally,
dedup/budget gates function, and position management is never blind.

### Problem

Three bugs cascade: live orders reach Polymarket CLOB successfully but
the process crash-loops every ~30 min, cancelling orders before they
fill on thin weather markets. DB writes dead since April 7.

**Bug A — Lock file race (v2/main.py:799)**:
`_acquire_lock()` opens the lock file with `O_TRUNC`, which erases the
incumbent PID before `flock()` is attempted. When flock fails, the
stale-check reads an empty file, `int("")` raises `ValueError`, and the
code treats it as a stale lock. The new process deletes the file, creates
a fresh inode, and acquires flock on that — while the original process
still holds flock on the old (deleted) inode. Result: two V2 processes
running simultaneously against the same DB.

Observed: PID 9778 (10:52AM) and PID 15175 (12:07PM) both running.
Both hold `.polymarket_v2.lock` — different inodes.

**Bug B — SQLite connection leak (db_router.py:get_conn())**:
`get_conn()` opens a new `sqlite3.Connection` with 2 `ATTACH` statements
every call (no pooling, no reuse). Callers use `try/finally: conn.close()`
but exception paths before the `finally` can leak. With two processes
doubling the call rate, leaked connections accumulate. PID 9778 has
38 leaked connection sets × 3 DBs = ~234 FDs from SQLite alone (500 total).

**Bug C — launchd FD soft limit (256)**:
`launchctl limit maxfiles` reports soft=256. Once the leaked FDs exceed
this, every subsequent `get_conn()`, `open()`, and `ZoneInfo()` fails:
```
OSError: [Errno 24] Too many open files: '/usr/share/zoneinfo/...'
sqlite3.OperationalError: unable to open database file
```

**Cascade**: A→B→C→ FD exhaustion in ~30 min → SQLite dies → process
crashes → launchd restarts → startup reconciliation cancels all open
CLOB orders (0 fills recovered) → new process places fresh orders →
FD leak again in ~30 min → crash → cancel → repeat.

Orders DO reach the CLOB. The exchange adapter uses HTTP (not SQLite),
so it works even after FD exhaustion. But position/order DB writes fail,
so the system is blind to what it placed.

### What happened (Apr 7–13)

```
PERIOD          RESTARTS  LIVE ORDERS  FILLS  $ ON CLOB
Apr 7  (last DB write)    —            —      —
Apr 8           2         —            0      —
Apr 9          24         69           0      $724
Apr 10          0         20           0      $235
Apr 11          0         20           0      $258
Apr 12          0         16           0      $201
Apr 13          6         24           0      $259
TOTAL          32        149           0      $1,677

Zero fills across all 32 restart reconciliations.
Every restart: "0 fills recovered, N stale cancelled"
```

The live pipeline works end-to-end: signal → OMS → exchange ACK.
8 cities received live orders today (Dallas, Toronto, Taipei, Istanbul,
Hong Kong, Wuhan, Warsaw, Mexico City). Orders sit on the book but
get cancelled by the next crash before filling on thin weather markets.

Meanwhile, the dry OMS simulates fills instantly (same signals, same
cities). Since April 7: 160 dry fills vs 0 live fills. The dry/live
gap is NOT a signal routing problem — it's an infrastructure problem
that kills order lifetime.

**DB impact**: Last v2_orders row: 2026-04-07T01:01:25.
Last v2_positions row: same. ~1,700 position creates logged but
never persisted (exist only in process memory, lost on crash).

### Evidence

```
$ lsof -p 9778 | grep trading.db | wc -l    → 38 (leaked connections)
$ lsof -p 9778 | wc -l                      → 500 (total FDs)
$ launchctl limit maxfiles                   → 256 unlimited

Today's timeline:
  00:11  Restart (fresh FDs)
  00:16  8 live orders ACKED (Taipei, Warsaw, Istanbul, Mexico City)
  00:39  FD EXHAUSTION — 28 min after restart
  08:36  3 more orders (Warsaw, HK, Wuhan) — CLOB works, DB doesn't
  09:44  Restart — cancels 1 ghost order, 0 fills
  09:49  13 orders (Dallas, Toronto, Taipei, Istanbul, HK)
  10:46  Restart — cancels 5 CLOB orders, 0 fills
  10:48  Restart — cancels 8 stale
  10:52  PID 9778 starts (becomes zombie, 90% CPU)
  12:07  PID 15175 starts (lock bug lets it through)

ops_monitor from PID 9778:  sig=175 ord=6 fill=6 live_pos=11
ops_monitor from PID 15175: sig=0   ord=0 fill=0 live_pos=0
  (Two instances reporting different state)
```

### Acceptance criteria

Bug A — Lock file:
- [ ] Do NOT use `O_TRUNC` on the initial open; read PID first, flock second
- [ ] On flock failure: read PID from the file the OTHER process wrote
      (not the one we just truncated)
- [ ] Verify: launching a second `python -m v2.main` while one is running
      prints "already running" and exits with code 1

Bug B — Connection leak:
- [ ] `get_conn()` returns connections from a bounded pool (or is replaced
      by a pool that reuses connections per-tier)
- [ ] OR: audit every `get_conn()` call site in v2/ for missing `conn.close()`
      in exception paths, and add context managers / `with` blocks
- [ ] FD count for the V2 process stays under 100 after 24h of operation

Bug C — FD limit:
- [ ] V2 launchd plist sets `SoftResourceLimits` → `NumberOfFiles` ≥ 4096
- [ ] OR: raise via `resource.setrlimit()` at V2 startup

### Error handling
- Lock acquisition failure with live process → log ERROR + sys.exit(1)
- Lock acquisition failure with dead process → remove stale lock + WARNING + retry once
- Connection pool exhaustion → block with timeout, then ERROR (never silent fail)
- FD near limit → log WARNING at 80% threshold (defense in depth)

### Chunks
- [ ] Chunk 1: Fix lock file — remove O_TRUNC, read-then-flock
- [ ] Chunk 2: Fix connection management — pool or context managers
- [ ] Chunk 3: Raise FD limit in launchd plist
- [ ] Chunk 4: Kill stale PID 9778, verify single process, verify DB writes resume
- [ ] Chunk 5: Reconcile orphaned CLOB orders from Apr 7–13 window

### Immediate triage (before code fix)
1. Kill PID 9778 (stale, thrashing at 90% CPU, FD-exhausted)
2. Verify PID 15175 is healthy and writing to DB
3. If DB writes still failing: restart V2 (single process)
4. Run `_reconcile_clob_on_startup` manually to recover orphaned fills

---

## Test Evaluation

| Function/Path | Discovery | Cost | Decision | Reason |
|---|---|---|---|---|
| p_bucket_hit() | Days | Money | UNIT TEST | Core math, wrong = bad exits |
| exit_ev vs hold_ev | Days | Money | UNIT TEST | Wrong EV = exits winners |
| guard_start_hour | Hours | Medium | UNIT TEST | Wrong hour = high FP rate |
| execute_guard_exit() | Hours | Money | UNIT TEST | Wrong sell = lost money |
| ExitMonitor guard slot | Immediate | Low | Log + manual | Crashes visibly, shadow safe |
| Backtest replay | Immediate | Low | No test | One-time script, output verified |
| Redis obs read | Immediate | Low | No test (log) | Missing obs logged, skips |
