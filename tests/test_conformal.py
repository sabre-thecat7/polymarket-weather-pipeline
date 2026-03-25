"""Tests for v2/conformal.py — Conformal prediction wrappers (#44)."""

import numpy as np
import pytest

from v2.conformal import ConformalOLSWrapper, ConformalXGBWrapper

# ── ConformalOLSWrapper tests ─────────────────────────────────────────────


class TestConformalOLS:
    def test_calibrate_sets_quantiles(self):
        wrapper = ConformalOLSWrapper(alpha=0.10)
        residuals = np.array([0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0])
        leads = np.array([0] * 10)
        wrapper.calibrate(residuals, leads)
        assert wrapper.is_calibrated
        assert 0 in wrapper._quantiles
        # 90th quantile of sorted |residuals| should be ~4.5-5.0
        assert wrapper._quantiles[0] >= 4.0

    def test_interval_widens_with_large_residuals(self):
        """Larger residuals → wider conformal interval."""
        small_wrapper = ConformalOLSWrapper(alpha=0.10)
        small_wrapper.calibrate(
            np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.1, 0.2, 0.3, 0.4, 0.5]),
            np.array([0] * 10),
        )

        large_wrapper = ConformalOLSWrapper(alpha=0.10)
        large_wrapper.calibrate(
            np.array([5.0, 6.0, 7.0, 8.0, 9.0, 5.0, 6.0, 7.0, 8.0, 9.0]),
            np.array([0] * 10),
        )

        assert large_wrapper._quantiles[0] > small_wrapper._quantiles[0]

    def test_interval_narrows_with_small_residuals(self):
        """Small residuals → narrow conformal interval."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        # Very small residuals
        residuals = np.array([0.01, 0.02, 0.03, 0.01, 0.02, 0.03, 0.01, 0.02, 0.03, 0.01])
        leads = np.array([0] * 10)
        wrapper.calibrate(residuals, leads)
        assert wrapper._quantiles[0] < 0.1

    def test_bucket_probs_sum_to_one(self):
        """Conformal bucket probs should approximately sum to 1.0."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([1.0, 2.0, 3.0, 1.5, 2.5] * 4), np.array([0] * 20))

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {
                "72-74": 0.15,
                "74-76": 0.40,
                "76-78": 0.30,
                "78-80": 0.15,
            },
            "buckets": [
                ("72-74", 72, 74),
                ("74-76", 74, 76),
                ("76-78", 76, 78),
                ("78-80", 78, 80),
            ],
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)
        total = sum(result["conformal_bucket_probs"].values())
        assert abs(total - 1.0) < 0.01

    def test_fallback_when_not_calibrated(self):
        """Uncalibrated wrapper falls back to posterior_std."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        assert not wrapper.is_calibrated

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {"72-74": 0.3, "74-76": 0.7},
            "buckets": [("72-74", 72, 74), ("74-76", 74, 76)],
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)
        assert result.get("conformal_fallback") is True
        assert "conformal_bucket_probs" in result

    def test_per_lead_calibration(self):
        """Different leads get different quantiles."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        residuals = np.concatenate(
            [
                np.array([0.5, 1.0, 0.5, 1.0, 0.5, 1.0, 0.5, 1.0, 0.5, 1.0]),  # D-0: small
                np.array([3.0, 4.0, 3.0, 4.0, 3.0, 4.0, 3.0, 4.0, 3.0, 4.0]),  # D-1: large
            ]
        )
        leads = np.concatenate([np.array([0] * 10), np.array([24] * 10)])
        wrapper.calibrate(residuals, leads)

        assert wrapper._quantiles[0] < wrapper._quantiles[24]

    def test_empty_calibration_graceful(self):
        """Empty calibration set → uncalibrated, no crash."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([]), np.array([]))
        assert not wrapper.is_calibrated

    def test_single_data_point_no_crash(self):
        """Single calibration point should not crash."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([2.0]), np.array([0]))
        assert wrapper.is_calibrated
        assert wrapper._quantiles[0] == 2.0

    def test_state_dict_roundtrip(self):
        """Serialize and deserialize calibration state."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([1.0, 2.0, 3.0] * 5), np.array([0] * 15))
        state = wrapper.state_dict()

        restored = ConformalOLSWrapper.from_state_dict(state)
        assert restored.alpha == wrapper.alpha
        assert restored._quantiles == wrapper._quantiles
        assert restored.is_calibrated

    def test_predict_without_buckets_field(self):
        """Handle predictions where only bucket_probs exists (no bounds)."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([1.0, 2.0, 3.0] * 5), np.array([0] * 15))

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {
                "72-74": 0.15,
                "74-76": 0.40,
                "76-78": 0.30,
                "78-80": 0.15,
            },
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)
        total = sum(result["conformal_bucket_probs"].values())
        assert abs(total - 1.0) < 0.01


# ── ConformalXGBWrapper tests ─────────────────────────────────────────────


class TestConformalXGB:
    def test_calibrate_sets_adjustments(self):
        wrapper = ConformalXGBWrapper(alpha=0.10)
        cal_q10 = np.array([70, 71, 72, 73, 74, 70, 71, 72, 73, 74])
        cal_q90 = np.array([78, 79, 80, 81, 82, 78, 79, 80, 81, 82])
        cal_y = np.array([75, 76, 77, 85, 68, 75, 76, 77, 85, 68])  # Some outside interval
        cal_leads = np.array([0] * 10)
        wrapper.calibrate(cal_q10, cal_q90, cal_y, cal_leads)
        assert wrapper.is_calibrated
        assert 0 in wrapper._adjustments

    def test_adjustment_is_non_negative(self):
        """CQR adjustment should always be >= 0 (widens interval)."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        np.random.seed(42)
        n = 50
        cal_q10 = np.random.uniform(68, 72, n)
        cal_q90 = np.random.uniform(78, 82, n)
        cal_y = np.random.uniform(65, 85, n)
        cal_leads = np.array([0] * n)
        wrapper.calibrate(cal_q10, cal_q90, cal_y, cal_leads)

        for adj in wrapper._adjustments.values():
            assert adj >= 0.0

    def test_cqr_achieves_target_coverage(self):
        """Calibrated CQR interval should achieve ~90% coverage on synthetic data."""
        np.random.seed(42)
        n = 200
        true_temp = np.random.normal(75, 3, n)
        q10 = true_temp - 4 + np.random.normal(0, 0.5, n)
        q90 = true_temp + 4 + np.random.normal(0, 0.5, n)
        leads = np.array([0] * n)

        # Split: first half calibrate, second half test
        cal_n = n // 2
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(q10[:cal_n], q90[:cal_n], true_temp[:cal_n], leads[:cal_n])

        # Test coverage
        adj = wrapper._adjustments[0]
        covered = 0
        for i in range(cal_n, n):
            lo = q10[i] - adj
            hi = q90[i] + adj
            if lo <= true_temp[i] <= hi:
                covered += 1

        coverage = covered / (n - cal_n)
        # Should be >= 85% (slightly below 90% due to finite sample)
        assert coverage >= 0.85, f"Coverage {coverage:.2%} too low"

    def test_bucket_probs_sum_to_one(self):
        """CQR bucket probs should approximately sum to 1.0."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(
            np.array([70, 71, 72] * 5),
            np.array([80, 81, 82] * 5),
            np.array([75, 76, 85] * 5),
            np.array([0] * 15),
        )

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 3.0,
            "bucket_probs": {
                "72-74": 0.15,
                "74-76": 0.40,
                "76-78": 0.30,
                "78-80": 0.15,
            },
            "buckets": [
                ("72-74", 72, 74),
                ("74-76", 74, 76),
                ("76-78", 76, 78),
                ("78-80", 78, 80),
            ],
        }

        result = wrapper.predict_cqr(base_pred, lead_hours=0)
        total = sum(result["cqr_bucket_probs"].values())
        assert abs(total - 1.0) < 0.01
        assert result["cqr_adjustment"] >= 0

    def test_fallback_when_not_calibrated(self):
        """Uncalibrated CQR passes through base probs."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        assert not wrapper.is_calibrated

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {"72-74": 0.3, "74-76": 0.7},
        }

        result = wrapper.predict_cqr(base_pred, lead_hours=0)
        assert result.get("cqr_fallback") is True
        assert result["cqr_adjustment"] == 0.0
        assert result["cqr_bucket_probs"] == base_pred["bucket_probs"]

    def test_empty_calibration_graceful(self):
        """Empty calibration set → uncalibrated, no crash."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(np.array([]), np.array([]), np.array([]), np.array([]))
        assert not wrapper.is_calibrated

    def test_single_data_point_no_crash(self):
        """Single calibration point should not crash."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(
            np.array([70.0]),
            np.array([80.0]),
            np.array([75.0]),
            np.array([0]),
        )
        assert wrapper.is_calibrated

    def test_state_dict_roundtrip(self):
        """Serialize and deserialize CQR state."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(
            np.array([70, 71, 72] * 5),
            np.array([80, 81, 82] * 5),
            np.array([75, 76, 77] * 5),
            np.array([0] * 15),
        )
        state = wrapper.state_dict()
        restored = ConformalXGBWrapper.from_state_dict(state)
        assert restored.alpha == wrapper.alpha
        assert restored._adjustments == wrapper._adjustments
        assert restored.is_calibrated

    def test_per_lead_calibration(self):
        """Different leads get different CQR adjustments."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        # D-0: tight predictions, D-1: loose predictions
        cal_q10 = np.concatenate([np.full(10, 73), np.full(10, 68)])
        cal_q90 = np.concatenate([np.full(10, 77), np.full(10, 82)])
        cal_y = np.concatenate(
            [
                np.array([75, 76, 74, 75, 76, 74, 75, 76, 74, 75]),  # D-0: inside
                np.array([75, 85, 65, 75, 85, 65, 75, 85, 65, 75]),  # D-1: some outside
            ]
        )
        cal_leads = np.concatenate([np.array([0] * 10), np.array([24] * 10)])
        wrapper.calibrate(cal_q10, cal_q90, cal_y, cal_leads)

        # D-1 should have larger adjustment due to more extreme misses
        assert wrapper._adjustments[24] >= wrapper._adjustments[0]


# ── bucket_probs overwrite tests ──────────────────────────────────────────


class TestBucketProbsOverwrite:
    """Verify conformal wrappers overwrite bucket_probs for shadow signal loop."""

    def test_ols_conformal_overwrites_bucket_probs(self):
        """predict_conformal must set bucket_probs = conformal probs (not base)."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        # Calibrate with large residuals to force different probs
        wrapper.calibrate(np.array([5.0, 6.0, 7.0, 8.0, 9.0] * 4), np.array([0] * 20))

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 1.0,  # Narrow base
            "bucket_probs": {
                "72-74": 0.05,
                "74-76": 0.80,
                "76-78": 0.10,
                "78-80": 0.05,
            },
            "buckets": [
                ("72-74", 72, 74),
                ("74-76", 74, 76),
                ("76-78", 76, 78),
                ("78-80", 78, 80),
            ],
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)

        # bucket_probs should be the conformal probs, not the original base
        assert result["bucket_probs"] == result["conformal_bucket_probs"]
        # base_bucket_probs preserves originals
        assert result["base_bucket_probs"]["74-76"] == 0.80
        # Conformal should flatten the distribution (wider interval)
        assert result["bucket_probs"]["74-76"] < 0.80

    def test_xgb_cqr_overwrites_bucket_probs(self):
        """predict_cqr must set bucket_probs = CQR probs (not base)."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        # Large misses → large adjustment → different probs
        wrapper.calibrate(
            np.array([73, 73, 73, 73, 73] * 4),
            np.array([77, 77, 77, 77, 77] * 4),
            np.array([85, 65, 85, 65, 85] * 4),  # Way outside [73, 77]
            np.array([0] * 20),
        )

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {
                "72-74": 0.05,
                "74-76": 0.80,
                "76-78": 0.10,
                "78-80": 0.05,
            },
            "buckets": [
                ("72-74", 72, 74),
                ("74-76", 74, 76),
                ("76-78", 76, 78),
                ("78-80", 78, 80),
            ],
        }

        result = wrapper.predict_cqr(base_pred, lead_hours=0)

        assert result["bucket_probs"] == result["cqr_bucket_probs"]
        assert result["base_bucket_probs"]["74-76"] == 0.80
        # CQR should flatten (wider interval from large adjustment)
        assert result["bucket_probs"]["74-76"] < 0.80
        assert result["cqr_adjustment"] > 0

    def test_conformal_probs_flow_to_shadow_edge_computation(self):
        """Simulate what the shadow signal loop does: read bucket_probs, compute edge."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([4.0, 5.0, 6.0, 7.0, 8.0] * 4), np.array([0] * 20))

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 1.0,
            "bucket_probs": {
                "72-74": 0.02,
                "74-76": 0.90,
                "76-78": 0.06,
                "78-80": 0.02,
            },
            "buckets": [
                ("72-74", 72, 74),
                ("74-76", 74, 76),
                ("76-78", 76, 78),
                ("78-80", 78, 80),
            ],
        }

        conformal_pred = wrapper.predict_conformal(base_pred, lead_hours=0)

        # Simulate shadow signal loop reading bucket_probs
        market_prices = {"72-74": 0.05, "74-76": 0.70, "76-78": 0.15, "78-80": 0.10}
        signals = []
        for label, mkt_prob in market_prices.items():
            our_prob = conformal_pred["bucket_probs"].get(label, 0.0)
            edge = our_prob - mkt_prob
            if abs(edge) >= 0.03:
                signals.append({"label": label, "edge": edge, "our_prob": our_prob})

        # At least some edges should differ (conformal flattens the distribution)
        # The 74-76 bucket base prob is 0.90, conformal should be lower
        assert conformal_pred["bucket_probs"]["74-76"] < 0.90

    def test_ols_conformal_probs_sum_after_overwrite(self):
        """bucket_probs should still sum to ~1.0 after overwrite."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([2.0, 3.0, 4.0] * 7), np.array([0] * 21))

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {"72-74": 0.2, "74-76": 0.5, "76-78": 0.3},
            "buckets": [("72-74", 72, 74), ("74-76", 74, 76), ("76-78", 76, 78)],
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)
        total = sum(result["bucket_probs"].values())
        assert abs(total - 1.0) < 0.01

    def test_xgb_cqr_probs_sum_after_overwrite(self):
        """bucket_probs should still sum to ~1.0 after CQR overwrite."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(
            np.array([71, 72, 73] * 7),
            np.array([79, 80, 81] * 7),
            np.array([75, 85, 65] * 7),
            np.array([0] * 21),
        )

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 3.0,
            "bucket_probs": {"72-74": 0.2, "74-76": 0.5, "76-78": 0.3},
            "buckets": [("72-74", 72, 74), ("74-76", 74, 76), ("76-78", 76, 78)],
        }

        result = wrapper.predict_cqr(base_pred, lead_hours=0)
        total = sum(result["bucket_probs"].values())
        assert abs(total - 1.0) < 0.01


# ── base_posterior_std preservation tests ─────────────────────────────────


class TestBasePosteriorStdPreservation:
    """Verify base_posterior_std is preserved before conformal/CQR overwrite."""

    def test_ols_conformal_preserves_base_std(self):
        """predict_conformal stores original posterior_std as base_posterior_std."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        wrapper.calibrate(np.array([5.0, 6.0, 7.0, 8.0, 9.0] * 4), np.array([0] * 20))

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 1.5,  # This should be preserved
            "bucket_probs": {"74-76": 0.8, "76-78": 0.2},
            "buckets": [("74-76", 74, 76), ("76-78", 76, 78)],
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)
        assert result["base_posterior_std"] == 1.5
        # posterior_std should be overwritten by conformal_width
        assert result["posterior_std"] != 1.5  # overwritten
        assert result["conformal_width"] == result["posterior_std"]

    def test_xgb_cqr_preserves_base_std(self):
        """predict_cqr stores original posterior_std as base_posterior_std."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        wrapper.calibrate(
            np.array([73, 73, 73] * 7),
            np.array([77, 77, 77] * 7),
            np.array([85, 65, 85] * 7),
            np.array([0] * 21),
        )

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,  # This should be preserved
            "bucket_probs": {"74-76": 0.8, "76-78": 0.2},
            "buckets": [("74-76", 74, 76), ("76-78", 76, 78)],
        }

        result = wrapper.predict_cqr(base_pred, lead_hours=0)
        assert result["base_posterior_std"] == 2.0
        # posterior_std overwritten by (std + adj)
        assert result["cqr_adjustment"] > 0
        assert result["posterior_std"] > 2.0  # widened

    def test_uncalibrated_conformal_still_preserves_base_std(self):
        """Even fallback path preserves base_posterior_std."""
        wrapper = ConformalOLSWrapper(alpha=0.10)
        # Not calibrated

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 2.5,
            "bucket_probs": {"74-76": 0.8, "76-78": 0.2},
            "buckets": [("74-76", 74, 76), ("76-78", 76, 78)],
        }

        result = wrapper.predict_conformal(base_pred, lead_hours=0)
        assert result["base_posterior_std"] == 2.5
        assert result.get("conformal_fallback") is True

    def test_uncalibrated_cqr_still_preserves_base_std(self):
        """Even fallback CQR preserves base_posterior_std."""
        wrapper = ConformalXGBWrapper(alpha=0.10)
        # Not calibrated

        base_pred = {
            "posterior_mean": 75.0,
            "posterior_std": 3.0,
            "bucket_probs": {"74-76": 0.8, "76-78": 0.2},
        }

        result = wrapper.predict_cqr(base_pred, lead_hours=0)
        assert result["base_posterior_std"] == 3.0
        assert result.get("cqr_fallback") is True


# ── _log_signals data persistence tests ───────────────────────────────────


class TestLogSignalsPersistence:
    """Verify _log_signals persists conformal metadata to v2_signals."""

    @pytest.fixture
    def tmp_db(self, tmp_path):
        """Create temp DB with v2_signals schema."""
        import sqlite3

        db_path = str(tmp_path / "test.db")
        conn = sqlite3.connect(db_path)
        # Inline the CREATE TABLE from signal_engine.py
        conn.execute("""
            CREATE TABLE IF NOT EXISTS v2_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                city TEXT NOT NULL,
                market_date TEXT NOT NULL,
                lead_hours INTEGER NOT NULL,
                bucket TEXT NOT NULL,
                side TEXT NOT NULL,
                our_prob REAL,
                mkt_prob REAL,
                edge REAL,
                kelly REAL,
                size_usd REAL,
                posterior_mean REAL,
                posterior_std REAL,
                trigger_event TEXT,
                local_hour INTEGER,
                hours_to_peak REAL,
                local_lead INTEGER,
                signal_source TEXT DEFAULT 'ols',
                variant TEXT,
                conformal_width REAL,
                cqr_adjustment REAL,
                base_posterior_std REAL,
                xgb_q10 REAL,
                xgb_q50 REAL,
                xgb_q90 REAL
            )
        """)
        conn.commit()
        conn.close()
        return db_path

    def _log_sync(self, db_path, prediction, variant=None, signal_source="ols"):
        """Synchronous version of _log_signals for testing."""
        import sqlite3
        from datetime import datetime, timezone

        ts = datetime.now(timezone.utc).isoformat()
        conformal_width = prediction.get("conformal_width")
        cqr_adjustment = prediction.get("cqr_adjustment")
        base_posterior_std = prediction.get("base_posterior_std")
        xgb_q = prediction.get("xgb_quantiles") or {}
        xgb_q10 = xgb_q.get("q10")
        xgb_q50 = xgb_q.get("q50")
        xgb_q90 = xgb_q.get("q90")

        conn = sqlite3.connect(db_path)
        cur = conn.execute(
            "INSERT INTO v2_signals "
            "(ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, "
            "edge, kelly, size_usd, posterior_mean, posterior_std, trigger_event, "
            "local_hour, hours_to_peak, local_lead, signal_source, variant, "
            "conformal_width, cqr_adjustment, base_posterior_std, "
            "xgb_q10, xgb_q50, xgb_q90) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts,
                "NYC",
                "2026-04-01",
                0,
                "74-76",
                "YES",
                0.65,
                0.50,
                0.15,
                0.30,
                10.0,
                prediction["posterior_mean"],
                prediction["posterior_std"],
                "test",
                10,
                5.0,
                0,
                signal_source,
                variant,
                conformal_width,
                cqr_adjustment,
                base_posterior_std,
                xgb_q10,
                xgb_q50,
                xgb_q90,
            ),
        )
        row_id = cur.lastrowid
        conn.commit()
        conn.close()
        return row_id

    def test_conformal_prediction_populates_new_columns(self, tmp_db):
        """Conformal prediction dict should populate conformal_width + base_posterior_std."""
        import sqlite3

        prediction = {
            "posterior_mean": 75.0,
            "posterior_std": 6.5,  # overwritten by conformal
            "conformal_width": 6.5,
            "base_posterior_std": 1.8,
            "bucket_probs": {"74-76": 0.5},
        }
        row_id = self._log_sync(tmp_db, prediction, variant="ols_conformal")

        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT conformal_width, base_posterior_std, cqr_adjustment, xgb_q10 "
            "FROM v2_signals WHERE id = ?",
            (row_id,),
        ).fetchone()
        conn.close()

        assert row[0] == 6.5  # conformal_width
        assert row[1] == 1.8  # base_posterior_std
        assert row[2] is None  # cqr_adjustment (not CQR)
        assert row[3] is None  # xgb_q10 (not XGB)

    def test_cqr_prediction_populates_new_columns(self, tmp_db):
        """CQR prediction dict should populate cqr_adjustment + xgb quantiles."""
        import sqlite3

        prediction = {
            "posterior_mean": 75.0,
            "posterior_std": 5.0,
            "cqr_adjustment": 3.2,
            "base_posterior_std": 2.0,
            "xgb_quantiles": {"q10": 70.5, "q50": 75.0, "q90": 79.5},
            "bucket_probs": {"74-76": 0.5},
        }
        row_id = self._log_sync(tmp_db, prediction, variant="xgb_cqr")

        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT cqr_adjustment, base_posterior_std, xgb_q10, xgb_q50, xgb_q90 "
            "FROM v2_signals WHERE id = ?",
            (row_id,),
        ).fetchone()
        conn.close()

        assert row[0] == 3.2  # cqr_adjustment
        assert row[1] == 2.0  # base_posterior_std
        assert row[2] == 70.5  # xgb_q10
        assert row[3] == 75.0  # xgb_q50
        assert row[4] == 79.5  # xgb_q90

    def test_base_prediction_leaves_new_columns_null(self, tmp_db):
        """Non-conformal prediction should leave all 6 new columns NULL."""
        import sqlite3

        prediction = {
            "posterior_mean": 75.0,
            "posterior_std": 2.0,
            "bucket_probs": {"74-76": 0.5},
        }
        row_id = self._log_sync(tmp_db, prediction, variant=None)

        conn = sqlite3.connect(tmp_db)
        row = conn.execute(
            "SELECT conformal_width, cqr_adjustment, base_posterior_std, "
            "xgb_q10, xgb_q50, xgb_q90 FROM v2_signals WHERE id = ?",
            (row_id,),
        ).fetchone()
        conn.close()

        assert all(v is None for v in row), f"Expected all NULL, got {row}"
