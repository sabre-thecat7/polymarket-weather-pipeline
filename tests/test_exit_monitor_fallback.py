"""ExitMonitor snapshot-fallback unit tests.

Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
"""

import os
import sys
import time
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.exit_monitor import (
    SNAPSHOT_FALLBACK_ENABLED,
    SNAPSHOT_FALLBACK_MAX_SNAPSHOT_AGE_S,
    SNAPSHOT_FALLBACK_STALE_THRESHOLD_S,
    SNAPSHOT_FALLBACK_TRIGGER_SOURCE,
    _is_stale_for_fallback,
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
