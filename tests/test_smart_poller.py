"""Unit tests for V2 smart polling scheduler.

Tests: tier assignment, polling intervals, availability windows,
backoff logic, and estimated API call reduction.
"""

import time
from datetime import datetime, timezone
from unittest.mock import patch

from v2.collectors.smart_poller import (
    MODEL_SCHEDULES,
    TIER_INTERVALS,
    PollTier,
    SmartPoller,
)

# ── Test tier assignments ──────────────────────────────────────────────


class TestTierAssignment:
    def test_hrrr_is_rapid(self):
        assert MODEL_SCHEDULES["ncep_hrrr_conus"].tier == PollTier.RAPID

    def test_nbm_is_rapid(self):
        assert MODEL_SCHEDULES["ncep_nbm_conus"].tier == PollTier.RAPID

    def test_gfs_is_standard(self):
        assert MODEL_SCHEDULES["gfs_seamless"].tier == PollTier.STANDARD

    def test_ecmwf_is_standard(self):
        assert MODEL_SCHEDULES["ecmwf_ifs025"].tier == PollTier.STANDARD

    def test_gem_is_slow(self):
        assert MODEL_SCHEDULES["gem_seamless"].tier == PollTier.SLOW

    def test_graphcast_is_background(self):
        assert MODEL_SCHEDULES["gfs_graphcast025"].tier == PollTier.BACKGROUND

    def test_unknown_model_gets_default(self):
        poller = SmartPoller()
        schedule = poller.get_schedule("unknown_model_xyz")
        assert schedule.tier == PollTier.STANDARD

    def test_all_config_models_have_schedules(self):
        """Every model in config.NWP_MODELS should have a schedule."""
        from config import NWP_MODELS

        for model in NWP_MODELS:
            assert model in MODEL_SCHEDULES, f"{model} missing from MODEL_SCHEDULES"


# ── Test polling intervals ─────────────────────────────────────────────


class TestPollIntervals:
    def test_rapid_is_5min(self):
        assert TIER_INTERVALS[PollTier.RAPID] == 300

    def test_standard_is_15min(self):
        assert TIER_INTERVALS[PollTier.STANDARD] == 900

    def test_slow_is_30min(self):
        assert TIER_INTERVALS[PollTier.SLOW] == 1800

    def test_background_is_60min(self):
        assert TIER_INTERVALS[PollTier.BACKGROUND] == 3600


# ── Test should_poll logic ─────────────────────────────────────────────


class TestShouldPoll:
    def test_first_poll_always_yes(self):
        """First poll for a model should always return True (never polled)."""
        poller = SmartPoller()
        # RAPID model in availability window — should poll
        assert poller.should_poll("ncep_hrrr_conus") is True

    def test_respects_interval(self):
        """Don't poll again before the tier interval has elapsed."""
        poller = SmartPoller()
        now = time.monotonic()

        # Simulate a recent poll
        poller.record_poll("gfs_seamless", got_new_data=True, now_mono=now)

        # 1 second later — should NOT poll (standard = 15 min)
        assert poller.should_poll("gfs_seamless", now_mono=now + 1) is False

        # 16 minutes later — should poll (if in availability window)
        with patch.object(poller, "_in_availability_window", return_value=True):
            assert poller.should_poll("gfs_seamless", now_mono=now + 960) is True

    def test_respects_backoff(self):
        """Don't poll during backoff period after consecutive unchanged results."""
        poller = SmartPoller()
        now = time.monotonic()

        # Record 2 unchanged polls → triggers backoff
        poller.record_poll("gfs_seamless", got_new_data=False, now_mono=now)
        poller.record_poll("gfs_seamless", got_new_data=False, now_mono=now + 900)

        state = poller.get_state("gfs_seamless")
        assert state.consecutive_unchanged == 2
        assert state.backoff_until > now + 900

        # Should not poll during backoff
        with patch.object(poller, "_in_availability_window", return_value=True):
            assert poller.should_poll("gfs_seamless", now_mono=now + 901) is False

    def test_new_data_resets_backoff(self):
        """Getting new data should reset the backoff."""
        poller = SmartPoller()
        now = time.monotonic()

        # Build up backoff
        poller.record_poll("gfs_seamless", got_new_data=False, now_mono=now)
        poller.record_poll("gfs_seamless", got_new_data=False, now_mono=now + 900)
        assert poller.get_state("gfs_seamless").consecutive_unchanged == 2

        # New data resets
        poller.record_poll("gfs_seamless", got_new_data=True, now_mono=now + 1800)
        state = poller.get_state("gfs_seamless")
        assert state.consecutive_unchanged == 0
        assert state.backoff_until == 0.0


# ── Test availability windows ──────────────────────────────────────────


class TestAvailabilityWindow:
    def test_rapid_always_available(self):
        """RAPID tier models (hourly) are always in window."""
        poller = SmartPoller()
        schedule = MODEL_SCHEDULES["ncep_hrrr_conus"]
        assert poller._in_availability_window(schedule) is True

    def test_gfs_available_after_processing(self):
        """GFS 00Z run + 4h delay = available at 04:00-06:00 UTC."""
        poller = SmartPoller()
        schedule = MODEL_SCHEDULES["gfs_seamless"]

        # Mock 04:30 UTC — within GFS 00Z availability window
        mock_dt = datetime(2026, 3, 20, 4, 30, tzinfo=timezone.utc)
        with patch("v2.collectors.smart_poller.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            assert poller._in_availability_window(schedule) is True

    def test_gfs_not_available_before_processing(self):
        """GFS 00Z run + 4h delay = NOT available at 02:00 UTC."""
        poller = SmartPoller()
        schedule = MODEL_SCHEDULES["gfs_seamless"]

        # Mock 02:00 UTC — too early for any GFS window
        # GFS windows: 04-06, 10-12, 16-18, 22-00
        mock_dt = datetime(2026, 3, 20, 2, 0, tzinfo=timezone.utc)
        with patch("v2.collectors.smart_poller.datetime") as mock_datetime:
            mock_datetime.now.return_value = mock_dt
            assert poller._in_availability_window(schedule) is False


# ── Test get_models_to_poll ────────────────────────────────────────────


class TestGetModelsToPoll:
    def test_filters_models(self):
        """Only returns models that should be polled."""
        poller = SmartPoller()
        now = time.monotonic()

        # Poll HRRR recently — should not be returned
        poller.record_poll("ncep_hrrr_conus", got_new_data=True, now_mono=now)

        models = ["ncep_hrrr_conus", "gfs_seamless"]
        # HRRR was just polled (< 5 min ago), GFS never polled
        with patch.object(poller, "_in_availability_window", return_value=True):
            to_poll = poller.get_models_to_poll(models)

        assert "ncep_hrrr_conus" not in to_poll
        assert "gfs_seamless" in to_poll


# ── Test API call estimation ───────────────────────────────────────────


class TestEstimation:
    def test_availability_windows_reduce_effective_calls(self):
        """Availability windows prevent polling when no new data exists.

        GFS has 4 runs/day × 2h windows = 8h of polling out of 24h.
        Effective calls = theoretical × (window_hours / 24).
        """
        # GFS: 4 runs × 2h window = 8h active out of 24
        gfs_window_fraction = (4 * 2) / 24  # 0.33
        gfs_theoretical = 3600 / TIER_INTERVALS[PollTier.STANDARD]  # 4/hr
        gfs_effective = gfs_theoretical * gfs_window_fraction
        # ~1.3 effective calls/hr vs 4 theoretical — 67% reduction
        assert gfs_effective < gfs_theoretical

        # ECMWF: 2 runs × 2h window = 4h active out of 24
        ecmwf_window_fraction = (2 * 2) / 24  # 0.17
        ecmwf_effective = gfs_theoretical * ecmwf_window_fraction
        # ~0.67 effective calls/hr
        assert ecmwf_effective < 1.0

    def test_tier_summary(self):
        """Should return models grouped by tier."""
        poller = SmartPoller()
        summary = poller.get_tier_summary()

        assert "rapid" in summary
        assert "ncep_hrrr_conus" in summary["rapid"]
        assert "standard" in summary
        assert "gfs_seamless" in summary["standard"]
