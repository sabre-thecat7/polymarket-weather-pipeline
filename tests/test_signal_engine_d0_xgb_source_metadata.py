from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from v2 import config as v2cfg
from v2.signal_engine import SignalEngine


def _conn(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def test_v2_signals_source_metadata_columns_migrate_from_old_schema(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = _conn(db_path)
    conn.execute(
        """
        CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            lead_hours INTEGER NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr("v2.signal_engine.get_conn", lambda _tier="trading": _conn(db_path))

    engine = SignalEngine(MagicMock(), MagicMock())
    engine._ensure_table()

    conn = _conn(db_path)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(v2_signals)")}
    assert {
        "observed_running_max",
        "observed_max_source",
        "observed_max_age_min",
        "observed_market_local_date",
    }.issubset(columns)


def test_v2_signals_wallet_pattern_metadata_columns_migrate_from_old_schema(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    conn = _conn(db_path)
    conn.execute(
        """
        CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            lead_hours INTEGER NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr("v2.signal_engine.get_conn", lambda _tier="trading": _conn(db_path))

    engine = SignalEngine(MagicMock(), MagicMock())
    engine._ensure_table()

    conn = _conn(db_path)
    columns = {
        row["name"]: row["type"].upper() for row in conn.execute("PRAGMA table_info(v2_signals)")
    }
    assert columns["wallet_pattern_label"] == "TEXT"
    assert columns["wallet_pattern_reasons"] == "TEXT"
    assert columns["wallet_pattern_sample_count"] == "INTEGER"
    assert columns["wallet_pattern_pf"] == "REAL"


@pytest.mark.asyncio
async def test_signal_engine_attaches_wallet_pattern_metadata_from_store(monkeypatch):
    import v2.signal_engine as signal_engine
    from wallet_analytics.strategy_layer import ensure_wallet_strategy_schema

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    ensure_wallet_strategy_schema(conn)
    conn.execute(
        """
        INSERT INTO wallet_pattern_results
        (city, side, lead_label, price_band, bucket_shape, source_quality,
         sample_count, gross_profit, gross_loss, pnl, avoid_count, updated_at)
        VALUES ('Toronto', 'NO', 'D-0', 'expensive', 'exact_bucket', 'fresh',
                22, 90, 40, 50, 0, '2026-05-27T00:00:00+00:00')
        """
    )
    conn.commit()
    monkeypatch.setattr(signal_engine, "get_conn", lambda name="trading": conn)
    engine = object.__new__(signal_engine.SignalEngine)
    signals = [
        {
            "signal_source": "xgb",
            "side": "NO",
            "bucket": "27°C",
            "mkt_prob": 0.24,
            "edge": -0.16,
            "observed_max_source": "metar",
            "observed_max_age_min": 8.0,
        }
    ]

    await engine._attach_wallet_pattern_metadata(
        city="Toronto",
        lead_hours=0,
        local_hour=13,
        hours_to_peak=2.0,
        signal_source="xgb",
        signals=signals,
    )

    assert signals[0]["wallet_pattern_label"] == "wallet_pattern_strong"
    assert signals[0]["wallet_pattern_reasons"] == (
        "historical_pf>=1.50;historical_pnl>0;"
        "price_band=expensive;edge_bucket=15%+;source_quality=fresh"
    )
    assert signals[0]["wallet_pattern_sample_count"] == 22
    assert signals[0]["wallet_pattern_pf"] == pytest.approx(2.25)


@pytest.mark.asyncio
async def test_signal_engine_marks_wallet_pattern_unknown_when_store_missing(monkeypatch):
    import v2.signal_engine as signal_engine

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    monkeypatch.setattr(signal_engine, "get_conn", lambda name="trading": conn)
    engine = object.__new__(signal_engine.SignalEngine)
    signals = [
        {
            "signal_source": "xgb",
            "side": "YES",
            "bucket": "27°C",
            "mkt_prob": 0.08,
            "edge": 0.16,
            "observed_max_source": "metar",
            "observed_max_age_min": 8.0,
        }
    ]

    await engine._attach_wallet_pattern_metadata(
        city="Toronto",
        lead_hours=0,
        local_hour=13,
        hours_to_peak=2.0,
        signal_source="xgb",
        signals=signals,
    )

    assert signals[0]["wallet_pattern_label"] == "wallet_pattern_unknown"
    assert "wallet_pattern_store_unavailable" in signals[0]["wallet_pattern_reasons"]
    assert signals[0]["wallet_pattern_sample_count"] == 0
    assert signals[0]["wallet_pattern_pf"] is None


@pytest.mark.asyncio
async def test_log_signals_persists_observed_source_metadata(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    monkeypatch.setattr("v2.signal_engine.get_conn", lambda _tier="trading": _conn(db_path))
    engine = SignalEngine(MagicMock(), MagicMock())

    await engine._log_signals(
        "NYC",
        "2026-05-20",
        0,
        [
            {
                "bucket": "70-71",
                "side": "YES",
                "our_prob": 0.8,
                "mkt_prob": 0.5,
                "edge": 0.3,
                "kelly": 0.1,
                "size_usd": 10.0,
                "observed_running_max": 69.0,
                "observed_max_source": "metar",
                "observed_max_age_min": 7.5,
                "observed_market_local_date": "2026-05-20",
                "wallet_pattern_label": "wallet_pattern_strong",
                "wallet_pattern_reasons": "historical_pf>=1.50",
                "wallet_pattern_sample_count": 22,
                "wallet_pattern_pf": 1.8,
            },
            {
                "bucket": "72-73",
                "side": "YES",
                "our_prob": 0.6,
                "mkt_prob": 0.4,
                "edge": 0.2,
                "kelly": 0.05,
                "size_usd": 5.0,
            },
        ],
        {"posterior_mean": 71.0, "posterior_std": 2.0},
        "test",
        local_hour=14,
        hours_to_peak=1.0,
        local_lead=0,
        signal_source="xgb",
        variant="xgb_base",
    )

    conn = _conn(db_path)
    rows = conn.execute(
        """
        SELECT bucket, observed_running_max, observed_max_source,
               observed_max_age_min, observed_market_local_date,
               wallet_pattern_label, wallet_pattern_reasons,
               wallet_pattern_sample_count, wallet_pattern_pf
        FROM v2_signals
        ORDER BY id
        """
    ).fetchall()
    assert rows[0]["observed_running_max"] == pytest.approx(69.0)
    assert rows[0]["observed_max_source"] == "metar"
    assert rows[0]["observed_max_age_min"] == pytest.approx(7.5)
    assert rows[0]["observed_market_local_date"] == "2026-05-20"
    assert rows[0]["wallet_pattern_label"] == "wallet_pattern_strong"
    assert rows[0]["wallet_pattern_reasons"] == "historical_pf>=1.50"
    assert rows[0]["wallet_pattern_sample_count"] == 22
    assert rows[0]["wallet_pattern_pf"] == pytest.approx(1.8)
    assert rows[1]["observed_running_max"] is None
    assert rows[1]["observed_max_source"] is None
    assert rows[1]["observed_max_age_min"] is None
    assert rows[1]["observed_market_local_date"] is None
    assert rows[1]["wallet_pattern_label"] == "wallet_pattern_unknown"
    assert rows[1]["wallet_pattern_reasons"] == "wallet_pattern_missing_signal_time"
    assert rows[1]["wallet_pattern_sample_count"] == 0
    assert rows[1]["wallet_pattern_pf"] is None


@pytest.mark.asyncio
async def test_d0_xgb_generation_attaches_source_metadata_before_signal_logging(monkeypatch):
    import v2.signal_engine as signal_engine

    fixed_now = datetime(2026, 5, 20, 16, 0, tzinfo=timezone.utc)
    target_date = (
        fixed_now.astimezone(signal_engine.ZoneInfo("America/New_York")).date().isoformat()
    )
    full_label = "Will the high be between 70-71°F on May 20?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

        @classmethod
        def strptime(cls, value, fmt):
            return datetime.strptime(value, fmt)

    class Redis:
        async def hgetall(self, key):
            if "forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": fixed_now.isoformat()}
            if "ensemble" in key:
                return {}
            if "market" in key:
                return {full_label: "0.10"}
            if key == "pm:obs:NYC":
                return {
                    "max_so_far": "69.0",
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": (fixed_now - timedelta(minutes=5)).isoformat(),
                    "observed_market_local_date": target_date,
                }
            return {}

        async def hget(self, key, field):
            return fixed_now.isoformat() if field == "ts" else None

    class ModelServer:
        def __init__(self):
            self.registry = MagicMock()
            self.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
            self.registry.get_shadows.return_value = []

        def is_loaded(self, city):
            return True

        def xgb_loaded(self):
            return True

        def predict_xgb(
            self, city, forecasts, target_date, lead_hours, ensemble_spread=None, buckets=None
        ):
            return {
                "posterior_mean": 71.0,
                "posterior_std": 2.0,
                "bucket_probs": {full_label: 0.35},
            }

        def predict_cqr(self, *args, **kwargs):
            return {"cqr_adjustment": 1.0}

    engine = SignalEngine(ModelServer(), Redis())
    engine.oms = MagicMock(mode="live")
    engine.oms.on_signal = AsyncMock(return_value={"id": 1})
    engine._log_signals = AsyncMock(return_value=[1])
    engine._log_shadow_signals = AsyncMock()
    engine._load_deployed_capital = MagicMock(
        return_value=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0)
    )
    engine._lookup_token_ids_redis = AsyncMock(
        return_value={full_label: {"condition_id": "cond", "clob_token_yes": "yes-token"}}
    )
    engine._read_token_bbo = AsyncMock(return_value=(0.09, 0.11))

    monkeypatch.setattr(signal_engine, "datetime", FixedDateTime)
    monkeypatch.setattr(signal_engine, "_DEFAULT_PEAK_HOUR", 16)
    monkeypatch.setattr(
        signal_engine.config,
        "CITIES",
        {"NYC": {"tz": "America/New_York", "temperature_unit": "fahrenheit"}},
    )
    monkeypatch.setattr(signal_engine.config, "BANKROLL", 10000)
    monkeypatch.setattr(signal_engine.config, "LIVE_AVOID_HOURS_ET", set())
    monkeypatch.setattr(signal_engine.config, "US_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(signal_engine.config, "INTL_MIN_HOURS_TO_PEAK", 0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_BUDGET_USD", 2500.0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MAX_CITY_DAY_USD", 200.0)

    with patch("scripts.auto_tier.get_tier", return_value="live"):
        await engine._generate_signals("NYC", target_date, "test")

    logged_signals = engine._log_signals.await_args.args[3]
    assert logged_signals
    assert logged_signals[0]["observed_running_max"] == pytest.approx(69.0)
    assert logged_signals[0]["observed_max_source"] == "metar"
    assert logged_signals[0]["observed_max_age_min"] == pytest.approx(5.0)
    assert logged_signals[0]["observed_market_local_date"] == target_date


@pytest.mark.asyncio
async def test_shadow_signal_logging_attaches_observed_source_metadata():
    engine = SignalEngine(MagicMock(), MagicMock())
    engine._log_signals = AsyncMock(return_value=[1])
    shadow_cfg = SimpleNamespace(name="xgb", variant="xgb_base")

    await engine._log_shadow_signals(
        "NYC",
        "2026-05-20",
        0,
        [
            {
                "label": "Will the high be between 70-71°F on May 20?",
                "short": "70-71",
                "yes_price": 0.10,
            }
        ],
        [
            (
                shadow_cfg,
                {
                    "posterior_mean": 71.0,
                    "posterior_std": 2.0,
                    "bucket_probs": {"Will the high be between 70-71°F on May 20?": 0.35},
                },
            )
        ],
        "test",
        min_edge=0.05,
        bankroll=1000.0,
        local_hour=14,
        hours_to_peak=1.0,
        local_lead=0,
        obs_metadata={
            "observed_running_max": 69.0,
            "observed_max_source": "metar",
            "observed_max_age_min": 5.0,
            "observed_market_local_date": "2026-05-20",
        },
    )

    shadow_signals = engine._log_signals.await_args.args[3]
    assert shadow_signals
    assert shadow_signals[0]["observed_running_max"] == pytest.approx(69.0)
    assert shadow_signals[0]["observed_max_source"] == "metar"
    assert shadow_signals[0]["observed_max_age_min"] == pytest.approx(5.0)
    assert shadow_signals[0]["observed_market_local_date"] == "2026-05-20"


@pytest.mark.asyncio
async def test_shadow_d0_xgb_signal_insert_gets_explicit_wallet_unknown(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.db"
    monkeypatch.setattr("v2.signal_engine.get_conn", lambda _tier="trading": _conn(db_path))
    engine = SignalEngine(MagicMock(), MagicMock())
    shadow_cfg = SimpleNamespace(name="xgb", variant="xgb_base")

    await engine._log_shadow_signals(
        "NYC",
        "2026-05-20",
        0,
        [
            {
                "label": "Will the high be between 70-71°F on May 20?",
                "short": "70-71",
                "yes_price": 0.10,
            }
        ],
        [
            (
                shadow_cfg,
                {
                    "posterior_mean": 71.0,
                    "posterior_std": 2.0,
                    "bucket_probs": {"Will the high be between 70-71°F on May 20?": 0.35},
                },
            )
        ],
        "test",
        min_edge=0.05,
        bankroll=1000.0,
        local_hour=14,
        hours_to_peak=1.0,
        local_lead=0,
    )

    conn = _conn(db_path)
    row = conn.execute(
        """
        SELECT wallet_pattern_label, wallet_pattern_reasons,
               wallet_pattern_sample_count, wallet_pattern_pf
        FROM v2_signals
        """
    ).fetchone()

    assert row["wallet_pattern_label"] == "wallet_pattern_unknown"
    assert row["wallet_pattern_reasons"] == "wallet_pattern_missing_signal_time"
    assert row["wallet_pattern_sample_count"] == 0
    assert row["wallet_pattern_pf"] is None
