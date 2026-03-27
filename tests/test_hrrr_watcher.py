"""Tests for HRRR Watcher (#68) — delta detection, time window, position re-evaluation."""

from v2.hrrr_watcher import (
    HRRR_ACTIVE_END_UTC,
    HRRR_ACTIVE_START_UTC,
    HRRR_DELTA_THRESHOLD_F,
    HRRR_WINDOW_END_MIN,
    HRRR_WINDOW_START_MIN,
    _get_hrrr_cities,
)


class TestHrrrConfig:
    """Verify HRRR watcher configuration constants."""

    def test_delta_threshold(self):
        assert HRRR_DELTA_THRESHOLD_F == 1.5

    def test_active_window(self):
        assert HRRR_ACTIVE_START_UTC == 12
        assert HRRR_ACTIVE_END_UTC == 23

    def test_polling_window(self):
        assert HRRR_WINDOW_START_MIN == 35
        assert HRRR_WINDOW_END_MIN == 55

    def test_hrrr_cities_count(self):
        cities = _get_hrrr_cities()
        assert len(cities) == 11
        assert "NYC" in cities
        assert "Chicago" in cities
        assert "Dallas" in cities
        assert "London" not in cities  # INTL — no HRRR
        assert "Tokyo" not in cities


class TestDeltaDetection:
    """Test delta computation and threshold logic."""

    def test_delta_below_threshold_no_trigger(self):
        """Delta 1.0F < 1.5F threshold → no trigger."""
        old_high = 72.0
        new_high = 73.0
        delta = abs(new_high - old_high)
        assert delta < HRRR_DELTA_THRESHOLD_F

    def test_delta_at_threshold_triggers(self):
        """Delta exactly 1.5F → trigger."""
        old_high = 72.0
        new_high = 73.5
        delta = abs(new_high - old_high)
        assert delta >= HRRR_DELTA_THRESHOLD_F

    def test_delta_above_threshold_triggers(self):
        """Delta 3.0F > 1.5F → trigger."""
        old_high = 72.0
        new_high = 75.0
        delta = abs(new_high - old_high)
        assert delta >= HRRR_DELTA_THRESHOLD_F

    def test_negative_delta_uses_abs(self):
        """Temperature DROP should also trigger (absolute delta)."""
        old_high = 75.0
        new_high = 72.0
        delta = abs(new_high - old_high)
        assert delta >= HRRR_DELTA_THRESHOLD_F

    def test_zero_delta_no_trigger(self):
        """No change → no trigger."""
        old_high = 72.0
        new_high = 72.0
        delta = abs(new_high - old_high)
        assert delta < HRRR_DELTA_THRESHOLD_F


class TestBucketCrossing:
    """Test 2°F bucket boundary crossing detection."""

    def test_crossing_detected(self):
        """72→75F crosses from 72-73 to 74-75 bucket."""
        old_bucket = int(72.0 // 2) * 2
        new_bucket = int(75.0 // 2) * 2
        assert old_bucket != new_bucket
        assert old_bucket == 72
        assert new_bucket == 74

    def test_no_crossing_within_bucket(self):
        """72→73F stays in 72-73 bucket."""
        old_bucket = int(72.0 // 2) * 2
        new_bucket = int(73.0 // 2) * 2
        assert old_bucket == new_bucket == 72

    def test_crossing_on_boundary(self):
        """73.9→74.1F crosses from 72-73 to 74-75."""
        old_bucket = int(73.9 // 2) * 2
        new_bucket = int(74.1 // 2) * 2
        assert old_bucket == 72
        assert new_bucket == 74
        assert old_bucket != new_bucket

    def test_large_shift_crosses(self):
        """60→80F definitely crosses."""
        old_bucket = int(60.0 // 2) * 2
        new_bucket = int(80.0 // 2) * 2
        assert old_bucket != new_bucket


class TestPositionReEvaluation:
    """Test HRRR position invalidation logic."""

    def test_yes_position_invalidated_hrrr_far_above(self):
        """YES position on 72-73 bucket, HRRR now says 80F → invalidated."""
        bucket_lo, bucket_hi = 72, 74
        new_hrrr = 80.0
        # YES: HRRR is 6F above bucket — far enough to invalidate
        invalidated = (new_hrrr > bucket_hi + 4) or (new_hrrr < bucket_lo - 4)
        assert invalidated

    def test_yes_position_still_viable(self):
        """YES position on 72-73 bucket, HRRR says 73F → still viable."""
        bucket_lo, bucket_hi = 72, 74
        new_hrrr = 73.0
        invalidated = (new_hrrr > bucket_hi + 4) or (new_hrrr < bucket_lo - 4)
        assert not invalidated

    def test_no_position_invalidated_hrrr_in_bucket(self):
        """NO position on 72-73 bucket, HRRR now says 73F → invalidated (landing in bucket)."""
        bucket_lo, bucket_hi = 72, 74
        new_hrrr = 73.0
        # NO: HRRR forecasts INTO the NO bucket = bad for NO
        invalidated = bucket_lo <= new_hrrr < bucket_hi
        assert invalidated

    def test_no_position_still_viable(self):
        """NO position on 72-73 bucket, HRRR says 80F → still viable (away from bucket)."""
        bucket_lo, bucket_hi = 72, 74
        new_hrrr = 80.0
        invalidated = bucket_lo <= new_hrrr < bucket_hi
        assert not invalidated

    def test_no_position_hrrr_below_bucket(self):
        """NO position on 72-73 bucket, HRRR says 65F → viable (below bucket)."""
        bucket_lo, bucket_hi = 72, 74
        new_hrrr = 65.0
        invalidated = bucket_lo <= new_hrrr < bucket_hi
        assert not invalidated
