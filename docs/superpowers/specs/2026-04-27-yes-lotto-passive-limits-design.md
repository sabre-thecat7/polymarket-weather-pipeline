# YES Lotto Passive Limit Posting — Design Spec

**Date**: 2026-04-27
**Author**: Brainstorming session
**Status**: Design — pending plan + implementation
**Related**: `/edge-analysis` deep dive 2026-04-26 — YES dry vs live PF gap (1.41 vs 0.34); 22 of 23 matched-signal mismatches were `algo_skip: empty_book` rejections on YES lotto markets

---

## Problem

Live YES lotto positions consistently fail to fill while dry mode prints positive P&L on the same signals.

Post-epoch evidence:
- **Dry YES**: 229 closed, +$1,431 P&L, PF 1.41 (across 50 cities). On the 12 live-universe cities only: +$2,341 P&L, PF 2.65.
- **Live YES**: 101 closed, -$272 P&L, PF 0.34 (12 cities).
- **Dry `tp_hold` sleeve** (lotto winners that hit trailing TP): 19 trades, 100% WR, +$1,506. Live captured 3 of these worth +$20.
- **Same-signal matching**: 178 signals fired in both engines. 22 of 23 dry-filled / live-rejected pairs were `algo_skip: empty_book`.

Root cause is in `v2/execution.py:select_algo`: YES lotto signals have edge ≥5%, so they get routed to `LimitWithEscalation`. That algo has an empty-book early-return (line 151-168) that fires when both bid and ask are 0 in the L2 book. `PassiveLimit` would handle the same case fine — it falls back to the signal price when the book is empty (line 287-290). Routing fix.

## Goal

Reroute YES lotto signals (entry price < $0.10) to `PassiveLimit` so we post a maker order at our fair value when the book is empty, capturing some fraction of the dry P&L that is currently uncapturable in live.

Realistic capture target: **20-40% of dry YES lotto P&L** within 14 days of deploy. Not 100% — sometimes the market moves through us before our limit is hit; sometimes nobody crosses to lift our quote. But meaningfully better than today's near-zero capture.

## Non-goals

- NOT changing NO-side execution (NO already fills well aggressively; today's NO `empty_book` rejects are rare and resolve naturally on next cycle).
- NOT changing YES core / mid / expensive (price ≥ $0.10) — both dry and live show negative PF here. No edge to capture.
- NOT building a market-making engine (the existing MM in `v2/mm_order_manager.py` is a separate two-sided quoting system).
- NOT retraining models or changing signal generation. Signals are unchanged; only routing changes.
- NOT introducing edge-bin filtering (e.g., "only 7-10% edge"). Possible v2 once we have live evidence of what works.

## Scope

| Dimension | In scope | Out of scope |
|---|---|---|
| Side | YES | NO |
| Tier (entry price) | < $0.10 (lotto) | ≥ $0.10 (core, mid, expensive) |
| Edge | All edges | — |
| Mode | Both `dry` and `live` (so dry baseline is comparable) | — |
| Lead | All leads (D-0, D-1, D-2) | — |
| Cities | All cities in `V2_LIVE_CITIES` (currently 12) | — |

## Architecture

### Files modified

**`v2/execution.py`** — additions:
- Constants:
  - `YES_LOTTO_PASSIVE_TIMEOUT_S = 900` (15 min — matches signal cycle)
  - `YES_LOTTO_PER_CITY_CAP = 3` (max open YES lotto live limits per city)
  - `YES_LOTTO_KILL_OPEN_COUNT = 30` (hard kill: total open count)
  - `YES_LOTTO_KILL_OPEN_USD = 300` (hard kill: total open USD)
  - `YES_LOTTO_PASSIVE_ALGO_NAME = "passive_limit_yes_lotto"` (orders are tagged with this `algo` value)
- Helpers:
  - `_is_yes_lotto(order: dict) -> bool` — `side == 'YES' and 0 < price < 0.10`
  - `_yes_lotto_kill_active() -> bool` — checks count/USD thresholds; returns True if either tripped
  - `_yes_lotto_open_count_for_city(city: str, mode: str) -> int` — count query for cap check
- Routing: at the top of `select_algo`, before iceberg / slippage routing, add a YES lotto branch. If `_is_yes_lotto(order)` and not `_yes_lotto_kill_active()`, return `PassiveLimit(timeout_s=YES_LOTTO_PASSIVE_TIMEOUT_S, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)`.
- `PassiveLimit.execute`: add a pre-check at the top. If `name == YES_LOTTO_PASSIVE_ALGO_NAME` and per-city open count ≥ `YES_LOTTO_PER_CITY_CAP`, return early with `skipped=True, skip_reason='yes_lotto_per_city_cap'`. Existing bid_depth check still applies after.
- `PassiveLimit.__init__`: accept optional `name_override` parameter so the YES lotto path can tag its orders distinctly.

**`v2/oms.py`** — minor:
- When recording the order in `v2_orders`, propagate `algo.name` to the existing `algo` column (already happens — verify it works with the override).
- Add a daily kill-state reset: at UTC midnight rollover, clear the in-memory kill flag (if any). Existing scheduler doesn't run a midnight task — easiest is to read fresh metrics on each `select_algo` call (no cached state).

**`v2/ops_monitor.py`** — additions:
- Add 10 new `yes_lotto_*` metrics to the `ops_metrics` write path. Field list in Section 3 (Observability) below.
- Each metric is computed by a single SQL query against `v2_orders` and `v2_positions`. No new tables.

**`scripts/audit_yes_lotto_passive.py`** — new file:
- Daily audit script modeled on `scripts/audit_yes_tp_sells.py`.
- Writes a markdown report. Fail with non-zero exit if routing audit fails (any YES lotto routed to non-passive algo).

**`docs/TODO.md`** — added (already done in this session):
- Daily YES lotto passive-limit audit row in the Recurring Run Schedule.

### Files NOT modified

- `v2/signal_engine.py` — signals are unchanged
- `v2/risk_gate.py` — existing budget/loss-cap gates still apply
- `v2/exit_monitor.py` — exit logic unchanged (lotto holds to resolution; trailing TP already exists)
- `v2/exchange.py` — uses existing `place_order` / `cancel_order` API
- DB schema — no migrations

## Data Flow

```
Signal (v2_signals table)
  ↓
SignalEngine.emit() → OMS.process_signal()
  ↓
OMS computes order dict (city, bucket, side, price, size_usd, edge, ...)
  ↓
OMS calls select_algo(order, book_slippage)
  ↓
  ├── NEW: if _is_yes_lotto(order) and not _yes_lotto_kill_active(mode=order['mode']):
  │       return PassiveLimit(timeout_s=900, name_override='passive_limit_yes_lotto')
  │       # kill check is live-only; dry always routes here regardless of live state
  │
  ├── if size > $200 → IcebergOrder              (unchanged)
  ├── if book_slippage > 10% → PassiveLimit      (unchanged, default 1800s)
  ├── if book_slippage > 4%  → PassiveLimit      (unchanged)
  ├── if book_slippage > 2%  → LimitWithEscalation (unchanged)
  ├── if book_slippage ≤ 2%  → LimitWithEscalation (unchanged)
  └── else (no book data, edge>5%) → LimitWithEscalation (unchanged)
                                   → PassiveLimit (unchanged)
  ↓
algo.execute(exchange, order, bid, ask, book_depth)
  ↓
  PassiveLimit (YES lotto path):
    1. Pre-check: count open YES lotto live limits in this city for this mode.
       If ≥ YES_LOTTO_PER_CITY_CAP → return skipped, skip_reason='yes_lotto_per_city_cap'
    2. Existing bid_depth check (unchanged)
    3. Compute target: bid+1tick if bid>0, else order["price"] (signal fair value)
    4. exchange.place_order(token_id, "BUY", target_price, size_usd)
    5. Wait timeout_s=900
    6. If partial/no fill → exchange.cancel_order(...)
  ↓
OMS records result in v2_orders with algo='passive_limit_yes_lotto'
  ↓
Next signal cycle (~15 min later):
  - If signal still valid: new order placed (cycle repeats; existing reprice path handles deduplication)
  - If signal disappeared: no new order created
  - Old TTL'd order is already cancelled by step 6
```

### Key invariants

- Every other algo routing path is untouched (NO orders, YES core/mid/expensive, large orders, all existing slippage routing).
- Per-city cap is enforced inside the algo, not duplicated in OMS.
- TTL-based cancel is what kills stale orders — no separate watcher loop.
- Orders are tagged with `algo='passive_limit_yes_lotto'` so analytics can isolate them post-hoc.
- Kill switch is read fresh on every `select_algo` call (no cached state) — auto-resets when underlying metrics drop back below thresholds.

## Observability — Four Layers

### Layer 1 — Telemetry (always-on, written every ops_monitor cycle)

New fields in `ops_metrics`:

| Metric | Source | Purpose |
|---|---|---|
| `yes_lotto_open_count` | `COUNT(*) FROM v2_orders WHERE mode='live' AND status='placed' AND algo='passive_limit_yes_lotto'` | Open in book right now |
| `yes_lotto_open_usd` | `SUM(size_usd) ...` | Capital sitting in book |
| `yes_lotto_open_positions` | `COUNT(*) FROM v2_positions WHERE mode='live' AND status='open' AND side='YES' AND entry_price<0.10` | Filled & still open |
| `yes_lotto_open_positions_usd` | `SUM(cost_basis) ...` | Capital actually deployed |
| `yes_lotto_per_city_max` | `MAX(c) FROM (SELECT city, COUNT(*) c FROM v2_orders WHERE ... GROUP BY city)` | Highest city concentration |
| `yes_lotto_posts_1h` | count of orders placed in last hour | Throughput |
| `yes_lotto_fills_1h` | count of fills in last hour | Fill rate |
| `yes_lotto_cancels_1h` | count of TTL cancels in last hour | TTL churn |
| `yes_lotto_cap_skips_1h` | count of `yes_lotto_per_city_cap` skips | Cap firing rate |
| `yes_lotto_pnl_7d` | rolling 7-day P&L from closed YES lotto positions | Performance check |
| `yes_lotto_kill_active` | 0/1 from `_yes_lotto_kill_active()` | Hard guard state |

Picked up automatically by post-restart gate via existing `ops_metrics` read path.

### Layer 2 — Soft warnings (logged + dashboard-surfaced)

Each ops_monitor cycle (every 15 min) checks thresholds. Tripped warnings emit `log.warning("YES_LOTTO_WARN: ...")`:

| Warning | Threshold |
|---|---|
| `lotto_count_high` | open count > 20 |
| `lotto_exposure_high` | open USD > $150 |
| `lotto_per_city_high` | any city has 3+ open (i.e., cap is being hit) |
| `lotto_cap_skips_burst` | > 5 cap skips in last hour |
| `lotto_cancel_rate_high` | TTL cancels / total posts > 80% in last hour |
| `lotto_pnl_drag` | rolling 7-day P&L < -$100 |

### Layer 3 — Hard guard rails (auto-disable, live-mode only)

If `yes_lotto_open_count > 30` (live only) OR `yes_lotto_open_usd > $300` (live only):
- Emit `log.error("YES_LOTTO_KILL: ...")`
- `_yes_lotto_kill_active(mode='live')` returns True
- **Live** routing falls through to existing rules (live YES lotto reverts to LimitWithEscalation = pre-change behavior)
- **Dry** routing is unaffected — kill switch is scoped to live mode so the dry baseline remains comparable
- Once underlying metrics drop back below thresholds (TTL cancels reduce open count), kill auto-clears

Per-city cap (Layer 1, inside `PassiveLimit.execute`) is also mode-scoped: dry orders count only against dry cap, live orders only against live cap. Each mode independently tops out at 3 open per city.

### Layer 4 — Daily audit script

`scripts/audit_yes_lotto_passive.py` runs daily, writes markdown report. Sections:

1. **Routing audit** — `SELECT algo, COUNT(*) FROM v2_orders WHERE mode='live' AND side='YES' AND price<0.10 AND created_at>'YYYY-MM-DD' GROUP BY algo`. Expected: 100% `passive_limit_yes_lotto`. Any other algo = REGRESSION.
2. **Empty-book regression check** — count of `algo_skip: empty_book` for YES lotto today vs Apr 26 baseline of ~22/day. Expected: drop to near zero.
3. **Per-city distribution** — open count, fill count, avg latency per city.
4. **Fill rate** — filled / placed for YES lotto. Track per city and aggregate.
5. **Adverse selection check** — for matched signals (both dry & live fired), compare live entry_price vs dry entry_price. Live should not be systematically worse.
6. **Cap-fire log** — list of `yes_lotto_per_city_cap` skip events with city/timestamp.
7. **P&L vs baseline** — 7-day rolling YES lotto live P&L; alert if drifting below -$100.
8. **Kill-switch events** — list of any kill-active periods.

Wired into Story 23 daily validator output for visibility in `post_restart_gate`.

## Behavioral Acceptance Checklist

This is the gate for declaring "the change is working." Each item must be checked off before we close the experiment.

| # | Behavior | How to verify | Status |
|---|---|---|---|
| B1 | YES lotto signals route to `passive_limit_yes_lotto` | Audit Section 1 shows 100% | ☐ |
| B2 | Empty-book rejections on YES lotto drop to near zero | Audit Section 2 shows < 5/day | ☐ |
| B3 | Per-city cap (3) prevents 4th simultaneous open in any city | `yes_lotto_per_city_max` ≤ 3 in ops_metrics | ☐ |
| B4 | TTL cancels work — no orders aging > 30 min before cancel | Audit Section 4 shows median age ≈ 15 min | ☐ |
| B5 | Cancel-and-replace works — same signal at +15 min creates new order at new price | Logs show cancel-then-place pattern | ☐ |
| B6 | Hard kill switch fires at 30 open OR $300 USD | Manual seed test, then verify `yes_lotto_kill_active=1` | ☐ |
| B7 | Kill switch falls back cleanly to LimitWithEscalation | While kill active, YES lotto orders show old behavior (`empty_book` rejects return) | ☐ |
| B8 | NO orders unchanged | Daily audit shows NO order counts/algos stable vs baseline | ☐ |
| B9 | YES core/mid/expensive unchanged | Same — verify still routed to LimitWithEscalation | ☐ |
| B10 | At least 5 actual YES lotto fills via passive limits | `yes_lotto_fills_1h` accumulates | ☐ |
| B11 | At least 5 resolved dates with YES lotto live P&L recorded | After 5+ market_dates resolve post-deploy | ☐ |
| B12 | YES lotto live PF improves toward dry baseline (target: ≥ 1.0 on 5+ resolved dates) | Audit Section 7 | ☐ |
| B13 | No adverse selection (live entry_price not systematically worse than dry) | Audit Section 5 shows median delta ≤ 1 tick | ☐ |
| B14 | Per-city cap actually fires at least once (validates safety net works) | Audit Section 6 shows ≥ 1 cap-fire event | ☐ |

When B1-B14 are all checked, the change is declared validated. Until then, the audit script runs daily and the experiment remains under active monitoring.

## Testing Plan

### Regression unit tests — `tests/test_execution_yes_lotto.py`

**Routing — new branch fires when expected**
- `test_select_algo_yes_lotto_low_price_routes_passive`
- `test_select_algo_yes_lotto_empty_book_routes_passive`
- `test_select_algo_yes_lotto_high_edge_still_passive`

**Routing — new branch does NOT fire elsewhere**
- `test_select_algo_no_lotto_unchanged`
- `test_select_algo_yes_core_unchanged`
- `test_select_algo_yes_mid_unchanged`
- `test_select_algo_yes_expensive_unchanged`
- `test_select_algo_iceberg_still_fires_for_large_yes_lotto`
- `test_select_algo_existing_slippage_routing_unchanged` — sweep current routing matrix

**Per-city cap**
- `test_passive_limit_yes_lotto_cap_blocks_at_3`
- `test_passive_limit_yes_lotto_cap_allows_at_2`
- `test_passive_limit_yes_lotto_cap_per_city_isolated`
- `test_passive_limit_yes_lotto_cap_only_counts_live`
- `test_passive_limit_non_lotto_no_cap_check`

**Pricing & TTL**
- `test_passive_limit_yes_lotto_uses_bid_plus_tick_when_bid_exists`
- `test_passive_limit_yes_lotto_uses_signal_price_on_empty_book`
- `test_passive_limit_yes_lotto_ttl_900_not_1800`

**Hard kill switch**
- `test_select_algo_yes_lotto_kill_active_falls_through`
- `test_yes_lotto_kill_triggers_at_count_threshold`
- `test_yes_lotto_kill_triggers_at_usd_threshold`
- `test_yes_lotto_kill_clears_when_metrics_drop`

### E2E tests — `tests/test_e2e_yes_lotto_passive.py`

- `test_yes_lotto_signal_to_order_dry`
- `test_yes_lotto_signal_to_order_live_mock`
- `test_yes_lotto_repost_on_signal_recurrence`
- `test_yes_lotto_no_repost_when_signal_disappears`
- `test_yes_lotto_dry_unchanged_when_live_kill_active`

### Audit script tests — `tests/test_audit_yes_lotto_passive.py`

- `test_audit_routing_section_detects_misroute`
- `test_audit_empty_book_drop_calculation`
- `test_audit_adverse_selection_calculation`
- `test_audit_cap_fire_log`

### Existing test suite

- `tests/test_oms.py`, `tests/test_execution.py`, `tests/test_e2e_*.py` — must pass with zero regressions.

## Rollout Plan

1. **Day 0 (deploy)**:
   - Run all unit + E2E tests, must be green.
   - Deploy with feature working in both dry and live.
   - Verify `select_algo` routing change is live: `grep "passive_limit_yes_lotto" logs/v2_error.log` should show new entries.

2. **Day 1**:
   - Run audit script first time. Section 1 should show 100% routing. Section 2 should show empty_book drop.
   - Check ops_metrics has `yes_lotto_*` fields populating.
   - Confirm B1, B2, B8, B9.

3. **Day 2-5**:
   - Daily audit run. Check fill rate, cancel rate, per-city distribution.
   - Confirm B3, B4, B5, B10.

4. **Day 7+**:
   - 5 resolved dates available. Compute YES lotto live PF.
   - Confirm B11, B12, B13.

5. **Day 14**:
   - Full review against B1-B14 checklist.
   - If all green: declare validated, remove from active monitoring.
   - If any red: triage — adjust thresholds, scope, or roll back.

## Risk Register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Per-city cap too tight, blocks legitimate signals | Medium | Low (fewer fills, no losses) | Cap = 3, plenty of room. Bump to 5 if Section 6 shows frequent cap fires with valid signals. |
| Kill switch flapping | Low | Low | Read fresh metrics on each call, no cached state. Underlying metrics decay naturally as TTL cancels fire. |
| Adverse selection — fills only when others know we're wrong | Medium | Medium | Audit Section 5 measures this. If live entry_price systematically worse than dry, scope down. |
| Repost churn floods exchange API | Low | Low | TTL=900s means each signal causes ≤ 4 cancel/place pairs per hour per bucket. With ≤ 36 concurrent limits, peak ≈ 144 ops/hr — well under any rate limit. |
| Routing change breaks existing algos | Low | High | Regression test sweep covers full routing matrix; E2E tests cover existing flows. |
| Bug in PassiveLimit cap pre-check exhausts DB connections | Low | Medium | Cap query is single SQLite SELECT, < 1ms. Use existing connection pool. |

## Open Questions (None blocking)

None. Design is complete; ready for plan + implementation.

## References

- `/edge-analysis` deep dive 2026-04-26 (live YES dry vs live PF gap analysis)
- `v2/execution.py` (current algos and `select_algo`)
- `v2/oms.py:979-1226` (algo dispatch from OMS)
- `v2/ops_monitor.py` (ops_metrics write path)
- `scripts/audit_yes_tp_sells.py` (audit script template)
- `docs/TODO.md` (operational watch list — daily run row added)
