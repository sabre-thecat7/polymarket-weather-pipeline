# YES TP Snapshot-Fallback for ExitMonitor — Design Spec

**Date**: 2026-04-27
**Author**: Brainstorming session
**Status**: Design — pending plan + implementation
**Related**: Toronto 2026-04-27 19°C YES live position (id=3961) failed to fire trailing TP despite price moving from entry $0.04 to peak $0.32 (a +700% move). The dry counterpart (pos 3956) fired correctly via the batch path. Investigation found 16 of 17 open YES lotto positions today have **zero** BBO history feed, meaning the realtime ExitMonitor cannot fire TP for them.

---

## Problem

Live ExitMonitor depends 100% on the CLOB WebSocket for price updates. When a token's WS feed is silent — whether due to subscription gaps, reconnect drops, or simply Polymarket not pushing updates because no trades cross — ExitMonitor's `last_price[token]` never advances, `peak` never updates, and `tp_activated` stays 0. The trailing TP design becomes a no-op for that position.

This is a real production failure. On 2026-04-27 we deployed the YES lotto routing fix that successfully opened 17 live YES lotto positions, but only **1** (Jakarta 33°C) had a working BBO feed. The other 16 are sitting at `peak=$entry`, blind to their own price action. If those markets resolve YES, we collect the binary $1.00 payout. If they don't, we miss the trailing-TP profit-taking the design intended (Toronto 19°C dry captured +$31.52 on a $1.91 cost basis — a 16x return — via batch fallback at 75% take_pct on $0.32 peak).

## Goal

Add a `market_snapshots`-backed activation fallback to ExitMonitor so YES positions whose WS feed is stale > 10 minutes still activate trailing TP based on REST-polled snapshot prices. The fallback is **activation-only**: it never places a SELL order. When the WS feed returns, the realtime path takes over and places the SELL using the actual L2 executable bid.

Realistic capture target: positions that previously held silently to resolution will now have trailing TP activated when their market price moves past the threshold. When WS recovers (typical case), the realtime path realizes the profit. When WS never recovers (rare), the position holds to resolution as before — same outcome as today's bug.

## Non-goals

- NOT placing exits via snapshot price (executable bid is required for SELL; snapshot mid is unsafe).
- NOT changing WebSocket subscription logic. The set still drives realtime; this is purely a parallel safety net.
- NOT extending to NO-side positions. NO trailing TP is currently disabled across all segments; YAGNI for now.
- NOT changing `KEY_TOKENS_ACTIVE` hydration or refresh cadence.
- NOT changing the dry-mode batch processor in `position_manager.py`. It already works correctly for dry positions.

## Scope

| Dimension | In scope | Out of scope |
|---|---|---|
| Side | YES (lotto + core + mid + expensive) | NO |
| Mode | live | dry (already covered by existing batch path) |
| Action | mark `tp_activated=1`, update `trail_peak`, emit `v2_tp_events` activation/peak rows | place SELL orders, mark `tp_active`, update OMS state |
| Trigger source tag | `snapshot_fallback` | (separate from existing `realtime`/`batch`) |
| Staleness threshold | last realtime price update > 600 seconds | otherwise (delegate to realtime path) |
| Sweep cadence | every ExitMonitor stat-cycle (5 min) | new tasks/processes |

## Architecture

### Files modified

**`v2/exit_monitor.py`** — additions:
- Constants:
  - `SNAPSHOT_FALLBACK_STALE_THRESHOLD_S = 600` (10 min)
  - `SNAPSHOT_FALLBACK_ENABLED = True` (kill switch for emergencies)
- New attribute on `ExitMonitor`:
  - `self._last_realtime_update_ts: dict[str, float]` — token_id → epoch seconds; persisted to Redis for resilience across restarts.
- New method:
  - `async def _snapshot_fallback_sweep(self) -> dict` — invoked from existing 5-min stat-cycle. Returns dict of metric counts (activations, peaks, stale_count, max_age).
- Modify `on_price_update` to update `self._last_realtime_update_ts[token_id] = time.monotonic()` on every WS message.
- Persist `last_realtime_update_ts` to Redis hash `pm:exit:last_rt_ts` periodically (every stat cycle, batched HSET).

**`v2/ops_monitor.py`** — additions:
- Add 4 new `_OPS_METRICS_REQUIRED_COLUMNS` rows: `exit_fallback_activations_1h`, `exit_fallback_peaks_1h`, `exit_stale_token_count`, `exit_stale_token_max_age_min`.
- New helper `_compute_exit_fallback_metrics()` querying `v2_tp_events` for fallback-source rows in last 1h, plus current stale-token state from Redis.
- Wire into `_collect_db_metrics` after the YES lotto block.
- Soft warning checks added to `_check_yes_lotto_warnings` (or a new sibling `_check_exit_fallback_warnings`) for `EXIT_FALLBACK_WARN`.

**`scripts/audit_yes_lotto_passive.py`** — additions:
- Add Section 8: fallback path activation counts (last 24h + 7d totals).
- Add Section 9: current stale-token snapshot (count + max age + breakdown by city).

**`tests/test_exit_monitor_fallback.py`** — NEW unit tests (see Testing section).
**`tests/test_exit_monitor_fallback_e2e.py`** — NEW E2E integration test.
**`tests/test_ops_monitor_yes_lotto.py`** — extended with 2 new metric tests.
**`tests/test_audit_yes_lotto_passive.py`** — extended with 2 new section tests.

### Files NOT modified

- `v2/clob_ws.py` — WebSocket subscription stays primary
- `v2/redis_client.py` — `_hydrate_active_tokens` unchanged
- `v2/oms.py` — order routing unchanged
- `v2/position_manager.py` — batch processor (dry-mode) unchanged
- DB schema for `v2_positions`, `v2_tp_events`, `v2_orders` — no migrations beyond `ops_metrics` columns

## Data Flow

```
Realtime path (unchanged + 1 line):
  WS message → ExitMonitor.on_price_update(token_id, bid, ask)
    1. self._last_realtime_update_ts[token_id] = time.monotonic()  ← NEW
    2. Existing activation/peak/exit logic
    3. SELL order placed when pullback fires (uses real L2 bid)

Snapshot-fallback sweep (NEW, every 5 min from stat-cycle):
  1. Query: SELECT id, city, market_date, bucket, side, entry_price,
            tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, clob_token_id
            FROM v2_positions
            WHERE status='open' AND mode='live' AND side='YES'
            AND tp_activation IS NOT NULL
  2. For each position:
     a. age = monotonic_now - self._last_realtime_update_ts.get(token_id, 0)
        (defaults to large age if token never seen — covers fresh positions on a stale token)
     b. If age <= 600s: skip (realtime is fresh, let it handle)
     c. Fetch latest market_snapshots row for (city, market_date, bucket):
        SELECT yes_price, fetch_ts FROM market_snapshots
        WHERE city=? AND market_date=? AND bucket_label LIKE %?% 
        ORDER BY fetch_ts DESC LIMIT 1
        (allow snapshot up to 10 min old; older = skip)
     d. current_price = yes_price (snapshot mid for YES side)
     e. activation_price = entry_price * tp_activation
     f. State machine:
        if tp_activated == 0 AND current_price >= activation_price:
          UPDATE v2_positions SET tp_activated=1, trail_peak=current_price 
            WHERE id=? AND status='open'
          INSERT v2_tp_events (event_type='activation', trigger_source='snapshot_fallback', ...)
        elif tp_activated == 1 AND current_price > trail_peak:
          UPDATE v2_positions SET trail_peak=current_price 
            WHERE id=? AND status='open'
          INSERT v2_tp_events (event_type='peak', trigger_source='snapshot_fallback', ...)
        else:
          (no change)
  3. Update aggregate counters; log summary if any activations/peaks fired.

Recovery (when WS feed returns):
  - on_price_update sets last_rt_ts[token_id] = now
  - Next sweep cycle sees age < 10min, skips this token
  - Realtime path runs activation/peak/exit logic with already-set tp_activated/trail_peak
  - When pullback condition fires (real L2 bid), realtime places SELL
```

### Key invariants

- **Fallback never places SELL.** `_snapshot_fallback_sweep` only writes `v2_positions` activation/peak fields and `v2_tp_events` rows. It never inserts into `v2_orders` or calls `exchange.place_order`.
- **trail_peak is monotonic.** Both paths only update peak when `current_price > trail_peak`.
- **tp_activated is monotonic.** Once set to 1, never reset to 0 by either path.
- **Realtime always wins on price.** When WS update arrives, last_rt_ts updates and fallback skips that token next cycle.
- **State persisted via DB.** Both paths read `tp_activated` and `trail_peak` from `v2_positions`; no in-memory divergence.
- **Idempotent UPDATEs.** All writes use `WHERE status='open' AND id=?` so concurrent close cannot corrupt state.

## Recovery Semantics

| Scenario | Outcome |
|---|---|
| WS returns within 1h, price still high | Realtime takes over, places SELL at real bid (the goal). |
| WS returns but price already pulled back below pullback threshold | Realtime reads `tp_activated=1, trail_peak=X` from DB, immediately fires SELL at current bid. |
| WS never returns, price stays at peak | Position holds to resolution. Captures up to $1.00 binary if YES wins; $0 if NO. Same as pre-TP YES lotto behavior. |
| Position binary-resolves before WS returns | Existing resolution path closes the position with full binary P&L. |
| Concurrent realtime activation + fallback sweep | First writer wins. Second sees `tp_activated=1` already, skips activation. Peak update is monotonic — both paths can safely run. |

## Observability

### New ops_metrics columns (`_OPS_METRICS_REQUIRED_COLUMNS`)

| Column | Type | Source |
|---|---|---|
| `exit_fallback_activations_1h` | INTEGER | count of `v2_tp_events` rows with `trigger_source='snapshot_fallback' AND event_type='activation' AND ts > now-1h` |
| `exit_fallback_peaks_1h` | INTEGER | same query, `event_type='peak'` |
| `exit_stale_token_count` | INTEGER | count of open YES live positions whose `last_rt_ts` age > 600s |
| `exit_stale_token_max_age_min` | INTEGER | max staleness across open YES live positions |

### Soft warnings (logged at WARNING level, surfaced via post-restart gate)

| Warning ID | Threshold | Meaning |
|---|---|---|
| `EXIT_FALLBACK_WARN: stale_yes_positions` | `exit_stale_token_count > 5` | WS subscription health degraded — many positions running on fallback. Worth investigating WS health. |
| `EXIT_FALLBACK_WARN: persistent_stale` | any single position stale > 1h | Specific position has been blind via realtime for an hour. Indicates real outage or persistent subscription gap. |

### Audit script additions (`scripts/audit_yes_lotto_passive.py`)

- **Section 8** — Fallback path stats: total activations + peaks via `snapshot_fallback` in last 24h + 7d. Compared to realtime counts. Healthy means realtime ≫ fallback (most activations from primary path).
- **Section 9** — Current stale-token snapshot: count of stale tokens, max age, top 10 stalest by city/bucket. Operators can manually intervene if needed.

## Error Handling

| Failure mode | Behavior |
|---|---|
| `market_snapshots` query returns no row | Skip this position for this cycle, log debug. Retry next cycle. |
| `market_snapshots` row > 10 min old | Skip — fallback only useful with reasonably-fresh snapshot. Log debug. |
| Redis read of `last_rt_ts` raises | Treat as stale (fail-defensive). Fallback runs. |
| Redis write of `last_rt_ts` raises | Log warning, continue. In-memory dict is authoritative; Redis is just for restart resilience. |
| Activation logic raises on one position | Log error with position id, skip, continue with rest of sweep. |
| Snapshot price is 0 or NaN | Skip — can't compute activation. |
| Snapshot price below entry mid-cycle | Don't update peak (monotonic). Don't deactivate. |
| Position closes between query and update | UPDATE statement uses `WHERE status='open'`. Idempotent. |
| Two ExitMonitor instances running (shouldn't happen, but safety) | Idempotent UPDATEs prevent duplicate state changes. Both paths emit deduplication-resistant tp_events (sequence guard via id ordering). |

## Behavioral Acceptance Checklist

These are the explicit conditions for declaring the fallback validated:

| # | Behavior | How to verify | Status |
|---|---|---|---|
| F1 | Fallback fires when token is stale > 10 min AND price > activation | Unit test + first production fire logged in `v2_tp_events` with `trigger_source='snapshot_fallback'` | ☐ |
| F2 | Fallback never places a SELL order | Unit test + audit confirms zero `v2_orders.action='SELL'` rows from fallback path | ☐ |
| F3 | When WS recovers, realtime takes over with activated state | E2E test + production observation: position with fallback activation later has SELL fired by `realtime` source | ☐ |
| F4 | Fallback skips NO-side positions | Unit test | ☐ |
| F5 | Fallback skips dry-mode positions | Unit test | ☐ |
| F6 | trail_peak never decreases | Unit test on both paths | ☐ |
| F7 | tp_activated never resets to 0 | Unit test | ☐ |
| F8 | Stale token count metric populates correctly | ops_monitor metric test | ☐ |
| F9 | Audit Section 8 + 9 render correctly | Audit script test | ☐ |
| F10 | Realtime-only path unchanged when WS healthy | Regression test | ☐ |
| F11 | First production fallback activation observed within 7 days of deploy | Audit Section 8 shows ≥1 fallback activation | ☐ |
| F12 | First fallback→realtime takeover observed (a position with fallback activation that later realized SELL via realtime) | Cross-reference `v2_tp_events` activation source + `v2_orders` exit source on same position | ☐ |

When F1-F10 are green and F11-F12 observed in production, the change is validated and the daily audit row in `docs/TODO.md` can be removed once the broader YES lotto monitoring also exits.

## Testing Plan

### Unit tests — `tests/test_exit_monitor_fallback.py` (NEW)

**Staleness threshold:**
- `test_stale_threshold_at_10min_does_not_trigger`
- `test_stale_threshold_at_11min_triggers`
- `test_realtime_update_resets_staleness`

**Activation logic:**
- `test_fallback_activates_when_snapshot_above_threshold`
- `test_fallback_does_not_activate_below_threshold`
- `test_fallback_updates_peak_after_activation`
- `test_fallback_does_not_lower_peak`

**Scope filters:**
- `test_fallback_skips_no_side_positions`
- `test_fallback_skips_dry_mode_positions`
- `test_fallback_skips_closed_positions`
- `test_fallback_skips_positions_without_tp_activation`

**Safety:**
- `test_fallback_never_emits_exit_order_event`
- `test_fallback_never_inserts_v2_orders_row`

**Error handling:**
- `test_fallback_handles_missing_snapshot_gracefully`
- `test_fallback_skips_stale_snapshots_over_10min`
- `test_fallback_handles_redis_failure_gracefully`
- `test_fallback_handles_zero_or_nan_snapshot_price`
- `test_concurrent_close_safe`

### E2E test — `tests/test_exit_monitor_fallback_e2e.py` (NEW)

- `test_fallback_then_realtime_takeover` — Full lifecycle: stale token → fallback activation → WS resumes → realtime SELL.
- `test_two_paths_dont_double_emit` — Realtime activation already happened; fallback sweep sees `activated=1` and emits no duplicate.

### ops_monitor metric tests — extend `tests/test_ops_monitor_yes_lotto.py`

- `test_exit_fallback_metrics_count` — seed `v2_tp_events` with mixed sources, assert metric only counts `snapshot_fallback`
- `test_exit_stale_token_count_metric` — seed positions with various last_rt_ts, assert metric counts only > 10 min

### Audit script tests — extend `tests/test_audit_yes_lotto_passive.py`

- `test_audit_section_8_fallback_stats`
- `test_audit_section_9_stale_token_snapshot`

### Regression tests

- `test_realtime_only_path_unchanged` — WS feed fresh → fallback never runs → realtime activation behavior identical to pre-change
- `test_dry_mode_batch_unchanged` — dry positions still activated by `position_manager.py` batch path; fallback doesn't interfere

## Rollout Plan

1. **Day 0 (deploy)**:
   - Run all unit + E2E tests, must be green.
   - Restart V2 to pick up new code.
   - Verify ops_metrics columns populate.
   - Verify daily audit Section 8/9 render.

2. **Day 1**:
   - Run audit. Section 9 shows current stale-token state. Expect non-zero (we have ~16 stale right now).
   - Section 8 expected: at least a few activations within 24h as the existing 16 stale YES lotto positions hit their thresholds.

3. **Day 2-7**:
   - Monitor `exit_fallback_activations_1h` daily.
   - Track first fallback→realtime takeover event (F12).
   - Compare YES lotto live PF vs prior 7-day baseline.

4. **Day 14**:
   - Behavioral checklist F1-F12 review.
   - If F11-F12 observed: declare validated.
   - If not: triage — adjust threshold, scope, or roll back.

## Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Fallback activates on a stale snapshot price (snapshot itself is stale) | Low | Medium (false activation, but no SELL placed so no money lost) | Hard cap: only use snapshot if `fetch_ts > now - 10 min`. Older = skip. |
| Fallback floods `v2_tp_events` with peak rows on volatile markets | Low | Low (table grows; no functional impact) | Naturally rate-limited by snapshot cadence: market_snapshots polls every ~3 min, sweep runs every 5 min, so at most one peak event per token per 5-min cycle. Existing realtime path peak emission has its own debounce; fallback's lower frequency makes it inherently quieter. |
| WS recovers but realtime path doesn't see fallback-activated state | Low | Medium | Both paths read `tp_activated` and `trail_peak` from DB on every cycle, so realtime sees fallback state immediately. Tested in E2E. |
| Both paths simultaneously emit activation event | Low | Low (duplicate ledger row, no harm) | UPDATE WHERE tp_activated=0 returns rowcount=0 if already activated. Skip event emission when rowcount=0. |
| 10-min threshold is wrong for some markets | Medium | Low | Configurable constant. Easy to adjust post-deploy based on observed false-positive rate. |
| Snapshot path never runs because realtime is always fresh in test environments | Medium | Low (testing gap) | E2E test simulates stale state explicitly via mocked `last_rt_ts`. |
| Performance: sweep N positions × DB query each cycle | Low | Low | At expected scale (50-100 open positions), 5-min cadence, single SELECT per position = trivial. Add monitoring for sweep duration. |

## Open Questions

None blocking. Design complete; ready for plan + implementation.

## References

- Toronto 2026-04-27 19°C investigation: live pos 3961 had `peak=$0.04` (entry, never updated) while dry pos 3956 fired TP correctly via batch source for +$31.52
- BBO history coverage check: 16 of 17 open YES lotto positions had 0 rows in `bbo_history` for 2026-04-27
- `v2/clob_ws.py:117-138` — current WS subscription logic (one-shot per connect, refresh every 5 min for new tokens)
- `v2/exit_monitor.py` — current realtime-only ExitMonitor implementation
- `v2/position_manager.py` — existing batch-mode TP processor (dry-only path)
- `scripts/audit_yes_lotto_passive.py` — daily audit script (now augmented with Section 8/9)
- Spec for the YES lotto routing fix that surfaced this bug: `docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md`
