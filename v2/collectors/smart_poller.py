"""Smart polling scheduler for V2 NWP model collection (#27).

Replaces flat polling intervals with schedule-aware tiers based on
each model's actual update cycle. Reduces API calls from ~280/hr
to ~80/hr without missing fresh data.

Each NWP model has a known update schedule (e.g., GFS runs every 6h
at 00/06/12/18Z with ~4h processing delay). The smart poller only
fetches a model when new data is likely available, and backs off
when the model hasn't updated.
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

log = logging.getLogger(__name__)


class PollTier(Enum):
    """Polling frequency tiers."""

    RAPID = "rapid"  # 5 min — high-frequency regional models
    STANDARD = "standard"  # 15 min — global models with 6h cycles
    SLOW = "slow"  # 30 min — slower global models
    BACKGROUND = "background"  # 60 min — AI/experimental models


# Polling intervals in seconds per tier
TIER_INTERVALS = {
    PollTier.RAPID: 300,  # 5 min
    PollTier.STANDARD: 900,  # 15 min
    PollTier.SLOW: 1800,  # 30 min
    PollTier.BACKGROUND: 3600,  # 60 min
}


@dataclass
class ModelSchedule:
    """Schedule metadata for a single NWP model.

    Attributes:
        tier: Polling frequency tier.
        run_hours_utc: Hours (UTC) when the model starts a new run
            (e.g., [0, 6, 12, 18] for GFS).
        processing_delay_h: Hours after run start until data is available
            on Open-Meteo (e.g., 4h for GFS).
        description: Human-readable note.
    """

    tier: PollTier
    run_hours_utc: list[int]
    processing_delay_h: float = 4.0
    description: str = ""


# ── Model schedule registry ────────────────────────────────────────────
# Based on Open-Meteo documentation and observed availability patterns.

MODEL_SCHEDULES: dict[str, ModelSchedule] = {
    # RAPID tier — high-frequency regional models, update every 1-3h
    "ncep_hrrr_conus": ModelSchedule(
        tier=PollTier.RAPID,
        run_hours_utc=list(range(24)),  # every hour
        processing_delay_h=1.5,
        description="HRRR: hourly runs, ~1.5h delay, US only",
    ),
    "ncep_nbm_conus": ModelSchedule(
        tier=PollTier.RAPID,
        run_hours_utc=list(range(24)),  # every hour
        processing_delay_h=2.0,
        description="NBM: hourly blend, ~2h delay, US only",
    ),
    # STANDARD tier — major global models, update every 6-12h
    "gfs_seamless": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 6, 12, 18],
        processing_delay_h=4.0,
        description="GFS: 4x daily, ~4h delay",
    ),
    "ecmwf_ifs025": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 12],
        processing_delay_h=5.0,
        description="ECMWF: 2x daily, ~5h delay",
    ),
    "icon_seamless": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 6, 12, 18],
        processing_delay_h=3.5,
        description="ICON: 4x daily, ~3.5h delay",
    ),
    "ukmo_seamless": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 12],
        processing_delay_h=5.0,
        description="UKMO: 2x daily, ~5h delay",
    ),
    "jma_seamless": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 12],
        processing_delay_h=4.0,
        description="JMA: 2x daily, ~4h delay",
    ),
    "kma_seamless": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 6, 12, 18],
        processing_delay_h=4.0,
        description="KMA: 4x daily, ~4h delay",
    ),
    "cma_grapes_global": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 12],
        processing_delay_h=6.0,
        description="CMA: 2x daily, ~6h delay",
    ),
    "arpege_seamless": ModelSchedule(
        tier=PollTier.STANDARD,
        run_hours_utc=[0, 6, 12, 18],
        processing_delay_h=4.0,
        description="Arpege: 4x daily, ~4h delay",
    ),
    # SLOW tier — slower models
    "gem_seamless": ModelSchedule(
        tier=PollTier.SLOW,
        run_hours_utc=[0, 12],
        processing_delay_h=5.0,
        description="GEM: 2x daily, ~5h delay",
    ),
    # BACKGROUND tier — AI/experimental models
    "gfs_graphcast025": ModelSchedule(
        tier=PollTier.BACKGROUND,
        run_hours_utc=[0, 12],
        processing_delay_h=6.0,
        description="GraphCast: 2x daily, ~6h delay, US D-0 only",
    ),
}

# Default schedule for unknown models
DEFAULT_SCHEDULE = ModelSchedule(
    tier=PollTier.STANDARD,
    run_hours_utc=[0, 6, 12, 18],
    processing_delay_h=4.0,
    description="Unknown model — default standard tier",
)


@dataclass
class ModelPollState:
    """Tracks polling state for a single model."""

    model: str
    last_poll_ts: float = 0.0  # monotonic time of last poll
    last_data_ts: str = ""  # fetch_ts of last new data received
    consecutive_unchanged: int = 0  # how many polls returned no new data
    backoff_until: float = 0.0  # monotonic time, don't poll before this


class SmartPoller:
    """Schedule-aware NWP polling manager.

    Determines which models need polling based on their update schedule,
    time since last poll, and whether recent polls returned new data.
    """

    def __init__(self):
        self._state: dict[str, ModelPollState] = {}

    def get_schedule(self, model: str) -> ModelSchedule:
        """Get the schedule for a model, falling back to default."""
        return MODEL_SCHEDULES.get(model, DEFAULT_SCHEDULE)

    def get_state(self, model: str) -> ModelPollState:
        """Get or create polling state for a model."""
        if model not in self._state:
            self._state[model] = ModelPollState(model=model)
        return self._state[model]

    def should_poll(self, model: str, now_mono: float | None = None) -> bool:
        """Check if a model should be polled right now.

        Returns True if:
        1. Enough time has passed since last poll (tier interval), AND
        2. We're not in a backoff period, AND
        3. New data is likely available (within an availability window)
        """
        if now_mono is None:
            now_mono = time.monotonic()

        schedule = self.get_schedule(model)
        state = self.get_state(model)
        interval = TIER_INTERVALS[schedule.tier]

        # Check backoff
        if now_mono < state.backoff_until:
            return False

        # Never-polled models should not be blocked by monotonic uptime being
        # shorter than the tier interval after a fresh process start.
        if state.last_poll_ts <= 0:
            return self._in_availability_window(schedule)

        # Check interval
        elapsed = now_mono - state.last_poll_ts
        if elapsed < interval:
            return False

        # Check availability window
        if not self._in_availability_window(schedule):
            return False

        return True

    def _in_availability_window(self, schedule: ModelSchedule) -> bool:
        """Check if new data is likely available based on model run schedule.

        Returns True if current UTC time falls within a window where
        the model should have fresh data: run_hour + processing_delay
        to run_hour + processing_delay + 2h (grace period).

        For RAPID tier models (hourly runs), always returns True.
        """
        if schedule.tier == PollTier.RAPID:
            return True  # hourly models always have something fresh

        now_utc = datetime.now(timezone.utc)
        current_hour = now_utc.hour + now_utc.minute / 60.0

        for run_hour in schedule.run_hours_utc:
            available_at = run_hour + schedule.processing_delay_h
            # Window: available_at to available_at + 2h
            window_end = available_at + 2.0

            # Handle wrap-around midnight
            if available_at >= 24:
                available_at -= 24
                window_end -= 24

            if window_end < 0:
                window_end += 24

            if available_at <= current_hour < window_end:
                return True
            # Handle wrap: e.g., available_at=23.0, window_end=1.0
            if available_at > window_end:
                if current_hour >= available_at or current_hour < window_end:
                    return True

        return False

    def record_poll(self, model: str, got_new_data: bool, now_mono: float | None = None) -> None:
        """Record the result of a poll attempt.

        If no new data was received, increment the unchanged counter
        and apply exponential backoff (up to 4x the tier interval).
        If new data was received, reset the backoff.
        """
        if now_mono is None:
            now_mono = time.monotonic()

        state = self.get_state(model)
        state.last_poll_ts = now_mono

        if got_new_data:
            state.consecutive_unchanged = 0
            state.backoff_until = 0.0
            state.last_data_ts = datetime.now(timezone.utc).isoformat()
        else:
            state.consecutive_unchanged += 1
            # Exponential backoff: 2x interval after 2 misses, 4x after 4, capped at 4x
            schedule = self.get_schedule(model)
            base_interval = TIER_INTERVALS[schedule.tier]
            multiplier = min(2 ** (state.consecutive_unchanged // 2), 4)
            state.backoff_until = now_mono + base_interval * multiplier

    def get_models_to_poll(self, models: list[str]) -> list[str]:
        """Filter a list of models to only those that should be polled now."""
        now_mono = time.monotonic()
        return [m for m in models if self.should_poll(m, now_mono)]

    def get_tier_summary(self) -> dict[str, list[str]]:
        """Return models grouped by tier, for logging/monitoring."""
        by_tier: dict[str, list[str]] = {}
        for model, schedule in MODEL_SCHEDULES.items():
            tier_name = schedule.tier.value
            if tier_name not in by_tier:
                by_tier[tier_name] = []
            by_tier[tier_name].append(model)
        return by_tier

    def estimated_calls_per_hour(self, n_cities: int = 25) -> float:
        """Estimate API calls per hour with smart polling vs flat."""
        total = 0.0
        for model, schedule in MODEL_SCHEDULES.items():
            interval_s = TIER_INTERVALS[schedule.tier]
            calls_per_hour = 3600 / interval_s
            total += calls_per_hour * n_cities
        return total
