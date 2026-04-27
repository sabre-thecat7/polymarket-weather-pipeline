"""ExitMonitor snapshot-fallback unit tests.

Spec: docs/superpowers/specs/2026-04-27-yes-tp-snapshot-fallback-design.md
"""

import os
import sys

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
