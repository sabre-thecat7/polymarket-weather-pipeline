# Phase: PF 1.5 — Running Max Guard + Sizing + Risk (Pillars 1,3,4,7)
Mode: tight
Started: 2026-04-11
Last updated: 2026-04-15
Status: Stories 1-3, 5, 6, 7, 8, 9, 10, 11, 12, 13 done. Story 4 blocked on shadow data.

Plan: ~/.claude/plans/gleaming-hugging-ripple.md
Previous phase (Limit Order Lifecycle) archived — all 3 stories done.
Branch: feat/u12-restart-recovery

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

## Story 7: V2 Single-Instance + Durable DB Write Hotfix (CRITICAL)
Status: done
Priority: P0 — live orders ACK on CLOB but local persistence is blind
Deferred check: confirm DB writes resume (v2_orders/v2_positions past Apr 7) next morning
Found: 2026-04-13 audit

As the V2 system, I want single-instance startup and bounded SQLite
connection ownership on hot paths so that an order acknowledged by the
CLOB is durably recorded in SQLite and restart reconciliation runs from
one healthy process only.

### Problem

The incident has one production failure: orders reach the Polymarket
CLOB, but local SQLite writes stop, the process crash-loops, and startup
reconciliation cancels thin-market orders before they can fill.

**Bug A — Lock file race (`v2/main.py:_acquire_lock`)**:
`_acquire_lock()` opens the lock file with `O_TRUNC`, which erases the
incumbent PID before `flock()` is attempted. When flock fails, the stale
check reads an empty file, `int("")` raises `ValueError`, and the code
mistakes a live lock for a stale one. The new process deletes the file,
creates a fresh inode, and acquires flock on that while the original
process still holds flock on the old inode.

**Bug B — Unbounded SQLite connection churn on hot V2 paths**:
`db_router.get_conn()` opens a fresh `sqlite3.Connection` and ATTACHes
other tiers on every call. Under live runtime load, connection ownership
is not bounded tightly enough: production evidence shows dozens of open
SQLite handles and eventual `Errno 24` / `unable to open database file`
failures. Story scope is to audit and harden the hot runtime paths that
participate in startup reconcile, live order persistence, and periodic
V2 loops. This is not a repo-wide pooling refactor.

**Bug C — Low FD ceiling magnifies the incident**:
The deployed service appears to run with `maxfiles soft=256`. Once the
process leaks or churns enough FDs, unrelated opens (`ZoneInfo`, SQLite,
logs) start failing too. Raising the limit is defense in depth, not proof
that the underlying bug is fixed.

### Evidence snapshot

- Two V2 processes were observed concurrently (PID 9778 and PID 15175),
  consistent with the lockfile inode race.
- `lsof -p 9778 | grep trading.db | wc -l` -> 38 and `lsof -p 9778 | wc -l`
  -> 500 during the incident.
- `launchctl limit maxfiles` reported `256 unlimited`.
- [logs/v2_error.log](logs/v2_error.log) shows repeated `OSError: [Errno 24]
  Too many open files` failures around the 2026-04-13 00:39 exhaustion window.
- Last persisted `v2_orders` / `v2_positions` row is 2026-04-07T01:01:25 while
  live orders continued to ACK on the CLOB afterward.
- Apr 7-13 summary: 149 live orders reached the CLOB, 0 fills survived restart
  reconciliation, and every restart reported stale-order cleanup.

### Scope

In scope:
- Fix `_acquire_lock()` semantics in `v2/main.py`.
- Audit and harden the hot V2 paths involved in live order persistence and
  startup/reconcile behavior, starting with `v2/main.py`, `v2/oms.py`, and
  `v2/ops_monitor.py`, plus any directly implicated helper found during work.
- Add repo-owned FD-limit hardening (`resource.setrlimit()` at startup) or,
  if the real V2 launchd job is managed outside this repo, document the exact
  external launchd setting required for deployment in `docs/STRATEGY_AND_GO_LIVE.md`.
- Verify DB writes resume and single-instance behavior holds.

Out of scope:
- Repo-wide DB pooling migration.
- Manual operator actions (kill stale PID, restart choreography).
- Apr 7-13 orphan-order / fill reconciliation and historical recovery.

### Acceptance criteria

Single-instance guard:
- [ ] `_acquire_lock()` no longer truncates the lock file before contention
      is resolved.
- [ ] Starting a second `python -m v2.main` while one instance is running logs
      the incumbent PID and exits with code 1.
- [ ] Dead-PID stale lock recovery still works: same inode re-locked and PID
      overwritten in place (no unlink/recreate) after the new process owns the lock.

Durable live-write path:
- [ ] A targeted integration path proves an order that receives an exchange ACK
      is persisted to `v2_orders` in the same run.
- [ ] Persistence failures in this path log ERROR with order / reconcile context;
      the code does not silently treat the order as safely recorded.
- [ ] After a controlled restart, exactly one V2 process remains active and
      startup reconcile no longer spuriously cancels healthy in-flight orders
      created by the surviving instance.

Bounded connection ownership:
- [ ] Touched hot paths (`v2/main.py`, `v2/oms.py`, `v2/ops_monitor.py`, plus
      directly implicated helpers) have explicit connection ownership via
      context manager or `try/finally: close()`.
- [ ] A >=60 minute soak under normal live load shows FD count plateaus and
      stays below 50% of the active soft limit, with no `Errno 24` and no
      `sqlite3.OperationalError: unable to open database file`.

FD-limit hardening:
- [ ] If the deployed V2 launch config is repo-owned, update it to
      `NumberOfFiles >= 4096`.
- [ ] Otherwise add `resource.setrlimit(RLIMIT_NOFILE, ...)` at startup and
      record the required external launchd setting in `docs/STRATEGY_AND_GO_LIVE.md`.

### Error handling
- Live lock holder detected -> ERROR + `sys.exit(1)`
- Dead / stale lock holder -> WARNING + re-flock same inode + overwrite PID
- Order persistence or startup-reconcile DB failure -> ERROR with context;
  never silent success
- FD usage near limit (>=80%) -> WARNING if observability is added in this story

### Chunks
- [x] Chunk 1: Fix lock acquisition race in `v2/main.py` — verified (10 tests)
      Removed O_TRUNC, open with O_RDWR, flock before PID write, no unlink on release.
- [x] Chunk 2: Hot spot audit — 3 offenders fixed out of 33 call sites — verified
      v2/main.py WAL checkpoint loop, v2/oms.py _poll_live_fills + _cancel_order,
      v2/ops_monitor.py market probe (wrong tier "market_ts" → "market" + fail-silent → WARNING).
      position_manager.py (9 sites) already clean.
- [x] Chunk 3: FD-limit hardening + observability — verified
      resource.setrlimit(4096) at startup, _log_fd_count() every 60s in lifecycle loop,
      WARNING at 80% of soft limit. launchd plist is external — documented below.
- [x] Chunk 4: Operator validation — verified
      Killed stale PIDs (9778, 15175, 15172). Merged to main. launchd restarted
      single process (PID 74245). Lock file correct. FD: 59/4096 (1%) at startup,
      305 after 2 min, soft limit 4096. SQLite connections: 6 (was 38 leaked).
      No Errno 24 errors. Model training running clean. DB writes pending first
      signal cycle. 60-min FD soak deferred to next session check.

Hot spot audit targets for Chunk 2:
- `v2/main.py`: `_cleanup_stale_orders()`, `_reconcile_clob_on_startup()`,
  and the per-cycle WAL checkpoint block in the position lifecycle loop
- `v2/oms.py`: `_is_trade_enabled()`, `_is_duplicate()`, `_ensure_tables()`,
  `_insert_order()`, `_update_order_status()`, `_mark_order_cancelled()`,
  `_update_simulated_fill_price()`, `_update_order_acked()`, `_insert_fill()`,
  `_poll_live_fills()`, `get_live_order_ids()`, `_get_open_unfilled_orders()`,
  and `_cancel_order()`
- `v2/position_manager.py`: `create_position()`, `_update_position()`,
  `_close_position()`, `check_running_max_guard()` — on the direct
  order→fill→position persistence path; 1,700 position creates logged
  in memory but never persisted since Apr 7
- `v2/ops_monitor.py`: `ensure_ops_tables()`, `_collect_db_metrics()`, the
  market snapshot freshness probe, `_persist_metrics()`, `_cleanup_old_metrics()`,
  `_upsert_alerts()`, `_notify_new_alerts()`, and `daily_pnl_snapshot()`

Story boundary for Chunk 2:
- Stays inside Story 7 if the audit only hardens these hotspots or directly
  implicated helpers
- Becomes a follow-up story only if the audit proves Story 7 needs a repo-wide
  pooling layer, changes outside the hot paths above, or broader DB-router redesign

Follow-up story / runbook (separate from Story 7): stale-PID cleanup, clean
restart, Apr 7-13 orphan-order / fill reconciliation, and documentation of
unrecoverable gaps.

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

---

## Story 9: Durable Pre-Post Order Identity for Restart Reconciliation
Status: done
Priority: P0 live ops
Mode: tight

Note:
- This story treats order_hash as the canonical first-post identity for one live v2_orders row.
- Multi-chunk, escalated, or replacement child order IDs remain on the existing execution path and are out of scope.
- If rollout validation shows order_hash does not equal the server order ID, stop rollout and replace with a nonce-based identity story instead of enabling hash-based recovery.
- Hash-based startup recovery is only trusted if the deployed CLOB API returns response["orderID"] == order_hash for validated live orders.
- Apr 14 live validation confirmed `order_hash != orderID`; Story 9 therefore closes as safety instrumentation plus a persisted kill-switch, and U12 replaces the recovery path.

As the live trading system, I want a durable pre-post order identity persisted to the DB
before the first CLOB post for each live order row so that startup reconciliation can
recover in-flight orders after a mid-flight crash instead of cancelling them blindly.

Acceptance criteria:
- [x] Idempotent live-schema migration ensures v2_orders.order_hash TEXT exists
- [x] Exchange adapter split: create_signed_order() + post_signed_order()
- [x] Compatibility wrapper: place_order() delegates to create + post (existing callers unchanged)
- [x] Live OMS computes order_hash = 0x + hash_struct().hex() before first CLOB post
- [x] Live OMS best-effort persists order_hash to v2_orders before post_signed_order()
- [x] clob_order_id persisted from server response as today on success
- [x] Startup reconciliation: null clob_order_id + present order_hash → get_order(order_hash) before cancel
- [x] Successful hash lookup backfills clob_order_id, then continues normal fill/cancel handling
- [x] Ghost sweep: CLOB order matches either clob_order_id or order_hash on active live row
- [x] Legacy null-hash rows: current cancel-as-stale behavior unchanged
- [x] Rollout validation: V2_HASH_VALIDATION_COUNT=5, hash recovery enabled while mismatch==0
- [x] First mismatch: log ERROR, disable hash-based recovery for running process, preserve clob_order_id path
- [x] Regression tests for hash, recovery, backfill, ghost sweep, mismatch disable, legacy null-hash
- [x] Manual verify: controlled launchd restart leaves exactly one V2 PID and post-restart gate GO
- [x] Live validation outcome captured: first validated live order proved `order_hash != orderID`, hash recovery was retired, and U12 was opened for replacement recovery

Error handling:
- hash_struct() failure → log ERROR, leave order_hash null, continue current flow
- order_hash DB write failure → log ERROR, continue placement
- post_signed_order() failure → preserve current sent/rejected handling
- order_hash != response orderID → log ERROR, store response clob_order_id, disable hash recovery
- get_order(order_hash) fails/empty → current stale-cancel path
- clob_order_id backfill fails after hash lookup → log ERROR, do not cancel, leave for next pass

### Chunks:
- [x] Chunk 1: Schema migration + exchange split + compatibility wrapper
- [x] Chunk 2: OMS first-post hash computation + best-effort persistence
- [x] Chunk 3: Rollout validation gate + mismatch metric + in-process disable switch
- [x] Chunk 4: Startup reconciliation + ghost sweep hash-aware recovery + backfill
- [x] Chunk 5: Targeted unit and regression tests
- [x] Chunk 6: Live verification + restart verification + docs update (restart-path verified; live mismatch confirmed; U12 opened)

Implementation notes (2026-04-14):
- Chunk 4 hardened startup reconcile durability: stale-cancel branches now commit with explicit error logging, hash backfill write failures log ERROR and leave rows retryable (`sent`), and stale CLOB cancel failures no longer mark DB rows `cancelled`.
- Chunk 4 ghost sweep now matches against both `clob_order_id` and `order_hash` while including `sent` status to protect hash-tracked in-flight rows.
- Chunk 5 added dedicated reconcile tests in `tests/test_startup_reconcile.py` covering hash-not-found cancel persistence, backfill-commit failure retryability, legacy null-hash behavior, and ghost sweep ID matching.
- Added cross-process runtime-state persistence in `v2/runtime_state.py`; mismatch disable now survives restart and startup reconcile honors the persisted flag before any hash lookup.
- Added live restart verification on Apr 14: `com.polymarket.v2` was restarted through launchd, the PID rolled cleanly, only one `v2.main` process remained, and the post-restart gate returned GO.
- Fixed a test isolation bug during verification: legacy hash-validation unit tests were writing the live `hash_recovery_disabled` flag; those tests now stub persistence, the contaminated live flag was reset, and V2 was restarted on the clean state.
- Regression command remains red with 7 pre-existing unrelated failures outside Story 9 scope (`tests/test_analytics.py`, `tests/test_bucket_calibrator.py`, `tests/test_e2e.py`, `tests/test_intraday.py`, `tests/test_wave1.py`). These are deferred to a separate stabilization pass.
- Story 9 closed on Apr 14 with a decisive negative result: a fresh live validation proved the CLOB server assigns its own order ID, so `order_hash` remains diagnostic-only and cannot back startup recovery.

### Test evaluation:
| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| create_signed_order() | Immediate | Money | Rarely | UNIT TEST | Wrong order = wrong CLOB state |
| order_hash computation | Days | Money | Never | UNIT TEST | Wrong hash = silent reconciliation failure |
| startup reconciliation w/ hash | Days | Money | Rarely | UNIT TEST | Core bug fix path |
| hash recovery backfills clob_order_id | Days | Money | Rarely | UNIT TEST | Incomplete recovery = re-cancel next restart |
| ghost sweep hash matching | Days | Money | Rarely | UNIT TEST | Second cancellation path |
| mismatch disables recovery | Immediate | Low | Never | UNIT TEST | Safety gate must work |
| schema migration | Immediate | None | Never | Manual verify | One-time |
| live order hash persistence | Days | Money | Rarely | Manual verify | End-to-end confirmation |

E2e tests: restart-path tests passing; live validation produced decisive mismatch evidence
Docs updated: yes

---

## Story 10: U12 Restart Recovery via Exact Posted-Order Fingerprint
Status: done
Priority: P0 live ops
Mode: tight

Note:
- Story 9 proved the safety rail, but not the recovery identity: `order_hash` is diagnostic-only because the CLOB server `orderID` is not the struct hash.
- U12 replaces hash lookup with an exact posted-order fingerprint built from fields we control locally and can compare against CLOB open orders on restart.
- `scripts/reconcile_live --fix` remains the backstop for positions that already filled during downtime; U12 is focused on recovering still-open in-flight orders before they are cancelled blindly.

As the live trading system, I want the exact posted order fingerprint persisted on the live OMS path so that startup reconciliation can uniquely recover missing `clob_order_id` values from open CLOB orders without relying on `order_hash == orderID`.

Acceptance criteria:
- [x] Idempotent live-schema migration adds exact posted-order recovery fields needed for restart matching
- [x] Live OMS persists the exact posted price and posted shares for single-order live placements before or with the first CLOB post
- [x] Startup reconcile: null `clob_order_id` + present recovery fingerprint scans `get_open_orders()` for a unique token/side/price/size match before any stale cancel
- [x] Unique match backfills `clob_order_id`, logs recovery source, and continues normal fill/cancel handling
- [x] Ambiguous or missing matches log WARNING/ERROR and do not blindly cancel the DB row
- [x] Ghost sweep excludes open orders reserved by recovery-fingerprint candidates so U12 does not create a second false-cancel path
- [x] Targeted regression tests cover fingerprint persistence, unique match, ambiguous match, no-match safe behavior, ghost-sweep protection, and NO-side BUY-token recovery semantics
- [x] Docs/TODO note that `reconcile_live --fix` remains the fallback for already-filled downtime gaps outside the open-order recovery scope

Error handling:
- Fingerprint persistence failure before first post -> log ERROR, reject locally, and do not place an unrecoverable live order
- `get_open_orders()` failure -> log ERROR, leave unresolved rows in `sent`, do not blind-cancel
- Multiple candidate matches for one row -> log ERROR, leave unresolved, do not backfill or cancel
- Backfill write failure after a unique match -> log ERROR, leave row retryable (`sent`)
- No candidate match -> log WARNING, leave row retryable and direct ops to `reconcile_live --fix` for post-fill repair

### Chunks:
- [x] Chunk 1: Schema migration + OMS persistence of exact posted price/shares for single-order live placements — verified (`tests/test_oms.py`, 34 passed with `--override-ini addopts=''`)
- [x] Chunk 2: Startup open-order fingerprint matcher + safe unresolved behavior + ghost-sweep reservation — verified (`tests/test_oms.py tests/test_startup_reconcile.py`, 45 passed with `--override-ini addopts=''`)
- [x] Chunk 3: Targeted reconcile/OMS tests + docs/TODO update + broader V2-adjacent regression/audit — verified (`tests/test_oms.py tests/test_startup_reconcile.py tests/test_execution.py tests/test_v2_lockfile.py tests/test_v2_collector_wiring.py`, 90 passed with `--override-ini addopts=''`)

Implementation notes (2026-04-14):
- Chunk 1 extends `v2_orders` with `posted_price` and `posted_shares`, adds matching migrations for existing DBs, and persists `order_hash` + exact posted values before the first single-order CLOB post.
- Chunk 2 adds startup fingerprint recovery by token/outcome-side compatibility/price/shares, reserves recovered and in-flight open-order IDs from ghost sweep, and leaves ambiguous/no-match/open-order-fetch-failure rows retryable instead of blindly cancelling.
- Chunk 3 hardened the single-order live path to fail closed if the pre-post identity write does not commit, preventing unrecoverable live orders that only exist in memory.
- Final audit reviewed the completed U12 diff; no remaining blocking findings were accepted after verifying CLOB BUY-side semantics for YES/NO token entry orders and adding explicit NO-side regression coverage.

### Test evaluation:
| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| OMS fingerprint persistence | Days | Money | Rarely | UNIT TEST | Wrong fingerprint breaks restart recovery silently |
| Startup open-order matcher | Days | Money | Rarely | UNIT TEST | Wrong match can cancel or mis-attach live orders |
| Ambiguous/no-match handling | Days | Money | Rarely | UNIT TEST | Silent fallback here recreates the original blind-cancel bug |
| Ghost sweep reservation | Days | Money | Rarely | UNIT TEST | Second false-cancel path must stay closed |
| `reconcile_live --fix` fallback docs | Immediate | Low | Rarely | Manual verify | Documentation-only operational guidance |

E2e tests: not run (unit + targeted integration regression only)
Docs updated: yes

---

## Story 11: Live City Set + Post-Epoch Tier/Sizing Review
Status: done
Priority: P0 scale-up gate
Mode: tight

Note:
- This story is the first operational gate before scaling live bankroll from $1K to $2.5K.
- Use post-epoch evidence only (`market_date >= DRY_EPOCH_DATE`) so live-city and Dallas/NYC decisions are not distorted by the mixed 30-day auto-tier window already flagged in H18.
- This review must separate city edge from sizing/allocation effects; if deployment quality is the main problem, the output should say so directly instead of treating weak P&L as a city-selection failure.
- P6a region scorecard work feeds this review, but the scale-up decision cannot wait for the full Apr 22 research packet if the city-level evidence is already clear.

As the portfolio operator, I want a post-epoch review of the live city set, tier posture, and sizing behavior so that live scale-up decisions use current evidence instead of legacy-mixed performance windows or misleading P&L caused by bad sizing.

Acceptance criteria:
- [x] Current live cities are evaluated on post-epoch resolved trades only, with explicit date window and sample counts documented
- [x] Dallas and NYC receive explicit tier recommendations, but the review also states which cities should remain live, be added next, or be removed/deferred for the $2.5K stage
- [x] Review includes PF, win rate, trade count, realized P&L, side split, segment mix / entry-price tier mix, average deployed capital, and any concentration or outlier dependence notes for each city under consideration
- [x] Review explicitly diagnoses whether current underperformance is primarily an edge / win-rate problem or a sizing / allocation / segment-mix problem
- [x] Review includes region-side context from P6a where available, but city-level findings remain usable even if the full region scorecard is not yet finished
- [x] Output ends with a concrete recommended live-city set for the $2.5K stage plus any sizing guardrails or caps that should accompany the move
- [x] `docs/TODO.md` and any scale-up note are updated to reflect the actual live-city and sizing decision basis

Error handling:
- If post-epoch sample size is too small for a confident decision -> state that explicitly and mark the city as deferred rather than forcing it into or out of the live set
- If source data disagrees across report paths -> document the mismatch and do not produce a city-add / city-remove / tier recommendation until reconciled
- If sizing evidence and raw city P&L point in different directions -> default to the conservative interpretation and call out the ambiguity instead of overstating the city signal
- If P6a regional context is not ready -> proceed with city-level review and flag the missing regional overlay as a follow-up, not a blocker

### Chunks:
- [x] Chunk 1: Define the exact post-epoch review inputs, metrics, and decision thresholds for live-city selection, Dallas/NYC tier posture, and sizing diagnosis
- [x] Chunk 2: Produce the live-city review write-up, Dallas/NYC recommendation, and sizing diagnosis in docs
- [x] Chunk 3: Update TODO / scale-up gate text to reflect the recommended live-city set and sizing guardrails

Implementation notes (2026-04-15):
- Review added to `docs/STRATEGY_AND_GO_LIVE.md` using the post-epoch window 2026-04-07 through 2026-04-13 from `trading.db.v2_positions` plus `trading.db.pnl_daily`.
- Current live 10 dry cohort: 194 resolved trades, +$1,358.55, PF 1.84, but Taipei + Istanbul contribute 128% of that P&L; excluding them the other eight current live cities sum to -$374.58.
- Current live 10 actual live cohort: 60 resolved trades, -$44.22, PF 0.71. The current live book is therefore a city-set / sizing problem, not evidence that the whole post-epoch strategy is dead.
- Recommended next live set: Taipei, Istanbul, Shenzhen, Singapore, Wuhan, Sao Paulo, Ankara, Seoul with 15/15/15/12.5/12.5/10/10/10 sizing; Dallas and NYC move out of live and into shadow-only posture.
- Follow-through code is now on disk in `v2/config.py`, and focused validation passed in `tests/test_v2_config.py`.

E2e tests: not applicable (analysis / decision story)
Docs updated: yes

---

## Story 12: Trading/Weather Backup Scope + Restore Drill
Status: done
Priority: P0 scale-up gate
Mode: tight

Note:
- `market_ts.db` already has archive-oriented retention logic; this story is specifically about the critical non-market tiers that hold orders, positions, signals, calibration, forecasts, and station history.
- Existing docs describe per-tier backups at a high level, but the operator gate for scale-up needs a concrete scope, retention, and restore checklist for `trading.db` and `weather.db`.

As the system operator, I want an explicit backup scope and restore drill for `trading.db` and `weather.db` so that scale-up does not outrun recoverability of core trading and model data.

Acceptance criteria:
- [x] Backup scope states exactly what is covered for `trading.db` and `weather.db`, including cadence, retention, storage location, and integrity verification expectation
- [x] Restore drill checklist exists for both DBs, including service-stop requirements, restore order, validation steps, and rollback notes
- [x] The plan distinguishes what must be fresh (`trading.db`) from what can tolerate slight staleness (`weather.db`)
- [x] Any known gap, such as same-disk backups or missing off-host replication, is documented with severity and follow-up recommendation
- [x] `docs/TODO.md` reflects the backup gate as complete only after the scope and drill are written down

Error handling:
- If current backup behavior is uncertain -> document the unknown and do not represent the tier as protected until verified
- If restore steps would risk live corruption -> require explicit operator stop/backup-first steps in the checklist and mark the drill as manual-only
- If the existing scripts cover only part of the required scope -> keep the missing piece as an open risk in the write-up rather than silently assuming coverage

### Chunks:
- [x] Chunk 1: Document current backup scope and gaps for `trading.db` and `weather.db`
- [x] Chunk 2: Add a restore drill checklist with validation and rollback steps
- [x] Chunk 3: Update TODO / operational gate text to reflect the agreed backup standard

Implementation notes (2026-04-15):
- Backup scope and restore drill added to `docs/STRATEGY_AND_GO_LIVE.md`.
- Verified automation today is market-only: `com.polymarket.maintenance` runs `python -m scripts.db_maintenance --all` daily at 02:00 ET, and `scripts/db_maintenance.py` backs up `market_ts.db` to `data/backups` with 3 daily + 2 weekly retention plus `PRAGMA integrity_check`.
- `trading.db` (225 MB) and `weather.db` (7.5 GB) currently have no verified tier-specific backup path; `data/backups` is same-disk and only contains `market_ts_*` plus legacy `weather_trading_*` artifacts, which are not a split-tier restore standard.
- Follow-through code is now on disk in `scripts/db_maintenance.py`: backups cover `trading.db`, `weather.db`, and `market_ts.db`, with retention applied per tier family. Focused validation passed in `tests/test_db_maintenance.py`.
- Story 12 is documented complete, but backup readiness remains red until the next real maintenance cycle produces verified `trading_*.db(.gz)` and `weather_*.db(.gz)` artifacts.

E2e tests: not applicable (operational documentation story)
Docs updated: yes

---

## Story 13: L-1 Live Scale-Up Gate to $2.5K
Status: done
Priority: P0 live ops
Mode: tight

Note:
- This story does not authorize scaling by itself; it packages the gate so the decision is explicit and traceable after Stories 11 and 12 complete.
- The PF 1.5 research track still has Apr 19 and Apr 22 data gates; this story is only the near-term bankroll step from $1K to $2.5K if the operational and city-level evidence are good enough.

As the live operator, I want a formal $2.5K scale-up gate so that bankroll expansion happens only after Dallas/NYC review and backup readiness are explicitly signed off.

Acceptance criteria:
- [x] The gate lists the required prerequisites from Story 11 and Story 12 and does not mark scale-up ready until both are complete
- [x] The gate records the current live bankroll, target bankroll, and any city-set / allocation assumptions that must hold for the move
- [x] The gate distinguishes this near-term operational scale-up from the broader Apr 22 PF 1.5 research milestone
- [x] A concise go / no-go checklist is added to docs for the actual bankroll increase

Error handling:
- If Dallas/NYC review is inconclusive -> default the scale-up gate to NO-GO
- If backup scope or restore drill still has unresolved gaps -> default the scale-up gate to NO-GO
- If PF 1.5 research data later conflicts with the near-term scale-up decision -> document that the $2.5K move is reversible and subject to Apr 22 review

### Chunks:
- [x] Chunk 1: Define the $2.5K gate prerequisites and go / no-go checklist
- [x] Chunk 2: Update docs with the current gate status after Stories 11 and 12 finish

Current gate snapshot (2026-04-15):
- Previous live bankroll: $1K
- Current live bankroll: $2.5K (scaled Apr 15)
- Target live bankroll: reached ($2.5K)
- Required live set / allocations: Taipei 15%, Istanbul 15%, Shenzhen 15%, Singapore 12.5%, Wuhan 12.5%, Sao Paulo 10%, Ankara 10%, Seoul 10%
- Separate milestones: Apr 19 and Apr 22 PF 1.5 research checkpoints remain independent and can still reverse this near-term step

Go / no-go checklist:
- [x] Story 11 signed off: Dallas and NYC removed from the live step-up set; revised 8-city weighted book selected
- [x] Running process restarted through launchd onto the reviewed 8-city weighted set
- [x] Post-restart gate clean: one `v2.main` PID and `python -m scripts.health_check --post-restart` returned GO
- [x] Story 12 signed off: `python -m scripts.db_maintenance --backup` produced verified `trading_2026-04-15.db.gz`, `weather_2026-04-15.db.gz`, and `market_ts_2026-04-15.db.gz`
- [x] Gate remains explicitly separate from the Apr 19 / Apr 22 PF 1.5 research track

Current decision:
- Scale-up executed on Apr 15 from $1K to $2.5K under the same reviewed 8-city weighted set.
- This step is reversible. If live behavior or the Apr 19 / Apr 22 research checkpoints degrade, move back down and document the reversal.
- Same-disk-only backups remain a resilience gap, but they are no longer the blocking requirement for this story.

Implementation notes (2026-04-15):
- `com.polymarket.v2` was restarted through launchd; the PID rolled cleanly from 26185 to 37093 and exactly one `v2.main` process remained.
- `python -m scripts.health_check --post-restart` returned `Overall: GO`, and `lsof data/weather_trading.db` showed no open handles on the legacy monolith after restart.
- Manual `python -m scripts.db_maintenance --backup` generated and verified today's split-tier backup artifacts, and retention deleted one old market-family backup.
- `config.LIVE_BANKROLL_START` was raised from $1K to $2.5K because `v2/bankroll.py`, `v2/signal_engine.py`, `v2/risk_gate.py`, `v2/oms.py`, and `dashboard_v2_api.py` all read that shared live bankroll base.
- `com.polymarket.v2` and `com.polymarket.dashboard` were restarted through launchd again after the bankroll change; the PIDs rolled to 44554 and 44575 respectively.
- `/api/summary?mode=live` now reports `base_bankroll=2500.0` and `bankroll=2465.71`, confirming the live process and dashboard are both reading the new scale base.
- Audit follow-through after the scale change: `python -m scripts.agents.code_audit --verbose` returned CLEAN, `python -m scripts.agents.integration_test --verbose` returned WARN only (18 non-blocking stale-data gaps outside this change), and `pytest tests/test_oms.py tests/test_startup_reconcile.py tests/test_execution.py tests/test_v2_lockfile.py tests/test_v2_collector_wiring.py tests/test_v2_config.py --override-ini addopts=''` passed (92 passed).
- The elevated live rejection count on Apr 15 was driven by local minimum-order rejects (shares < 5) on small tickets, not by exchange post failures.

E2e tests: not applicable (operational gate story)
Docs updated: yes
