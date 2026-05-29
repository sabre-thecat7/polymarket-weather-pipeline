"""End-to-end YES TP snapshot fallback flow.

Verifies: fallback activation → WS resumes → realtime takes over.
Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
"""

import os
import sqlite3
import sys
from unittest.mock import patch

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
        pass  # fixture owns lifecycle


@pytest.fixture
def trading_db(tmp_path):
    db_path = tmp_path / "trading.db"
    raw = sqlite3.connect(db_path, check_same_thread=False)
    raw.execute("""CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER,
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
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    # Phase 1: WS feed is silent. Snapshot shows price moved to 0.20.
    async def snapshot_at_020(*args, **kwargs):
        return 0.20

    last_rt_ts = {"TOK_T19": 0.0}
    with patch("v2.exit_monitor.get_conn", return_value=trading_db):
        result = await _snapshot_fallback_sweep_impl(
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
    with patch("v2.exit_monitor.get_conn", return_value=trading_db):
        result2 = await _snapshot_fallback_sweep_impl(
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=snapshot_at_020,
        )
    assert result2["activated"] == 0  # already activated; not stale anymore
    assert result2["stale_count"] == 0

    # Phase 3: simulate realtime update lifting peak to 0.32 (would happen via on_price_update)
    trading_db._conn.execute(
        "UPDATE v2_positions SET trail_peak=0.32 WHERE id=1 AND trail_peak < 0.32"
    )
    trading_db._conn.commit()
    pos2 = trading_db._conn.execute("SELECT trail_peak FROM v2_positions WHERE id=1").fetchone()
    assert abs(pos2[0] - 0.32) < 1e-9


@pytest.mark.asyncio
async def test_no_double_emit_when_realtime_already_activated(trading_db):
    """Realtime activates first; fallback sweep sees tp_activated=1 and emits no duplicate."""
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    # Pre-activate via realtime (simulate)
    trading_db._conn.execute("UPDATE v2_positions SET tp_activated=1, trail_peak=0.20 WHERE id=1")
    trading_db._conn.execute(
        "INSERT INTO v2_tp_events (ts, position_id, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-5 minutes'), 1, 'activation', 'realtime', 'YES')"
    )
    trading_db._conn.commit()

    # Now run fallback with stale token, snapshot at the same 0.20 (no peak improvement)
    async def snapshot(*args):
        return 0.20

    last_rt_ts = {"TOK_T19": 0.0}
    with patch("v2.exit_monitor.get_conn", return_value=trading_db):
        result = await _snapshot_fallback_sweep_impl(
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=snapshot,
        )

    assert result["activated"] == 0  # already activated; no double-emit
    assert result["peaks"] == 0  # peak not improved

    # tp_events still has only one row (no duplicate)
    n_events = trading_db._conn.execute(
        "SELECT COUNT(*) FROM v2_tp_events WHERE position_id=1"
    ).fetchone()[0]
    assert n_events == 1


@pytest.mark.asyncio
async def test_fallback_fixed_tp_submits_tracked_sell_order(trading_db):
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    trading_db._conn.execute(
        "UPDATE v2_positions SET exit_strategy='d0_xgb_yes_lotto_fixed_tp', "
        "tp_activation=3.0, tp_take_pct=0.75, trail_peak=0.08, entry_price=0.08, "
        "cost_basis=5.20, shares=65, order_id=909 WHERE id=1"
    )
    trading_db._conn.commit()
    submitted = []

    async def snapshot_at_trigger(*args):
        return 0.26

    async def executable_bid(position):
        return {"price": 0.25, "source": "mock_book", "reason": None}

    async def submit_exit(position, *, exit_price, take_pct, exit_reason, wait_for_post=False):
        submitted.append((position["id"], position["order_id"], exit_price, take_pct, exit_reason))
        return {"id": 777, "status": "acked", "clob_order_id": "clob-777"}

    with patch("v2.exit_monitor.get_conn", return_value=trading_db):
        result = await _snapshot_fallback_sweep_impl(
            last_rt_ts={"TOK_T19": 0.0},
            now_monotonic=1000.0,
            get_snapshot_price=snapshot_at_trigger,
            get_executable_exit_price=executable_bid,
            submit_exit_order=submit_exit,
        )

    assert result["exit_orders"] == 1
    assert submitted == [(1, 909, 0.26, 0.75, "tp_fixed_harvest")]

    rows = trading_db._conn.execute(
        "SELECT event_type, order_id, exit_reason FROM v2_tp_events ORDER BY id"
    ).fetchall()
    assert ("exit_order", 777, "tp_fixed_harvest") in rows
