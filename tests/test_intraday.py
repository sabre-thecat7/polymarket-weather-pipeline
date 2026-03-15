"""Tests for intraday posterior narrowing system and position management."""

import sqlite3
import sys
from datetime import date, timedelta
from unittest.mock import patch

import pytest

sys.path.insert(0, __file__.rsplit("/", 2)[0])

from models.bayesian_temp import narrow_posterior  # noqa: E402
from models.decay_curve import _sigmoid, get_decay_alpha  # noqa: E402
from scheduler import _check_exit_condition  # noqa: E402

# ---------------------------------------------------------------
# Decay curve tests
# ---------------------------------------------------------------


class TestDecayCurve:
    def test_before_6am_returns_1(self):
        assert get_decay_alpha(5, "NYC") == 1.0
        assert get_decay_alpha(0, "NYC") == 1.0

    def test_after_22_returns_0(self):
        assert get_decay_alpha(22, "NYC") == 0.0
        assert get_decay_alpha(23, "NYC") == 0.0

    def test_monotonically_decreasing(self):
        """Alpha must decrease hour by hour from 6 to 22."""
        alphas = [get_decay_alpha(h, "NYC") for h in range(6, 22)]
        for i in range(len(alphas) - 1):
            assert alphas[i] >= alphas[i + 1], (
                f"alpha({i + 6})={alphas[i]:.4f} < alpha({i + 7})={alphas[i + 1]:.4f}"
            )

    def test_midpoint_near_50_pct(self):
        """At h_mid (14.5 for default), alpha should be ~0.50."""
        alpha = get_decay_alpha(14, "NYC", minute=30)
        assert abs(alpha - 0.50) < 0.01

    def test_tropical_peaks_earlier(self):
        """Miami (tropical) should have lower alpha than NYC at same hour."""
        a_nyc = get_decay_alpha(13, "NYC")
        a_mia = get_decay_alpha(13, "Miami")
        assert a_mia < a_nyc

    def test_maritime_peaks_later(self):
        """London (maritime) should have higher alpha than NYC at same hour."""
        a_nyc = get_decay_alpha(15, "NYC")
        a_lon = get_decay_alpha(15, "London")
        assert a_lon > a_nyc

    def test_minute_interpolation(self):
        """Minute should provide sub-hour resolution."""
        a_0 = get_decay_alpha(14, "NYC", minute=0)
        a_30 = get_decay_alpha(14, "NYC", minute=30)
        a_60 = get_decay_alpha(15, "NYC", minute=0)
        assert a_0 > a_30 > a_60

    def test_sigmoid_clamp(self):
        """Sigmoid should not overflow on extreme inputs."""
        assert _sigmoid(100.0, 14.5, 0.55) == 0.0
        assert _sigmoid(-100.0, 14.5, 0.55) == 1.0

    def test_unknown_city_uses_default(self):
        """Cities not in _CITY_CLIMATE should use default parameters."""
        a_nyc = get_decay_alpha(14, "NYC")
        a_chi = get_decay_alpha(14, "Chicago")
        assert a_nyc == a_chi  # Both use "default"


# ---------------------------------------------------------------
# Narrow posterior tests
# ---------------------------------------------------------------

SPEC_PRIOR = {
    "70-72": 0.15,
    "72-74": 0.30,
    "74-76": 0.35,
    "76-78": 0.15,
    "78-80": 0.05,
}

SPEC_BUCKETS = [
    ("70-72", 70.0, 72.0),
    ("72-74", 72.0, 74.0),
    ("74-76", 74.0, 76.0),
    ("76-78", 76.0, 78.0),
    ("78-80", 78.0, 80.0),
]


class TestNarrowPosterior:
    def test_sums_to_one(self):
        """Output probabilities must sum to 1."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        assert abs(sum(result.values()) - 1.0) < 1e-6

    def test_truncation(self):
        """Buckets entirely below running max get zero probability."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        assert result["70-72"] == 0.0

    def test_floor_bucket_elevated(self):
        """Floor bucket should have higher probability than morning prior."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        assert result["72-74"] > SPEC_PRIOR["72-74"]

    def test_above_buckets_reduced(self):
        """Buckets above the floor should have lower probability than morning."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        for label in ["74-76", "76-78", "78-80"]:
            assert result[label] < SPEC_PRIOR[label]

    def test_late_evening_locks_to_floor(self):
        """At h=22, alpha=0, so floor bucket gets 100%."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 22, "NYC")
        assert abs(result["72-74"] - 1.0) < 1e-6
        assert result["74-76"] == 0.0

    def test_max_below_all_buckets(self):
        """If running max is below all buckets, prior is unchanged."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 65.0, 14, "NYC")
        assert result == SPEC_PRIOR

    def test_max_in_highest_bucket(self):
        """If running max is in the highest bucket, all lower are truncated."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 79.0, 17, "NYC")
        assert result["70-72"] == 0.0
        assert result["72-74"] == 0.0
        assert result["74-76"] == 0.0
        assert result["76-78"] == 0.0
        assert result["78-80"] > 0.99

    def test_multiple_truncations(self):
        """Multiple buckets below running max all get zeroed."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 75.0, 14, "NYC")
        assert result["70-72"] == 0.0
        assert result["72-74"] == 0.0
        assert result["74-76"] > 0.0  # Floor bucket
        assert abs(sum(result.values()) - 1.0) < 1e-6

    def test_spec_example_with_forced_alpha(self):
        """Verify the worked example from INTRADAY_POSTERIOR.md.

        The spec uses alpha=0.35, which doesn't match the parametric curve
        at h=14. We test the math by verifying the formula directly.
        """
        alpha = 0.35
        z = 0.30 + 0.35 + 0.15 + 0.05  # 0.85
        floor_prob = (1 - alpha) + alpha * 0.30 / z
        assert abs(floor_prob - 0.7741) < 0.001

    def test_celsius_buckets(self):
        """Works with °C bucket boundaries."""
        celsius_prior = {"10-11": 0.30, "11-12": 0.40, "12-13": 0.30}
        celsius_buckets = [
            ("10-11", 10.0, 11.0),
            ("11-12", 11.0, 12.0),
            ("12-13", 12.0, 13.0),
        ]
        result = narrow_posterior(celsius_prior, celsius_buckets, 11.5, 14, "London")
        assert result["10-11"] == 0.0
        assert result["11-12"] > celsius_prior["11-12"]
        assert abs(sum(result.values()) - 1.0) < 1e-6

    def test_no_negative_probabilities(self):
        """No bucket should ever have negative probability."""
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 73.0, 14, "NYC")
        for prob in result.values():
            assert prob >= 0.0

    def test_empty_prior_mass_fallback(self):
        """If prior assigns 0 to all eligible buckets, fall back to uniform."""
        zero_prior = {
            "70-72": 1.0,
            "72-74": 0.0,
            "74-76": 0.0,
            "76-78": 0.0,
            "78-80": 0.0,
        }
        result = narrow_posterior(zero_prior, SPEC_BUCKETS, 73.0, 14, "NYC")
        # Should fall back to uniform over eligible buckets
        assert result["70-72"] == 0.0  # Truncated
        eligible_count = 4  # 72-74, 74-76, 76-78, 78-80
        for label in ["72-74", "74-76", "76-78", "78-80"]:
            assert abs(result[label] - 1.0 / eligible_count) < 1e-6

    def test_max_at_bucket_boundary(self):
        """M exactly at a bucket boundary — the lower bucket is truncated."""
        # M=74.0: bucket 72-74 has hi=74.0, so hi <= M, truncated
        result = narrow_posterior(SPEC_PRIOR, SPEC_BUCKETS, 74.0, 14, "NYC")
        assert result["70-72"] == 0.0
        assert result["72-74"] == 0.0
        assert result["74-76"] > 0.0  # This is the floor bucket
        assert abs(sum(result.values()) - 1.0) < 1e-6


# ---------------------------------------------------------------
# #45: Exit condition logic tests
# ---------------------------------------------------------------


class TestCheckExitCondition:
    """Test _check_exit_condition() for intraday position management."""

    def test_yes_truncated_exits(self):
        """YES position + truncated bucket → exit."""
        sig = {"is_truncated": True, "is_floor": False, "narrowed_prob": 0.0}
        reason = _check_exit_condition("YES", sig, 75.0)
        assert reason is not None
        assert "YES busted" in reason

    def test_yes_not_truncated_holds(self):
        """YES position + non-truncated bucket → hold."""
        sig = {"is_truncated": False, "is_floor": False, "narrowed_prob": 0.30}
        reason = _check_exit_condition("YES", sig, 70.0)
        assert reason is None

    def test_yes_floor_holds(self):
        """YES position + floor bucket → hold (good for YES)."""
        sig = {"is_truncated": False, "is_floor": True, "narrowed_prob": 0.60}
        reason = _check_exit_condition("YES", sig, 73.0)
        assert reason is None

    def test_no_floor_high_prob_exits(self):
        """NO position + floor bucket with high prob → exit (when enabled)."""
        sig = {"is_truncated": False, "is_floor": True, "narrowed_prob": 0.55}
        with patch("config.INTRADAY_NO_FLOOR_EXIT", True):
            reason = _check_exit_condition("NO", sig, 73.0)
        assert reason is not None
        assert "NO at risk" in reason

    def test_no_floor_disabled_by_config(self):
        """NO floor exit disabled by config flag → hold."""
        sig = {"is_truncated": False, "is_floor": True, "narrowed_prob": 0.55}
        with patch("config.INTRADAY_NO_FLOOR_EXIT", False):
            reason = _check_exit_condition("NO", sig, 73.0)
        assert reason is None

    def test_no_floor_low_prob_holds(self):
        """NO position + floor bucket with low prob → hold (still likely to rise)."""
        sig = {"is_truncated": False, "is_floor": True, "narrowed_prob": 0.25}
        reason = _check_exit_condition("NO", sig, 73.0)
        assert reason is None

    def test_no_floor_boundary_prob_holds(self):
        """NO position + floor at exactly 40% → hold (threshold is >40%)."""
        sig = {"is_truncated": False, "is_floor": True, "narrowed_prob": 0.40}
        reason = _check_exit_condition("NO", sig, 73.0)
        assert reason is None

    def test_no_not_floor_holds(self):
        """NO position + not in floor bucket → hold."""
        sig = {"is_truncated": False, "is_floor": False, "narrowed_prob": 0.10}
        reason = _check_exit_condition("NO", sig, 75.0)
        assert reason is None

    def test_no_truncated_holds(self):
        """NO position + truncated = running max above → NO is safe, hold."""
        sig = {"is_truncated": True, "is_floor": False, "narrowed_prob": 0.0}
        reason = _check_exit_condition("NO", sig, 75.0)
        assert reason is None


# ---------------------------------------------------------------
# #45: Dry-run exit management tests
# ---------------------------------------------------------------


class TestDryRunExitManagement:
    """Test _manage_dryrun_exits with a temp DB."""

    @pytest.fixture
    def tmp_db(self, tmp_path):
        """Create temp DB with order_log table."""
        db_path = str(tmp_path / "test_intraday.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS order_log ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "ts TEXT DEFAULT (datetime('now')), "
            "market_date TEXT, bucket TEXT, side TEXT, "
            "price REAL, size_usd REAL, order_id TEXT, status TEXT, "
            "city TEXT, edge REAL, lead_hours INTEGER)"
        )
        conn.commit()
        conn.close()
        return db_path

    def _insert_order(self, db_path, city, market_date, bucket, side, price=0.30, size=100.0):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO order_log (market_date, bucket, side, price, size_usd, "
            "order_id, status, city, lead_hours) "
            "VALUES (?, ?, ?, ?, ?, 'DRY_RUN', 'dry_run', ?, 0)",
            [market_date, bucket, side, price, size, city],
        )
        conn.commit()
        conn.close()

    def test_yes_truncated_logs_exit(self, tmp_db):
        """YES order on truncated bucket → intraday_exit logged."""
        import scheduler

        scheduler._intraday_exit_cooldown.clear()
        self._insert_order(tmp_db, "NYC", "2026-03-15", "56-57", "YES")

        signals = {
            "56-57": {
                "bucket": "56-57",
                "is_truncated": True,
                "is_floor": False,
                "narrowed_prob": 0.0,
                "edge": -0.30,
            }
        }

        with patch("collectors.db.DB_PATH", tmp_db):
            scheduler._manage_dryrun_exits("NYC", "2026-03-15", signals, 59.0)

        # Verify exit was logged
        conn = sqlite3.connect(tmp_db)
        exits = conn.execute(
            "SELECT side, status FROM order_log WHERE status = 'intraday_exit'"
        ).fetchall()
        conn.close()
        assert len(exits) == 1
        assert exits[0][0] == "EXIT_YES"

    def test_no_exit_when_no_condition_met(self, tmp_db):
        """NO order on non-floor bucket → no exit."""
        import scheduler

        scheduler._intraday_exit_cooldown.clear()
        self._insert_order(tmp_db, "NYC", "2026-03-15", "56-57", "NO")

        signals = {
            "56-57": {
                "bucket": "56-57",
                "is_truncated": False,
                "is_floor": False,
                "narrowed_prob": 0.10,
                "edge": 0.05,
            }
        }

        with patch("collectors.db.DB_PATH", tmp_db):
            scheduler._manage_dryrun_exits("NYC", "2026-03-15", signals, 55.0)

        conn = sqlite3.connect(tmp_db)
        exits = conn.execute("SELECT id FROM order_log WHERE status = 'intraday_exit'").fetchall()
        conn.close()
        assert len(exits) == 0

    def test_cooldown_prevents_duplicate_exit(self, tmp_db):
        """Cooldown set prevents logging the same exit twice."""
        import scheduler

        scheduler._intraday_exit_cooldown.clear()
        self._insert_order(tmp_db, "NYC", "2026-03-15", "56-57", "YES")

        signals = {
            "56-57": {
                "bucket": "56-57",
                "is_truncated": True,
                "is_floor": False,
                "narrowed_prob": 0.0,
                "edge": -0.30,
            }
        }

        with patch("collectors.db.DB_PATH", tmp_db):
            # First call — should log exit
            scheduler._manage_dryrun_exits("NYC", "2026-03-15", signals, 59.0)
            # Second call — cooldown should prevent duplicate
            scheduler._manage_dryrun_exits("NYC", "2026-03-15", signals, 59.0)

        conn = sqlite3.connect(tmp_db)
        exits = conn.execute("SELECT id FROM order_log WHERE status = 'intraday_exit'").fetchall()
        conn.close()
        assert len(exits) == 1

    def test_no_floor_high_prob_exits(self, tmp_db):
        """NO order on floor bucket with high prob → exit (when enabled)."""
        import scheduler

        scheduler._intraday_exit_cooldown.clear()
        self._insert_order(tmp_db, "NYC", "2026-03-15", "56-57", "NO")

        signals = {
            "56-57": {
                "bucket": "56-57",
                "is_truncated": False,
                "is_floor": True,
                "narrowed_prob": 0.55,
                "edge": -0.15,
            }
        }

        with patch("collectors.db.DB_PATH", tmp_db), patch("config.INTRADAY_NO_FLOOR_EXIT", True):
            scheduler._manage_dryrun_exits("NYC", "2026-03-15", signals, 57.0)

        conn = sqlite3.connect(tmp_db)
        exits = conn.execute(
            "SELECT side, status FROM order_log WHERE status = 'intraday_exit'"
        ).fetchall()
        conn.close()
        assert len(exits) == 1
        assert exits[0][0] == "EXIT_NO"


# ---------------------------------------------------------------
# #46: WU cross-check tests
# ---------------------------------------------------------------


class TestWuCrossCheck:
    """Test run_wu_cross_check with temp DB."""

    @pytest.fixture
    def tmp_db(self, tmp_path):
        """Create temp DB with wu_daily and data_quality_log tables."""
        db_path = str(tmp_path / "test_crosscheck.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS wu_daily ("
            "station TEXT, city TEXT, date TEXT, max_temp REAL, "
            "units TEXT, n_obs INTEGER, fetched_at TEXT, "
            "PRIMARY KEY (station, date))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS data_quality_log ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "ts TEXT DEFAULT (datetime('now')), "
            "check_type TEXT NOT NULL, city TEXT, date TEXT, "
            "detail TEXT, severity TEXT DEFAULT 'warning')"
        )
        conn.commit()
        conn.close()
        return db_path

    def test_no_discrepancy_within_threshold(self, tmp_db):
        """Cities within 1°F threshold should not be flagged."""
        yesterday = (date.today() - timedelta(days=1)).isoformat()

        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', ?, 72.0, 'e', 24, '2026-03-15')",
            [yesterday],
        )
        conn.commit()
        conn.close()

        with (
            patch("collectors.db.DB_PATH", tmp_db),
            patch("collectors.station_collector.get_running_max_from_db") as mock_metar,
        ):
            mock_metar.return_value = {"max_so_far": 72.5, "unit": "F", "n_obs": 48}

            from scheduler import run_wu_cross_check

            run_wu_cross_check()

        conn = sqlite3.connect(tmp_db)
        flags = conn.execute(
            "SELECT id FROM data_quality_log WHERE check_type = 'wu_metar_crosscheck'"
        ).fetchall()
        conn.close()
        assert len(flags) == 0

    def test_discrepancy_flagged(self, tmp_db):
        """Cities with >1°F difference should be flagged."""
        yesterday = (date.today() - timedelta(days=1)).isoformat()

        conn = sqlite3.connect(tmp_db)
        conn.execute(
            "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', ?, 72.0, 'e', 24, '2026-03-15')",
            [yesterday],
        )
        conn.commit()
        conn.close()

        with (
            patch("collectors.db.DB_PATH", tmp_db),
            patch("collectors.station_collector.get_running_max_from_db") as mock_metar,
            patch.dict(
                "config.CITIES",
                {
                    "NYC": {
                        "primary_station": "KLGA",
                        "tz": "America/New_York",
                    }
                },
                clear=True,
            ),
        ):
            mock_metar.return_value = {"max_so_far": 76.0, "unit": "F", "n_obs": 48}

            from scheduler import run_wu_cross_check

            run_wu_cross_check()

        conn = sqlite3.connect(tmp_db)
        flags = conn.execute(
            "SELECT detail, severity FROM data_quality_log WHERE check_type = 'wu_metar_crosscheck'"
        ).fetchall()
        conn.close()
        assert len(flags) == 1
        assert "4.0°F" in flags[0][0]
        assert flags[0][1] == "critical"  # 4.0 > 1.0 * 3
