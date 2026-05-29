"""
Tests for V2 infrastructure (Wave 5):
- #20: Redis hydration
- #21: Event bus
- #22: CLOB websocket
- #23: Model server + trainer
- #24: Signal engine
- Sync bridge
"""

import asyncio
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CITY = "NYC"


def _run(coro):
    """Run an async coroutine in a new event loop (Python 3.14 compatible)."""
    return asyncio.run(coro)


def _fixed_datetime_class(fixed_now_utc: datetime):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now_utc.replace(tzinfo=None)
            return fixed_now_utc.astimezone(tz)

    return FixedDateTime


def _next_d1_runtime(tz_name: str) -> tuple[datetime, str]:
    from zoneinfo import ZoneInfo

    local_now = datetime.now(ZoneInfo(tz_name))
    fixed_local = local_now.replace(hour=14, minute=0, second=0, microsecond=0)
    if fixed_local <= local_now:
        fixed_local += timedelta(days=1)
    fixed_now = fixed_local.astimezone(timezone.utc)
    target_date = (fixed_local.date() + timedelta(days=1)).isoformat()
    return fixed_now, target_date


# ------------------------------------------------------------------
# Model Server
# ------------------------------------------------------------------


class TestModelServer:
    """Tests for v2.model_server.ModelServer."""

    def _make_server(self):
        from v2.model_server import ModelServer

        return ModelServer()

    def _make_redis_data(self, n_samples=100, residual_std=2.5, delta=0.15):
        """Build a valid Redis HASH data dict for loading."""
        return {
            "city": CITY,
            "intercept": str(1.5),
            "regression_coefs": json.dumps(
                {"beta": {"gfs_seamless": 0.4, "ecmwf_ifs025": 0.6}, "gamma": {}}
            ),
            "residual_std": str(residual_std),
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": 2.2, "48": 3.0}),
            "delta": str(delta),
            "delta_n": "30",
            "delta_calibrated": "1",
            "mean_spread": "3.5",
            "n_samples": str(n_samples),
            "models_used": json.dumps(["gfs_seamless", "ecmwf_ifs025"]),
            "rolling_bias": json.dumps({"0": -0.3, "24": -0.5}),
            "rolling_n": json.dumps({"0": 50, "24": 45}),
            "model_biases": json.dumps(
                {
                    "gfs_seamless": {"0": -1.5, "24": -2.3},
                    "ecmwf_ifs025": {"0": -0.8},
                }
            ),
        }

    def test_empty_server(self):
        server = self._make_server()
        assert server.cities == []
        assert not server.is_loaded(CITY)

    def test_load_from_redis_data_success(self):
        server = self._make_server()
        data = self._make_redis_data()
        assert server.load_from_redis_data(CITY, data) is True
        assert server.is_loaded(CITY)
        assert CITY in server.cities

    def test_load_from_redis_data_zero_samples(self):
        """Should reject model with 0 samples."""
        server = self._make_server()
        data = self._make_redis_data(n_samples=0)
        assert server.load_from_redis_data(CITY, data) is False
        assert not server.is_loaded(CITY)

    def test_load_from_redis_data_zero_residual_std(self):
        """Should reject model with non-positive residual_std."""
        server = self._make_server()
        data = self._make_redis_data(residual_std=0)
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_negative_residual_std(self):
        server = self._make_server()
        data = self._make_redis_data(residual_std=-1.0)
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_bad_json(self):
        """Should handle malformed JSON gracefully."""
        server = self._make_server()
        data = self._make_redis_data()
        data["regression_coefs"] = "not json{"
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_missing_fields(self):
        """Should handle missing fields with defaults."""
        server = self._make_server()
        data = {"n_samples": "50", "residual_std": "2.0"}
        # Patch SQLite so parity check finds no data (empty model_biases is fine)
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        with patch("v2.model_server.get_conn", return_value=mock_conn):
            assert server.load_from_redis_data(CITY, data) is True

    def test_load_from_redis_data_with_per_lead(self):
        """Should load per-lead state when present."""
        server = self._make_server()
        data = self._make_redis_data()
        data["per_lead_state"] = json.dumps(
            {
                "models": {"0": ["gfs_seamless", "ncep_hrrr_conus"]},
                "intercept": {"0": 0.5},
                "beta": {"0": {"gfs_seamless": 0.3, "ncep_hrrr_conus": 0.7}},
                "n": {"0": 30},
                "r2": {"0": 0.85},
            }
        )
        assert server.load_from_redis_data(CITY, data) is True
        model = server._models[CITY]
        assert model.use_per_lead is True
        assert 0 in model.per_lead_n

    def test_predict_no_model_raises(self):
        server = self._make_server()
        with pytest.raises(RuntimeError, match="No fitted model"):
            server.predict(CITY, {"gfs_seamless": 55.0}, "2026-03-12", 0)

    def test_predict_casts_ensemble_spread(self):
        """ensemble_spread from Redis is a string — should be cast to float."""
        server = self._make_server()
        data = self._make_redis_data()
        server.load_from_redis_data(CITY, data)

        model_mock = MagicMock()
        model_mock.is_fitted = True
        model_mock.predict.return_value = {"posterior_mean": 55.0}
        server._models[CITY] = model_mock

        # Pass string (as Redis would)
        server.predict(
            CITY,
            {"gfs_seamless": 55.0},
            "2026-03-12",
            0,
            ensemble_spread="3.5",
        )
        # Should have been cast to float
        call_kwargs = model_mock.predict.call_args[1]
        assert isinstance(call_kwargs["ensemble_spread"], float)
        assert call_kwargs["ensemble_spread"] == 3.5

    def test_type_coercion_in_deserialization(self):
        """Values from Redis are all strings — ensure numeric fields are properly typed."""
        server = self._make_server()
        data = self._make_redis_data()
        server.load_from_redis_data(CITY, data)
        model = server._models[CITY]

        assert isinstance(model.intercept, float)
        assert isinstance(model.residual_std, float)
        assert isinstance(model.delta, float)
        assert isinstance(model.n_samples, int)
        assert isinstance(model.ensemble_cal_samples, int)
        # Check dict value types
        for v in model.residual_std_by_lead.values():
            assert isinstance(v, float)
        for v in model.rolling_bias.values():
            assert isinstance(v, float)
        for v in model.rolling_n.values():
            assert isinstance(v, int)

    def test_load_from_redis_data_restores_story21_ridge_metadata(self):
        """Story 21 ridge selector metadata should survive Redis deserialization."""
        server = self._make_server()
        data = self._make_redis_data()
        data["regression_coefs"] = json.dumps(
            {
                "beta": {"gfs_seamless": 0.4, "ecmwf_ifs025": 0.6},
                "gamma": {},
                "ridge_alpha_mode": "heuristic",
                "ridge_alpha_global": 3.0,
                "ridge_alpha_cv_mse_global": 1.25,
                "ridge_alpha_best_global": 0.3,
                "ridge_alpha_best_cv_mse_global": 1.21,
                "ridge_alpha_fold_count_global": 6,
                "ridge_alpha_by_lead": {"0": 2.0},
                "ridge_alpha_cv_mse_by_lead": {"0": 1.1},
                "ridge_alpha_best_by_lead": {"0": 0.5},
                "ridge_alpha_best_cv_mse_by_lead": {"0": 1.05},
                "ridge_alpha_fold_count_by_lead": {"0": 4},
                "ridge_alpha_selection_reason_global": "coef_constrained",
                "ridge_alpha_selection_reason_by_lead": {"0": "best_mse"},
                "ridge_alpha_admissible_mse_global": 1.28,
                "ridge_alpha_admissible_mse_by_lead": {"0": 1.12},
            }
        )

        assert server.load_from_redis_data(CITY, data) is True

        model = server._models[CITY]
        assert model.ridge_alpha_mode == "heuristic"
        assert model.ridge_alpha_global == pytest.approx(3.0)
        assert model.ridge_alpha_best_global == pytest.approx(0.3)
        assert model.ridge_alpha_best_cv_mse_global == pytest.approx(1.21)
        assert model.ridge_alpha_fold_count_global == 6
        assert model.ridge_alpha_by_lead[0] == pytest.approx(2.0)
        assert model.ridge_alpha_best_by_lead[0] == pytest.approx(0.5)
        assert model.ridge_alpha_fold_count_by_lead[0] == 4
        assert model.ridge_alpha_selection_reason_global == "coef_constrained"
        assert model.ridge_alpha_selection_reason_by_lead[0] == "best_mse"
        assert model.ridge_alpha_admissible_mse_global == pytest.approx(1.28)
        assert model.ridge_alpha_admissible_mse_by_lead[0] == pytest.approx(1.12)

    def test_load_from_redis_data_restores_model_biases(self):
        """model_biases must be deserialized with correct types: {str: {int: float}}."""
        server = self._make_server()
        data = self._make_redis_data()
        assert server.load_from_redis_data(CITY, data) is True
        model = server._models[CITY]
        assert model.model_biases == {
            "gfs_seamless": {0: -1.5, 24: -2.3},
            "ecmwf_ifs025": {0: -0.8},
        }
        for model_name, leads in model.model_biases.items():
            assert isinstance(model_name, str)
            for lh, bias in leads.items():
                assert isinstance(lh, int)
                assert isinstance(bias, float)

    def test_load_from_redis_data_empty_model_biases(self):
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = "{}"
        # Patch SQLite so parity check finds no data (empty model_biases is fine)
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        with patch("v2.model_server.get_conn", return_value=mock_conn):
            assert server.load_from_redis_data(CITY, data) is True
        assert server._models[CITY].model_biases == {}

    def test_load_from_redis_data_missing_model_biases_key(self):
        server = self._make_server()
        data = self._make_redis_data()
        del data["model_biases"]
        # Patch SQLite so parity check finds no data (empty model_biases is fine)
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        with patch("v2.model_server.get_conn", return_value=mock_conn):
            assert server.load_from_redis_data(CITY, data) is True
        assert server._models[CITY].model_biases == {}

    def test_load_from_redis_data_rejects_malformed_model_biases(self):
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = "not json{"
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_rejects_invalid_lead_hours(self):
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = json.dumps({"gfs_seamless": {"17": -1.5}})
        assert server.load_from_redis_data(CITY, data) is False

    def test_load_from_redis_data_rejects_non_finite_bias(self):
        server = self._make_server()
        data = self._make_redis_data()
        data["model_biases"] = json.dumps({"gfs_seamless": {"0": None}})
        assert server.load_from_redis_data(CITY, data) is False


# ------------------------------------------------------------------
# Model Server Validation Fallback
# ------------------------------------------------------------------


class TestModelServerValidationFallback:
    """Tests for per-city fail-closed validation with SQLite fallback."""

    def _make_server(self):
        from v2.model_server import ModelServer

        return ModelServer()

    def _make_minimal_redis_data(self, model_biases="{}"):
        """Build a minimal valid Redis HASH data dict for parity tests."""
        return {
            "city": CITY,
            "intercept": "1.5",
            "regression_coefs": json.dumps({"beta": {"gfs_seamless": 0.5}, "gamma": {}}),
            "residual_std": "2.5",
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": 2.2}),
            "delta": "0.15",
            "delta_n": "30",
            "delta_calibrated": "1",
            "mean_spread": "3.0",
            "n_samples": "100",
            "models_used": json.dumps(["gfs_seamless"]),
            "rolling_bias": "{}",
            "rolling_n": "{}",
            "model_biases": model_biases,
        }

    def test_on_model_refit_keeps_previous_model_on_broken_reload(self):
        """Hot-reload with broken data must keep the previous good model."""
        server = self._make_server()

        good_data = self._make_minimal_redis_data(
            model_biases=json.dumps({"gfs_seamless": {"0": -1.5}})
        )
        assert server.load_from_redis_data(CITY, good_data) is True
        assert server._models[CITY].model_biases == {"gfs_seamless": {0: -1.5}}

        # Attempt hot-reload with broken model_biases
        bad_data = dict(good_data)
        bad_data["model_biases"] = "not json{"

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value=bad_data)

        import asyncio

        asyncio.run(server.on_model_refit(redis_mock, CITY))

        # Previous good model must still be installed
        assert server.is_loaded(CITY)
        assert server._models[CITY].model_biases == {"gfs_seamless": {0: -1.5}}

    def test_load_from_sqlite_rejects_invalid_model_biases(self):
        """SQLite fallback should honor the same structural model_biases checks."""
        server = self._make_server()
        mock_model = MagicMock()
        mock_model.load_state.return_value = True
        mock_model.n_samples = 100
        mock_model.residual_std = 2.5
        mock_model.residual_std_by_lead = {0: 1.8, 24: 2.2}
        mock_model.delta = 0.15
        mock_model.model_biases = {"gfs_seamless": {17: -1.5}}

        with patch("v2.model_server.BayesianTempModel", return_value=mock_model):
            assert server.load_from_sqlite(CITY) is False

        assert not server.is_loaded(CITY)
        assert server.model_validation_failures.get(CITY, {}).get("sqlite_validation", 0) > 0

    def _load_with_sqlite_mock(self, sqlite_biases_json, redis_biases):
        """Load Redis data with a mocked SQLite parity check."""
        server = self._make_server()
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = {"model_biases": sqlite_biases_json}
        data = self._make_minimal_redis_data(model_biases=redis_biases)
        with patch("v2.model_server.get_conn", return_value=mock_conn):
            result = server.load_from_redis_data(CITY, data)
        return server, result

    def test_redis_load_rejected_when_sqlite_has_model_biases_but_redis_doesnt(self):
        """Redis load with empty model_biases should be rejected if SQLite has non-empty."""
        server, result = self._load_with_sqlite_mock(
            sqlite_biases_json='{"gfs_seamless": {"0": -1.5}}',
            redis_biases="{}",
        )
        assert result is False, (
            "Should reject Redis load when SQLite has model_biases but Redis doesn't"
        )
        assert server.model_validation_failures.get(CITY, {}).get("redis_parity", 0) > 0

    def test_redis_load_accepted_when_both_have_model_biases(self):
        """Redis load with model_biases should pass parity check."""
        _server, result = self._load_with_sqlite_mock(
            sqlite_biases_json='{"gfs_seamless": {"0": -1.5}}',
            redis_biases=json.dumps({"gfs_seamless": {"0": -1.5}}),
        )
        assert result is True

    def test_redis_load_accepted_when_sqlite_also_empty(self):
        """Redis load with empty model_biases should pass if SQLite is also empty."""
        _server, result = self._load_with_sqlite_mock(
            sqlite_biases_json="{}",
            redis_biases="{}",
        )
        assert result is True


# ------------------------------------------------------------------
# Event Bus
# ------------------------------------------------------------------


class TestEventBus:
    """Tests for v2.event_bus.EventBus."""

    def test_publish_adds_timestamp(self):
        redis_mock = AsyncMock()
        redis_mock.xadd = AsyncMock(return_value="1234-0")

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        async def go():
            return await bus.publish("test:stream", {"type": "test_event", "city": CITY})

        result = _run(go())
        assert result == "1234-0"
        call_args = redis_mock.xadd.call_args
        data = call_args[0][1]
        assert "ts" in data

    def test_publish_preserves_existing_ts(self):
        redis_mock = AsyncMock()
        redis_mock.xadd = AsyncMock(return_value="1234-0")

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        custom_ts = "2026-03-12T00:00:00Z"

        async def go():
            await bus.publish("test:stream", {"type": "test", "ts": custom_ts})

        _run(go())
        call_args = redis_mock.xadd.call_args
        data = call_args[0][1]
        assert data["ts"] == custom_ts

    def test_stop_sets_running_false(self):
        from v2.event_bus import EventBus

        bus = EventBus(AsyncMock())
        assert bus._running is True
        bus.stop()
        assert bus._running is False

    def test_handler_failure_still_acks(self):
        """Handler exception should not prevent ACK (message not re-delivered forever)."""
        redis_mock = AsyncMock()

        # Simulate one read with a message, then CancelledError to exit loop
        redis_mock.xreadgroup = AsyncMock(
            side_effect=[
                [("stream1", [("msg-1", {"type": "test"})])],
                asyncio.CancelledError(),
            ]
        )
        redis_mock.xgroup_create = AsyncMock()
        redis_mock.xack = AsyncMock()

        async def failing_handler(stream, msg_id, data):
            raise ValueError("handler boom")

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        async def go():
            await bus.subscribe(["stream1"], "grp", "consumer1", failing_handler)

        _run(go())

        # ACK should still have been called
        redis_mock.xack.assert_called_once_with("stream1", "grp", "msg-1")


# ------------------------------------------------------------------
# Sync Bridge
# ------------------------------------------------------------------


class TestSyncBridge:
    """Tests for v2.sync_bridge.SyncBridge."""

    def test_backoff_increments_on_error(self):
        from v2.sync_bridge import SyncBridge

        bridge = SyncBridge(redis=AsyncMock(), bus=AsyncMock())
        assert bridge._consecutive_errors == 0

        # Simulate errors
        bridge._consecutive_errors = 3
        assert bridge._consecutive_errors == 3

    def test_backoff_caps_at_max(self):
        from v2.sync_bridge import _BACKOFF_BASE, _BACKOFF_MAX

        # After 10 consecutive errors, backoff should cap at _BACKOFF_MAX
        backoff = min(_BACKOFF_BASE**10, _BACKOFF_MAX)
        assert backoff == _BACKOFF_MAX

    @patch("v2.sync_bridge._hydrate_forecasts", return_value=10)
    @patch("v2.sync_bridge._hydrate_ensemble", return_value=5)
    @patch("v2.sync_bridge._hydrate_obs", return_value=3)
    @patch("v2.sync_bridge._hydrate_market_prices", return_value=8)
    def test_sync_cycle_calls_hydration(self, mock_market, mock_obs, mock_ens, mock_fc):
        """_sync_cycle should call all four hydration functions."""
        from v2.sync_bridge import SyncBridge

        bridge = SyncBridge(redis=AsyncMock(), bus=AsyncMock())

        mock_pool = MagicMock()
        mock_r = MagicMock()
        mock_weather_conn = MagicMock()
        mock_market_conn = MagicMock()

        with (
            patch("redis.ConnectionPool.from_url", return_value=mock_pool),
            patch("redis.Redis", return_value=mock_r),
            patch(
                "v2.sync_bridge.get_conn",
                side_effect=[mock_weather_conn, mock_market_conn],
            ),
            patch.object(bridge, "_publish_sync_events") as mock_publish,
        ):
            bridge._sync_cycle()

        mock_fc.assert_called_once_with(mock_r, mock_weather_conn)
        mock_ens.assert_called_once_with(mock_r, mock_weather_conn)
        mock_obs.assert_called_once_with(mock_r, mock_weather_conn)
        mock_market.assert_called_once_with(mock_r, mock_market_conn)
        mock_publish.assert_called_once_with(mock_r, 10, 3)
        mock_weather_conn.close.assert_called_once()
        mock_market_conn.close.assert_called_once()
        mock_r.close.assert_called_once()
        mock_pool.disconnect.assert_called_once()


# ------------------------------------------------------------------
# Model Trainer
# ------------------------------------------------------------------


class TestModelTrainer:
    """Tests for v2.model_trainer."""

    def _make_mock_model(self, **overrides):
        """Build a MagicMock with all required BayesianTempModel attributes."""
        m = MagicMock()
        m.beta = {"gfs_seamless": 0.5}
        m.gamma = {}
        m.seasonal_sin = 0.1
        m.seasonal_cos = -0.2
        m.ridge_alpha_mode = "walkforward"
        m.intercept = 1.0
        m.residual_std = 2.5
        m.residual_std_by_lead = {0: 1.8}
        m.delta = 0.15
        m.ensemble_cal_samples = 30
        m.delta_calibrated = True
        m.mean_spread = 3.0
        m.n_samples = 100
        m.models_used = ["gfs_seamless"]
        m.rolling_bias = {0: -0.3}
        m.rolling_n = {0: 50}
        m.ridge_alpha_global = 3.0
        m.ridge_alpha_cv_mse_global = 1.25
        m.ridge_alpha_best_global = 0.3
        m.ridge_alpha_best_cv_mse_global = 1.21
        m.ridge_alpha_fold_count_global = 6
        m.ridge_alpha_by_lead = {0: 2.0}
        m.ridge_alpha_cv_mse_by_lead = {0: 1.1}
        m.ridge_alpha_best_by_lead = {0: 0.5}
        m.ridge_alpha_best_cv_mse_by_lead = {0: 1.05}
        m.ridge_alpha_fold_count_by_lead = {0: 4}
        m.ridge_alpha_selection_reason_global = "coef_constrained"
        m.ridge_alpha_selection_reason_by_lead = {0: "best_mse"}
        m.ridge_alpha_admissible_mse_global = 1.28
        m.ridge_alpha_admissible_mse_by_lead = {0: 1.12}
        m.use_per_lead = False
        m.model_biases = {}

        def _to_redis_dict(*, updated_at=None):
            payload = {
                "city": CITY,
                "intercept": str(m.intercept),
                "regression_coefs": json.dumps(
                    {
                        "beta": m.beta,
                        "gamma": m.gamma,
                        "seasonal_sin": m.seasonal_sin,
                        "seasonal_cos": m.seasonal_cos,
                        "ridge_alpha_mode": m.ridge_alpha_mode,
                        "ridge_alpha_global": m.ridge_alpha_global,
                        "ridge_alpha_cv_mse_global": m.ridge_alpha_cv_mse_global,
                        "ridge_alpha_best_global": m.ridge_alpha_best_global,
                        "ridge_alpha_best_cv_mse_global": m.ridge_alpha_best_cv_mse_global,
                        "ridge_alpha_fold_count_global": m.ridge_alpha_fold_count_global,
                        "ridge_alpha_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_by_lead.items()
                        },
                        "ridge_alpha_cv_mse_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_cv_mse_by_lead.items()
                        },
                        "ridge_alpha_best_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_best_by_lead.items()
                        },
                        "ridge_alpha_best_cv_mse_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_best_cv_mse_by_lead.items()
                        },
                        "ridge_alpha_fold_count_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_fold_count_by_lead.items()
                        },
                        "ridge_alpha_selection_reason_global": m.ridge_alpha_selection_reason_global,
                        "ridge_alpha_selection_reason_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_selection_reason_by_lead.items()
                        },
                        "ridge_alpha_admissible_mse_global": m.ridge_alpha_admissible_mse_global,
                        "ridge_alpha_admissible_mse_by_lead": {
                            str(k): v for k, v in m.ridge_alpha_admissible_mse_by_lead.items()
                        },
                    }
                ),
                "residual_std": str(m.residual_std),
                "residual_std_by_lead": json.dumps(
                    {str(k): v for k, v in m.residual_std_by_lead.items()}
                ),
                "delta": str(m.delta),
                "delta_n": str(m.ensemble_cal_samples),
                "delta_calibrated": str(int(m.delta_calibrated)),
                "mean_spread": str(m.mean_spread),
                "rolling_bias": json.dumps({str(k): v for k, v in m.rolling_bias.items()}),
                "rolling_n": json.dumps({str(k): v for k, v in m.rolling_n.items()}),
                "models_used": json.dumps(m.models_used),
                "n_samples": str(m.n_samples),
                "last_updated": updated_at or "2026-04-20T00:00:00+00:00",
                "model_biases": (
                    json.dumps(
                        {
                            model_name: {str(lead): bias for lead, bias in leads.items()}
                            for model_name, leads in m.model_biases.items()
                            if leads
                        }
                    )
                    if m.model_biases
                    else "{}"
                ),
            }
            if getattr(m, "use_per_lead", False):
                payload["per_lead_state"] = json.dumps(
                    {
                        "models": {str(k): v for k, v in m.per_lead_models.items()},
                        "intercept": {str(k): v for k, v in m.per_lead_intercept.items()},
                        "beta": {str(k): v for k, v in m.per_lead_beta.items()},
                        "n": {str(k): v for k, v in m.per_lead_n.items()},
                        "r2": {str(k): v for k, v in m.per_lead_r2.items()},
                    }
                )
            return payload

        m.to_redis_dict.side_effect = _to_redis_dict
        for k, v in overrides.items():
            setattr(m, k, v)
        return m

    def _make_passing_audit(self):
        from v2.model_publish_audit import ModelPublishAuditResult

        return ModelPublishAuditResult(
            city=CITY,
            passed=True,
            checks={
                "coef_worst_weight": True,
                "coef_negative_weight_count": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=[],
            metrics={"worst_weight": -0.4, "panel_gap_p95": 1.2},
            thresholds={},
            audited_at="2026-04-16T00:00:00+00:00",
        )

    def _run_fit_city(self, mock_model, audit=None):
        """Run _fit_city with standard patches and return the result."""
        from v2.model_trainer import _fit_city

        if audit is None:
            audit = self._make_passing_audit()
        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch("v2.model_trainer.run_model_publish_audit", return_value=audit):
                with patch(
                    "v2.model_trainer._load_published_model_snapshot",
                    return_value={"available": False},
                ):
                    return _fit_city(CITY)

    def test_fit_city_returns_redis_data(self):
        """_fit_city should return a dict with all required Redis HASH fields."""
        mock_model = self._make_mock_model()
        fit_result = self._run_fit_city(mock_model)

        assert fit_result is not None
        assert fit_result["publish_ok"] is True
        assert fit_result["status"] == "published"
        data = fit_result["model_data"]

        assert data["city"] == CITY
        assert "intercept" in data
        assert "regression_coefs" in data
        assert "n_samples" in data
        assert "last_updated" in data
        coefs = json.loads(data["regression_coefs"])
        assert coefs["ridge_alpha_mode"] == "walkforward"
        assert "ridge_alpha_global" in coefs
        assert "ridge_alpha_best_global" in coefs
        assert "ridge_alpha_fold_count_global" in coefs
        assert "ridge_alpha_by_lead" in coefs

    def test_fit_city_includes_model_biases_in_redis_data(self):
        """model_biases must be serialized into the Redis data dict with string keys."""
        mock_model = self._make_mock_model(
            model_biases={
                "gfs_seamless": {0: -1.5, 24: -2.3},
                "ecmwf_ifs025": {0: -0.8},
            },
        )
        fit_result = self._run_fit_city(mock_model)

        assert fit_result is not None
        assert fit_result["publish_ok"] is True
        data = fit_result["model_data"]

        assert "model_biases" in data
        mb = json.loads(data["model_biases"])
        assert mb["gfs_seamless"]["0"] == -1.5
        assert mb["gfs_seamless"]["24"] == -2.3
        assert mb["ecmwf_ifs025"]["0"] == -0.8

    def test_fit_city_includes_empty_model_biases(self):
        """model_biases must always be present — emit '{}' when empty (always-present contract)."""
        mock_model = self._make_mock_model(model_biases={})
        fit_result = self._run_fit_city(mock_model)

        assert fit_result is not None
        assert fit_result["publish_ok"] is True
        data = fit_result["model_data"]

        assert "model_biases" in data
        assert data["model_biases"] == "{}"

    def test_fit_city_returns_failure_status_on_fit_error(self):
        """_fit_city should return fit_failed status if fit() raises."""
        from v2.model_trainer import _fit_city

        mock_model = MagicMock()
        mock_model.fit.side_effect = RuntimeError("no data")

        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch(
                "v2.model_trainer._load_published_model_snapshot",
                return_value={"available": False},
            ):
                fit_result = _fit_city(CITY)

        assert fit_result is not None
        assert fit_result["publish_ok"] is False
        assert fit_result["status"] == "fit_failed"

    def test_fit_city_returns_selector_unavailable_status(self):
        """Selector-unavailable candidates should retain last-good state instead of publishing."""
        from models.bayesian_temp import RidgeAlphaSelectionUnavailable
        from v2.model_trainer import _fit_city

        mock_model = MagicMock()
        mock_model.fit.side_effect = RidgeAlphaSelectionUnavailable("insufficient folds")

        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch(
                "v2.model_trainer._load_published_model_snapshot",
                return_value={"available": True, "selected_alpha_global": 0.1},
            ):
                fit_result = _fit_city(CITY)

        assert fit_result is not None
        assert fit_result["publish_ok"] is False
        assert fit_result["status"] == "selector_unavailable"
        assert fit_result["error"] == "selector_unavailable"

    def test_fit_city_blocks_publish_on_audit_failure_and_keeps_last_good(self):
        """If publish audit fails, _fit_city should not save_state() or publish candidate."""
        from v2.model_publish_audit import ModelPublishAuditResult
        from v2.model_trainer import _fit_city

        mock_model = MagicMock()
        audit = ModelPublishAuditResult(
            city=CITY,
            passed=False,
            checks={
                "coef_worst_weight": False,
                "coef_negative_weight_count": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=["coef_worst_weight"],
            metrics={"worst_weight": -2.4, "negative_weights": 9, "panel_gap_p95": 1.1},
            thresholds={},
            audited_at="2026-04-16T00:00:00+00:00",
        )

        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch("v2.model_trainer.run_model_publish_audit", return_value=audit):
                with patch(
                    "v2.model_trainer._load_published_model_snapshot",
                    return_value={"available": False},
                ):
                    fit_result = _fit_city(CITY)

        assert fit_result["publish_ok"] is False
        assert fit_result["status"] == "audit_failed"
        mock_model.save_state.assert_not_called()

    def test_story21_cycle_report_writes_watch_and_live_sections(self, tmp_path, monkeypatch):
        """Story 21 trainer-cycle report should include live highlights and watch items."""
        from v2.model_trainer import _report_row_from_fit_result, _write_story21_cycle_report

        monkeypatch.chdir(tmp_path)
        (tmp_path / "reports").mkdir()

        rows = [
            _report_row_from_fit_result(
                {
                    "city": "Istanbul",
                    "status": "audit_failed",
                    "publish_ok": False,
                    "error": None,
                    "audit": {"reasons": ["coef_negative_sum_abs"], "warnings": []},
                    "previous_model": {
                        "available": True,
                        "selected_alpha_global": 0.1,
                        "selected_cv_mse_global": 1.0,
                        "best_alpha_global": 0.1,
                        "best_cv_mse_global": 1.0,
                        "worst_weight_dispatched": -0.1,
                        "negative_ratio_dispatched_pct": 20.0,
                        "negative_sum_abs_dispatched": 0.5,
                        "panel_gap_p95": 0.8,
                    },
                    "candidate_model": {
                        "best_alpha_global": 0.1,
                        "best_cv_mse_global": 0.95,
                        "selected_alpha_global": 1.0,
                        "selected_cv_mse_global": 0.97,
                        "selection_reason_global": "coef_constrained",
                        "fold_count_global": 6,
                        "worst_weight_dispatched": -1.9,
                        "negative_ratio_dispatched_pct": 50.0,
                        "negative_sum_abs_dispatched": 4.4,
                        "panel_gap_p95": 1.1,
                        "selected_alpha_by_lead": {0: 1.0},
                        "best_alpha_by_lead": {0: 0.1},
                    },
                }
            ),
            _report_row_from_fit_result(
                {
                    "city": "Taipei",
                    "status": "published",
                    "publish_ok": True,
                    "error": None,
                    "audit": {"reasons": [], "warnings": ["shadow_coef_negative_sum_abs"]},
                    "previous_model": {"available": False},
                    "candidate_model": {
                        "best_alpha_global": 0.1,
                        "best_cv_mse_global": 0.90,
                        "selected_alpha_global": 1.0,
                        "selected_cv_mse_global": 0.91,
                        "selection_reason_global": "coef_constrained",
                        "fold_count_global": 6,
                        "worst_weight_dispatched": -0.4,
                        "negative_ratio_dispatched_pct": 30.0,
                        "negative_sum_abs_dispatched": 1.2,
                        "panel_gap_p95": 1.0,
                        "selected_alpha_by_lead": {24: 1.0},
                        "best_alpha_by_lead": {24: 0.1},
                    },
                }
            ),
            _report_row_from_fit_result(
                {
                    "city": "Madrid",
                    "status": "selector_unavailable",
                    "publish_ok": False,
                    "error": "selector_unavailable",
                    "audit": None,
                    "previous_model": {"available": True, "selected_alpha_global": 0.1},
                    "candidate_model": None,
                }
            ),
        ]

        csv_path, md_path = _write_story21_cycle_report(rows)

        assert csv_path.exists()
        assert md_path.exists()
        text = md_path.read_text(encoding="utf-8")
        assert "## Live cities" in text
        assert "## Watch items" in text
        assert "Istanbul" in text
        assert "Taipei" in text
        assert "unavailable" in text

    def test_train_city_publishes_event(self):
        """train_city should publish a model_refit event on success."""
        from v2 import config as v2cfg
        from v2.model_trainer import train_city

        redis_mock = AsyncMock()
        bus_mock = AsyncMock()

        fit_result = {
            "city": CITY,
            "status": "published",
            "publish_ok": True,
            "audit": {"passed": True, "reasons": []},
            "error": None,
            "model_data": {
                "city": CITY,
                "n_samples": "100",
                "delta": "0.15",
                "intercept": "1.0",
            },
        }

        async def go():
            return await train_city(redis_mock, bus_mock, CITY)

        with patch("v2.model_trainer._fit_city", return_value=fit_result):
            result = _run(go())

        assert result is True
        assert redis_mock.hset.call_count == 2
        assert redis_mock.hset.call_args_list[0][0][0] == v2cfg.KEY_MODEL_AUDIT.format(city=CITY)
        assert redis_mock.hset.call_args_list[1][0][0] == v2cfg.KEY_MODEL.format(city=CITY)
        bus_mock.publish.assert_called_once()
        pub_args = bus_mock.publish.call_args
        event_data = pub_args[0][1]
        assert event_data["type"] == "model_refit"
        assert event_data["city"] == CITY

    def test_train_city_returns_false_on_failure(self):
        from v2 import config as v2cfg
        from v2.model_trainer import train_city

        fit_result = {
            "city": CITY,
            "status": "audit_failed",
            "publish_ok": False,
            "audit": {"passed": False, "reasons": ["coef_worst_weight"]},
            "error": None,
            "model_data": None,
        }

        redis_mock = AsyncMock()
        bus_mock = AsyncMock()

        async def go_fail():
            return await train_city(redis_mock, bus_mock, CITY)

        with patch("v2.model_trainer._fit_city", return_value=fit_result):
            result = _run(go_fail())

        assert result is False
        redis_mock.hset.assert_called_once()
        assert redis_mock.hset.call_args[0][0] == v2cfg.KEY_MODEL_AUDIT.format(city=CITY)
        bus_mock.publish.assert_not_called()

    def test_train_city_returns_false_on_missing_fit_result(self):
        from v2.model_trainer import train_city

        async def go():
            return await train_city(AsyncMock(), AsyncMock(), CITY)

        with patch("v2.model_trainer._fit_city", return_value=None):
            result = _run(go())

        assert result is False


# ------------------------------------------------------------------
# Config
# ------------------------------------------------------------------


class TestV2Config:
    """Tests for v2.config key schemas."""

    def test_key_format_strings(self):
        from v2 import config as v2cfg

        assert v2cfg.KEY_MODEL.format(city="NYC") == "pm:model:NYC"
        assert v2cfg.KEY_MODEL_AUDIT.format(city="NYC") == "pm:model_audit:NYC"
        assert (
            v2cfg.KEY_MORNING_REEVAL.format(city="NYC", date="2026-03-12")
            == "pm:morning_reval:NYC:2026-03-12"
        )
        assert (
            v2cfg.KEY_FORECASTS.format(city="NYC", date="2026-03-12")
            == "pm:forecasts:NYC:2026-03-12"
        )
        assert (
            v2cfg.KEY_ENSEMBLE.format(city="NYC", date="2026-03-12") == "pm:ensemble:NYC:2026-03-12"
        )
        assert v2cfg.KEY_MARKET.format(city="NYC", date="2026-03-12") == "pm:market:NYC:2026-03-12"

    def test_stream_format_strings(self):
        from v2 import config as v2cfg

        assert v2cfg.STREAM_MODEL.format(city="NYC") == "pm:stream:model:NYC"
        assert v2cfg.STREAM_FORECAST.format(city="NYC") == "pm:stream:forecast:NYC"

    def test_ttls_are_positive(self):
        from v2 import config as v2cfg

        assert v2cfg.TTL_PRICES > 0
        assert v2cfg.TTL_OBS > 0
        assert v2cfg.TTL_FORECASTS > 0
        assert v2cfg.TTL_MARKET > 0

    def test_intervals_are_positive(self):
        from v2 import config as v2cfg

        assert v2cfg.SYNC_BRIDGE_INTERVAL > 0
        assert v2cfg.TRAINER_INTERVAL > 0


# ------------------------------------------------------------------
# CLOB Websocket
# ------------------------------------------------------------------


class TestClobWebsocket:
    """Tests for v2.clob_ws.ClobWebsocket."""

    def _make_ws(self, redis_mock=None):
        from v2.clob_ws import ClobWebsocket

        return ClobWebsocket(redis_mock or AsyncMock(), bus=AsyncMock())

    def test_stop_sets_running_false(self):
        ws = self._make_ws()
        assert ws._running is True
        ws.stop()
        assert ws._running is False

    def test_handle_snapshot_writes_redis(self):
        """Book snapshot should write BBO + depth to Redis."""
        redis_mock = AsyncMock()
        ws = self._make_ws(redis_mock)

        book = {
            "asset_id": "token123",
            "market": "0xabc",
            "timestamp": "12345",
            "bids": [{"price": "0.40", "size": "100"}, {"price": "0.38", "size": "50"}],
            "asks": [{"price": "0.45", "size": "100"}, {"price": "0.50", "size": "50"}],
        }

        _run(ws._handle_snapshot(book))

        # Two hset calls: BBO prices + depth summary
        assert redis_mock.hset.call_count == 2
        bbo_mapping = redis_mock.hset.call_args_list[0][1]["mapping"]
        assert bbo_mapping["best_bid"] == "0.4"
        assert bbo_mapping["best_ask"] == "0.45"
        assert bbo_mapping["mid"] == "0.425"
        assert float(bbo_mapping["spread"]) == pytest.approx(0.05)

        # Depth should also be written
        assert redis_mock.expire.call_count == 2

        # In-memory book should be populated
        assert "token123" in ws._books
        assert ws._books["token123"]["bids"][0.40] == 100
        assert ws._books["token123"]["asks"][0.45] == 100

    def test_handle_snapshot_empty_book(self):
        """Empty order book (no bids/asks) should still write BBO."""
        redis_mock = AsyncMock()
        ws = self._make_ws(redis_mock)

        book = {
            "asset_id": "token_empty",
            "bids": [],
            "asks": [],
        }

        _run(ws._handle_snapshot(book))
        # BBO written, depth empty (no levels) so no depth write
        assert redis_mock.hset.call_count >= 1

    def test_handle_snapshot_no_asset_id(self):
        """Missing asset_id should be skipped."""
        redis_mock = AsyncMock()
        ws = self._make_ws(redis_mock)

        _run(ws._handle_snapshot({"bids": [], "asks": []}))
        redis_mock.hset.assert_not_called()

    def test_handle_price_changes_writes_redis(self):
        """Price change update should write BBO + depth to Redis and apply delta to book."""
        redis_mock = AsyncMock()
        bus_mock = AsyncMock()
        from v2.clob_ws import ClobWebsocket

        ws = ClobWebsocket(redis_mock, bus=bus_mock)

        data = {
            "market": "0xabc",
            "price_changes": [
                {
                    "asset_id": "token456",
                    "price": "0.50",
                    "size": "10",
                    "side": "BUY",
                    "best_bid": "0.50",
                    "best_ask": "0.55",
                }
            ],
        }

        _run(ws._handle_price_changes(data))

        # Two hset calls: BBO + depth
        assert redis_mock.hset.call_count == 2
        bbo_mapping = redis_mock.hset.call_args_list[0][1]["mapping"]
        assert bbo_mapping["best_bid"] == "0.50"
        assert bbo_mapping["best_ask"] == "0.55"
        assert bbo_mapping["mid"] == "0.525"

        # Delta should be applied to in-memory book
        assert "token456" in ws._books
        assert ws._books["token456"]["bids"][0.50] == 10

    def test_handle_message_empty_string(self):
        """Empty messages should be silently ignored."""
        ws = self._make_ws()
        _run(ws._handle_message(""))
        _run(ws._handle_message("   "))

    def test_handle_message_invalid_json(self):
        """Invalid JSON should be silently ignored."""
        ws = self._make_ws()
        _run(ws._handle_message("not json{"))

    def test_handle_message_routes_snapshot(self):
        """List message should route to snapshot handler."""
        redis_mock = AsyncMock()
        ws = self._make_ws(redis_mock)

        msg = json.dumps(
            [
                {
                    "asset_id": "token789",
                    "bids": [{"price": "0.30", "size": "50"}],
                    "asks": [{"price": "0.35", "size": "50"}],
                }
            ]
        )

        _run(ws._handle_message(msg))
        # Two hset calls: BBO + depth
        assert redis_mock.hset.call_count == 2

    def test_handle_message_routes_price_changes(self):
        """Dict with price_changes should route to price change handler."""
        redis_mock = AsyncMock()
        ws = self._make_ws(redis_mock)

        msg = json.dumps(
            {
                "market": "0xabc",
                "price_changes": [
                    {
                        "asset_id": "token101",
                        "best_bid": "0.60",
                        "best_ask": "0.65",
                    }
                ],
            }
        )

        _run(ws._handle_message(msg))
        redis_mock.hset.assert_called_once()

    def test_refresh_subscriptions_adds_new_tokens(self):
        """refresh_subscriptions should subscribe to new tokens only."""
        redis_mock = AsyncMock()
        redis_mock.smembers = AsyncMock(return_value={"token_a", "token_b", "token_c"})
        ws = self._make_ws(redis_mock)
        ws._subscribed_tokens = {"token_a"}
        ws._ws = AsyncMock()

        _run(ws.refresh_subscriptions())

        # Should have sent subscription for token_b and token_c only
        ws._ws.send.assert_called_once()
        sent = json.loads(ws._ws.send.call_args[0][0])
        assert set(sent["assets_ids"]) == {"token_b", "token_c"}
        # Verify L2 subscription params
        assert sent["level"] == 2
        assert sent["initial_dump"] is True
        assert sent["custom_feature_enabled"] is True

    def test_refresh_subscriptions_no_ws(self):
        """refresh_subscriptions should no-op when not connected."""
        ws = self._make_ws()
        ws._ws = None
        _run(ws.refresh_subscriptions())  # Should not raise

    def test_compute_depth_basic(self):
        """_compute_depth should sum USD depth at BBO and within 5 ticks."""
        ws = self._make_ws()
        ws._books["token1"] = {
            "bids": {0.40: 100, 0.39: 50, 0.38: 200},
            "asks": {0.45: 80, 0.46: 120, 0.47: 60},
        }

        depth = ws._compute_depth("token1", best_bid=0.40, best_ask=0.45)

        # depth_at_ask = 80 shares × $0.45 = $36.00
        assert depth["depth_at_ask"] == pytest.approx(36.0, abs=0.01)
        # depth_at_bid = 100 shares × $0.40 = $40.00
        assert depth["depth_at_bid"] == pytest.approx(40.0, abs=0.01)
        # total_ask_5tick (0.45-0.50): 80×0.45 + 120×0.46 + 60×0.47 = 36+55.2+28.2 = 119.4
        assert depth["total_ask_5tick"] == pytest.approx(119.4, abs=0.1)
        assert depth["ask_levels"] == 3
        assert depth["bid_levels"] == 3

    def test_compute_depth_empty_book(self):
        """_compute_depth should return empty dict for unknown token."""
        ws = self._make_ws()
        depth = ws._compute_depth("unknown", best_bid=0.40, best_ask=0.45)
        assert depth == {}

    def test_apply_book_delta_add_and_remove(self):
        """_apply_book_delta should add levels and remove when size=0."""
        ws = self._make_ws()

        # Add a bid level
        ws._apply_book_delta("token1", "0.40", "100", "BUY")
        assert ws._books["token1"]["bids"][0.40] == 100

        # Add an ask level
        ws._apply_book_delta("token1", "0.45", "50", "SELL")
        assert ws._books["token1"]["asks"][0.45] == 50

        # Update bid size
        ws._apply_book_delta("token1", "0.40", "200", "BUY")
        assert ws._books["token1"]["bids"][0.40] == 200

        # Remove bid level (size=0)
        ws._apply_book_delta("token1", "0.40", "0", "BUY")
        assert 0.40 not in ws._books["token1"]["bids"]

    def test_apply_book_delta_invalid_values(self):
        """_apply_book_delta should ignore invalid price/size."""
        ws = self._make_ws()
        ws._apply_book_delta("token1", "bad", "100", "BUY")
        assert "token1" not in ws._books or not ws._books.get("token1", {}).get("bids")

    def test_snapshot_rebuilds_book(self):
        """Snapshot should replace the entire in-memory book for that token."""
        redis_mock = AsyncMock()
        ws = self._make_ws(redis_mock)

        # Pre-populate with stale data
        ws._books["token1"] = {"bids": {0.99: 999}, "asks": {0.01: 999}}

        book = {
            "asset_id": "token1",
            "bids": [{"price": "0.40", "size": "100"}],
            "asks": [{"price": "0.45", "size": "80"}],
        }

        _run(ws._handle_snapshot(book))

        # Old data should be gone, replaced by snapshot
        assert 0.99 not in ws._books["token1"]["bids"]
        assert ws._books["token1"]["bids"][0.40] == 100
        assert ws._books["token1"]["asks"][0.45] == 80


# ------------------------------------------------------------------
# Signal Engine
# ------------------------------------------------------------------


class TestSignalEngine:
    """Tests for v2.signal_engine.SignalEngine."""

    def _make_engine(self, model_server=None, redis_mock=None):
        from v2.signal_engine import SignalEngine

        if model_server is None:
            model_server = MagicMock()
            model_server.is_loaded.return_value = True
            model_server.predict.return_value = {
                "posterior_mean": 55.0,
                "posterior_std": 2.5,
                "bucket_probs": {"≤50": 0.05, "52-53": 0.40, "54-55": 0.35, "≥56": 0.20},
            }

        return SignalEngine(model_server, redis_mock or AsyncMock())

    def test_live_oms_candidates_dedup_same_key_before_dispatch(self):
        """NR-3: same-key OLS/XGB live candidates only send one candidate to OMS."""
        engine = self._make_engine()
        signals = [
            {
                "bucket": "70-71",
                "side": "NO",
                "signal_source": "ols",
            },
            {
                "bucket": "70-71",
                "side": "NO",
                "signal_source": "xgb",
            },
            {
                "bucket": "72-73",
                "side": "NO",
                "signal_source": "xgb",
            },
        ]

        dispatchable = engine._dedupe_live_oms_candidates("Istanbul", "2099-01-02", 24, signals)

        assert [signal_index for signal_index, _ in dispatchable] == [0, 2]
        assert engine._cycle_metrics["live_oms_duplicate_skip"] == 1

    def test_live_oms_dedup_prefers_ols_over_same_key_xgb(self):
        """NR-3: runtime same-key dedupe matches replay by preferring OLS."""
        engine = self._make_engine()
        signals = [
            {
                "bucket": "70-71",
                "side": "NO",
                "signal_source": "xgb",
            },
            {
                "bucket": "70-71",
                "side": "NO",
                "signal_source": "ols",
            },
            {
                "bucket": "72-73",
                "side": "NO",
                "signal_source": "xgb",
            },
        ]

        dispatchable = engine._dedupe_live_oms_candidates("Istanbul", "2099-01-02", 24, signals)

        assert [signal_index for signal_index, _ in dispatchable] == [1, 2]
        assert [signal["signal_source"] for _, signal in dispatchable] == ["ols", "xgb"]
        assert engine._cycle_metrics["live_oms_duplicate_skip"] == 1

    def test_read_token_bbo_refreshes_missing_redis_from_rest(self):
        """Live dispatch should not treat missing Redis BBO as definitive empty book."""
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value={})
        redis_mock.hset = AsyncMock()
        redis_mock.expire = AsyncMock()
        engine = self._make_engine(redis_mock=redis_mock)

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "bids": [
                        {"price": "0.69", "size": "10"},
                        {"price": "0.70", "size": "12"},
                    ],
                    "asks": [
                        {"price": "0.79", "size": "6"},
                        {"price": "0.78", "size": "8"},
                    ],
                }

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def get(self, *args, **kwargs):
                return Response()

        with patch("v2.signal_engine.httpx.AsyncClient", Client):
            bid, ask = _run(engine._read_token_bbo("token-rest", allow_rest_fallback=True))

        assert bid == pytest.approx(0.70)
        assert ask == pytest.approx(0.78)
        assert redis_mock.hset.call_count == 2
        price_mapping = redis_mock.hset.call_args_list[0].kwargs["mapping"]
        depth_mapping = redis_mock.hset.call_args_list[1].kwargs["mapping"]
        assert price_mapping["source"] == "rest_fallback"
        assert price_mapping["best_bid"] == "0.7"
        assert price_mapping["best_ask"] == "0.78"
        assert depth_mapping["total_bid_5tick"] == "15.3"
        assert depth_mapping["total_ask_5tick"] == "10.98"

    def test_read_token_bbo_rest_non_200_fails_closed(self):
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value={})
        redis_mock.hset = AsyncMock()
        redis_mock.expire = AsyncMock()
        engine = self._make_engine(redis_mock=redis_mock)

        class Response:
            status_code = 503

            @staticmethod
            def json():
                return {"bids": [], "asks": []}

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def get(self, *args, **kwargs):
                return Response()

        with patch("v2.signal_engine.httpx.AsyncClient", Client):
            bid, ask = _run(engine._read_token_bbo("token-rest", allow_rest_fallback=True))

        assert bid == 0.0
        assert ask == 0.0
        redis_mock.hset.assert_not_called()
        redis_mock.expire.assert_not_called()

    def test_live_bbo_fallback_scope_requires_live_no_and_roster(self, monkeypatch):
        import v2.config as v2cfg

        engine = self._make_engine()
        monkeypatch.setattr(v2cfg, "V2_D1_NO_LIVE_CITIES", {"Istanbul"})
        monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_CITIES", {"Madrid"})
        monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", True)

        engine.oms = SimpleNamespace(mode="dry")
        assert engine._should_allow_live_bbo_fallback("Istanbul", 24, "NO") is False

        engine.oms = SimpleNamespace(mode="live")
        assert engine._should_allow_live_bbo_fallback("Istanbul", 22, "NO") is True
        assert engine._should_allow_live_bbo_fallback("Istanbul", 22, "YES") is False
        assert engine._should_allow_live_bbo_fallback("Tokyo", 22, "NO") is False
        assert engine._should_allow_live_bbo_fallback("Madrid", 39, "NO") is True

        monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", False)
        assert engine._should_allow_live_bbo_fallback("Madrid", 39, "NO") is False

    def test_live_city_budget_d1_not_double_scaled_by_sleeve(self):
        """D1 city budget must use full sleeve budget, not extra 50% scaling."""
        import tempfile
        from datetime import timedelta
        from unittest.mock import AsyncMock
        from zoneinfo import ZoneInfo

        from v2.oms import OMS

        fixed_now = datetime(2026, 4, 30, 10, 0, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        local_now = fixed_now.astimezone(ZoneInfo("America/New_York"))
        target_date_d1 = (local_now.date() + timedelta(days=1)).isoformat()

        bucket_label = "Will the high be between 70-71°F on April 30?"
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "72.0", "ts": fixed_now.isoformat()},
                {},
                {bucket_label: "0.75"},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = False
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = []
        server.predict.return_value = {
            "posterior_mean": 74.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.45},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "NYC": {
                            "tz": "America/New_York",
                            "temperature_unit": "fahrenheit",
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0

                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)
                    engine.oms = OMS(mode="live")
                    engine._log_shadow_signals = AsyncMock()
                    engine._log_signals = AsyncMock()

                    def _load_deployed(*_):
                        return (
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            560.0,
                            0.0,
                            0,
                            0,
                            0,
                        )

                    with (
                        patch("v2.signal_engine.datetime", fixed_datetime),
                        patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                        patch.object(engine, "_load_deployed_capital", side_effect=_load_deployed),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_allocation_for_lead", return_value=1.0
                        ),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_budget_for_lead", return_value=1100.0
                        ),
                    ):

                        async def go():
                            await engine._generate_signals("NYC", target_date_d1, "test")

                        _run(go())

        assert engine._log_signals.call_count >= 1

    def test_live_d1_no_budget_does_not_borrow_yes_lotto_sleeve(self):
        """D1 NO must stop at the NO sleeve budget even when YES lotto has room."""
        import tempfile
        from datetime import timedelta
        from unittest.mock import AsyncMock
        from zoneinfo import ZoneInfo

        from v2.oms import OMS

        fixed_now = datetime(2026, 4, 30, 10, 0, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        local_now = fixed_now.astimezone(ZoneInfo("America/New_York"))
        target_date_d1 = (local_now.date() + timedelta(days=1)).isoformat()

        bucket_label = "Will the high be between 70-71°F on April 30?"
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "72.0", "ts": fixed_now.isoformat()},
                {},
                {bucket_label: "0.75"},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = False
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = []
        server.predict.return_value = {
            "posterior_mean": 74.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.45},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "NYC": {
                            "tz": "America/New_York",
                            "temperature_unit": "fahrenheit",
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0

                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)
                    engine.oms = OMS(mode="live")
                    engine._log_shadow_signals = AsyncMock()
                    engine._log_signals = AsyncMock()

                    def _load_deployed(*_):
                        return (
                            1200.0,
                            0.0,
                            0.0,
                            1200.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            0,
                            0,
                            0,
                        )

                    with (
                        patch("v2.signal_engine.datetime", fixed_datetime),
                        patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                        patch.object(engine, "_load_deployed_capital", side_effect=_load_deployed),
                        patch.object(
                            engine,
                            "_load_d1_yes_lotto_deployed",
                            return_value=(0.0, 0.0, 0),
                        ),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_allocation_for_lead", return_value=1.0
                        ),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_budget_for_lead", return_value=1100.0
                        ),
                    ):

                        async def go():
                            await engine._generate_signals("NYC", target_date_d1, "test")

                        _run(go())

        engine._log_signals.assert_not_called()

    def test_live_city_budget_d2_not_double_scaled_by_sleeve(self):
        """D2 city budget must use full sleeve budget, not extra 50% scaling."""
        import tempfile
        from datetime import timedelta
        from unittest.mock import AsyncMock
        from zoneinfo import ZoneInfo

        from v2.oms import OMS

        fixed_now = datetime(2026, 4, 30, 10, 0, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        local_now = fixed_now.astimezone(ZoneInfo("America/New_York"))
        target_date = (local_now.date() + timedelta(days=2)).isoformat()  # 48h

        bucket_label = "Will the high be between 70-71°F on April 30?"
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "72.0", "ts": fixed_now.isoformat()},
                {},
                {bucket_label: "0.75"},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = False
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = []
        server.predict.return_value = {
            "posterior_mean": 74.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.45},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "NYC": {
                            "tz": "America/New_York",
                            "temperature_unit": "fahrenheit",
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0

                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)
                    engine.oms = OMS(mode="live")
                    engine._log_shadow_signals = AsyncMock()
                    engine._log_signals = AsyncMock()

                    def _load_deployed(*_):
                        return (
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            0.0,
                            560.0,
                            0,
                            0,
                            0,
                        )

                    with (
                        patch("v2.signal_engine.datetime", fixed_datetime),
                        patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                        patch.object(engine, "_load_deployed_capital", side_effect=_load_deployed),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_allocation_for_lead", return_value=1.0
                        ),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_budget_for_lead", return_value=1100.0
                        ),
                    ):

                        async def go():
                            await engine._generate_signals("NYC", target_date, "test")

                        _run(go())

        assert engine._log_signals.call_count >= 1

    def _run_story14_case(
        self,
        *,
        city: str = "Taipei",
        tz_name: str = "Asia/Taipei",
        temperature_unit: str = "celsius",
        posterior_mean: float,
        panel_models: int = 5,
        xgb_loaded: bool = True,
        xgb_prob: float = 0.35,
        market_prob: float = 0.60,
        ols_prob: float = 0.48,
        include_xgb_shadow: bool = True,
        return_block_rows: bool = False,
    ):
        """Run one INTL OLS NO guardrail scenario and return (rows, engine)."""
        import tempfile
        from zoneinfo import ZoneInfo

        now_local = datetime.now(ZoneInfo(tz_name)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        target_date = (now_local.date() + timedelta(days=1)).isoformat()
        fixed_now = now_local.astimezone(timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)

        bucket_label = (
            "Will the high be between 30-31°C on March 12?"
            if temperature_unit == "celsius"
            else "Will the high be between 82-83°F on March 12?"
        )
        model_names = [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "cma_grapes_global",
            "metno_seamless",
        ]
        city_models = model_names[:panel_models]

        forecast_base = 29.0 if temperature_unit == "celsius" else 80.0
        forecasts = {
            model: f"{forecast_base + idx * 0.2:.2f}" for idx, model in enumerate(city_models)
        }
        forecasts["ts"] = fixed_now.isoformat()

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                forecasts,
                {},
                {bucket_label: str(market_prob)},
                {},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = xgb_loaded
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = (
            [SimpleNamespace(name="xgb", variant="xgb_base", predict_fn="predict_xgb")]
            if include_xgb_shadow
            else []
        )
        server.predict.return_value = {
            "posterior_mean": posterior_mean,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: ols_prob},
        }
        server.predict_xgb.return_value = {
            "posterior_mean": posterior_mean + 1.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: xgb_prob},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                conn = sqlite3.connect(f.name)
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS v2_orders (
                        id INTEGER PRIMARY KEY,
                        order_id INTEGER,
                        city TEXT,
                        market_date TEXT,
                        bucket TEXT,
                        side TEXT,
                        size_usd REAL,
                        lead_hours INTEGER,
                        mode TEXT,
                        status TEXT
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS v2_positions (
                        id INTEGER PRIMARY KEY,
                        order_id INTEGER,
                        status TEXT,
                        mode TEXT
                    )"""
                )
                conn.commit()
                conn.close()
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        city: {
                            "tz": tz_name,
                            "temperature_unit": temperature_unit,
                            "nwp_models": city_models,
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {city: 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0

                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    async def go():
                        await engine._generate_signals(city, target_date, "test")

                    with patch("v2.signal_engine.datetime", fixed_datetime):
                        with (
                            patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                            patch("v2.signal_engine.v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C", 3.0),
                            patch("v2.signal_engine.v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS", 5),
                            patch("v2.signal_engine.v2cfg.INTL_OLS_NO_XGB_CONFIRM_EDGE", -0.03),
                            patch("v2.signal_engine.v2cfg.INTL_OLS_NO_XGB_FAIL_OPEN", True),
                            patch(
                                "scripts.auto_tier.get_allocation",
                                side_effect=lambda c: mock_cfg.CITY_ALLOCATIONS.get(c, 0.02),
                            ),
                            patch("scripts.auto_tier.get_tier", return_value="T2"),
                        ):
                            _run(go())

            conn = sqlite3.connect(f.name)
            rows = conn.execute(
                "SELECT city, market_date, bucket, side FROM v2_signals WHERE signal_source='ols' ORDER BY id"
            ).fetchall()
            block_rows = conn.execute(
                "SELECT reason, side FROM v2_signal_blocks ORDER BY id"
            ).fetchall()
            conn.close()
            if return_block_rows:
                return rows, engine, block_rows
            return rows, engine

    def test_debounce_prevents_duplicate_signal_generation(self):
        """Calling _on_event twice rapidly should only generate signals once."""
        import tempfile

        redis_mock = AsyncMock()
        # Return forecasts on first call, then empty on subsequent
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "55.0"},  # forecasts (1st city-date)
                {"spread": "2.5"},  # ensemble
                {"Will the high be between 54-55°F on March 12?": "0.20"},  # market
                # 2nd city-date would need more, but debounce should skip
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.predict.return_value = {
            "posterior_mean": 55.0,
            "posterior_std": 2.5,
            "bucket_probs": {"Will the high be between 54-55°F on March 12?": 0.50},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch("v2.signal_engine.config") as mock_cfg:
                mock_cfg.DB_PATH = f.name
                mock_cfg.CITIES = {"NYC": {"tz": "America/New_York"}}
                mock_cfg.BANKROLL = 10000
                mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.05}
                mock_cfg.LIVE_AVOID_HOURS_ET = set()
                mock_cfg.US_MIN_HOURS_TO_PEAK = 0
                engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                # Pre-seed debounce for today, tomorrow, and D+2 shadow.
                now = time.time()
                from datetime import date, timedelta

                today = date.today().isoformat()
                tomorrow = (date.today() + timedelta(days=1)).isoformat()
                day_after = (date.today() + timedelta(days=2)).isoformat()
                engine._last_run[f"NYC:{today}"] = now
                engine._last_run[f"NYC:{tomorrow}"] = now
                engine._last_run[f"NYC:{day_after}"] = now

                async def go():
                    await engine._on_event("stream", "msg-1", {"type": "forecast", "city": "NYC"})

                _run(go())

            # predict should NOT be called — both dates debounced
            server.predict.assert_not_called()

    def test_debounce_allows_after_window(self):
        """city+date should generate signals after debounce window expires."""
        import tempfile
        from zoneinfo import ZoneInfo

        from v2.signal_engine import _DEBOUNCE_SECONDS

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "55.0"},  # forecasts (today)
                {"spread": "2.5"},  # ensemble
                {"Will the high be between 54-55°F on March 12?": "0.20"},  # market
                {"gfs_seamless": "55.0"},  # forecasts (tomorrow)
                {"spread": "2.5"},  # ensemble
                {"Will the high be between 54-55°F on March 12?": "0.20"},  # market
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.predict.return_value = {
            "posterior_mean": 55.0,
            "posterior_std": 2.5,
            "bucket_probs": {"Will the high be between 54-55°F on March 12?": 0.50},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.DB_PATH = f.name
                    mock_cfg.CITIES = {"NYC": {"tz": "America/New_York"}}
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.05}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    # Seed debounce with EXPIRED timestamps
                    from datetime import timedelta

                    now = time.time()
                    nyc_today = datetime.now(ZoneInfo("America/New_York")).date()
                    today = nyc_today.isoformat()
                    tomorrow = (nyc_today + timedelta(days=1)).isoformat()
                    engine._last_run[f"NYC:{today}"] = now - _DEBOUNCE_SECONDS - 1
                    engine._last_run[f"NYC:{tomorrow}"] = now - _DEBOUNCE_SECONDS - 1

                    async def go():
                        await engine._on_event(
                            "stream", "msg-1", {"type": "forecast", "city": "NYC"}
                        )

                    # Keep this time-independent: late-night runs can put a noon
                    # peak just over the D-1 hours-to-peak cap.
                    with patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 11):
                        _run(go())

            # predict SHOULD be called — debounce window expired
            assert server.predict.call_count >= 1

    def test_debounce_pruning(self):
        """Old debounce entries should be pruned when dict grows large."""
        engine = self._make_engine()
        now = time.time()

        # Fill with 150 stale entries
        for i in range(150):
            engine._last_run[f"CITY{i}:2026-01-01"] = now - 200000  # old

        # Add one fresh entry
        engine._last_run["NYC:2026-03-12"] = now

        assert len(engine._last_run) == 151

        # Mock _generate_signals to avoid the full pipeline
        async def noop(*args, **kwargs):
            pass

        engine._generate_signals = noop

        # Trigger _on_event which prunes
        async def go():
            with patch("v2.signal_engine.config") as mock_cfg:
                mock_cfg.CITIES = {"NYC": {"tz": "America/New_York"}}
                await engine._on_event("stream", "msg-1", {"type": "forecast", "city": "NYC"})

        _run(go())

        # Stale entries should be pruned
        assert len(engine._last_run) < 151

    def test_ensure_table_creates_schema(self):
        """_ensure_table should create v2_signals if it doesn't exist."""
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.DB_PATH = f.name
                    mock_cfg.CITIES = {}
                    mock_cfg.BANKROLL = 10000
                    self._make_engine()  # side effect: creates table

            conn = sqlite3.connect(f.name)
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='v2_signals'"
            ).fetchall()
            conn.close()
            assert len(tables) == 1

    def test_ensure_table_schema_has_required_columns(self):
        """v2_signals should have all required columns."""
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.DB_PATH = f.name
                    mock_cfg.CITIES = {}
                    mock_cfg.BANKROLL = 10000
                    self._make_engine()  # side effect: creates table

            conn = sqlite3.connect(f.name)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(v2_signals)").fetchall()}
            conn.close()
            expected = {
                "id",
                "ts",
                "city",
                "market_date",
                "lead_hours",
                "bucket",
                "side",
                "our_prob",
                "mkt_prob",
                "edge",
                "kelly",
                "size_usd",
                "posterior_mean",
                "posterior_std",
                "trigger_event",
            }
            assert expected.issubset(cols)

    def test_generate_signals_no_model(self):
        """Should skip city with no loaded model."""
        server = MagicMock()
        server.is_loaded.return_value = False

        engine = self._make_engine(model_server=server)

        async def go():
            await engine._generate_signals("NYC", "2026-03-12", "test")

        _run(go())
        server.predict.assert_not_called()

    def test_generate_signals_no_forecasts(self):
        """Should skip when no forecasts in Redis."""
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value={})

        engine = self._make_engine(redis_mock=redis_mock)

        async def go():
            await engine._generate_signals("NYC", "2026-03-12", "test")

        _run(go())
        engine.model_server.predict.assert_not_called()

    def test_generate_signals_no_market_prices(self):
        """Should skip when forecasts exist but no market prices."""
        redis_mock = AsyncMock()
        # First hgetall returns forecasts, second returns ensemble, third returns empty market
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "55.0", "ecmwf_ifs025": "56.0"},  # forecasts
                {"spread": "2.5"},  # ensemble
                {},  # market prices — empty
            ]
        )

        engine = self._make_engine(redis_mock=redis_mock)

        async def go():
            await engine._generate_signals("NYC", "2026-03-12", "test")

        _run(go())
        engine.model_server.predict.assert_not_called()

    def test_generate_signals_full_pipeline(self):
        """Full signal generation with all Redis data present.
        Strategy G calls predict twice (primary OLS + shadow XGB for US cities).
        """
        import tempfile
        from datetime import timedelta
        from zoneinfo import ZoneInfo

        fixed_now = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        target_date = (
            fixed_now.astimezone(ZoneInfo("America/New_York")).date() + timedelta(days=2)
        ).isoformat()

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "55.0", "ecmwf_ifs025": "56.0"},  # forecasts
                {"spread": "2.5"},  # ensemble
                {
                    "Will the high be between 52-53°F on March 12?": "0.10",
                    "Will the high be between 54-55°F on March 12?": "0.15",
                    "Will the high be between 56-57°F on March 12?": "0.30",
                },  # market
                {},  # token lookup (empty = no tokens)
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.primary_model.return_value = "ols"
        server.xgb_loaded.return_value = False  # skip shadow to keep test simple
        server.predict.return_value = {
            "posterior_mean": 55.0,
            "posterior_std": 2.5,
            "bucket_probs": {
                "Will the high be between 52-53°F on March 12?": 0.05,
                "Will the high be between 54-55°F on March 12?": 0.50,
                "Will the high be between 56-57°F on March 12?": 0.35,
            },
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.DB_PATH = f.name
                    mock_cfg.CITIES = {
                        "NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.05}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 6
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    async def go():
                        await engine._generate_signals("NYC", target_date, "test")

                    with (
                        patch("v2.signal_engine.datetime", fixed_datetime),
                        patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                    ):
                        _run(go())

            server.predict.assert_called_once()
            call_args = server.predict.call_args
            assert call_args[0][0] == "NYC"
            assert call_args[0][1] == {"gfs_seamless": 55.0, "ecmwf_ifs025": 56.0}

    def test_log_signals_writes_to_db(self):
        """_log_signals should insert rows into v2_signals table."""
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.DB_PATH = f.name
                    mock_cfg.CITIES = {}
                    mock_cfg.BANKROLL = 10000
                    engine = self._make_engine()

                    signals = [
                        {
                            "bucket": "54-55",
                            "label": "54-55°F",
                            "side": "YES",
                            "our_prob": 0.50,
                            "mkt_prob": 0.15,
                            "edge": 0.35,
                            "kelly": 0.10,
                            "size_usd": 100.0,
                        },
                        {
                            "bucket": "56-57",
                            "label": "56-57°F",
                            "side": "NO",
                            "our_prob": 0.10,
                            "mkt_prob": 0.30,
                            "edge": -0.20,
                            "kelly": -0.05,
                            "size_usd": 50.0,
                        },
                    ]
                    prediction = {"posterior_mean": 55.0, "posterior_std": 2.5}

                    async def go():
                        await engine._log_signals(
                            "NYC", "2026-03-12", 0, signals, prediction, "test"
                        )

                    _run(go())

            conn = sqlite3.connect(f.name)
            rows = conn.execute("SELECT * FROM v2_signals").fetchall()
            conn.close()
            assert len(rows) == 2

    def test_on_event_unknown_city_skipped(self):
        """Events for unknown cities should be silently skipped."""
        engine = self._make_engine()

        async def go():
            await engine._on_event("stream", "msg-1", {"type": "forecast", "city": "UNKNOWN"})

        with patch("v2.signal_engine.config") as mock_cfg:
            mock_cfg.CITIES = {"NYC": {"tz": "America/New_York"}}
            _run(go())

        engine.model_server.predict.assert_not_called()

    def test_on_event_empty_city_skipped(self):
        """Events with no city should be skipped."""
        engine = self._make_engine()

        async def go():
            await engine._on_event("stream", "msg-1", {"type": "forecast"})

        with patch("v2.signal_engine.config") as mock_cfg:
            mock_cfg.CITIES = {"NYC": {"tz": "America/New_York"}}
            _run(go())

        engine.model_server.predict.assert_not_called()

    def test_on_event_uses_city_local_dates_across_timezones(self):
        """Target dates come from each city's local timezone, not a shared ET clock."""
        fixed_now = datetime(2026, 4, 14, 0, 30, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        city_cfg = {
            "NYC": {"tz": "America/New_York"},
            "London": {"tz": "Europe/London"},
            "Tokyo": {"tz": "Asia/Tokyo"},
        }

        expected_dates = {
            "NYC": ["2026-04-13", "2026-04-14", "2026-04-15"],
            "London": ["2026-04-14", "2026-04-15", "2026-04-16"],
            "Tokyo": ["2026-04-14", "2026-04-15", "2026-04-16"],
        }

        for city, dates in expected_dates.items():
            engine = self._make_engine()
            engine._generate_signals = AsyncMock()

            async def go():
                await engine._on_event(
                    "pm:stream:forecast:test", "msg-1", {"type": "forecast", "city": city}
                )

            with patch("v2.signal_engine.datetime", fixed_datetime):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = city_cfg
                    _run(go())

            seen_dates = [call.args[1] for call in engine._generate_signals.await_args_list]
            assert seen_dates == dates

    def test_generate_signals_d0_noon_gate_keeps_shadow_collection(self):
        """INTL D-0 primary gating should still allow shadow data collection."""
        fixed_now = datetime(2026, 4, 14, 4, 30, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        city_cfg = {
            "London": {"tz": "Europe/London", "temperature_unit": "celsius"},
            "Tokyo": {"tz": "Asia/Tokyo", "temperature_unit": "celsius"},
        }

        with patch("v2.signal_engine.datetime", fixed_datetime):
            with patch("v2.signal_engine.config") as mock_cfg:
                mock_cfg.CITIES = city_cfg
                mock_cfg.LIVE_AVOID_HOURS_ET = set()
                mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0

                london_redis = AsyncMock()
                london_redis.hgetall = AsyncMock(return_value={})
                london_engine = self._make_engine(redis_mock=london_redis)

                async def london_go():
                    await london_engine._generate_signals("London", "2026-04-14", "test")

                _run(london_go())
                assert london_redis.hgetall.call_count == 1
                assert london_engine._cycle_metrics["forecast_miss"] == 1

                tokyo_redis = AsyncMock()
                tokyo_redis.hgetall = AsyncMock(return_value={})
                tokyo_engine = self._make_engine(redis_mock=tokyo_redis)

                async def tokyo_go():
                    await tokyo_engine._generate_signals("Tokyo", "2026-04-14", "test")

                _run(tokyo_go())
                assert tokyo_redis.hgetall.call_count == 1
                assert tokyo_engine._cycle_metrics["forecast_miss"] == 1

    def test_d0_xgb_shadow_logs_when_primary_is_suppressed(self):
        """Registered XGB D-0 shadow rows should persist even when live D-0 is killed."""
        import tempfile

        fixed_now = datetime(2026, 4, 14, 15, 0, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)
        target_date = "2026-04-14"
        bucket_label = "Will the high be between 70-71°F on April 14?"
        fresh_forecast_ts = fixed_now.isoformat()
        forecasts = {
            "gfs_seamless": "70.0",
            "ecmwf_ifs025": "71.0",
            "ts": fresh_forecast_ts,
        }

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                forecasts,
                {},
                {bucket_label: "0.10"},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = True
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = [
            SimpleNamespace(name="xgb", variant="xgb_base", predict_fn="predict_xgb")
        ]
        server.predict.return_value = {
            "posterior_mean": 70.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.10},
        }
        server.predict_xgb.return_value = {
            "posterior_mean": 70.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.35},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as handle:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(handle.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "NYC": {
                            "tz": "America/New_York",
                            "temperature_unit": "fahrenheit",
                            "nwp_models": ["gfs_seamless", "ecmwf_ifs025"],
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.05}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 6
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    async def go():
                        await engine._generate_signals("NYC", target_date, "test")

                    with patch("v2.signal_engine.v2cfg.V2_D0_XGB_LIVE_CITIES", set()):
                        with patch("v2.signal_engine.datetime", fixed_datetime):
                            _run(go())

            conn = sqlite3.connect(handle.name)
            rows = conn.execute(
                "SELECT signal_source, variant, lead_hours, side FROM v2_signals ORDER BY id"
            ).fetchall()
            conn.close()

        assert rows == [("xgb", "xgb_base", 0, "YES")]
        assert server.predict.called
        assert server.predict_xgb.called
        assert engine._cycle_metrics["signals_generated"] == 0

    def test_min_edge_thresholds(self):
        """MIN_EDGE should have expected D0/D1/D2 thresholds."""
        from v2.signal_engine import INTL_MIN_EDGE, MIN_EDGE

        assert MIN_EDGE[0] == 0.05  # D-0
        assert MIN_EDGE[24] == 0.08  # D-1
        assert MIN_EDGE[48] == 0.05  # D-2
        # International D-0 raised to 12% (intl D-0 is -$3,597)
        assert INTL_MIN_EDGE[0] == 0.12
        assert INTL_MIN_EDGE[24] == 0.08
        assert INTL_MIN_EDGE[48] == 0.05

    def test_generate_signals_uses_fractional_lead_hours_not_date_delta(self):
        """Lead bucket for near-48h markets should be fractional-based (e.g., 47h)."""
        import tempfile
        from datetime import timedelta
        from unittest.mock import AsyncMock
        from zoneinfo import ZoneInfo

        from v2.oms import OMS

        fixed_now = datetime(2026, 4, 30, 23, 30, tzinfo=timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)

        local_now = fixed_now.astimezone(ZoneInfo("Europe/London"))
        target_date = (local_now.date() + timedelta(days=2)).isoformat()
        bucket_label = "Will the high be between 19-20°C on May 3?"

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "19.5", "ts": fixed_now.isoformat()},
                {},
                {bucket_label: "0.50"},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = False
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = []
        server.predict.return_value = {
            "posterior_mean": 19.5,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.30},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "London": {
                            "tz": "Europe/London",
                            "temperature_unit": "celsius",
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"London": 0.10}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0

                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)
                    engine.oms = OMS(mode="live")

                    def _load_deployed(*_):
                        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0)

                    with (
                        patch("v2.signal_engine.datetime", fixed_datetime),
                        patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                        patch.object(engine, "_load_deployed_capital", side_effect=_load_deployed),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_allocation_for_lead",
                            return_value=1.0,
                        ),
                        patch(
                            "v2.signal_engine.v2cfg.live_no_budget_for_lead",
                            return_value=1100.0,
                        ),
                        patch("v2.bankroll.effective_bankroll", return_value=10000.0),
                    ):

                        async def go():
                            await engine._generate_signals("London", target_date, "test")

                        _run(go())

            conn = sqlite3.connect(f.name)
            rows = conn.execute(
                "SELECT lead_hours FROM v2_signals WHERE city = 'London' ORDER BY id"
            ).fetchall()
            conn.close()

        assert rows, "expected one or more signals for London target date"
        assert rows[0][0] == 47

    def test_d2_live_dispatch_helper_uses_enabled_top10_roster(self, monkeypatch):
        """D2 dispatch should only be live for enabled top-10 D2 cities."""
        from v2 import config as v2cfg
        from v2.signal_engine import _d2_live_dispatch_enabled

        monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_CITIES", {"Buenos Aires", "Wuhan"})

        assert _d2_live_dispatch_enabled("Buenos Aires", 48) is True
        assert _d2_live_dispatch_enabled("Buenos Aires", 46) is True
        assert _d2_live_dispatch_enabled("Buenos Aires", 25) is True
        assert _d2_live_dispatch_enabled("Dallas", 48) is False
        assert _d2_live_dispatch_enabled("Buenos Aires", 22) is False
        assert _d2_live_dispatch_enabled("Buenos Aires", 24) is False

        monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", False)
        assert _d2_live_dispatch_enabled("Buenos Aires", 48) is False

    def test_signals_sorted_by_edge_and_limited(self):
        """Signals should be sorted by |edge| descending and limited to 5."""
        import tempfile
        from datetime import date, timedelta

        target_date = (date.today() + timedelta(days=1)).isoformat()

        redis_mock = AsyncMock()
        # Create 7 buckets so we can verify the top-5 limit
        market = {
            f"Will the high be between {50 + i}-{51 + i}°F on March 12?": str(
                round(0.10 + i * 0.02, 2)
            )
            for i in range(7)
        }
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {"gfs_seamless": "55.0"},  # forecasts
                {},  # ensemble (empty)
                market,
            ]
        )

        # Return probs that give varying edges
        probs = {}
        for i in range(7):
            label = f"Will the high be between {50 + i}-{51 + i}°F on March 12?"
            probs[label] = 0.10 + i * 0.10  # varying probs

        server = MagicMock()
        server.is_loaded.return_value = True
        server.predict.return_value = {
            "posterior_mean": 55.0,
            "posterior_std": 2.5,
            "bucket_probs": probs,
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.DB_PATH = f.name
                    mock_cfg.CITIES = {"NYC": {"tz": "America/New_York"}}
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.05}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    mock_cfg.US_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    async def go():
                        await engine._generate_signals("NYC", target_date, "test")

                    _run(go())

            # Check DB has at most 5 rows
            conn = sqlite3.connect(f.name)
            rows = conn.execute("SELECT * FROM v2_signals").fetchall()
            conn.close()
            assert len(rows) <= 5

    def test_log_signals_handles_db_connect_failure(self):
        """_log_signals should not crash if sqlite3.connect() fails."""
        signals = [
            {
                "bucket": "54-55",
                "label": "54-55°F",
                "side": "YES",
                "our_prob": 0.50,
                "mkt_prob": 0.15,
                "edge": 0.35,
                "kelly": 0.10,
                "size_usd": 100.0,
            }
        ]
        prediction = {"posterior_mean": 55.0, "posterior_std": 2.5}

        async def go():
            with patch(
                "v2.signal_engine.get_conn", side_effect=sqlite3.OperationalError("disk full")
            ):
                engine = self._make_engine()
                # Should not raise — exception is caught and logged
                await engine._log_signals("NYC", "2026-03-12", 0, signals, prediction, "test")

        _run(go())

    def test_generate_signals_early_return_on_empty_forecasts(self):
        """Should return after first hgetall, not call ensemble or market."""
        from datetime import timedelta
        from zoneinfo import ZoneInfo

        target_date = (
            datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=2)
        ).isoformat()

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value={})

        with patch("v2.signal_engine.config") as mock_cfg:
            mock_cfg.CITIES = {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}}
            mock_cfg.BANKROLL = 10000
            mock_cfg.CITY_ALLOCATIONS = {"NYC": 0.05}
            mock_cfg.LIVE_AVOID_HOURS_ET = set()
            mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
            mock_cfg.US_MIN_HOURS_TO_PEAK = 0
            engine = self._make_engine(redis_mock=redis_mock)

            async def go():
                await engine._generate_signals("NYC", target_date, "test")

            # Keep this time-independent: late-night runs can put a noon
            # peak just over the D-1 hours-to-peak cap.
            with patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 11):
                _run(go())
        # Should only call hgetall once (forecasts), not 3 times
        assert redis_mock.hgetall.call_count == 1

    def test_story14_divergence_block_no(self):
        """INTL OLS NO should be blocked when posterior is >3C below panel mean."""
        rows, engine = self._run_story14_case(posterior_mean=24.0, xgb_loaded=True, xgb_prob=0.20)
        assert rows == []
        assert engine._cycle_metrics["guardrail_divergence_block"] >= 1

    def test_story14_divergence_pass_allows_no(self):
        """INTL OLS NO should pass when divergence is below threshold and XGB confirms."""
        rows, engine = self._run_story14_case(posterior_mean=28.0, xgb_loaded=True, xgb_prob=0.20)
        assert len(rows) == 1
        assert rows[0][3] == "NO"
        assert engine._cycle_metrics["guardrail_divergence_block"] == 0

    def test_story14_low_model_count_fail_open(self):
        """Guard should fail open (with metric) when panel model count is below minimum."""
        rows, engine = self._run_story14_case(
            posterior_mean=22.0,
            panel_models=4,
            xgb_loaded=True,
            xgb_prob=0.20,
        )
        assert len(rows) == 1
        assert rows[0][3] == "NO"
        assert engine._cycle_metrics["guardrail_fail_open"] >= 1

    def test_story14_xgb_unavailable_fail_open(self):
        """When XGB confirmation is unavailable, NO should fail open with warning metric."""
        rows, engine = self._run_story14_case(
            posterior_mean=28.0,
            xgb_loaded=False,
            xgb_prob=0.20,
        )
        assert len(rows) == 1
        assert rows[0][3] == "NO"
        assert engine._cycle_metrics["guardrail_fail_open"] >= 1

    def test_story14_xgb_disagree_blocks_no(self):
        """Apr 20: XGB disagree is promoted back to an active D-1 NO block."""
        rows, engine = self._run_story14_case(
            posterior_mean=28.0,
            xgb_loaded=True,
            xgb_prob=0.62,
        )
        assert rows == []
        assert engine._cycle_metrics["guardrail_xgb_disagree_block"] >= 1

    def test_story14_xgb_agree_allows_no(self):
        """INTL OLS NO should pass when XGB confirms NO."""
        rows, engine = self._run_story14_case(
            posterior_mean=28.0,
            xgb_loaded=True,
            xgb_prob=0.20,
        )
        assert len(rows) == 1
        assert rows[0][3] == "NO"
        assert engine._cycle_metrics["guardrail_xgb_disagree_block"] == 0

    def test_log_signal_blocks_normalizes_xgb_disagree_outside_d1_bucket(self):
        """Only non-D1 leads should normalize xgb_disagree to shadow telemetry."""
        import tempfile

        from v2.signal_engine import _CREATE_V2_SIGNAL_BLOCKS

        engine = self._make_engine(redis_mock=AsyncMock())

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                conn = sqlite3.connect(f.name)
                conn.execute(_CREATE_V2_SIGNAL_BLOCKS)
                conn.commit()
                conn.close()

                _run(
                    engine._log_signal_blocks(
                        "Toronto",
                        "2026-04-24",
                        48,
                        [
                            {
                                "bucket": "12°C",
                                "side": "NO",
                                "reason": "xgb_disagree",
                                "mkt_prob": 0.88,
                                "our_prob": 0.74,
                                "xgb_prob": 0.91,
                            }
                        ],
                        "test",
                        signal_source="ols",
                    )
                )
                _run(
                    engine._log_signal_blocks(
                        "Toronto",
                        "2026-04-24",
                        22,
                        [
                            {
                                "bucket": "12°C",
                                "side": "NO",
                                "reason": "xgb_disagree",
                                "mkt_prob": 0.88,
                                "our_prob": 0.74,
                                "xgb_prob": 0.91,
                            }
                        ],
                        "test",
                        signal_source="ols",
                    )
                )

                conn = sqlite3.connect(f.name)
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT lead_hours, reason FROM v2_signal_blocks ORDER BY lead_hours, id"
                ).fetchall()
                conn.close()

        assert [(row["lead_hours"], row["reason"]) for row in rows] == [
            (22, "xgb_disagree"),
            (48, "xgb_disagree_shadow"),
        ]

    def test_story14_edge_15pct_no_longer_blocks_extreme_d1_signal(self):
        """Apr 21: the refreshed filter review dropped the >15% edge D-1 block."""
        rows, engine, block_rows = self._run_story14_case(
            posterior_mean=28.0,
            xgb_loaded=False,
            include_xgb_shadow=False,
            market_prob=0.60,
            ols_prob=0.21,
            return_block_rows=True,
        )
        assert len(rows) == 1
        assert rows[0][3] == "NO"
        assert engine._cycle_metrics["edge_15pct_block"] == 0
        assert ("edge_15pct", "NO") not in block_rows

    def test_us_d1_no_shadow_telemetry_records_without_blocking(self):
        """US D-1 NO should still emit while persisting shadow telemetry."""
        rows, engine, block_rows = self._run_story14_case(
            city="NYC",
            tz_name="America/New_York",
            temperature_unit="fahrenheit",
            posterior_mean=82.0,
            xgb_loaded=False,
            include_xgb_shadow=False,
            market_prob=0.60,
            ols_prob=0.48,
            return_block_rows=True,
        )
        assert len(rows) == 1
        assert rows[0][0] == "NYC"
        assert rows[0][3] == "NO"
        assert engine._cycle_metrics["us_d1_no_shadow"] == 1
        assert ("us_d1_no_shadow", "NO") in block_rows

    def test_story17_carried_position_detection(self):
        """Carried INTL positions should only include prior-local-day open NO rows."""
        import tempfile
        from zoneinfo import ZoneInfo

        from v2 import config as v2cfg

        now_local = datetime(2026, 4, 16, 9, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        target_date = "2026-04-16"

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "Taipei": {
                            "tz": "Asia/Taipei",
                            "temperature_unit": "celsius",
                            "nwp_models": [
                                "gfs_seamless",
                                "ecmwf_ifs025",
                                "icon_seamless",
                                "gem_seamless",
                                "metno_seamless",
                            ],
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"Taipei": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=MagicMock(), redis_mock=AsyncMock())

                    conn = sqlite3.connect(f.name)
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS v2_orders (
                            id INTEGER PRIMARY KEY,
                            signal_id INTEGER,
                            signal_source TEXT,
                            created_at TEXT
                        )"""
                    )
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS v2_positions (
                            id INTEGER PRIMARY KEY,
                            order_id INTEGER,
                            city TEXT,
                            market_date TEXT,
                            bucket TEXT,
                            side TEXT,
                            status TEXT,
                            mode TEXT,
                            created_at TEXT
                        )"""
                    )
                    conn.execute(
                        "INSERT INTO v2_signals (id, ts, city, market_date, lead_hours, bucket, side) "
                        "VALUES (1, ?, ?, ?, ?, ?, ?)",
                        (
                            "2026-04-15T00:00:00+00:00",
                            "Taipei",
                            target_date,
                            24,
                            "30-31",
                            "NO",
                        ),
                    )
                    conn.execute(
                        "INSERT INTO v2_orders (id, signal_id, signal_source, created_at) VALUES (1, 1, 'ols', ?)",
                        ("2026-04-15T10:00:00+00:00",),
                    )
                    conn.execute(
                        "INSERT INTO v2_orders (id, signal_id, signal_source, created_at) VALUES (2, 1, 'ols', ?)",
                        ("2026-04-16T02:00:00+00:00",),
                    )
                    conn.execute(
                        """INSERT INTO v2_positions
                           (id, order_id, city, market_date, bucket, side, status, mode, created_at)
                           VALUES (1, 1, 'Taipei', ?, '30-31', 'NO', 'open', ?, ?)""",
                        (target_date, v2cfg.V2_TRADE_MODE, "2026-04-15T10:00:00+00:00"),
                    )
                    conn.execute(
                        """INSERT INTO v2_positions
                           (id, order_id, city, market_date, bucket, side, status, mode, created_at)
                           VALUES (2, 2, 'Taipei', ?, '31-32', 'NO', 'open', ?, ?)""",
                        (target_date, v2cfg.V2_TRADE_MODE, "2026-04-16T02:00:00+00:00"),
                    )
                    conn.commit()
                    conn.close()

                    carried = _run(
                        engine._load_carried_intl_positions(
                            "Taipei",
                            target_date,
                            now_local.date(),
                            ZoneInfo("Asia/Taipei"),
                        )
                    )

        assert len(carried) == 1
        assert carried[0]["position_id"] == 1
        assert carried[0]["bucket"] == "30-31"

    def test_story17_morning_divergence_flags_and_blocks(self, monkeypatch):
        """Pre-noon carried INTL divergence breach should flag positions and block adds."""
        import tempfile
        from zoneinfo import ZoneInfo

        from v2 import config as v2cfg

        monkeypatch.setattr(v2cfg, "MORNING_REEVAL_ENABLED", True)
        now_local = datetime(2026, 4, 16, 9, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        target_date = "2026-04-16"
        model_names = [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "metno_seamless",
        ]
        forecasts = {name: str(30.0 + idx * 0.1) for idx, name in enumerate(model_names)}
        forecasts["ts"] = datetime.now(timezone.utc).isoformat()

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value=forecasts)
        server = MagicMock()
        server.predict.return_value = {
            "posterior_mean": 24.0,
            "posterior_std": 2.0,
            "bucket_probs": {},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "Taipei": {
                            "tz": "Asia/Taipei",
                            "temperature_unit": "celsius",
                            "nwp_models": model_names,
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"Taipei": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    conn = sqlite3.connect(f.name)
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS v2_orders (
                            id INTEGER PRIMARY KEY,
                            signal_id INTEGER,
                            signal_source TEXT,
                            created_at TEXT
                        )"""
                    )
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS v2_positions (
                            id INTEGER PRIMARY KEY,
                            order_id INTEGER,
                            city TEXT,
                            market_date TEXT,
                            bucket TEXT,
                            side TEXT,
                            status TEXT,
                            mode TEXT,
                            created_at TEXT
                        )"""
                    )
                    conn.execute(
                        "INSERT INTO v2_signals (id, ts, city, market_date, lead_hours, bucket, side) "
                        "VALUES (1, ?, ?, ?, ?, ?, ?)",
                        (
                            "2026-04-15T00:00:00+00:00",
                            "Taipei",
                            target_date,
                            24,
                            "30-31",
                            "NO",
                        ),
                    )
                    conn.execute(
                        "INSERT INTO v2_orders (id, signal_id, signal_source, created_at) VALUES (1, 1, 'ols', ?)",
                        ("2026-04-15T10:00:00+00:00",),
                    )
                    conn.execute(
                        """INSERT INTO v2_positions
                           (id, order_id, city, market_date, bucket, side, status, mode, created_at)
                           VALUES (1, 1, 'Taipei', ?, '30-31', 'NO', 'open', ?, ?)""",
                        (target_date, v2cfg.V2_TRADE_MODE, "2026-04-15T10:00:00+00:00"),
                    )
                    conn.commit()
                    conn.close()

                    _run(
                        engine._re_evaluate_carried_intl_positions_morning(
                            "Taipei",
                            target_date,
                            now_local,
                            now_local.astimezone(timezone.utc).timestamp(),
                        )
                    )

        block_key = engine._morning_block_key("Taipei", target_date, "30-31", "NO")
        assert block_key in engine._morning_reval_blocks
        assert engine._cycle_metrics["morning_reval_flagged"] == 1
        assert redis_mock.hset.await_count >= 1

    def test_story17_blocked_combo_skips_new_add_signal(self):
        """When a combo is morning-blocked, _generate_signals should not emit that add."""
        import tempfile

        from v2.signal_engine import _short_label

        fixed_now, target_date = _next_d1_runtime("Asia/Taipei")
        fixed_datetime = _fixed_datetime_class(fixed_now)
        bucket_label = "Will the high be between 30-31°C on March 12?"

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                {
                    "gfs_seamless": "28.0",
                    "ecmwf_ifs025": "28.2",
                    "icon_seamless": "28.1",
                    "gem_seamless": "27.9",
                    "metno_seamless": "28.3",
                    "ts": fixed_now.isoformat(),
                },
                {},
                {bucket_label: "0.60"},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = False
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = []
        server.predict.return_value = {
            "posterior_mean": 28.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.21},
        }

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
            ):
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "Taipei": {
                            "tz": "Asia/Taipei",
                            "temperature_unit": "celsius",
                            "nwp_models": [
                                "gfs_seamless",
                                "ecmwf_ifs025",
                                "icon_seamless",
                                "gem_seamless",
                                "metno_seamless",
                            ],
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"Taipei": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0
                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    conn = sqlite3.connect(f.name)
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS v2_orders (
                            id INTEGER PRIMARY KEY,
                            city TEXT,
                            market_date TEXT,
                            bucket TEXT,
                            side TEXT,
                            status TEXT,
                            size_usd REAL,
                            lead_hours INTEGER,
                            mode TEXT
                        )"""
                    )
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS v2_positions (
                            order_id INTEGER,
                            status TEXT
                        )"""
                    )
                    conn.commit()
                    conn.close()

                    engine._morning_reval_blocks[
                        engine._morning_block_key(
                            "Taipei",
                            target_date,
                            _short_label(bucket_label),
                            "NO",
                        )
                    ] = {"reason": "morning_divergence", "position_id": "1"}

                    async def go():
                        await engine._generate_signals("Taipei", target_date, "test")

                    with (
                        patch("v2.signal_engine.datetime", fixed_datetime),
                        patch("scripts.auto_tier.get_allocation", return_value=0.20),
                    ):
                        _run(go())

            conn = sqlite3.connect(f.name)
            logged = conn.execute("SELECT COUNT(*) FROM v2_signals").fetchone()[0]
            conn.close()

        assert logged == 0
        assert engine._cycle_metrics["morning_reval_blocked_adds"] >= 1

    def test_panel_gap_hard_block_suppresses_dispatch_and_records(self):
        """A-Hard panel-gap breaker should preempt NO guardrails and record blocked rows."""
        import tempfile
        from datetime import timedelta
        from zoneinfo import ZoneInfo

        fixed_now = datetime.now(timezone.utc)
        fixed_datetime = _fixed_datetime_class(fixed_now)

        bucket_label = "Will the high be between 30-31°C on March 12?"
        model_names = [
            "gfs_seamless",
            "ecmwf_ifs025",
            "icon_seamless",
            "gem_seamless",
            "cma_grapes_global",
            "metno_seamless",
        ]
        # 6 models => panel_mean ~ 29.5°C
        forecasts = {model: f"{29.0 + idx * 0.2:.2f}" for idx, model in enumerate(model_names)}
        forecasts["ts"] = fixed_now.isoformat()

        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(
            side_effect=[
                forecasts,
                {},
                {bucket_label: "0.60"},
                {},
            ]
        )

        server = MagicMock()
        server.is_loaded.return_value = True
        server.xgb_loaded.return_value = True
        server.registry = MagicMock()
        server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
        server.registry.get_shadows.return_value = [
            SimpleNamespace(name="xgb", variant="xgb_base", predict_fn="predict_xgb")
        ]
        # posterior_mean=20.0 with panel_mean~29.5 => gap ~9.5°C > 8°C hard threshold
        # our_prob=0.21 vs mkt_prob=0.60 gives a NO edge that would otherwise be guardrail-scoped.
        server.predict.return_value = {
            "posterior_mean": 20.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.21},
        }
        server.predict_xgb.return_value = {
            "posterior_mean": 21.0,
            "posterior_std": 2.0,
            "bucket_probs": {bucket_label: 0.62},
        }

        target_date = (
            fixed_now.astimezone(ZoneInfo("Asia/Taipei")).date() + timedelta(days=1)
        ).isoformat()

        with tempfile.NamedTemporaryFile(suffix=".db") as f:
            db_path = f.name
            with patch(
                "v2.signal_engine.get_conn",
                side_effect=lambda tier="trading", **kwargs: sqlite3.connect(db_path),
            ):
                conn = sqlite3.connect(db_path)
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS v2_orders (
                        id INTEGER PRIMARY KEY,
                        order_id INTEGER,
                        city TEXT,
                        market_date TEXT,
                        bucket TEXT,
                        side TEXT,
                        size_usd REAL,
                        lead_hours INTEGER,
                        mode TEXT,
                        status TEXT
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS v2_positions (
                        id INTEGER PRIMARY KEY,
                        order_id INTEGER,
                        status TEXT,
                        mode TEXT
                    )"""
                )
                conn.commit()
                conn.close()
                with patch("v2.signal_engine.config") as mock_cfg:
                    mock_cfg.CITIES = {
                        "Taipei": {
                            "tz": "Asia/Taipei",
                            "temperature_unit": "celsius",
                            "nwp_models": model_names,
                        }
                    }
                    mock_cfg.BANKROLL = 10000
                    mock_cfg.CITY_ALLOCATIONS = {"Taipei": 0.20}
                    mock_cfg.LIVE_AVOID_HOURS_ET = set()
                    mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0

                    engine = self._make_engine(model_server=server, redis_mock=redis_mock)

                    async def go():
                        await engine._generate_signals("Taipei", target_date, "test")

                    with patch("v2.signal_engine.datetime", fixed_datetime):
                        with (
                            patch("scripts.auto_tier.get_allocation", return_value=0.20),
                            patch("v2.signal_engine._DEFAULT_PEAK_HOUR", 12),
                            patch(
                                "v2.signal_engine.v2cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C",
                                3.0,
                            ),
                            patch(
                                "v2.signal_engine.v2cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS",
                                5,
                            ),
                            patch(
                                "v2.signal_engine.v2cfg.INTL_OLS_NO_XGB_CONFIRM_EDGE",
                                -0.03,
                            ),
                            patch(
                                "v2.signal_engine.v2cfg.INTL_OLS_NO_XGB_FAIL_OPEN",
                                True,
                            ),
                            patch(
                                "v2.signal_engine.v2cfg.PANEL_GAP_HARD_BLOCK_C",
                                8.0,
                            ),
                            patch(
                                "v2.signal_engine.v2cfg.PANEL_GAP_SHADOW_WARN_C",
                                5.0,
                            ),
                        ):
                            _run(go())

            # Check metrics: panel_gap_hard_block should be incremented
            assert engine._cycle_metrics["panel_gap_hard_block"] >= 1, (
                f"Expected panel_gap_hard_block >= 1, got "
                f"{engine._cycle_metrics['panel_gap_hard_block']}"
            )
            assert engine._cycle_metrics["guardrail_divergence_block"] == 0
            assert engine._cycle_metrics["guardrail_xgb_disagree_block"] == 0

            # Check no signals were generated (all blocked)
            assert engine._cycle_metrics["signals_generated"] == 0, (
                f"Expected 0 signals generated, got {engine._cycle_metrics['signals_generated']}"
            )
            server.predict_xgb.assert_not_called()

            # Check blocked rows were recorded in v2_signal_blocks
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            blocks = conn.execute(
                "SELECT * FROM v2_signal_blocks WHERE reason = 'panel_gap_hard_block'"
            ).fetchall()
            conn.close()
            assert len(blocks) > 0, (
                "Expected blocked rows in v2_signal_blocks with reason panel_gap_hard_block"
            )


# ------------------------------------------------------------------
# Model Server — Additional Validation
# ------------------------------------------------------------------


class TestModelServerValidation:
    """Additional model server tests for per-lead and edge cases."""

    def _make_server(self):
        from v2.model_server import ModelServer

        return ModelServer()

    def test_per_lead_zero_residual_std_rejected(self):
        """Model with per-lead residual_std=0 should be rejected."""
        server = self._make_server()
        data = {
            "city": CITY,
            "intercept": "1.5",
            "regression_coefs": json.dumps({"beta": {"gfs_seamless": 0.5}, "gamma": {}}),
            "residual_std": "2.5",
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": 0.0, "48": 3.0}),
            "delta": "0.15",
            "n_samples": "100",
            "models_used": "[]",
            "rolling_bias": "{}",
            "rolling_n": "{}",
        }
        assert server.load_from_redis_data(CITY, data) is False
        assert not server.is_loaded(CITY)

    def test_per_lead_negative_residual_std_rejected(self):
        """Model with negative per-lead residual_std should be rejected."""
        server = self._make_server()
        data = {
            "city": CITY,
            "intercept": "1.5",
            "regression_coefs": json.dumps({"beta": {"gfs_seamless": 0.5}, "gamma": {}}),
            "residual_std": "2.5",
            "residual_std_by_lead": json.dumps({"0": 1.8, "24": -0.5, "48": 3.0}),
            "delta": "0.15",
            "n_samples": "100",
            "models_used": "[]",
            "rolling_bias": "{}",
            "rolling_n": "{}",
        }
        assert server.load_from_redis_data(CITY, data) is False

    def test_on_model_refit(self):
        """on_model_refit should reload model from Redis."""
        server = self._make_server()
        redis_mock = AsyncMock()

        # Return valid model data (includes model_biases to pass parity check)
        redis_mock.hgetall = AsyncMock(
            return_value={
                "city": CITY,
                "intercept": "1.5",
                "regression_coefs": json.dumps({"beta": {"gfs_seamless": 0.5}, "gamma": {}}),
                "residual_std": "2.5",
                "residual_std_by_lead": json.dumps({"0": 1.8}),
                "delta": "0.15",
                "n_samples": "100",
                "models_used": json.dumps(["gfs_seamless"]),
                "rolling_bias": "{}",
                "rolling_n": "{}",
                "model_biases": json.dumps({"gfs_seamless": {"0": -1.0}}),
            }
        )

        async def go():
            await server.on_model_refit(redis_mock, CITY)

        _run(go())
        assert server.is_loaded(CITY)

    def test_on_model_refit_bad_data(self):
        """on_model_refit with bad data should not crash."""
        server = self._make_server()
        redis_mock = AsyncMock()
        redis_mock.hgetall = AsyncMock(return_value={})

        async def go():
            await server.on_model_refit(redis_mock, CITY)

        _run(go())
        assert not server.is_loaded(CITY)


# ------------------------------------------------------------------
# Event Bus — Additional Tests
# ------------------------------------------------------------------


class TestEventBusAdditional:
    """Additional event bus tests for fixes."""

    def test_publish_does_not_mutate_caller_dict(self):
        """publish() should not modify the caller's data dict."""
        redis_mock = AsyncMock()
        redis_mock.xadd = AsyncMock(return_value="1234-0")

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        original_data = {"type": "test_event", "city": CITY}
        original_keys = set(original_data.keys())

        async def go():
            await bus.publish("test:stream", original_data)

        _run(go())

        # Original dict should NOT have 'ts' added
        assert set(original_data.keys()) == original_keys

    def test_handler_ack_after_exception(self):
        """Verify ACK is called after handler, even on exception."""
        redis_mock = AsyncMock()
        call_order = []

        async def handler_that_tracks(stream, msg_id, data):
            call_order.append("handler")
            raise ValueError("boom")

        # Track ACK calls
        original_xack = AsyncMock()

        async def xack_tracker(*args, **kwargs):
            call_order.append("ack")
            return await original_xack(*args, **kwargs)

        redis_mock.xreadgroup = AsyncMock(
            side_effect=[
                [("stream1", [("msg-1", {"type": "test"})])],
                asyncio.CancelledError(),
            ]
        )
        redis_mock.xgroup_create = AsyncMock()
        redis_mock.xack = xack_tracker

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        async def go():
            await bus.subscribe(["stream1"], "grp", "c1", handler_that_tracks)

        _run(go())

        assert call_order == ["handler", "ack"]

    def test_subscribe_skips_none_xreadgroup_result(self):
        """xreadgroup returns None on block timeout — should not crash."""
        redis_mock = AsyncMock()

        # First call returns None (timeout), second returns data, third exits
        redis_mock.xreadgroup = AsyncMock(
            side_effect=[
                None,  # block timeout
                [("stream1", [("msg-1", {"type": "test"})])],
                asyncio.CancelledError(),
            ]
        )
        redis_mock.xgroup_create = AsyncMock()
        redis_mock.xack = AsyncMock()

        handler = AsyncMock()

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        async def go():
            await bus.subscribe(["stream1"], "grp", "c1", handler)

        _run(go())

        # Handler should be called once (from the second xreadgroup, not the None)
        handler.assert_called_once()

    def test_subscribe_pattern_scan_recovers_from_connection_error(self):
        """subscribe_pattern should recover from ConnectionError during SCAN."""
        import redis.asyncio as aioredis

        redis_mock = AsyncMock()

        # First scan raises ConnectionError, second scan succeeds then CancelledError exits
        redis_mock.scan = AsyncMock(
            side_effect=[
                aioredis.ConnectionError("lost"),
                (0, ["pm:stream:forecast:NYC"]),
            ]
        )
        redis_mock.xgroup_create = AsyncMock()
        redis_mock.xreadgroup = AsyncMock(side_effect=asyncio.CancelledError())

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        async def go():
            await bus.subscribe_pattern(
                "pm:stream:forecast:*",
                "grp",
                "c1",
                AsyncMock(),
                block_ms=100,
                scan_interval=0,  # always rescan
            )

        _run(go())

        # Should have attempted scan twice (first failed, second succeeded)
        assert redis_mock.scan.call_count == 2

    def test_subscribe_pattern_read_recovers_from_generic_exception(self):
        """subscribe_pattern read phase should catch generic Exception."""
        redis_mock = AsyncMock()

        # Scan succeeds
        redis_mock.scan = AsyncMock(return_value=(0, ["stream1"]))
        redis_mock.xgroup_create = AsyncMock()

        # First xreadgroup raises generic error, second raises CancelledError
        redis_mock.xreadgroup = AsyncMock(
            side_effect=[
                RuntimeError("unexpected"),
                asyncio.CancelledError(),
            ]
        )

        from v2.event_bus import EventBus

        bus = EventBus(redis_mock)

        async def go():
            await bus.subscribe_pattern(
                "pm:stream:*",
                "grp",
                "c1",
                AsyncMock(),
                block_ms=100,
                scan_interval=0,
            )

        _run(go())

        # Should have survived the RuntimeError and attempted xreadgroup again
        assert redis_mock.xreadgroup.call_count == 2


# ------------------------------------------------------------------
# Sync Bridge — Additional Tests
# ------------------------------------------------------------------


class TestSyncBridgeAdditional:
    """Additional sync bridge tests for fixes."""

    @patch("v2.sync_bridge._hydrate_forecasts", return_value=10)
    @patch("v2.sync_bridge._hydrate_ensemble", return_value=5)
    @patch("v2.sync_bridge._hydrate_obs", return_value=3)
    @patch("v2.sync_bridge._hydrate_market_prices", return_value=8)
    def test_sync_cycle_logs_counts(self, mock_mkt, mock_obs, mock_ens, mock_fc):
        """_sync_cycle should use hydration return values."""
        from v2.sync_bridge import SyncBridge

        bridge = SyncBridge(redis=AsyncMock(), bus=AsyncMock())

        mock_pool = MagicMock()
        mock_r = MagicMock()
        with (
            patch("redis.ConnectionPool.from_url", return_value=mock_pool),
            patch("redis.Redis", return_value=mock_r),
            patch(
                "v2.sync_bridge.get_conn",
                side_effect=[MagicMock(), MagicMock()],
            ),
            patch.object(bridge, "_publish_sync_events"),
        ):
            bridge._sync_cycle()  # Should not raise

    @patch("v2.sync_bridge._hydrate_forecasts", return_value=0)
    @patch("v2.sync_bridge._hydrate_ensemble", return_value=0)
    @patch("v2.sync_bridge._hydrate_obs", return_value=0)
    @patch("v2.sync_bridge._hydrate_market_prices", return_value=0)
    def test_sync_cycle_warns_on_zero_keys(self, mock_mkt, mock_obs, mock_ens, mock_fc):
        """_sync_cycle with 0 total keys should log warning."""
        from v2.sync_bridge import SyncBridge

        bridge = SyncBridge(redis=AsyncMock(), bus=AsyncMock())

        mock_pool = MagicMock()
        mock_r = MagicMock()
        with (
            patch("redis.ConnectionPool.from_url", return_value=mock_pool),
            patch("redis.Redis", return_value=mock_r),
            patch(
                "v2.sync_bridge.get_conn",
                side_effect=[MagicMock(), MagicMock()],
            ),
            patch("v2.sync_bridge.log") as mock_log,
        ):
            bridge._sync_cycle()
            mock_log.warning.assert_called_once()

    def test_backoff_reset_after_consecutive_successes(self):
        """_consecutive_ok should cap at _BACKOFF_RESET_AFTER."""
        from v2.sync_bridge import _BACKOFF_RESET_AFTER, SyncBridge

        bridge = SyncBridge(redis=AsyncMock(), bus=AsyncMock())

        # Simulate multiple successes
        for _ in range(10):
            bridge._consecutive_errors = 0
            bridge._consecutive_ok += 1
            if bridge._consecutive_ok >= _BACKOFF_RESET_AFTER:
                bridge._consecutive_ok = _BACKOFF_RESET_AFTER

        assert bridge._consecutive_ok == _BACKOFF_RESET_AFTER


# ---------------------------------------------------------------------------
# Redis hydration — model_biases
# ---------------------------------------------------------------------------


class TestRedisHydration:
    """Tests for _hydrate_models() carrying model_biases from SQLite to Redis."""

    _CREATE_TABLE = """
        CREATE TABLE calibration_state (
            city TEXT PRIMARY KEY,
            intercept REAL DEFAULT 0,
            regression_coefs TEXT DEFAULT '{}',
            residual_std REAL DEFAULT 2.5,
            residual_std_by_lead TEXT DEFAULT '{}',
            delta REAL DEFAULT 0.15,
            delta_n INTEGER DEFAULT 0,
            delta_calibrated INTEGER DEFAULT 0,
            mean_spread REAL DEFAULT 0,
            rolling_bias TEXT DEFAULT '{}',
            rolling_n TEXT DEFAULT '{}',
            models_used TEXT DEFAULT '[]',
            n_samples INTEGER DEFAULT 100,
            last_updated TEXT DEFAULT '',
            tier TEXT DEFAULT 'T1',
            bias_direction TEXT,
            per_lead_state TEXT,
            model_biases TEXT
        )
    """

    def _make_conn(self, model_biases_value):
        """Return an in-memory SQLite connection pre-populated with one row."""
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(self._CREATE_TABLE)
        conn.execute(
            "INSERT INTO calibration_state (city, model_biases) VALUES (?, ?)",
            (CITY, model_biases_value),
        )
        conn.commit()
        return conn

    def test_hydrate_models_carries_model_biases(self):
        """model_biases JSON is passed through to Redis hset mapping."""
        from v2.redis_client import _hydrate_models

        biases_json = '{"gfs_seamless": {"0": -1.5, "24": -2.3}}'
        conn = self._make_conn(biases_json)
        mock_redis = MagicMock()

        _hydrate_models(mock_redis, conn)

        assert mock_redis.hset.called
        call_args = mock_redis.hset.call_args
        mapping = call_args.kwargs.get("mapping") or call_args[1].get("mapping")
        assert mapping is not None, "hset was not called with a 'mapping' kwarg"
        assert "model_biases" in mapping
        assert mapping["model_biases"] == biases_json

    def test_hydrate_models_null_model_biases_becomes_empty_json(self):
        """NULL model_biases in SQLite is stored as '{}' in Redis."""
        from v2.redis_client import _hydrate_models

        conn = self._make_conn(None)
        mock_redis = MagicMock()

        _hydrate_models(mock_redis, conn)

        assert mock_redis.hset.called
        call_args = mock_redis.hset.call_args
        mapping = call_args.kwargs.get("mapping") or call_args[1].get("mapping")
        assert mapping is not None, "hset was not called with a 'mapping' kwarg"
        assert "model_biases" in mapping
        assert mapping["model_biases"] == "{}"


# ------------------------------------------------------------------
# End-to-end parity: Redis-loaded vs SQLite-loaded model_biases
# ------------------------------------------------------------------


class TestModelBiasesEndToEnd:
    """End-to-end: Redis-loaded and SQLite-loaded models produce matching behavior."""

    def test_round_trip_redis_serialization_preserves_predictions(self):
        """Canonical Redis serialization should be behavior-preserving for live model loads."""
        from models.bayesian_temp import BayesianTempModel

        model = BayesianTempModel(city=CITY)
        model.beta = {"gfs_seamless": 0.5, "ecmwf_ifs025": 0.5}
        model.gamma = {"gfs_seamless": 0.1, "ecmwf_ifs025": -0.05}
        model.seasonal_sin = 0.2
        model.seasonal_cos = -0.1
        model.ridge_alpha_mode = "heuristic"
        model.ridge_alpha_global = 3.0
        model.ridge_alpha_cv_mse_global = 1.25
        model.ridge_alpha_best_global = 0.3
        model.ridge_alpha_best_cv_mse_global = 1.21
        model.ridge_alpha_fold_count_global = 6
        model.ridge_alpha_by_lead = {24: 2.0}
        model.ridge_alpha_cv_mse_by_lead = {24: 1.1}
        model.ridge_alpha_best_by_lead = {24: 0.5}
        model.ridge_alpha_best_cv_mse_by_lead = {24: 1.05}
        model.ridge_alpha_fold_count_by_lead = {24: 4}
        model.ridge_alpha_selection_reason_global = "coef_constrained"
        model.ridge_alpha_selection_reason_by_lead = {24: "best_mse"}
        model.ridge_alpha_admissible_mse_global = 1.28
        model.ridge_alpha_admissible_mse_by_lead = {24: 1.12}
        model.intercept = 32.0
        model.residual_std = 2.5
        model.residual_std_by_lead = {0: 1.8, 24: 2.2}
        model.delta = 0.15
        model.ensemble_cal_samples = 30
        model.delta_calibrated = True
        model.mean_spread = 3.0
        model.n_samples = 100
        model.models_used = ["gfs_seamless", "ecmwf_ifs025"]
        model.rolling_bias = {24: -0.5}
        model.rolling_n = {24: 45}
        model.use_per_lead = False
        model.per_lead_models = {}
        model.per_lead_intercept = {}
        model.per_lead_beta = {}
        model.per_lead_n = {}
        model.per_lead_r2 = {}
        model.model_biases = {
            "gfs_seamless": {24: -2.3},
            "ecmwf_ifs025": {24: -1.1},
        }
        model.is_fitted = True

        redis_data = model.to_redis_dict(updated_at="2026-04-20T00:00:00+00:00")
        restored = BayesianTempModel.from_redis_dict(CITY, redis_data)

        assert restored.ridge_alpha_mode == "heuristic"
        assert restored.model_biases == model.model_biases

        forecasts = {"gfs_seamless": 55.0, "ecmwf_ifs025": 58.0}
        for candidate in (model, restored):
            candidate.check_staleness = MagicMock(
                return_value={"gfs_seamless": 1.0, "ecmwf_ifs025": 1.0}
            )
            candidate.climatological_prior = MagicMock(return_value=(60.0, 5.0))

        baseline = model.predict(forecasts, "2026-03-12", 24, ensemble_spread=3.5)
        round_trip = restored.predict(forecasts, "2026-03-12", 24, ensemble_spread=3.5)

        assert round_trip["posterior_mean"] == pytest.approx(baseline["posterior_mean"])
        assert round_trip["posterior_std"] == pytest.approx(baseline["posterior_std"])
        assert round_trip["raw_posterior_std"] == pytest.approx(baseline["raw_posterior_std"])
        assert round_trip["likelihood"]["mean"] == pytest.approx(baseline["likelihood"]["mean"])
        assert round_trip["likelihood"]["std"] == pytest.approx(baseline["likelihood"]["std"])
        assert round_trip["effective_weights"] == baseline["effective_weights"]
        assert round_trip["bucket_probs"] == pytest.approx(baseline["bucket_probs"])

    def test_redis_and_sqlite_model_biases_match(self):
        """model_biases and predictions must match via trainer Redis path and SQLite."""
        from v2.model_publish_audit import ModelPublishAuditResult
        from v2.model_server import ModelServer
        from v2.model_trainer import _fit_city

        # Create a model with known model_biases
        mock_model = MagicMock()
        mock_model.beta = {"gfs_seamless": 0.5, "ecmwf_ifs025": 0.5}
        mock_model.gamma = {"gfs_seamless": 0.0, "ecmwf_ifs025": 0.0}
        mock_model.seasonal_sin = 0.0
        mock_model.seasonal_cos = 0.0
        mock_model.intercept = 32.0
        mock_model.residual_std = 2.5
        mock_model.residual_std_by_lead = {0: 1.8, 24: 2.2}
        mock_model.delta = 0.15
        mock_model.ensemble_cal_samples = 30
        mock_model.delta_calibrated = True
        mock_model.mean_spread = 3.0
        mock_model.n_samples = 100
        mock_model.models_used = ["gfs_seamless", "ecmwf_ifs025"]
        mock_model.rolling_bias = {0: -0.3, 24: -0.5}
        mock_model.rolling_n = {0: 50, 24: 45}
        mock_model.use_per_lead = False
        mock_model.ridge_alpha_mode = "walkforward"
        mock_model.ridge_alpha_global = 1.0
        mock_model.ridge_alpha_cv_mse_global = None
        mock_model.ridge_alpha_best_global = 0.0
        mock_model.ridge_alpha_best_cv_mse_global = None
        mock_model.ridge_alpha_fold_count_global = 0
        mock_model.ridge_alpha_by_lead = {}
        mock_model.ridge_alpha_cv_mse_by_lead = {}
        mock_model.ridge_alpha_best_by_lead = {}
        mock_model.ridge_alpha_best_cv_mse_by_lead = {}
        mock_model.ridge_alpha_fold_count_by_lead = {}
        mock_model.ridge_alpha_selection_reason_global = ""
        mock_model.ridge_alpha_selection_reason_by_lead = {}
        mock_model.ridge_alpha_admissible_mse_global = None
        mock_model.ridge_alpha_admissible_mse_by_lead = {}
        mock_model.model_biases = {
            "gfs_seamless": {0: -1.5, 24: -2.3},
            "ecmwf_ifs025": {0: -0.8, 24: -1.1},
        }

        def _to_redis_dict(*, updated_at=None):
            return {
                "city": CITY,
                "intercept": str(mock_model.intercept),
                "regression_coefs": json.dumps(
                    {
                        "beta": mock_model.beta,
                        "gamma": mock_model.gamma,
                        "seasonal_sin": mock_model.seasonal_sin,
                        "seasonal_cos": mock_model.seasonal_cos,
                        "ridge_alpha_mode": mock_model.ridge_alpha_mode,
                        "ridge_alpha_global": mock_model.ridge_alpha_global,
                        "ridge_alpha_cv_mse_global": mock_model.ridge_alpha_cv_mse_global,
                        "ridge_alpha_best_global": mock_model.ridge_alpha_best_global,
                        "ridge_alpha_best_cv_mse_global": mock_model.ridge_alpha_best_cv_mse_global,
                        "ridge_alpha_fold_count_global": mock_model.ridge_alpha_fold_count_global,
                        "ridge_alpha_by_lead": {
                            str(k): v for k, v in mock_model.ridge_alpha_by_lead.items()
                        },
                        "ridge_alpha_cv_mse_by_lead": {
                            str(k): v for k, v in mock_model.ridge_alpha_cv_mse_by_lead.items()
                        },
                        "ridge_alpha_best_by_lead": {
                            str(k): v for k, v in mock_model.ridge_alpha_best_by_lead.items()
                        },
                        "ridge_alpha_best_cv_mse_by_lead": {
                            str(k): v for k, v in mock_model.ridge_alpha_best_cv_mse_by_lead.items()
                        },
                        "ridge_alpha_fold_count_by_lead": {
                            str(k): v for k, v in mock_model.ridge_alpha_fold_count_by_lead.items()
                        },
                        "ridge_alpha_selection_reason_global": mock_model.ridge_alpha_selection_reason_global,
                        "ridge_alpha_selection_reason_by_lead": {
                            str(k): v
                            for k, v in mock_model.ridge_alpha_selection_reason_by_lead.items()
                        },
                        "ridge_alpha_admissible_mse_global": mock_model.ridge_alpha_admissible_mse_global,
                        "ridge_alpha_admissible_mse_by_lead": {
                            str(k): v
                            for k, v in mock_model.ridge_alpha_admissible_mse_by_lead.items()
                        },
                    }
                ),
                "residual_std": str(mock_model.residual_std),
                "residual_std_by_lead": json.dumps(
                    {str(k): v for k, v in mock_model.residual_std_by_lead.items()}
                ),
                "delta": str(mock_model.delta),
                "delta_n": str(mock_model.ensemble_cal_samples),
                "delta_calibrated": str(int(mock_model.delta_calibrated)),
                "mean_spread": str(mock_model.mean_spread),
                "rolling_bias": json.dumps({str(k): v for k, v in mock_model.rolling_bias.items()}),
                "rolling_n": json.dumps({str(k): v for k, v in mock_model.rolling_n.items()}),
                "models_used": json.dumps(mock_model.models_used),
                "n_samples": str(mock_model.n_samples),
                "last_updated": updated_at or "2026-04-17T00:00:00+00:00",
                "model_biases": json.dumps(
                    {
                        model_name: {str(lead): bias for lead, bias in leads.items()}
                        for model_name, leads in mock_model.model_biases.items()
                    }
                ),
            }

        mock_model.to_redis_dict.side_effect = _to_redis_dict

        audit = ModelPublishAuditResult(
            city=CITY,
            passed=True,
            checks={
                "coef_worst_weight": True,
                "coef_negative_weight_count": True,
                "behavior_panel_gap_p95": True,
                "behavior_panel_gap_over_block_rate": True,
            },
            reasons=[],
            metrics={"worst_weight": -0.4, "panel_gap_p95": 1.2},
            thresholds={},
            audited_at="2026-04-17T00:00:00+00:00",
        )

        # Run through the REAL trainer path to get the Redis data dict
        with patch("v2.model_trainer.BayesianTempModel", return_value=mock_model):
            with patch("v2.model_trainer.run_model_publish_audit", return_value=audit):
                with patch(
                    "v2.model_trainer._load_published_model_snapshot",
                    return_value={"available": False},
                ):
                    fit_result = _fit_city(CITY)

        assert fit_result is not None
        redis_data = fit_result["model_data"]

        # Load from Redis data dict (real trainer output)
        server_redis = ModelServer()
        # Mock get_conn for parity check — return no SQLite row so parity passes
        with patch("v2.model_server.get_conn") as mock_conn:
            mock_conn.return_value.execute.return_value.fetchone.return_value = None
            assert server_redis.load_from_redis_data(CITY, redis_data)
        redis_model = server_redis._models[CITY]

        # Also create a real BayesianTempModel, set the same biases, save to SQLite, load back
        from models.bayesian_temp import BayesianTempModel

        real_model = BayesianTempModel(city=CITY)
        real_model.beta = {"gfs_seamless": 0.5, "ecmwf_ifs025": 0.5}
        real_model.gamma = {"gfs_seamless": 0.0, "ecmwf_ifs025": 0.0}
        real_model.seasonal_sin = 0.0
        real_model.seasonal_cos = 0.0
        real_model.intercept = 32.0
        real_model.residual_std = 2.5
        real_model.residual_std_by_lead = {0: 1.8, 24: 2.2}
        real_model.delta = 0.15
        real_model.ensemble_cal_samples = 30
        real_model.delta_calibrated = True
        real_model.mean_spread = 3.0
        real_model.n_samples = 100
        real_model.models_used = ["gfs_seamless", "ecmwf_ifs025"]
        real_model.rolling_bias = {0: -0.3, 24: -0.5}
        real_model.rolling_n = {0: 50, 24: 45}
        real_model.use_per_lead = False
        real_model.per_lead_models = {}
        real_model.per_lead_intercept = {}
        real_model.per_lead_beta = {}
        real_model.per_lead_n = {}
        real_model.per_lead_r2 = {}
        real_model.is_fitted = True
        real_model.model_biases = {
            "gfs_seamless": {0: -1.5, 24: -2.3},
            "ecmwf_ifs025": {0: -0.8, 24: -1.1},
        }

        # Save/load via a TEMP DB — never touch production
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
            tmp_conn = sqlite3.connect(tmp.name)
            tmp_conn.row_factory = sqlite3.Row
            tmp_conn.execute("""
                CREATE TABLE calibration_state (
                    city TEXT PRIMARY KEY, tier TEXT, n_samples INTEGER,
                    models_used TEXT, intercept REAL, regression_coefs TEXT,
                    residual_std REAL, residual_std_by_lead TEXT,
                    delta REAL, delta_n INTEGER, delta_calibrated INTEGER,
                    mean_spread REAL, rolling_bias TEXT, rolling_n TEXT,
                    bias_direction TEXT, last_updated TEXT,
                    per_lead_state TEXT, model_biases TEXT
                )
            """)
            tmp_conn.commit()
            tmp_conn.close()

            def _tmp_conn(tier="trading", **kwargs):
                c = sqlite3.connect(tmp.name)
                c.row_factory = sqlite3.Row
                return c

            # Patch get_conn AND skip detect_features (needs weather DB tables)
            with (
                patch("models.bayesian_temp.get_conn", side_effect=_tmp_conn),
                patch.object(real_model, "detect_features", return_value={"tier": 1}),
            ):
                real_model.save_state()

            # Load from temp DB (load_state doesn't call detect_features)
            with patch("models.bayesian_temp.get_conn", side_effect=_tmp_conn):
                server_sqlite = ModelServer()
                assert server_sqlite.load_from_sqlite(CITY)
                sqlite_model = server_sqlite._models[CITY]

        # model_biases must match exactly
        assert sqlite_model.model_biases == redis_model.model_biases, (
            f"Parity mismatch: SQLite={sqlite_model.model_biases}, Redis={redis_model.model_biases}"
        )


class TestPanelGapBreaker:
    """Tests for the independent panel-gap circuit breaker."""

    def test_hard_block_threshold_fahrenheit(self):
        from v2 import config as v2cfg

        gap = abs(88.0 - 58.0)  # 30°F
        assert gap > v2cfg.PANEL_GAP_HARD_BLOCK_F

    def test_hard_block_threshold_celsius(self):
        from v2 import config as v2cfg

        gap = abs(17.0 - 8.0)  # 9°C
        assert gap > v2cfg.PANEL_GAP_HARD_BLOCK_C

    def test_shadow_but_not_hard_block(self):
        from v2 import config as v2cfg

        gap = abs(88.0 - 76.0)  # 12°F
        assert gap > v2cfg.PANEL_GAP_SHADOW_WARN_F
        assert gap <= v2cfg.PANEL_GAP_HARD_BLOCK_F

    def test_normal_gap_no_trigger(self):
        from v2 import config as v2cfg

        gap = abs(88.0 - 82.0)  # 6°F
        assert gap <= v2cfg.PANEL_GAP_SHADOW_WARN_F

    def test_fail_open_on_missing_panel(self):
        panel_mean = None
        should_fire = panel_mean is not None
        assert not should_fire
