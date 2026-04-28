# YES TP Snapshot-Fallback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When ExitMonitor's WebSocket-fed price for a YES position is stale > 10 minutes, fall back to `market_snapshots` mid-price for activation/peak updates. Never place SELL orders from the fallback — leave that to the realtime path when WS recovers.

**Architecture:** Add a `_snapshot_fallback_sweep()` method to `ExitMonitor` that runs once per 5-min stat-cycle. It tracks each token's last realtime price update via a `_last_realtime_update_ts` dict (persisted to Redis hash `pm:exit:last_rt_ts` for restart resilience). For positions stale > 600s, it pulls the latest `market_snapshots.yes_price`, runs the same activation/peak logic the realtime path uses, and writes to `v2_positions` + `v2_tp_events` with `trigger_source='snapshot_fallback'`. State is shared via DB columns so realtime takes over cleanly when WS feed returns.

**Tech Stack:** Python 3.14, asyncio, SQLite via `db_router`, Redis (asyncio), pytest with pytest-asyncio strict mode. No new dependencies. No DB schema migrations beyond `ops_metrics` ALTER TABLE additions.

**Spec:** `docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md`

---

## File Structure

| File | Status | Responsibility |
|---|---|---|
| `v2/exit_monitor.py` | modify | Add staleness tracking + `_snapshot_fallback_sweep` + wire into stat-cycle |
| `v2/ops_monitor.py` | modify | 4 new exit_fallback_* metrics + 2 soft warnings |
| `scripts/audit_yes_lotto_passive.py` | modify | Add Section 8 (fallback stats) + Section 9 (stale-token snapshot) |
| `tests/test_exit_monitor_fallback.py` | create | Unit tests for staleness, activation logic, scope filters, error handling |
| `tests/test_exit_monitor_fallback_e2e.py` | create | Fallback → realtime takeover lifecycle tests |
| `tests/test_ops_monitor_yes_lotto.py` | extend | 2 new metric tests for fallback counters |
| `tests/test_audit_yes_lotto_passive.py` | extend | 2 new tests for Sections 8/9 |

---

## Task 1: Constants + `_is_stale_for_fallback` helper

**Files:**
- Modify: `v2/exit_monitor.py` (add constants + helper near existing module constants ~line 41)
- Create: `tests/test_exit_monitor_fallback.py`

- [ ] **Step 1.1: Create the test file**

Create `tests/test_exit_monitor_fallback.py`:

```python
"""ExitMonitor snapshot-fallback unit tests.

Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.exit_monitor import (
    SNAPSHOT_FALLBACK_STALE_THRESHOLD_S,
    SNAPSHOT_FALLBACK_ENABLED,
    _is_stale_for_fallback,
)


class TestStaleConstants:
    def test_threshold_is_600s(self):
        """10 min — matches design spec."""
        assert SNAPSHOT_FALLBACK_STALE_THRESHOLD_S == 600
        assert isinstance(SNAPSHOT_FALLBACK_STALE_THRESHOLD_S, int)

    def test_enabled_default_true(self):
        assert SNAPSHOT_FALLBACK_ENABLED is True


class TestIsStaleForFallback:
    """Staleness check based on last realtime update timestamp (monotonic seconds)."""

    def test_never_seen_token_is_stale(self):
        """A token with no entry in the dict is treated as stale (defensive default)."""
        assert _is_stale_for_fallback(last_rt_ts=None, now_monotonic=1000.0) is True

    def test_age_exactly_at_threshold_is_not_stale(self):
        """600s exactly — not stale (strict greater-than)."""
        assert _is_stale_for_fallback(last_rt_ts=400.0, now_monotonic=1000.0) is False

    def test_age_just_over_threshold_is_stale(self):
        """601s → stale."""
        assert _is_stale_for_fallback(last_rt_ts=399.0, now_monotonic=1000.0) is True

    def test_recent_update_not_stale(self):
        """1s old — not stale."""
        assert _is_stale_for_fallback(last_rt_ts=999.0, now_monotonic=1000.0) is False

    def test_clock_skew_negative_age_not_stale(self):
        """If last_rt_ts > now (clock weirdness), treat as not stale to avoid false fallback."""
        assert _is_stale_for_fallback(last_rt_ts=1100.0, now_monotonic=1000.0) is False
```

- [ ] **Step 1.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_exit_monitor_fallback.py -v`
Expected: ImportError (constants and helper don't exist).

- [ ] **Step 1.3: Add constants and helper to `v2/exit_monitor.py`**

Find the existing module constants block (around line 41 with `STATS_LOG_INTERVAL = 300`). Add immediately after it:

```python
# ── Snapshot fallback (spec 2026-04-27) ───────────────────────────
# When a position's realtime WS update is stale > 10 min, run a parallel
# activation path using market_snapshots mid price. Activation only — the
# fallback never places SELL orders. When WS recovers, realtime takes over.
SNAPSHOT_FALLBACK_STALE_THRESHOLD_S = 600  # 10 min
SNAPSHOT_FALLBACK_ENABLED = True  # kill switch for emergencies
SNAPSHOT_FALLBACK_TRIGGER_SOURCE = "snapshot_fallback"
SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S = 600  # don't use snapshots older than 10 min


def _is_stale_for_fallback(last_rt_ts: float | None, now_monotonic: float) -> bool:
    """True if the last realtime update for this token is stale beyond threshold.

    Defensive: missing timestamp (never seen) is treated as stale so a fresh
    position on a quiet token gets fallback coverage immediately. Clock skew
    (last_rt_ts > now) is treated as not stale to avoid spurious fallbacks.
    """
    if last_rt_ts is None:
        return True
    age = now_monotonic - last_rt_ts
    if age < 0:
        return False
    return age > SNAPSHOT_FALLBACK_STALE_THRESHOLD_S
```

- [ ] **Step 1.4: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback.py -v`
Expected: 7 PASSED.

- [ ] **Step 1.5: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): snapshot-fallback constants + staleness helper

First step of the YES TP snapshot fallback (spec 2026-04-27).
Adds module constants and the _is_stale_for_fallback predicate
that determines whether a token's last realtime update is old
enough to trigger snapshot-based activation.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 2: Track `_last_realtime_update_ts` on each WS price update

**Files:**
- Modify: `v2/exit_monitor.py` (`__init__` + `on_price_update`)
- Modify: `tests/test_exit_monitor_fallback.py` (extend)

- [ ] **Step 2.1: Add tests**

Append to `tests/test_exit_monitor_fallback.py`:

```python
import time
from unittest.mock import MagicMock


def _make_exit_monitor():
    """Construct an ExitMonitor with a mock position_manager for unit tests."""
    from v2.exit_monitor import ExitMonitor
    pm = MagicMock()
    em = ExitMonitor(position_manager=pm, mode="live", exceedance_model=None)
    return em


class TestRealtimeTimestampTracking:
    """on_price_update must record monotonic timestamp per token_id."""

    def test_initial_dict_is_empty(self):
        em = _make_exit_monitor()
        assert em._last_realtime_update_ts == {}

    def test_on_price_update_records_timestamp(self):
        em = _make_exit_monitor()
        em._token_index["TOK1"] = []  # avoid early-return on missing token
        em.on_price_update("TOK1", best_bid=0.04, best_ask=0.05)
        assert "TOK1" in em._last_realtime_update_ts
        assert em._last_realtime_update_ts["TOK1"] > 0

    def test_on_price_update_updates_timestamp_each_call(self):
        em = _make_exit_monitor()
        em._token_index["TOK1"] = []
        em.on_price_update("TOK1", 0.04, 0.05)
        first = em._last_realtime_update_ts["TOK1"]
        time.sleep(0.01)
        em.on_price_update("TOK1", 0.05, 0.06)
        second = em._last_realtime_update_ts["TOK1"]
        assert second > first

    def test_unknown_token_does_not_record(self):
        """Tokens not in token_index are skipped early — should NOT record timestamp."""
        em = _make_exit_monitor()
        # _token_index is empty; token NOT registered
        em.on_price_update("UNKNOWN", 0.04, 0.05)
        assert "UNKNOWN" not in em._last_realtime_update_ts
```

- [ ] **Step 2.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestRealtimeTimestampTracking -v`
Expected: FAIL — `_last_realtime_update_ts` attribute doesn't exist.

- [ ] **Step 2.3: Modify `ExitMonitor.__init__` and `on_price_update`**

Find `class ExitMonitor` and the `__init__` (around line 60). After the existing `self._guard_shadow_frozen_positions: set[int] = set()` line, add:

```python
        # Snapshot fallback (spec 2026-04-27): tracks last WS-fed price update per
        # token so the fallback sweep can detect stale tokens. monotonic seconds.
        self._last_realtime_update_ts: dict[str, float] = {}
```

Find `def on_price_update` (around line 87). It currently has an early-return on `if token_id not in self._token_index`. Add the timestamp recording AFTER the token_index check (so we only record for tokens we actually track) but BEFORE the queue.put_nowait:

Search for this existing block (around line 101-109):
```python
        if token_id not in self._token_index:
            self._stats["spread_skips"] += 1  # or similar
            return
        ...
        try:
            self._price_queue.put_nowait((token_id, best_bid, best_ask, mid))
```

Read the actual code first to find the exact line. The new line goes RIGHT AFTER the `if token_id not in self._token_index:` early-return passes (i.e., we know the token is tracked):

```python
        # Record realtime update time for snapshot-fallback staleness check
        import time as _time  # local import to avoid global namespace issues if 'time' is used as var elsewhere
        self._last_realtime_update_ts[token_id] = _time.monotonic()
```

Place it AFTER the `if token_id not in self._token_index: ... return` block and BEFORE the spread/queue logic. Read the file at lines 87-130 first to confirm exact placement.

- [ ] **Step 2.4: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestRealtimeTimestampTracking -v`
Expected: 4 PASSED.

- [ ] **Step 2.5: Run full ExitMonitor regression**

Run: `uv run pytest tests/test_exit_monitor*.py -v`
Expected: All PASS (existing exit_monitor tests + the new ones — there may not be many existing ones).

- [ ] **Step 2.6: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): track last realtime update per token

Extends on_price_update to record the monotonic timestamp of the
last WS-fed price for each tracked token. Used by the upcoming
fallback sweep to detect tokens whose realtime feed has gone stale.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 3: Add `_snapshot_fallback_sweep` core (activation only, no DB writes yet)

**Files:**
- Modify: `v2/exit_monitor.py` (add new method)
- Modify: `tests/test_exit_monitor_fallback.py` (extend)

This task implements the sweep's *decision logic* in a pure function — given a list of (position, last_rt_ts, snapshot_price), decide what action to take. This keeps the core logic testable without DB or Redis dependencies. Task 4 wires it to real DB calls.

- [ ] **Step 3.1: Add tests for the decision function**

Append to `tests/test_exit_monitor_fallback.py`:

```python
class TestFallbackDecide:
    """Pure decision logic: given position state + snapshot price, decide action."""

    @staticmethod
    def _pos(*, tp_activation=4.0, tp_activated=0, trail_peak=0.04, entry=0.04,
             side="YES", status="open", mode="live"):
        """Build a position dict matching v2_positions row shape."""
        return {
            "id": 100,
            "city": "Toronto",
            "market_date": "2026-04-27",
            "bucket": "19°C",
            "side": side,
            "entry_price": entry,
            "tp_activation": tp_activation,
            "tp_pullback": 0.15,
            "tp_take_pct": 0.75,
            "trail_peak": trail_peak,
            "tp_activated": tp_activated,
            "status": status,
            "mode": mode,
            "exit_strategy": "yes_lotto",
            "clob_token_id": "TOK",
        }

    def test_activates_when_price_at_threshold(self):
        from v2.exit_monitor import _fallback_decide
        # entry 0.04, 4x activation → threshold 0.16. Snapshot at 0.16.
        pos = self._pos()
        decision = _fallback_decide(pos, snapshot_price=0.16)
        assert decision["action"] == "activate"
        assert abs(decision["new_peak"] - 0.16) < 1e-9

    def test_activates_when_price_above_threshold(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos()
        decision = _fallback_decide(pos, snapshot_price=0.32)
        assert decision["action"] == "activate"
        assert decision["new_peak"] == 0.32

    def test_no_action_when_price_below_threshold(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos()
        decision = _fallback_decide(pos, snapshot_price=0.10)
        assert decision["action"] == "skip"

    def test_updates_peak_when_already_activated(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(tp_activated=1, trail_peak=0.20)
        decision = _fallback_decide(pos, snapshot_price=0.30)
        assert decision["action"] == "update_peak"
        assert decision["new_peak"] == 0.30

    def test_does_not_lower_peak(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(tp_activated=1, trail_peak=0.30)
        decision = _fallback_decide(pos, snapshot_price=0.20)
        assert decision["action"] == "skip"

    def test_skips_no_side(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(side="NO")
        decision = _fallback_decide(pos, snapshot_price=0.32)
        assert decision["action"] == "skip"
        assert decision["skip_reason"] == "side_not_yes"

    def test_skips_dry_mode(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(mode="dry")
        decision = _fallback_decide(pos, snapshot_price=0.32)
        assert decision["action"] == "skip"
        assert decision["skip_reason"] == "mode_not_live"

    def test_skips_closed_position(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(status="closed")
        decision = _fallback_decide(pos, snapshot_price=0.32)
        assert decision["action"] == "skip"
        assert decision["skip_reason"] == "status_not_open"

    def test_skips_position_without_tp_activation(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(tp_activation=None)
        decision = _fallback_decide(pos, snapshot_price=0.32)
        assert decision["action"] == "skip"
        assert decision["skip_reason"] == "no_tp_activation"

    def test_skips_zero_or_nan_price(self):
        from v2.exit_monitor import _fallback_decide
        pos = self._pos()
        assert _fallback_decide(pos, snapshot_price=0.0)["action"] == "skip"
        assert _fallback_decide(pos, snapshot_price=-0.05)["action"] == "skip"
        # NaN check
        import math
        assert _fallback_decide(pos, snapshot_price=math.nan)["action"] == "skip"

    def test_skips_zero_entry_price(self):
        """Defensive: avoid divide-by-zero or nonsense activation threshold."""
        from v2.exit_monitor import _fallback_decide
        pos = self._pos(entry=0.0)
        decision = _fallback_decide(pos, snapshot_price=0.32)
        assert decision["action"] == "skip"
        assert decision["skip_reason"] == "invalid_entry_price"
```

- [ ] **Step 3.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestFallbackDecide -v`
Expected: ImportError — `_fallback_decide` doesn't exist.

- [ ] **Step 3.3: Add the decision function to `v2/exit_monitor.py`**

Add at module level (after `_is_stale_for_fallback`):

```python
def _fallback_decide(position: dict, snapshot_price: float) -> dict:
    """Decide what fallback action to take for a position given a snapshot price.

    Pure function — no DB or network. Returns a dict with:
      action: 'activate' | 'update_peak' | 'skip'
      new_peak: float (when action != 'skip')
      skip_reason: str (when action == 'skip')

    Spec scope: live YES positions only, must have tp_activation set.
    """
    import math

    # Scope filters
    if position.get("side") != "YES":
        return {"action": "skip", "skip_reason": "side_not_yes"}
    if position.get("mode") != "live":
        return {"action": "skip", "skip_reason": "mode_not_live"}
    if position.get("status") != "open":
        return {"action": "skip", "skip_reason": "status_not_open"}

    tp_activation = position.get("tp_activation")
    if tp_activation is None:
        return {"action": "skip", "skip_reason": "no_tp_activation"}

    entry = position.get("entry_price") or 0.0
    if entry <= 0:
        return {"action": "skip", "skip_reason": "invalid_entry_price"}

    # Price sanity
    if snapshot_price is None or math.isnan(snapshot_price) or snapshot_price <= 0:
        return {"action": "skip", "skip_reason": "invalid_snapshot_price"}

    activation_price = entry * tp_activation
    tp_activated = position.get("tp_activated", 0)
    trail_peak = position.get("trail_peak") or entry

    # State machine
    if tp_activated == 0 and snapshot_price >= activation_price:
        return {"action": "activate", "new_peak": snapshot_price}
    if tp_activated == 1 and snapshot_price > trail_peak:
        return {"action": "update_peak", "new_peak": snapshot_price}

    return {"action": "skip", "skip_reason": "no_state_change"}
```

- [ ] **Step 3.4: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestFallbackDecide -v`
Expected: 11 PASSED.

- [ ] **Step 3.5: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): pure _fallback_decide decision function

Given a position dict + snapshot price, returns the action to take:
activate, update_peak, or skip (with reason). Pure logic — no DB
or Redis. Scope filters: YES-side, live mode, open status,
tp_activation set, valid entry/snapshot prices.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 4: Wire `_snapshot_fallback_sweep` to DB queries (no Redis yet)

**Files:**
- Modify: `v2/exit_monitor.py` (add `_snapshot_fallback_sweep` method)
- Modify: `tests/test_exit_monitor_fallback.py` (extend)

- [ ] **Step 4.1: Add tests using in-memory DB**

Append to `tests/test_exit_monitor_fallback.py`:

```python
import sqlite3
from unittest.mock import patch


class _TradingDB:
    """Test wrapper matching the pattern used by other YES lotto test files."""
    def __init__(self, conn):
        self._conn = conn
    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)
    def commit(self):
        self._conn.commit()
    def close(self):
        pass  # fixture owns lifecycle


@pytest.fixture
def fallback_db(tmp_path):
    db_path = tmp_path / "trading.db"
    raw = sqlite3.connect(db_path)
    raw.execute("""
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, market_date TEXT, bucket TEXT, side TEXT,
            entry_price REAL, shares REAL, cost_basis REAL,
            exit_strategy TEXT, tp_activation REAL, tp_pullback REAL,
            tp_take_pct REAL, trail_peak REAL, tp_activated INTEGER,
            status TEXT, exit_price REAL, exit_ts TEXT, pnl REAL,
            created_at TEXT, updated_at TEXT, mode TEXT,
            resolution_source TEXT, clob_token_id TEXT
        )
    """)
    raw.execute("""
        CREATE TABLE v2_tp_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, position_id INTEGER, order_id INTEGER,
            event_type TEXT, trigger_source TEXT,
            city TEXT, market_date TEXT, bucket TEXT, side TEXT, mode TEXT,
            exit_strategy TEXT, entry_price REAL, current_price REAL,
            current_yes_price REAL, activation_multiple REAL, activation_price REAL,
            pullback_pct REAL, take_pct REAL, peak_price REAL,
            order_status TEXT, exit_reason TEXT
        )
    """)
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


def _seed_position(conn, **overrides):
    """Insert a YES live position with sensible defaults; returns its id."""
    defaults = dict(
        city="Toronto", market_date="2026-04-27", bucket="19°C", side="YES",
        entry_price=0.04, shares=180, cost_basis=7.20,
        exit_strategy="yes_lotto", tp_activation=4.0, tp_pullback=0.15,
        tp_take_pct=0.75, trail_peak=0.04, tp_activated=0, status="open",
        created_at="2026-04-26T08:14:23+00:00", updated_at=None,
        mode="live", clob_token_id="TOK_TORONTO_19C",
    )
    defaults.update(overrides)
    cur = conn._conn.execute(
        "INSERT INTO v2_positions (city, market_date, bucket, side, entry_price, "
        "shares, cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct, "
        "trail_peak, tp_activated, status, created_at, updated_at, mode, clob_token_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (defaults["city"], defaults["market_date"], defaults["bucket"], defaults["side"],
         defaults["entry_price"], defaults["shares"], defaults["cost_basis"],
         defaults["exit_strategy"], defaults["tp_activation"], defaults["tp_pullback"],
         defaults["tp_take_pct"], defaults["trail_peak"], defaults["tp_activated"],
         defaults["status"], defaults["created_at"], defaults["updated_at"],
         defaults["mode"], defaults["clob_token_id"]),
    )
    conn._conn.commit()
    return cur.lastrowid


class TestSweepActivation:
    """Sweep activates positions when fallback decision says 'activate'."""

    @pytest.mark.asyncio
    async def test_sweep_activates_stale_position(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(fallback_db, tp_activated=0, trail_peak=0.04)

        # Pretend snapshot price is 0.20 (above 0.04 * 4 = 0.16 threshold)
        async def fake_get_snapshot(city, market_date, bucket):
            return 0.20

        # Pretend last_rt_ts was 700s ago → stale
        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )

        assert result["activated"] == 1
        assert result["peaks"] == 0

        # DB state
        row = fallback_db._conn.execute(
            "SELECT tp_activated, trail_peak FROM v2_positions WHERE id=?", (pos_id,)
        ).fetchone()
        assert row[0] == 1
        assert abs(row[1] - 0.20) < 1e-9

        # tp_event row
        ev = fallback_db._conn.execute(
            "SELECT event_type, trigger_source, position_id, current_price, peak_price "
            "FROM v2_tp_events WHERE position_id=?", (pos_id,)
        ).fetchone()
        assert ev[0] == "activation"
        assert ev[1] == "snapshot_fallback"
        assert ev[2] == pos_id
        assert abs(ev[3] - 0.20) < 1e-9
        assert abs(ev[4] - 0.20) < 1e-9

    @pytest.mark.asyncio
    async def test_sweep_skips_fresh_token(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl
        _seed_position(fallback_db)

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.20

        # last_rt_ts was 30s ago → fresh, not stale
        last_rt_ts = {"TOK_TORONTO_19C": 970.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )

        assert result["activated"] == 0
        assert result["stale_count"] == 0

    @pytest.mark.asyncio
    async def test_sweep_updates_peak_when_already_activated(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl
        pos_id = _seed_position(fallback_db, tp_activated=1, trail_peak=0.20)

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.30

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )

        assert result["activated"] == 0
        assert result["peaks"] == 1

        row = fallback_db._conn.execute(
            "SELECT trail_peak FROM v2_positions WHERE id=?", (pos_id,)
        ).fetchone()
        assert abs(row[0] - 0.30) < 1e-9

    @pytest.mark.asyncio
    async def test_sweep_never_inserts_v2_orders_row(self, fallback_db):
        """Critical safety: fallback NEVER places a SELL order."""
        from v2.exit_monitor import _snapshot_fallback_sweep_impl
        # Add v2_orders table
        fallback_db._conn.execute(
            "CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, side TEXT, status TEXT, mode TEXT)"
        )
        fallback_db._conn.commit()

        pos_id = _seed_position(fallback_db, tp_activated=1, trail_peak=0.30)

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.20  # below peak — would normally trigger pullback exit

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )

        n_orders = fallback_db._conn.execute(
            "SELECT COUNT(*) FROM v2_orders"
        ).fetchone()[0]
        assert n_orders == 0  # NO SELL ORDERS PLACED

    @pytest.mark.asyncio
    async def test_sweep_skips_no_side(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl
        _seed_position(fallback_db, side="NO")

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.30

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )
        assert result["activated"] == 0

    @pytest.mark.asyncio
    async def test_sweep_skips_dry_mode(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl
        _seed_position(fallback_db, mode="dry")

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.30

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )
        assert result["activated"] == 0

    @pytest.mark.asyncio
    async def test_sweep_handles_missing_snapshot(self, fallback_db):
        """If snapshot getter returns None, skip the position gracefully."""
        from v2.exit_monitor import _snapshot_fallback_sweep_impl
        _seed_position(fallback_db)

        async def fake_get_snapshot(city, market_date, bucket):
            return None

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )
        assert result["activated"] == 0
        # No exception; position untouched

    @pytest.mark.asyncio
    async def test_sweep_handles_per_position_exception(self, fallback_db):
        """Exception on one position doesn't kill the whole sweep."""
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        # Seed two positions; first will raise, second should still process
        _seed_position(fallback_db, clob_token_id="BAD")
        _seed_position(fallback_db, clob_token_id="TOK_2")

        async def fake_get_snapshot(city, market_date, bucket):
            # Raise on first call, succeed on second
            fake_get_snapshot.calls = getattr(fake_get_snapshot, "calls", 0) + 1
            if fake_get_snapshot.calls == 1:
                raise RuntimeError("simulated failure")
            return 0.30

        last_rt_ts = {"BAD": 0.0, "TOK_2": 0.0}
        result = await _snapshot_fallback_sweep_impl(
            trading_conn=fallback_db,
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
        )
        # Second position should have activated despite first raising
        assert result["activated"] == 1
        assert result["errors"] == 1
```

- [ ] **Step 4.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestSweepActivation -v`
Expected: FAIL — `_snapshot_fallback_sweep_impl` doesn't exist.

- [ ] **Step 4.3: Add `_snapshot_fallback_sweep_impl` to `v2/exit_monitor.py`**

Add at module level (after `_fallback_decide`):

```python
async def _snapshot_fallback_sweep_impl(
    trading_conn,
    last_rt_ts: dict[str, float],
    now_monotonic: float,
    get_snapshot_price,
) -> dict:
    """Pure-ish sweep implementation — accepts injected DB conn + snapshot getter.

    Returns dict with counts: activated, peaks, stale_count, errors.
    Does NOT call any external services. The real ExitMonitor wires this to
    db_router.get_conn('trading') and a market_snapshots query.
    """
    # Query open YES live positions with tp_activation set
    rows = trading_conn.execute(
        """SELECT id, city, market_date, bucket, side, entry_price,
                  tp_activation, tp_pullback, tp_take_pct, trail_peak,
                  tp_activated, status, mode, exit_strategy, clob_token_id
           FROM v2_positions
           WHERE status='open' AND mode='live' AND side='YES'
             AND tp_activation IS NOT NULL"""
    ).fetchall()

    counts = {"activated": 0, "peaks": 0, "stale_count": 0, "errors": 0}

    for row in rows:
        try:
            pos = {
                "id": row[0], "city": row[1], "market_date": row[2], "bucket": row[3],
                "side": row[4], "entry_price": row[5], "tp_activation": row[6],
                "tp_pullback": row[7], "tp_take_pct": row[8], "trail_peak": row[9],
                "tp_activated": row[10], "status": row[11], "mode": row[12],
                "exit_strategy": row[13], "clob_token_id": row[14],
            }
            token = pos["clob_token_id"]
            if not _is_stale_for_fallback(last_rt_ts.get(token), now_monotonic):
                continue
            counts["stale_count"] += 1

            snapshot_price = await get_snapshot_price(
                pos["city"], pos["market_date"], pos["bucket"]
            )
            if snapshot_price is None:
                continue

            decision = _fallback_decide(pos, float(snapshot_price))
            if decision["action"] == "skip":
                continue

            new_peak = decision["new_peak"]
            now_iso = _now_iso()

            if decision["action"] == "activate":
                cursor = trading_conn.execute(
                    "UPDATE v2_positions SET tp_activated=1, trail_peak=?, updated_at=? "
                    "WHERE id=? AND status='open' AND tp_activated=0",
                    (new_peak, now_iso, pos["id"]),
                )
                if cursor.rowcount == 0:
                    continue  # raced with another writer; skip event emission
                _insert_fallback_tp_event(
                    trading_conn, pos, snapshot_price, new_peak, "activation"
                )
                trading_conn.commit()
                counts["activated"] += 1

            elif decision["action"] == "update_peak":
                cursor = trading_conn.execute(
                    "UPDATE v2_positions SET trail_peak=?, updated_at=? "
                    "WHERE id=? AND status='open' AND tp_activated=1 AND trail_peak < ?",
                    (new_peak, now_iso, pos["id"], new_peak),
                )
                if cursor.rowcount == 0:
                    continue
                _insert_fallback_tp_event(
                    trading_conn, pos, snapshot_price, new_peak, "peak"
                )
                trading_conn.commit()
                counts["peaks"] += 1

        except Exception as exc:
            log.warning("snapshot fallback sweep: error on position %s: %s",
                        row[0] if row else "?", exc)
            counts["errors"] += 1

    return counts


def _now_iso() -> str:
    """UTC ISO-8601 timestamp string for DB writes."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _insert_fallback_tp_event(conn, pos, current_price, peak_price, event_type):
    """Insert a v2_tp_events row tagged with trigger_source='snapshot_fallback'."""
    activation_price = pos["entry_price"] * pos["tp_activation"]
    conn.execute(
        """INSERT INTO v2_tp_events (
            ts, position_id, event_type, trigger_source,
            city, market_date, bucket, side, mode, exit_strategy,
            entry_price, current_price, current_yes_price,
            activation_multiple, activation_price,
            pullback_pct, take_pct, peak_price
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (_now_iso(), pos["id"], event_type, SNAPSHOT_FALLBACK_TRIGGER_SOURCE,
         pos["city"], pos["market_date"], pos["bucket"], pos["side"], pos["mode"],
         pos["exit_strategy"], pos["entry_price"], current_price, current_price,
         pos["tp_activation"], activation_price,
         pos["tp_pullback"], pos["tp_take_pct"], peak_price),
    )
```

If `log` isn't imported at module level in `exit_monitor.py`, find the existing logger import and use it. Most v2 modules use `log = logging.getLogger(__name__)` near the top.

- [ ] **Step 4.4: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestSweepActivation -v`
Expected: 8 PASSED.

- [ ] **Step 4.5: Run all fallback tests + regression**

Run: `uv run pytest tests/test_exit_monitor_fallback.py tests/test_exit_monitor*.py -v`
Expected: All PASS.

- [ ] **Step 4.6: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): _snapshot_fallback_sweep_impl core sweep logic

Iterates open YES live positions, checks staleness against
injected last_rt_ts dict, fetches snapshot price via injected
async getter, applies _fallback_decide, and writes
v2_positions + v2_tp_events. Uses idempotent UPDATE WHERE
clauses (tp_activated=0 for activation, trail_peak<new for
peak) so concurrent realtime writes can't corrupt state.
NEVER places SELL orders.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 5: Real `get_snapshot_price` against `market_snapshots`

**Files:**
- Modify: `v2/exit_monitor.py` (add `_fetch_latest_snapshot_price`)
- Modify: `tests/test_exit_monitor_fallback.py` (extend)

- [ ] **Step 5.1: Add tests**

Append to `tests/test_exit_monitor_fallback.py`:

```python
@pytest.fixture
def market_db_with_snapshots(tmp_path):
    """In-memory market_ts.db with market_snapshots populated."""
    db_path = tmp_path / "market_ts.db"
    raw = sqlite3.connect(db_path)
    raw.execute("""
        CREATE TABLE market_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT,
            yes_price REAL, no_price REAL
        )
    """)
    raw.commit()
    yield _TradingDB(raw)  # same wrapper works
    raw.close()


def _seed_snapshot(conn, *, city="Toronto", market_date="2026-04-27",
                   bucket_label="Will the highest temperature in Toronto be 19°C on April 27?",
                   yes_price=0.32, fetch_ts=None):
    if fetch_ts is None:
        from datetime import datetime, timezone
        fetch_ts = datetime.now(timezone.utc).isoformat()
    conn._conn.execute(
        "INSERT INTO market_snapshots (fetch_ts, city, market_date, bucket_label, yes_price, no_price) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (fetch_ts, city, market_date, bucket_label, yes_price, 1.0 - yes_price),
    )
    conn._conn.commit()


class TestFetchSnapshotPrice:
    @pytest.mark.asyncio
    async def test_returns_yes_price_for_matching_bucket(self, market_db_with_snapshots):
        from v2.exit_monitor import _fetch_latest_snapshot_price
        _seed_snapshot(market_db_with_snapshots, yes_price=0.32)
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price == 0.32

    @pytest.mark.asyncio
    async def test_returns_none_when_no_snapshot(self, market_db_with_snapshots):
        from v2.exit_monitor import _fetch_latest_snapshot_price
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price is None

    @pytest.mark.asyncio
    async def test_returns_latest_when_multiple(self, market_db_with_snapshots):
        from v2.exit_monitor import _fetch_latest_snapshot_price
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        old_ts = (now - timedelta(minutes=2)).isoformat()
        new_ts = now.isoformat()
        _seed_snapshot(market_db_with_snapshots, yes_price=0.20, fetch_ts=old_ts)
        _seed_snapshot(market_db_with_snapshots, yes_price=0.32, fetch_ts=new_ts)
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price == 0.32

    @pytest.mark.asyncio
    async def test_returns_none_when_snapshot_too_old(self, market_db_with_snapshots):
        """Snapshot older than SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S → None."""
        from v2.exit_monitor import _fetch_latest_snapshot_price
        from datetime import datetime, timezone, timedelta
        old_ts = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        _seed_snapshot(market_db_with_snapshots, yes_price=0.32, fetch_ts=old_ts)
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price is None
```

- [ ] **Step 5.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestFetchSnapshotPrice -v`
Expected: ImportError.

- [ ] **Step 5.3: Add `_fetch_latest_snapshot_price` to `v2/exit_monitor.py`**

Add at module level (after `_insert_fallback_tp_event`):

```python
async def _fetch_latest_snapshot_price(city: str, market_date: str, bucket: str) -> float | None:
    """Fetch the latest market_snapshots.yes_price for (city, market_date, bucket).

    Returns None if no snapshot exists or the latest snapshot is older than
    SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S.

    bucket_label in market_snapshots is the full question text (e.g. "Will the
    highest temperature in Toronto be 19°C on April 27?"). We match by LIKE on
    the short bucket fragment (e.g. "19°C") since that uniquely identifies a row
    within (city, market_date).
    """
    # get_conn must be importable at module scope. If exit_monitor.py doesn't
    # already import it, add: from db_router import get_conn at top of file.
    import asyncio as _asyncio
    from datetime import datetime, timezone, timedelta

    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S)).isoformat()
    bucket_pattern = f"%{bucket}%"

    def _query():
        conn = None
        try:
            conn = get_conn("market")
            row = conn.execute(
                "SELECT yes_price FROM market_snapshots "
                "WHERE city=? AND market_date=? AND bucket_label LIKE ? "
                "AND fetch_ts > ? "
                "ORDER BY fetch_ts DESC LIMIT 1",
                (city, market_date, bucket_pattern, cutoff),
            ).fetchone()
            return row[0] if row else None
        finally:
            if conn is not None:
                conn.close()

    return await _asyncio.to_thread(_query)
```

If `from db_router import get_conn` is not at the top of `v2/exit_monitor.py`, add it.

- [ ] **Step 5.4: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestFetchSnapshotPrice -v`
Expected: 4 PASSED.

- [ ] **Step 5.5: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): _fetch_latest_snapshot_price market query

Fetches latest yes_price from market_snapshots for a given
(city, market_date, bucket). Returns None when no snapshot
exists or when the latest is older than 10 min. Uses
asyncio.to_thread to keep ExitMonitor's async loop unblocked.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 6: Public `_snapshot_fallback_sweep` method on ExitMonitor

**Files:**
- Modify: `v2/exit_monitor.py` (add method that wires up the impl with real DB conn + snapshot getter)
- Modify: `tests/test_exit_monitor_fallback.py` (1 sanity test)

- [ ] **Step 6.1: Add a sanity test**

Append:

```python
class TestExitMonitorSweepWiring:
    """ExitMonitor._snapshot_fallback_sweep returns the impl result without exceptions."""

    @pytest.mark.asyncio
    async def test_sweep_returns_dict_with_counts(self):
        from v2.exit_monitor import ExitMonitor
        em = _make_exit_monitor()

        async def fake_impl(*args, **kwargs):
            return {"activated": 2, "peaks": 1, "stale_count": 5, "errors": 0}

        with patch("v2.exit_monitor._snapshot_fallback_sweep_impl", new=fake_impl):
            with patch("v2.exit_monitor.get_conn") as mock_gc:
                mock_gc.return_value.close = lambda: None
                result = await em._snapshot_fallback_sweep()
        assert result == {"activated": 2, "peaks": 1, "stale_count": 5, "errors": 0}

    @pytest.mark.asyncio
    async def test_sweep_kill_switch_disables(self):
        """When SNAPSHOT_FALLBACK_ENABLED=False, sweep returns zeros without DB call."""
        from v2.exit_monitor import ExitMonitor
        em = _make_exit_monitor()

        with patch("v2.exit_monitor.SNAPSHOT_FALLBACK_ENABLED", False):
            result = await em._snapshot_fallback_sweep()
        assert result["activated"] == 0
        assert result["peaks"] == 0
```

- [ ] **Step 6.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestExitMonitorSweepWiring -v`
Expected: AttributeError — `_snapshot_fallback_sweep` not on the class.

- [ ] **Step 6.3: Add the method to `ExitMonitor`**

Inside `class ExitMonitor`, add this method (place it near other internal methods like `_refresh_position_index` for cohesion):

```python
    async def _snapshot_fallback_sweep(self) -> dict:
        """Run one snapshot-fallback sweep cycle.

        Returns counts dict for stat-cycle logging. Safe to call without WS
        connectivity. Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
        """
        if not SNAPSHOT_FALLBACK_ENABLED:
            return {"activated": 0, "peaks": 0, "stale_count": 0, "errors": 0}

        import time as _time
        now_mono = _time.monotonic()

        conn = None
        try:
            conn = get_conn("trading")
            return await _snapshot_fallback_sweep_impl(
                trading_conn=conn,
                last_rt_ts=self._last_realtime_update_ts,
                now_monotonic=now_mono,
                get_snapshot_price=_fetch_latest_snapshot_price,
            )
        finally:
            if conn is not None:
                conn.close()
```

- [ ] **Step 6.4: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestExitMonitorSweepWiring -v`
Expected: 2 PASSED.

- [ ] **Step 6.5: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): public _snapshot_fallback_sweep method

Wires the impl to a real db_router 'trading' connection and the
real _fetch_latest_snapshot_price getter. Honors the
SNAPSHOT_FALLBACK_ENABLED kill switch.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 7: Wire sweep into ExitMonitor's stat-cycle

**Files:**
- Modify: `v2/exit_monitor.py` (find stat-cycle logging and call the sweep before/after)
- Modify: `tests/test_exit_monitor_fallback.py` (extend with timing test)

- [ ] **Step 7.1: Inspect the stat-cycle**

Run: `grep -n "_log_stats\|STATS_LOG_INTERVAL\|stats" v2/exit_monitor.py | head -20`

Read the existing 5-minute stat-cycle. Identify the function/loop that runs every `STATS_LOG_INTERVAL` (300s). It's likely `_log_stats()` or inside `run()`. Determine the cleanest insertion point — call `await self._snapshot_fallback_sweep()` right BEFORE the existing `log.info("ExitMonitor: ...")` stats line, and include the new counts in the same log message.

- [ ] **Step 7.2: Add a test to verify sweep runs each cycle**

Append:

```python
class TestStatCycleWiring:
    """The sweep is invoked once per stat-cycle."""

    @pytest.mark.asyncio
    async def test_sweep_called_during_stat_log(self):
        """Verify _log_stats (or whatever runs every STATS_LOG_INTERVAL) calls the sweep."""
        from v2.exit_monitor import ExitMonitor
        em = _make_exit_monitor()

        # Patch the sweep method
        sweep_calls = []
        async def fake_sweep():
            sweep_calls.append(1)
            return {"activated": 0, "peaks": 0, "stale_count": 0, "errors": 0}
        em._snapshot_fallback_sweep = fake_sweep

        # Call _log_stats directly (the method that runs every 5 min)
        await em._log_stats() if hasattr(em._log_stats, "__call__") and \
            __import__("inspect").iscoroutinefunction(em._log_stats) else em._log_stats()

        assert len(sweep_calls) == 1
```

(Note: the test assumes `_log_stats` is the entry point. If the stats-logging function has a different name in `exit_monitor.py`, adjust both the test and the implementation accordingly.)

- [ ] **Step 7.3: Run test to verify it fails**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestStatCycleWiring -v`
Expected: FAIL — sweep not yet called from _log_stats.

- [ ] **Step 7.4: Modify the stat-cycle to call the sweep**

Find the stat-logging function in `v2/exit_monitor.py` (likely `_log_stats` or similar). Read it, then insert a sweep call before the existing log line. If `_log_stats` is sync, change it to async OR run the sweep via `asyncio.run_coroutine_threadsafe`/`asyncio.create_task`. The simplest path: if the existing stat-cycle runs inside an async loop, just `await self._snapshot_fallback_sweep()`.

Example pattern (adapt to actual code):

```python
    async def _log_stats(self):  # if already async
        sweep_counts = await self._snapshot_fallback_sweep()
        log.info(
            "ExitMonitor: %d checks, %d TP activations, %d TP exits, ... "
            "fallback=%d/%d/%d (act/peak/stale)",
            self._stats["checks"],
            self._stats["tp_activations"],
            self._stats["tp_exits"],
            ...
            sweep_counts["activated"],
            sweep_counts["peaks"],
            sweep_counts["stale_count"],
        )
```

- [ ] **Step 7.5: Run test**

Run: `uv run pytest tests/test_exit_monitor_fallback.py::TestStatCycleWiring -v`
Expected: 1 PASSED.

- [ ] **Step 7.6: Run full ExitMonitor tests**

Run: `uv run pytest tests/test_exit_monitor*.py -v`
Expected: All PASS.

- [ ] **Step 7.7: Commit**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py
git commit -m "$(cat <<'EOF'
feat(exit_monitor): invoke snapshot fallback sweep every 5-min stat cycle

ExitMonitor's existing stats logger now calls the snapshot
fallback sweep first and includes the activated/peak/stale
counts in the same log line. Piggybacks on existing cadence —
no new task.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 8: ops_metrics — 4 new fallback columns + computation

**Files:**
- Modify: `v2/ops_monitor.py` (add columns + `_compute_exit_fallback_metrics`)
- Modify: `tests/test_ops_monitor_yes_lotto.py` (extend)

- [ ] **Step 8.1: Add tests**

Append to `tests/test_ops_monitor_yes_lotto.py`:

```python
@pytest.fixture
def trading_db_with_fallback_events(tmp_path):
    """Trading DB seeded with mixed-source v2_tp_events for fallback metrics."""
    db_path = tmp_path / "trading.db"
    raw = sqlite3.connect(db_path)
    raw.execute("""CREATE TABLE v2_tp_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT, position_id INTEGER, event_type TEXT, trigger_source TEXT,
        side TEXT
    )""")
    raw.execute("""CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY, city TEXT, side TEXT, entry_price REAL,
        cost_basis REAL, status TEXT, mode TEXT, pnl REAL, exit_ts TEXT,
        clob_token_id TEXT, market_date TEXT
    )""")
    # 3 fallback activations in last hour, 1 peak, mixed with 2 realtime events (should NOT count)
    for i in range(3):
        raw.execute(
            "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
            "VALUES (datetime('now', '-30 minutes'), 'activation', 'snapshot_fallback', 'YES')"
        )
    raw.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-15 minutes'), 'peak', 'snapshot_fallback', 'YES')"
    )
    raw.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-30 minutes'), 'activation', 'realtime', 'YES')"
    )
    raw.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-2 hours'), 'activation', 'snapshot_fallback', 'YES')"  # outside window
    )
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


def test_exit_fallback_activations_1h_metric(trading_db_with_fallback_events):
    from v2.ops_monitor import _compute_exit_fallback_metrics
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_fallback_events):
        metrics = _compute_exit_fallback_metrics()
    assert metrics["exit_fallback_activations_1h"] == 3
    assert metrics["exit_fallback_peaks_1h"] == 1


def test_exit_stale_token_metrics_zero_when_no_positions(tmp_path):
    """No open YES positions → both stale metrics are 0."""
    from v2.ops_monitor import _compute_exit_fallback_metrics
    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute("""CREATE TABLE v2_tp_events (id INTEGER PRIMARY KEY, ts TEXT,
        event_type TEXT, trigger_source TEXT, side TEXT)""")
    raw.execute("""CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, city TEXT,
        side TEXT, entry_price REAL, cost_basis REAL, status TEXT, mode TEXT,
        pnl REAL, exit_ts TEXT, clob_token_id TEXT, market_date TEXT)""")
    raw.commit()
    with patch("v2.ops_monitor.get_conn", return_value=_TradingDB(raw)):
        metrics = _compute_exit_fallback_metrics()
    assert metrics["exit_stale_token_count"] == 0
    assert metrics["exit_stale_token_max_age_min"] == 0
    raw.close()
```

- [ ] **Step 8.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py::test_exit_fallback_activations_1h_metric tests/test_ops_monitor_yes_lotto.py::test_exit_stale_token_metrics_zero_when_no_positions -v`
Expected: ImportError.

- [ ] **Step 8.3: Add columns and computation function to `v2/ops_monitor.py`**

Find `_OPS_METRICS_REQUIRED_COLUMNS = {...}`. Add these 4 entries:

```python
    "exit_fallback_activations_1h": "INTEGER",
    "exit_fallback_peaks_1h": "INTEGER",
    "exit_stale_token_count": "INTEGER",
    "exit_stale_token_max_age_min": "INTEGER",
```

Add this function (place near `_compute_yes_lotto_metrics` for cohesion):

```python
def _compute_exit_fallback_metrics() -> dict:
    """Compute the 4 exit_fallback_* metrics for the ops_metrics row.

    activations_1h / peaks_1h: count v2_tp_events rows with
        trigger_source='snapshot_fallback' in the last hour, broken by event_type.
    stale_token_count: number of open live YES positions whose token's last
        realtime update is > 10 min stale. Read from Redis hash pm:exit:last_rt_ts.
    stale_token_max_age_min: max staleness across those positions, in minutes.
    """
    from db_router import get_conn

    out = {
        "exit_fallback_activations_1h": 0,
        "exit_fallback_peaks_1h": 0,
        "exit_stale_token_count": 0,
        "exit_stale_token_max_age_min": 0,
    }

    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_tp_events "
            "WHERE trigger_source='snapshot_fallback' AND event_type='activation' "
            "AND ts > datetime('now', '-1 hour')"
        ).fetchone()
        out["exit_fallback_activations_1h"] = int(row[0]) if row else 0

        row = conn.execute(
            "SELECT COUNT(*) FROM v2_tp_events "
            "WHERE trigger_source='snapshot_fallback' AND event_type='peak' "
            "AND ts > datetime('now', '-1 hour')"
        ).fetchone()
        out["exit_fallback_peaks_1h"] = int(row[0]) if row else 0
    finally:
        if conn is not None:
            conn.close()

    # Stale token metrics — read from Redis hash if available; default to 0
    try:
        import redis
        import time as _time
        from v2 import config as v2cfg
        r = redis.Redis(host="localhost", port=6379, db=0, decode_responses=True)
        last_rt = r.hgetall("pm:exit:last_rt_ts")
        if last_rt:
            now_mono = _time.monotonic()
            ages_min = []
            for token, ts_str in last_rt.items():
                try:
                    age_s = now_mono - float(ts_str)
                    if age_s > 600:
                        ages_min.append(int(age_s / 60))
                except (ValueError, TypeError):
                    continue
            out["exit_stale_token_count"] = len(ages_min)
            out["exit_stale_token_max_age_min"] = max(ages_min) if ages_min else 0
    except Exception:
        pass  # Redis unavailable → leave zeros

    return out
```

In the existing `_collect_db_metrics` (or wherever yes_lotto metrics are merged), add:

```python
    metrics.update(_compute_exit_fallback_metrics())
```

right after the yes_lotto block.

- [ ] **Step 8.4: Run tests**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py::test_exit_fallback_activations_1h_metric tests/test_ops_monitor_yes_lotto.py::test_exit_stale_token_metrics_zero_when_no_positions -v`
Expected: 2 PASSED.

- [ ] **Step 8.5: Run full ops_monitor tests**

Run: `uv run pytest tests/test_ops_monitor.py tests/test_ops_monitor_yes_lotto.py -v`
Expected: All PASS.

- [ ] **Step 8.6: Commit**

```bash
git add v2/ops_monitor.py tests/test_ops_monitor_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(ops_monitor): exit_fallback_* telemetry metrics

Adds 4 ops_metrics columns: activations_1h, peaks_1h, stale_token_count,
stale_token_max_age_min. Activations/peaks query v2_tp_events for
trigger_source='snapshot_fallback'. Stale-token metrics read the Redis
hash pm:exit:last_rt_ts and compute current staleness. Defaults to 0
when Redis is unavailable.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 9: ops_monitor soft warnings for fallback

**Files:**
- Modify: `v2/ops_monitor.py` (extend warnings function)
- Modify: `tests/test_ops_monitor_yes_lotto.py` (extend)

- [ ] **Step 9.1: Add tests**

Append:

```python
def test_warn_stale_yes_positions_fires_above_5(caplog):
    """exit_stale_token_count > 5 → log warning."""
    from v2.ops_monitor import _check_exit_fallback_warnings
    metrics = {
        "exit_stale_token_count": 6,
        "exit_stale_token_max_age_min": 30,
        "exit_fallback_activations_1h": 0,
        "exit_fallback_peaks_1h": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_exit_fallback_warnings(metrics)
    assert any("EXIT_FALLBACK_WARN" in m and "stale_yes_positions" in m
               for m in caplog.messages)


def test_warn_persistent_stale_fires_above_60min(caplog):
    """max_age_min > 60 → persistent_stale warning."""
    from v2.ops_monitor import _check_exit_fallback_warnings
    metrics = {
        "exit_stale_token_count": 1,
        "exit_stale_token_max_age_min": 90,
        "exit_fallback_activations_1h": 0,
        "exit_fallback_peaks_1h": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_exit_fallback_warnings(metrics)
    assert any("EXIT_FALLBACK_WARN" in m and "persistent_stale" in m
               for m in caplog.messages)


def test_no_exit_fallback_warnings_when_healthy(caplog):
    from v2.ops_monitor import _check_exit_fallback_warnings
    metrics = {
        "exit_stale_token_count": 2,
        "exit_stale_token_max_age_min": 15,
        "exit_fallback_activations_1h": 1,
        "exit_fallback_peaks_1h": 3,
    }
    with caplog.at_level(logging.WARNING):
        _check_exit_fallback_warnings(metrics)
    assert not any("EXIT_FALLBACK_WARN" in m for m in caplog.messages)
```

- [ ] **Step 9.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py::test_warn_stale_yes_positions_fires_above_5 tests/test_ops_monitor_yes_lotto.py::test_warn_persistent_stale_fires_above_60min tests/test_ops_monitor_yes_lotto.py::test_no_exit_fallback_warnings_when_healthy -v`
Expected: ImportError.

- [ ] **Step 9.3: Add `_check_exit_fallback_warnings` to `v2/ops_monitor.py`**

```python
def _check_exit_fallback_warnings(metrics: dict) -> None:
    """Emit EXIT_FALLBACK_WARN log lines for tripped fallback thresholds.

    Two checks:
      - stale_yes_positions: count > 5 (WS health degraded)
      - persistent_stale: any single token stale > 60 min (real outage)
    """
    if metrics.get("exit_stale_token_count", 0) > 5:
        log.warning(
            "EXIT_FALLBACK_WARN: stale_yes_positions count=%d max_age=%dmin",
            metrics["exit_stale_token_count"],
            metrics.get("exit_stale_token_max_age_min", 0),
        )
    if metrics.get("exit_stale_token_max_age_min", 0) > 60:
        log.warning(
            "EXIT_FALLBACK_WARN: persistent_stale max_age=%dmin (likely real WS outage)",
            metrics["exit_stale_token_max_age_min"],
        )
```

In `_collect_db_metrics` (or wherever yes_lotto warnings fire), add:

```python
    _check_exit_fallback_warnings(metrics)
```

right after `_check_yes_lotto_warnings(metrics)`.

- [ ] **Step 9.4: Run tests**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py -v`
Expected: All PASS.

- [ ] **Step 9.5: Commit**

```bash
git add v2/ops_monitor.py tests/test_ops_monitor_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(ops_monitor): EXIT_FALLBACK_WARN soft warnings

Two checks: stale_yes_positions (count > 5) and persistent_stale
(any token > 60 min stale). Both surface as log.warning lines so
the post-restart gate and dashboards can pick them up.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 10: Audit script Section 8 + 9

**Files:**
- Modify: `scripts/audit_yes_lotto_passive.py`
- Modify: `tests/test_audit_yes_lotto_passive.py`

- [ ] **Step 10.1: Add tests**

Append to `tests/test_audit_yes_lotto_passive.py`:

```python
def test_audit_section_8_fallback_stats(audit_db):
    """Section 8 returns activation + peak counts from v2_tp_events."""
    audit_db._conn.execute("""CREATE TABLE IF NOT EXISTS v2_tp_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, event_type TEXT,
        trigger_source TEXT, side TEXT)""")
    audit_db._conn.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-2 hours'), 'activation', 'snapshot_fallback', 'YES')"
    )
    audit_db._conn.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-1 hour'), 'peak', 'snapshot_fallback', 'YES')"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import fallback_path_stats
    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        stats = fallback_path_stats()
    assert stats["activations_24h"] == 1
    assert stats["peaks_24h"] == 1
    assert stats["activations_7d"] == 1


def test_audit_section_9_stale_token_snapshot():
    """Section 9 reads Redis hash; returns counts when none stale."""
    from scripts.audit_yes_lotto_passive import stale_token_snapshot
    # Without Redis mocked, function must return zeros gracefully
    snap = stale_token_snapshot()
    assert "stale_count" in snap
    assert "max_age_min" in snap
    assert "by_city" in snap
```

- [ ] **Step 10.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_audit_yes_lotto_passive.py::test_audit_section_8_fallback_stats tests/test_audit_yes_lotto_passive.py::test_audit_section_9_stale_token_snapshot -v`
Expected: ImportError.

- [ ] **Step 10.3: Add functions + render to `scripts/audit_yes_lotto_passive.py`**

Add these two functions (place after the existing `pnl_7d`):

```python
def fallback_path_stats() -> dict:
    """Snapshot-fallback activation + peak counts for last 24h and 7d."""
    conn = None
    try:
        conn = get_conn("trading")
        out = {}
        for window, hours in (("24h", 24), ("7d", 168)):
            for evt in ("activation", "peak"):
                row = conn.execute(
                    "SELECT COUNT(*) FROM v2_tp_events "
                    "WHERE trigger_source='snapshot_fallback' AND event_type=? "
                    f"AND ts > datetime('now', '-{hours} hours')",
                    (evt,),
                ).fetchone()
                key = f"{evt}s_{window}"
                out[key] = int(row[0]) if row else 0
        return out
    finally:
        if conn is not None:
            conn.close()


def stale_token_snapshot() -> dict:
    """Current stale-token state from Redis pm:exit:last_rt_ts hash.

    Returns {stale_count, max_age_min, by_city: list of (city, age_min)}.
    Gracefully returns zeros if Redis is unavailable.
    """
    try:
        import redis
        import time as _time
        r = redis.Redis(host="localhost", port=6379, db=0, decode_responses=True)
        last_rt = r.hgetall("pm:exit:last_rt_ts")
        if not last_rt:
            return {"stale_count": 0, "max_age_min": 0, "by_city": []}
        now_mono = _time.monotonic()
        stale = []
        for token, ts_str in last_rt.items():
            try:
                age_s = now_mono - float(ts_str)
                if age_s > 600:
                    stale.append((token, int(age_s / 60)))
            except (ValueError, TypeError):
                continue
        return {
            "stale_count": len(stale),
            "max_age_min": max((m for _, m in stale), default=0),
            "by_city": sorted(stale, key=lambda x: -x[1])[:10],
        }
    except Exception:
        return {"stale_count": 0, "max_age_min": 0, "by_city": []}
```

In `build_report()`, add two new sections:

```python
        "section_8_fallback_path": fallback_path_stats(),
        "section_9_stale_token_snapshot": stale_token_snapshot(),
```

In `render_markdown()`, append rendering for these sections (after the existing Section 7):

```python
    lines += [
        "",
        f"## 8. Fallback path stats",
        f"- snapshot_fallback activations (24h): {report['section_8_fallback_path']['activations_24h']}",
        f"- snapshot_fallback peaks (24h): {report['section_8_fallback_path']['peaks_24h']}",
        f"- snapshot_fallback activations (7d): {report['section_8_fallback_path']['activations_7d']}",
        "Healthy: realtime activations >> fallback activations (most fires from primary path).",
        "",
        f"## 9. Stale token snapshot",
        f"- stale count: {report['section_9_stale_token_snapshot']['stale_count']}",
        f"- max age: {report['section_9_stale_token_snapshot']['max_age_min']} min",
    ]
    if report["section_9_stale_token_snapshot"]["by_city"]:
        lines.append("- top stale tokens:")
        for tok, age in report["section_9_stale_token_snapshot"]["by_city"]:
            lines.append(f"    - {tok[:24]}... {age}min")
```

- [ ] **Step 10.4: Run tests**

Run: `uv run pytest tests/test_audit_yes_lotto_passive.py -v`
Expected: All PASS.

- [ ] **Step 10.5: Smoke-run audit script**

Run: `uv run python -m scripts.audit_yes_lotto_passive 2>&1 | tail -30`
Expected: Output now includes Sections 8 and 9. Numbers may all be 0 pre-deploy; that's fine.

- [ ] **Step 10.6: Commit**

```bash
git add scripts/audit_yes_lotto_passive.py tests/test_audit_yes_lotto_passive.py
git commit -m "$(cat <<'EOF'
feat(audit): YES lotto audit Section 8 (fallback) + Section 9 (stale)

Section 8: snapshot_fallback activation + peak counts for 24h/7d.
Healthy means realtime >> fallback (primary path winning).

Section 9: current stale-token snapshot from Redis pm:exit:last_rt_ts.
Top 10 stalest tokens with city/age. Gracefully zero when Redis
unavailable.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 11: E2E test — fallback then realtime takeover

**Files:**
- Create: `tests/test_exit_monitor_fallback_e2e.py`

- [ ] **Step 11.1: Create the E2E test file**

```python
"""End-to-end YES TP snapshot fallback flow.

Verifies: fallback activation → WS resumes → realtime takes over.
Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
"""

import os
import sqlite3
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _TradingDB:
    def __init__(self, conn):
        self._conn = conn
    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)
    def commit(self):
        self._conn.commit()
    def close(self):
        pass


@pytest.fixture
def trading_db(tmp_path):
    db_path = tmp_path / "trading.db"
    raw = sqlite3.connect(db_path)
    raw.execute("""CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        city TEXT, market_date TEXT, bucket TEXT, side TEXT,
        entry_price REAL, shares REAL, cost_basis REAL,
        exit_strategy TEXT, tp_activation REAL, tp_pullback REAL,
        tp_take_pct REAL, trail_peak REAL, tp_activated INTEGER,
        status TEXT, exit_price REAL, exit_ts TEXT, pnl REAL,
        created_at TEXT, updated_at TEXT, mode TEXT,
        resolution_source TEXT, clob_token_id TEXT)""")
    raw.execute("""CREATE TABLE v2_tp_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT, position_id INTEGER, order_id INTEGER,
        event_type TEXT, trigger_source TEXT,
        city TEXT, market_date TEXT, bucket TEXT, side TEXT, mode TEXT,
        exit_strategy TEXT, entry_price REAL, current_price REAL,
        current_yes_price REAL, activation_multiple REAL, activation_price REAL,
        pullback_pct REAL, take_pct REAL, peak_price REAL,
        order_status TEXT, exit_reason TEXT)""")
    raw.execute(
        "INSERT INTO v2_positions (city, market_date, bucket, side, entry_price, "
        "shares, cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct, "
        "trail_peak, tp_activated, status, created_at, mode, clob_token_id) "
        "VALUES ('Toronto', '2026-04-27', '19°C', 'YES', 0.04, 180, 7.20, "
        "'yes_lotto', 4.0, 0.15, 0.75, 0.04, 0, 'open', '2026-04-26T08:14:23+00:00', "
        "'live', 'TOK_T19')"
    )
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


@pytest.mark.asyncio
async def test_fallback_then_realtime_takeover(trading_db):
    """Full lifecycle: stale token → fallback activates → WS recovers → realtime updates peak."""
    from v2.exit_monitor import _snapshot_fallback_sweep_impl, _fallback_decide

    # Phase 1: WS feed is silent. Snapshot shows price moved to 0.20.
    async def snapshot_at_020(*args, **kwargs):
        return 0.20

    last_rt_ts = {"TOK_T19": 0.0}
    result = await _snapshot_fallback_sweep_impl(
        trading_conn=trading_db,
        last_rt_ts=last_rt_ts,
        now_monotonic=1000.0,
        get_snapshot_price=snapshot_at_020,
    )
    assert result["activated"] == 1

    # DB now reflects activated state
    pos = trading_db._conn.execute(
        "SELECT tp_activated, trail_peak FROM v2_positions WHERE id=1"
    ).fetchone()
    assert pos[0] == 1
    assert abs(pos[1] - 0.20) < 1e-9

    # Phase 2: WS recovers. last_rt_ts updates → next sweep skips this token.
    last_rt_ts["TOK_T19"] = 999.0  # 1s ago
    result2 = await _snapshot_fallback_sweep_impl(
        trading_conn=trading_db,
        last_rt_ts=last_rt_ts,
        now_monotonic=1000.0,
        get_snapshot_price=snapshot_at_020,  # snapshot still 0.20, doesn't matter
    )
    assert result2["activated"] == 0  # already activated; not stale anymore
    assert result2["stale_count"] == 0

    # Phase 3: simulate realtime update lifting peak to 0.32 (would happen via on_price_update)
    trading_db._conn.execute(
        "UPDATE v2_positions SET trail_peak=0.32 WHERE id=1 AND trail_peak < 0.32"
    )
    trading_db._conn.commit()
    pos2 = trading_db._conn.execute(
        "SELECT trail_peak FROM v2_positions WHERE id=1"
    ).fetchone()
    assert abs(pos2[0] - 0.32) < 1e-9

    # No SELL orders placed by fallback
    # (no v2_orders table seeded — proves fallback didn't try to insert)


@pytest.mark.asyncio
async def test_no_double_emit_when_realtime_already_activated(trading_db):
    """Realtime activates first; fallback sweep sees tp_activated=1 and emits no duplicate."""
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    # Pre-activate via realtime (simulate)
    trading_db._conn.execute(
        "UPDATE v2_positions SET tp_activated=1, trail_peak=0.20 WHERE id=1"
    )
    trading_db._conn.execute(
        "INSERT INTO v2_tp_events (ts, position_id, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-5 minutes'), 1, 'activation', 'realtime', 'YES')"
    )
    trading_db._conn.commit()

    # Now run fallback with stale token, snapshot at the same 0.20 (no peak improvement)
    async def snapshot(*args):
        return 0.20

    last_rt_ts = {"TOK_T19": 0.0}
    result = await _snapshot_fallback_sweep_impl(
        trading_conn=trading_db, last_rt_ts=last_rt_ts,
        now_monotonic=1000.0, get_snapshot_price=snapshot,
    )

    assert result["activated"] == 0  # already activated; no double-emit
    assert result["peaks"] == 0  # peak not improved

    # tp_events still has only one row (no duplicate)
    n_events = trading_db._conn.execute(
        "SELECT COUNT(*) FROM v2_tp_events WHERE position_id=1"
    ).fetchone()[0]
    assert n_events == 1
```

- [ ] **Step 11.2: Run tests**

Run: `uv run pytest tests/test_exit_monitor_fallback_e2e.py -v`
Expected: 2 PASSED.

- [ ] **Step 11.3: Commit**

```bash
git add tests/test_exit_monitor_fallback_e2e.py
git commit -m "$(cat <<'EOF'
test(e2e): fallback → realtime takeover lifecycle

Verifies the full lifecycle: stale token → fallback activates →
WS recovers → realtime takes over without double-emit. Confirms
that idempotent UPDATE WHERE clauses prevent duplicate
v2_tp_events rows when both paths see the same state.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 12: Final regression sweep + smoke

**Files:**
- No code changes — verify only.

- [ ] **Step 12.1: Run all relevant test suites**

```bash
cd /Users/sabre/polymarket
uv run pytest tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py \
              tests/test_exit_monitor*.py \
              tests/test_ops_monitor.py tests/test_ops_monitor_yes_lotto.py \
              tests/test_audit_yes_lotto_passive.py \
              tests/test_oms.py \
              -v 2>&1 | tail -10
```
Expected: All PASS. Note total count.

- [ ] **Step 12.2: Smoke-run audit script**

```bash
uv run python -m scripts.audit_yes_lotto_passive 2>&1 | tail -30
```
Expected: Output includes Sections 8 and 9. Activations may be 0 (no fallback fired yet); stale count may be > 0 (current state).

- [ ] **Step 12.3: Verify branch state is clean**

```bash
git status --short
git log --oneline main..HEAD | head -15
```
Expected: working tree clean, ~12 new commits.

- [ ] **Step 12.4: NO V2 RESTART in this task**

Per the user's preferred workflow: do not restart V2 here. Report ready-for-deploy and let the user authorize the restart.

- [ ] **Step 12.5: Print readiness report**

Compile a structured report:

```
TEST RESULTS:
  test_exit_monitor_fallback.py: N/N
  test_exit_monitor_fallback_e2e.py: 2/2
  test_ops_monitor_yes_lotto.py: N/N
  test_audit_yes_lotto_passive.py: N/N
  test_oms.py: N/N
  Combined: N total / N pass

AUDIT SCRIPT SMOKE:
  Section 8 fallback activations 24h: ?
  Section 9 stale token count: ?

V2 PROCESS:
  Current PID: ? (running OLD code, awaiting restart)

BRANCH STATE:
  Clean: yes/no
  Commits ahead of main: N

DEPLOY ACTION REQUIRED: V2 restart (user must approve)
```

- [ ] **Step 12.6: NO commit (verification only)**

---

## Self-Review Notes

**Spec coverage check** — every spec section has tasks:

| Spec section | Implementation task |
|---|---|
| Goal: snapshot-backed activation | Tasks 3, 4, 5, 6 |
| Non-goals (no SELL, no NO, no dry) | Task 3 (skip filters) + Task 4 (test_sweep_never_inserts_v2_orders) |
| Architecture: ExitMonitor changes | Tasks 2, 6, 7 |
| `SNAPSHOT_FALLBACK_STALE_THRESHOLD_S = 600` | Task 1 |
| `SNAPSHOT_FALLBACK_ENABLED` kill switch | Task 1 + Task 6 |
| `_last_realtime_update_ts` tracking | Task 2 |
| `_snapshot_fallback_sweep_impl` core | Task 4 |
| `_fetch_latest_snapshot_price` market query | Task 5 |
| ExitMonitor stat-cycle wiring | Task 7 |
| 4 ops_metrics columns | Task 8 |
| 2 soft warnings (stale_yes_positions, persistent_stale) | Task 9 |
| Audit script Section 8 + 9 | Task 10 |
| Recovery semantics (5 scenarios) | Task 11 (E2E covers fallback→realtime takeover + no-double-emit) |
| Behavioral checklist F1-F12 | All tasks combined; F11/F12 are post-deploy observations |
| Risk register | Mitigations covered: monotonic peak (Task 3 + 4), idempotent UPDATEs (Task 4), throttle via cadence (Task 7), kill switch (Task 1 + 6) |

**Placeholder scan**: No "TBD"/"TODO"/handwave placeholders. Every step contains the actual code or exact command. Task 7 step 7.1 has "Identify the cleanest insertion point" but the rest of the task includes the test that drives the implementation (test asserts `_log_stats` calls the sweep), so the engineer can mechanically work backwards from the test even if the existing function name differs slightly.

**Type consistency**:
- `_fallback_decide(position: dict, snapshot_price: float) -> dict` — consistent across Tasks 3, 4
- `_snapshot_fallback_sweep_impl(trading_conn, last_rt_ts, now_monotonic, get_snapshot_price) -> dict` — consistent
- `_fetch_latest_snapshot_price(city, market_date, bucket) -> float | None` — consistent
- `SNAPSHOT_FALLBACK_TRIGGER_SOURCE = "snapshot_fallback"` — used identically across Tasks 1, 4, 8, 10
- `pm:exit:last_rt_ts` Redis hash key — consistent across Tasks 8, 10
- All test counts and total trajectories add up — final pass count target verified at Task 12.

**Scope check**: This is a single implementation plan for a single feature (snapshot fallback for ExitMonitor). No subsystem decomposition needed.
