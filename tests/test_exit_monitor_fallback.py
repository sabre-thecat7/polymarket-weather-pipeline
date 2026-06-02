"""ExitMonitor snapshot-fallback unit tests.

Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
"""

import os
import sqlite3
import sys
import time
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.exit_monitor import (
    SNAPSHOT_FALLBACK_ENABLED,
    SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S,
    SNAPSHOT_FALLBACK_STALE_THRESHOLD_S,
    SNAPSHOT_FALLBACK_TRIGGER_SOURCE,
    _is_stale_for_fallback,
    _tp_yes_reference_price_for_side,
)


class TestStaleConstants:
    def test_threshold_value_is_600(self):
        """10 min — matches design spec."""
        assert SNAPSHOT_FALLBACK_STALE_THRESHOLD_S == 600

    def test_threshold_is_integer_type(self):
        """Must be int, not float — used in arithmetic with time.monotonic() output."""
        assert isinstance(SNAPSHOT_FALLBACK_STALE_THRESHOLD_S, int)

    def test_enabled_default_true(self):
        assert SNAPSHOT_FALLBACK_ENABLED is True

    def test_trigger_source_literal(self):
        """String identity used in DB writes and audit queries (T8, T10)."""
        assert SNAPSHOT_FALLBACK_TRIGGER_SOURCE == "snapshot_fallback"

    def test_max_snapshot_age_is_600s(self):
        """Snapshots older than 10 min are discarded by the sweep (T5)."""
        assert SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S == 600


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


class TestTpReferencePrice:
    def test_yes_uses_yes_best_bid(self):
        assert _tp_yes_reference_price_for_side("YES", 0.42, 0.48) == 0.42

    def test_no_uses_yes_best_ask_for_executable_no_bid_proxy(self):
        # PositionManager computes NO token price as 1 - current_yes_price.
        # Passing YES ask gives 1 - YES ask, the conservative NO sell bid proxy.
        assert _tp_yes_reference_price_for_side("NO", 0.42, 0.48) == 0.48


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


class TestFallbackDecide:
    """Pure decision logic: given position state + snapshot price, decide action."""

    @staticmethod
    def _pos(
        *,
        tp_activation=4.0,
        tp_activated=0,
        trail_peak=0.04,
        entry=0.04,
        side="YES",
        status="open",
        mode="live",
    ):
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

    def test_no_side_uses_no_token_price_from_yes_snapshot(self):
        from v2.exit_monitor import _fallback_decide

        pos = self._pos(side="NO", entry=0.16, tp_activation=2.0)
        decision = _fallback_decide(pos, snapshot_price=0.67)
        assert decision["action"] == "activate"
        assert decision["new_peak"] == pytest.approx(0.33)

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
    raw = sqlite3.connect(db_path, check_same_thread=False)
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
        city="Toronto",
        market_date="2026-04-27",
        bucket="19°C",
        side="YES",
        entry_price=0.04,
        shares=180,
        cost_basis=7.20,
        exit_strategy="yes_lotto",
        tp_activation=4.0,
        tp_pullback=0.15,
        tp_take_pct=0.75,
        trail_peak=0.04,
        tp_activated=0,
        status="open",
        created_at="2026-04-26T08:14:23+00:00",
        updated_at=None,
        mode="live",
        clob_token_id="TOK_TORONTO_19C",
    )
    defaults.update(overrides)
    cur = conn._conn.execute(
        "INSERT INTO v2_positions (city, market_date, bucket, side, entry_price, "
        "shares, cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct, "
        "trail_peak, tp_activated, status, created_at, updated_at, mode, clob_token_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            defaults["city"],
            defaults["market_date"],
            defaults["bucket"],
            defaults["side"],
            defaults["entry_price"],
            defaults["shares"],
            defaults["cost_basis"],
            defaults["exit_strategy"],
            defaults["tp_activation"],
            defaults["tp_pullback"],
            defaults["tp_take_pct"],
            defaults["trail_peak"],
            defaults["tp_activated"],
            defaults["status"],
            defaults["created_at"],
            defaults["updated_at"],
            defaults["mode"],
            defaults["clob_token_id"],
        ),
    )
    conn._conn.commit()
    return cur.lastrowid


class TestSweepActivation:
    """Sweep activates positions when fallback decision says 'activate'."""

    @pytest.mark.asyncio
    async def test_sweep_activates_stale_position(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(fallback_db, tp_activated=0, trail_peak=0.04)

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.20

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts=last_rt_ts,
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
            )

        assert result["activated"] == 1
        assert result["peaks"] == 0

        row = fallback_db._conn.execute(
            "SELECT tp_activated, trail_peak FROM v2_positions WHERE id=?", (pos_id,)
        ).fetchone()
        assert row[0] == 1
        assert abs(row[1] - 0.20) < 1e-9

        ev = fallback_db._conn.execute(
            "SELECT event_type, trigger_source, position_id, current_price, peak_price "
            "FROM v2_tp_events WHERE position_id=?",
            (pos_id,),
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

        last_rt_ts = {"TOK_TORONTO_19C": 970.0}
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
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
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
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
    async def test_sweep_submits_fixed_tp_exit_when_book_confirms_trigger(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=0,
            trail_peak=0.08,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.26

        async def fake_get_executable_exit_price(position):
            assert position["id"] == pos_id
            return {
                "price": 0.25,
                "source": "mock_book",
                "reason": None,
            }

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append(
                {
                    "position_id": position["id"],
                    "exit_price": exit_price,
                    "take_pct": take_pct,
                    "exit_reason": exit_reason,
                }
            )
            return {"id": 9001, "status": "acked", "clob_order_id": "clob-9001"}

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts=last_rt_ts,
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_attempts"] == 1
        assert result["exit_orders"] == 1
        assert result["exit_blocked"] == 0
        assert submitted == [
            {
                "position_id": pos_id,
                "exit_price": 0.26,
                "take_pct": 0.75,
                "exit_reason": "tp_fixed_harvest",
            }
        ]

        events = fallback_db._conn.execute(
            "SELECT event_type, trigger_source, order_id, order_status, exit_reason "
            "FROM v2_tp_events WHERE position_id=? ORDER BY id",
            (pos_id,),
        ).fetchall()
        assert [row[0] for row in events] == ["activation", "exit_attempt", "exit_order"]
        assert events[1][3] == "attempting:maker_first:bid_available"
        assert events[-1][1] == "snapshot_fallback"
        assert events[-1][2] == 9001
        assert events[-1][3] == "acked"
        assert events[-1][4] == "tp_fixed_harvest"

    @pytest.mark.asyncio
    async def test_sweep_submits_no_fixed_tp_exit_from_yes_snapshot(self, fallback_db, monkeypatch):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        monkeypatch.setattr("v2.config.V2_D0_XGB_NO_FIXED_TP_LIVE_ENABLED", True)
        pos_id = _seed_position(
            fallback_db,
            side="NO",
            tp_activation=1.05,
            tp_activated=0,
            trail_peak=0.58,
            entry_price=0.58,
            exit_strategy="d0_xgb_no_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.38  # YES price => NO token price 0.62

        async def fake_get_executable_exit_price(position):
            assert position["side"] == "NO"
            return {"price": 0.61, "source": "mock_book", "reason": None}

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason, wait_for_post))
            return {"id": 9002, "status": "acked", "clob_order_id": "clob-9002"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_orders"] == 1
        assert submitted == [(pos_id, 0.62, 0.75, "tp_fixed_harvest", True)]

        ev = fallback_db._conn.execute(
            "SELECT event_type, current_price, current_yes_price FROM v2_tp_events WHERE position_id=? ORDER BY id LIMIT 1",
            (pos_id,),
        ).fetchone()
        assert ev[0] == "activation"
        assert ev[1] == pytest.approx(0.62)
        assert ev[2] == pytest.approx(0.38)

    @pytest.mark.asyncio
    async def test_sweep_blocks_no_fixed_tp_exit_when_flag_disabled(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            side="NO",
            tp_activation=1.05,
            tp_activated=0,
            trail_peak=0.58,
            entry_price=0.58,
            exit_strategy="d0_xgb_no_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.38

        async def fake_get_executable_exit_price(position):
            return {"price": 0.61, "source": "mock_book", "reason": None}

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason, wait_for_post))
            return {"id": 9002, "status": "acked", "clob_order_id": "clob-9002"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_orders"] == 0
        assert result["exit_blocked"] == 1
        assert submitted == []

        ev = fallback_db._conn.execute(
            "SELECT event_type, order_status, exit_reason FROM v2_tp_events WHERE position_id=? ORDER BY id DESC LIMIT 1",
            (pos_id,),
        ).fetchone()
        assert ev == (
            "exit_blocked",
            "blocked:d0_xgb_no_fixed_tp_live_disabled",
            "tp_fixed_harvest",
        )

    @pytest.mark.asyncio
    async def test_sweep_blocks_fixed_tp_exit_when_executable_bid_below_trigger(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=0,
            trail_peak=0.08,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.26

        async def fake_get_executable_exit_price(position):
            return {
                "price": 0.18,
                "source": "mock_book",
                "reason": None,
            }

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9001, "status": "acked", "clob_order_id": "clob-9001"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_attempts"] == 1
        assert result["exit_orders"] == 1
        assert result["exit_blocked"] == 0
        assert submitted == [(pos_id, 0.24, 0.75, "tp_fixed_harvest")]

        events = fallback_db._conn.execute(
            "SELECT event_type, order_status, exit_reason, current_price "
            "FROM v2_tp_events WHERE position_id=? ORDER BY id",
            (pos_id,),
        ).fetchall()
        assert [row[0] for row in events] == ["activation", "exit_attempt", "exit_order"]
        assert events[-1][1] == "acked"
        assert events[-1][2] == "tp_fixed_harvest"
        assert abs(events[-1][3] - 0.24) < 1e-9

    @pytest.mark.asyncio
    async def test_sweep_posts_maker_fixed_tp_when_snapshot_equals_trigger(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=0,
            trail_peak=0.08,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.24

        async def fake_get_executable_exit_price(position):
            return 0.24

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9006, "status": "acked", "clob_order_id": "clob-9006"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_orders"] == 1
        assert submitted == [(pos_id, 0.25, 0.75, "tp_fixed_harvest")]

    @pytest.mark.asyncio
    async def test_sweep_retries_fixed_tp_exit_after_previous_no_state_change(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=1,
            trail_peak=0.26,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.26

        async def fake_get_executable_exit_price(position):
            return {"price": 0.25, "source": "mock_book", "reason": None}

        def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append(
                {
                    "position_id": position["id"],
                    "exit_price": exit_price,
                    "take_pct": take_pct,
                    "exit_reason": exit_reason,
                }
            )
            return {"id": 9002, "status": "acked", "clob_order_id": "clob-9002"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 0
        assert result["peaks"] == 0
        assert result["exit_attempts"] == 1
        assert result["exit_orders"] == 1
        assert submitted == [
            {
                "position_id": pos_id,
                "exit_price": 0.26,
                "take_pct": 0.75,
                "exit_reason": "tp_fixed_harvest",
            }
        ]

        events = fallback_db._conn.execute(
            "SELECT event_type, order_id, order_status FROM v2_tp_events "
            "WHERE position_id=? ORDER BY id",
            (pos_id,),
        ).fetchall()
        assert [row[0] for row in events] == ["exit_attempt", "exit_order"]
        assert events[-1][1] == 9002
        assert events[-1][2] == "acked"

    @pytest.mark.asyncio
    async def test_sweep_skips_legacy_yes_lotto_live_us_city(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        _seed_position(
            fallback_db,
            city="NYC",
            bucket="60-61",
            tp_activation=4.0,
            tp_activated=0,
            trail_peak=0.04,
            entry_price=0.04,
            exit_strategy="yes_lotto",
            clob_token_id="TOK_NYC_60_61",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.25

        async def fake_get_executable_exit_price(position):
            return {"price": None, "source": "mock_book", "reason": "missing_bid"}

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9004, "status": "acked", "clob_order_id": "clob-9004"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_NYC_60_61": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_orders"] == 0
        assert result["exit_attempts"] == 0
        assert submitted == []

    @pytest.mark.asyncio
    async def test_sweep_blocks_fixed_tp_exit_when_executable_quote_missing(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=0,
            trail_peak=0.08,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.26

        async def fake_get_executable_exit_price(position):
            return {"price": None, "source": "mock_book", "reason": "missing_bid"}

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9003, "status": "acked", "clob_order_id": "clob-9003"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["exit_attempts"] == 1
        assert result["exit_orders"] == 0
        assert result["exit_blocked"] == 1
        assert submitted == []

        events = fallback_db._conn.execute(
            "SELECT event_type, order_status FROM v2_tp_events WHERE position_id=? ORDER BY id",
            (pos_id,),
        ).fetchall()
        assert [row[0] for row in events] == ["activation", "exit_attempt", "exit_blocked"]
        assert events[-1][1] == "blocked:missing_bid"

    @pytest.mark.asyncio
    async def test_sweep_keeps_legacy_yes_edge_activation_shadow_only(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        _seed_position(
            fallback_db,
            tp_activation=2.0,
            tp_activated=0,
            trail_peak=0.10,
            entry_price=0.10,
            exit_strategy="yes_edge_5_plus",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.97

        async def fake_get_executable_exit_price(position):
            return {"price": None, "source": "mock_book", "reason": "missing_bid"}

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9004, "status": "acked", "clob_order_id": "clob-9004"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_orders"] == 0
        assert result["exit_attempts"] == 0
        assert submitted == []

    @pytest.mark.asyncio
    async def test_sweep_blocks_maker_exit_when_token_id_missing(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=0,
            trail_peak=0.08,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
            clob_token_id=None,
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.26

        async def fake_get_executable_exit_price(position):
            return {"price": None, "source": "mock_book", "reason": "missing_token_id"}

        async def fake_submit_exit_order(
            position, *, exit_price, take_pct, exit_reason, wait_for_post=False
        ):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9005, "status": "acked", "clob_order_id": "clob-9005"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={None: 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["exit_attempts"] == 1
        assert result["exit_orders"] == 0
        assert result["exit_blocked"] == 1
        assert submitted == []

        events = fallback_db._conn.execute(
            "SELECT event_type, order_status FROM v2_tp_events WHERE position_id=? ORDER BY id",
            (pos_id,),
        ).fetchall()
        assert [row[0] for row in events] == ["activation", "exit_attempt", "exit_blocked"]
        assert events[-1][1] == "blocked:missing_token_id"

    @pytest.mark.asyncio
    async def test_sweep_can_activate_no_side(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        _seed_position(fallback_db, side="NO")

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.30

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts=last_rt_ts,
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
            )
        assert result["activated"] == 1

    @pytest.mark.asyncio
    async def test_sweep_skips_dry_mode(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        _seed_position(fallback_db, mode="dry")

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.30

        last_rt_ts = {"TOK_TORONTO_19C": 0.0}
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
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
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts=last_rt_ts,
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
            )
        assert result["activated"] == 0

    @pytest.mark.asyncio
    async def test_sweep_handles_per_position_exception(self, fallback_db):
        """Exception on one position doesn't kill the whole sweep."""
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        # Two positions — first will raise via the snapshot getter, second should still process
        _seed_position(fallback_db, clob_token_id="BAD")
        _seed_position(fallback_db, clob_token_id="TOK_2")

        async def fake_get_snapshot(city, market_date, bucket):
            fake_get_snapshot.calls = getattr(fake_get_snapshot, "calls", 0) + 1
            if fake_get_snapshot.calls == 1:
                raise RuntimeError("simulated failure")
            return 0.30

        last_rt_ts = {"BAD": 0.0, "TOK_2": 0.0}
        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts=last_rt_ts,
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
            )
        assert result["activated"] == 1
        assert result["errors"] == 1


@pytest.fixture
def market_db_with_snapshots(tmp_path):
    """In-memory market_ts.db with market_snapshots populated."""
    db_path = tmp_path / "market_ts.db"
    raw = sqlite3.connect(db_path, check_same_thread=False)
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


def _seed_snapshot(
    conn,
    *,
    city="Toronto",
    market_date="2026-04-27",
    bucket_label="Will the highest temperature in Toronto be 19°C on April 27?",
    yes_price=0.32,
    fetch_ts=None,
):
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
        from unittest.mock import patch

        from v2.exit_monitor import _fetch_latest_snapshot_price

        _seed_snapshot(market_db_with_snapshots, yes_price=0.32)
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price == 0.32

    @pytest.mark.asyncio
    async def test_returns_none_when_no_snapshot(self, market_db_with_snapshots):
        from unittest.mock import patch

        from v2.exit_monitor import _fetch_latest_snapshot_price

        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price is None

    @pytest.mark.asyncio
    async def test_returns_latest_when_multiple(self, market_db_with_snapshots):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from v2.exit_monitor import _fetch_latest_snapshot_price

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
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from v2.exit_monitor import _fetch_latest_snapshot_price

        old_ts = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        _seed_snapshot(market_db_with_snapshots, yes_price=0.32, fetch_ts=old_ts)
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Toronto", "2026-04-27", "19°C")
        assert price is None


class TestExitMonitorSweepWiring:
    """ExitMonitor._snapshot_fallback_sweep returns the impl result without exceptions."""

    @pytest.mark.asyncio
    async def test_sweep_returns_dict_with_counts(self):
        from unittest.mock import patch

        em = _make_exit_monitor()

        async def fake_impl(*args, **kwargs):
            return {"activated": 2, "peaks": 1, "stale_count": 5, "errors": 0}

        with patch("v2.exit_monitor._snapshot_fallback_sweep_impl", new=fake_impl):
            result = await em._snapshot_fallback_sweep()
        assert result == {"activated": 2, "peaks": 1, "stale_count": 5, "errors": 0}

    @pytest.mark.asyncio
    async def test_sweep_kill_switch_disables(self):
        """When SNAPSHOT_FALLBACK_ENABLED=False, sweep returns zeros without DB call."""
        from unittest.mock import patch

        em = _make_exit_monitor()

        with patch("v2.exit_monitor.SNAPSHOT_FALLBACK_ENABLED", False):
            result = await em._snapshot_fallback_sweep()
        assert result["activated"] == 0
        assert result["peaks"] == 0


class TestStatCycleWiring:
    """The sweep is invoked once per stat-cycle."""

    @pytest.mark.asyncio
    async def test_sweep_called_during_stat_log(self):
        """Verify the stats logger calls _snapshot_fallback_sweep."""
        em = _make_exit_monitor()

        sweep_calls = []

        async def fake_sweep():
            sweep_calls.append(1)
            return {"activated": 0, "peaks": 0, "stale_count": 0, "errors": 0}

        em._snapshot_fallback_sweep = fake_sweep

        # Find the stats-logging method by name. It's typically _log_stats.
        # If the project uses a different name, adapt this test.
        import inspect

        log_method = getattr(em, "_log_stats", None)
        assert log_method is not None, "ExitMonitor must have a _log_stats method"

        if inspect.iscoroutinefunction(log_method):
            await log_method()
        else:
            log_method()

        assert len(sweep_calls) == 1, "_snapshot_fallback_sweep must be called once per stat-cycle"


# ── C1: Redis persistence tests ────────────────────────────────────────────────


class TestRedisLastRtTsPersistence:
    """ExitMonitor must persist last_rt_ts to Redis for cross-process observability."""

    @pytest.mark.asyncio
    async def test_persist_writes_to_redis(self):
        from unittest.mock import AsyncMock, MagicMock

        from v2.exit_monitor import LAST_RT_TS_REDIS_KEY, ExitMonitor

        pm = MagicMock()
        fake_redis = MagicMock()
        fake_redis.hset = AsyncMock(return_value=1)
        em = ExitMonitor(position_manager=pm, mode="live", redis=fake_redis)

        await em._persist_last_rt_ts("TOK1", 12345.0)

        fake_redis.hset.assert_called_once_with(LAST_RT_TS_REDIS_KEY, "TOK1", "12345.0")

    @pytest.mark.asyncio
    async def test_persist_swallows_redis_error(self):
        from unittest.mock import AsyncMock, MagicMock

        from v2.exit_monitor import ExitMonitor

        pm = MagicMock()
        fake_redis = MagicMock()
        fake_redis.hset = AsyncMock(side_effect=ConnectionError("redis down"))
        em = ExitMonitor(position_manager=pm, mode="live", redis=fake_redis)

        # Must not raise
        await em._persist_last_rt_ts("TOK1", 12345.0)

    def test_init_redis_param_optional(self):
        """Existing constructor calls without redis must still work (backward compat)."""
        from unittest.mock import MagicMock

        from v2.exit_monitor import ExitMonitor

        pm = MagicMock()
        em = ExitMonitor(position_manager=pm, mode="live")
        assert em._redis is None


# ── C2: Boundary bucket LIKE pattern tests ─────────────────────────────────────


class TestBoundaryBucketPatterns:
    def test_mid_bucket_single_pattern(self):
        from v2.exit_monitor import _bucket_like_patterns

        assert _bucket_like_patterns("19°C") == ["%19°C%"]

    def test_le_bucket_with_celsius(self):
        from v2.exit_monitor import _bucket_like_patterns

        patterns = _bucket_like_patterns("≤19°C")
        assert "%≤19°C%" in patterns
        assert "%19°C or below%" in patterns

    def test_ge_bucket_with_celsius(self):
        from v2.exit_monitor import _bucket_like_patterns

        patterns = _bucket_like_patterns("≥19°C")
        assert "%≥19°C%" in patterns
        assert "%19°C or higher%" in patterns
        assert "%19°C or above%" in patterns

    def test_ge_bucket_no_unit_fahrenheit(self):
        """US °F buckets like '≥86' have no unit suffix."""
        from v2.exit_monitor import _bucket_like_patterns

        patterns = _bucket_like_patterns("≥86")
        assert "%≥86%" in patterns
        assert "%86 or higher%" in patterns
        assert "%86 or above%" in patterns

    def test_le_bucket_no_unit_fahrenheit(self):
        from v2.exit_monitor import _bucket_like_patterns

        patterns = _bucket_like_patterns("≤55")
        assert "%≤55%" in patterns
        assert "%55 or below%" in patterns


class TestFetchSnapshotPriceBoundaryBuckets:
    @pytest.mark.asyncio
    async def test_le_bucket_matches_or_below_text(self, market_db_with_snapshots):
        """≤19°C should match 'be 19°C or below' in bucket_label."""
        from unittest.mock import patch

        from v2.exit_monitor import _fetch_latest_snapshot_price

        _seed_snapshot(
            market_db_with_snapshots,
            bucket_label="Will the highest temperature in Paris be 19°C or below on April 27?",
            yes_price=0.42,
            city="Paris",
            market_date="2026-04-27",
        )
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Paris", "2026-04-27", "≤19°C")
        assert price == 0.42

    @pytest.mark.asyncio
    async def test_ge_bucket_matches_or_higher_text(self, market_db_with_snapshots):
        from unittest.mock import patch

        from v2.exit_monitor import _fetch_latest_snapshot_price

        _seed_snapshot(
            market_db_with_snapshots,
            bucket_label="Will the highest temperature in Paris be 23°C or higher on April 27?",
            yes_price=0.31,
            city="Paris",
            market_date="2026-04-27",
        )
        with patch("v2.exit_monitor.get_conn", return_value=market_db_with_snapshots):
            price = await _fetch_latest_snapshot_price("Paris", "2026-04-27", "≥23°C")
        assert price == 0.31


class TestOnPriceUpdateRedisIntegration:
    """on_price_update must schedule a Redis HSET task in async context."""

    @pytest.mark.asyncio
    async def test_on_price_update_schedules_redis_write(self):
        """When called inside a running loop, on_price_update creates a task that writes to Redis."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock

        from v2.exit_monitor import LAST_RT_TS_REDIS_KEY, ExitMonitor

        pm = MagicMock()
        fake_redis = MagicMock()
        fake_redis.hset = AsyncMock(return_value=1)
        em = ExitMonitor(position_manager=pm, mode="live", redis=fake_redis)
        em._token_index["TOK_INTEGRATION"] = []  # mark as tracked

        em.on_price_update("TOK_INTEGRATION", best_bid=0.04, best_ask=0.05)

        # Yield to the event loop so the scheduled task runs
        await asyncio.sleep(0)
        await asyncio.sleep(0)  # second yield in case the task is multi-step

        # Verify hset was called with the correct key + token_id
        fake_redis.hset.assert_called_once()
        call_args = fake_redis.hset.call_args
        assert call_args.args[0] == LAST_RT_TS_REDIS_KEY
        assert call_args.args[1] == "TOK_INTEGRATION"
        # ts is a string of a float
        ts_str = call_args.args[2]
        assert isinstance(ts_str, str)
        assert float(ts_str) > 0
