import asyncio
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest


def _run(coro):
    return asyncio.run(coro)


def _fixed_datetime_class(fixed_now: datetime):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

        @classmethod
        def utcnow(cls):
            return fixed_now.astimezone(timezone.utc).replace(tzinfo=None)

    return FixedDateTime


def _next_d1_runtime(tz: ZoneInfo) -> tuple[datetime, type[datetime], str]:
    local_now = datetime.now(tz)
    fixed_local = local_now.replace(hour=8, minute=0, second=0, microsecond=0)
    if fixed_local <= local_now:
        fixed_local += timedelta(days=1)
    fixed_now = fixed_local.astimezone(timezone.utc)
    target_date = (fixed_local.date() + timedelta(days=1)).isoformat()
    return fixed_now, _fixed_datetime_class(fixed_now), target_date


def _create_budget_tables(conn: sqlite3.Connection) -> None:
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
            mode TEXT,
            signal_id INTEGER,
            signal_source TEXT,
            created_at TEXT,
            edge REAL,
            price REAL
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
            created_at TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            pnl REAL
        )"""
    )
    conn.commit()


def _create_segment_gap_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            side TEXT,
            signal_source TEXT,
            mkt_prob REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            signal_id INTEGER,
            ts TEXT,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            status TEXT,
            reject_reason TEXT,
            order_action TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            status TEXT,
            created_at TEXT
        )"""
    )
    conn.commit()


def _create_xgb_shadow_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_signals (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            side TEXT,
            signal_source TEXT,
            xgb_confirmed INTEGER,
            xgb_disagree INTEGER
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_signal_blocks (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            side TEXT,
            reason TEXT,
            signal_source TEXT
        )"""
    )
    conn.commit()


def test_story18_signal_rows_include_diagnostics_fields():
    from v2.signal_engine import SignalEngine

    city = "Taipei"
    tz = ZoneInfo("Asia/Taipei")
    fixed_now, fixed_datetime, target_date = _next_d1_runtime(tz)
    bucket_label = "Will the high be between 30-31\u00b0C on March 12?"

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
            {},
        ]
    )

    server = MagicMock()
    server.is_loaded.return_value = True
    server.xgb_loaded.return_value = False
    server.registry = MagicMock()
    server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
    server.registry.get_shadows.return_value = []
    server.isotonic_sample_count.return_value = 120
    server.sigma_multiplier_for.return_value = 1.0
    server.predict.return_value = {
        "posterior_mean": 28.0,
        "posterior_std": 2.0,
        "bucket_probs": {bucket_label: 0.48},
        "likelihood": {"mean": 29.2, "std": 2.5},
        "effective_weights": {
            "gfs_seamless": -0.2,
            "ecmwf_ifs025": 0.4,
        },
    }

    with tempfile.NamedTemporaryFile(suffix=".db") as f:
        with patch(
            "v2.signal_engine.get_conn",
            side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
        ):
            with patch("v2.signal_engine.config") as mock_cfg:
                mock_cfg.CITIES = {
                    city: {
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
                mock_cfg.CITY_ALLOCATIONS = {city: 0.20}
                mock_cfg.LIVE_AVOID_HOURS_ET = set()
                mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0

                conn = sqlite3.connect(f.name)
                _create_budget_tables(conn)
                conn.close()

                engine = SignalEngine(server, redis_mock)
                with (
                    patch("v2.signal_engine.datetime", fixed_datetime),
                    patch("v2.bankroll.effective_bankroll", return_value=10000.0),
                    patch("v2.bankroll.drawdown_multiplier", return_value=1.0),
                    patch("scripts.auto_tier.get_allocation", return_value=0.20),
                ):
                    _run(engine._generate_signals(city, target_date, "story18_test"))

            conn = sqlite3.connect(f.name)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """SELECT likelihood_mean, panel_mean, panel_gap, posterior_mean,
                          xgb_confirmed, xgb_disagree, negative_weight_count
                   FROM v2_signals
                   WHERE city = ? AND market_date = ?
                   ORDER BY id DESC LIMIT 1""",
                [city, target_date],
            ).fetchone()
            conn.close()

    assert row is not None
    assert row["likelihood_mean"] == pytest.approx(29.2)
    assert row["panel_mean"] is not None
    assert row["panel_gap"] == pytest.approx(row["panel_mean"] - row["posterior_mean"])
    assert row["negative_weight_count"] == 1
    assert row["xgb_confirmed"] is None
    assert row["xgb_disagree"] is None


def test_story18_block_reasons_are_persisted():
    from v2.signal_engine import SignalEngine

    city = "Taipei"
    tz = ZoneInfo("Asia/Taipei")
    fixed_now, fixed_datetime, target_date = _next_d1_runtime(tz)
    bucket_label = "Will the high be between 30-31\u00b0C on March 12?"

    redis_mock = AsyncMock()
    redis_mock.hgetall = AsyncMock(
        side_effect=[
            {
                "gfs_seamless": "30.0",
                "ecmwf_ifs025": "30.2",
                "icon_seamless": "30.1",
                "gem_seamless": "29.9",
                "metno_seamless": "30.3",
                "ts": fixed_now.isoformat(),
            },
            {},
            {bucket_label: "0.60"},
            {},
        ]
    )

    server = MagicMock()
    server.is_loaded.return_value = True
    server.xgb_loaded.return_value = False
    server.registry = MagicMock()
    server.registry.get_primary.return_value = SimpleNamespace(name="ols", variant="ols_base")
    server.registry.get_shadows.return_value = []
    server.isotonic_sample_count.return_value = 120
    server.sigma_multiplier_for.return_value = 1.0
    server.predict.return_value = {
        "posterior_mean": 24.0,
        "posterior_std": 2.0,
        "bucket_probs": {bucket_label: 0.21},
        "likelihood": {"mean": 24.5, "std": 2.5},
        "effective_weights": {"gfs_seamless": -0.1},
    }

    with tempfile.NamedTemporaryFile(suffix=".db") as f:
        with patch(
            "v2.signal_engine.get_conn",
            side_effect=lambda tier="trading", **kwargs: sqlite3.connect(f.name),
        ):
            with patch("v2.signal_engine.config") as mock_cfg:
                mock_cfg.CITIES = {
                    city: {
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
                mock_cfg.CITY_ALLOCATIONS = {city: 0.20}
                mock_cfg.LIVE_AVOID_HOURS_ET = set()
                mock_cfg.INTL_MIN_HOURS_TO_PEAK = 0

                conn = sqlite3.connect(f.name)
                _create_budget_tables(conn)
                conn.close()

                engine = SignalEngine(server, redis_mock)
                with (
                    patch("v2.signal_engine.datetime", fixed_datetime),
                    patch("v2.bankroll.effective_bankroll", return_value=10000.0),
                    patch("v2.bankroll.drawdown_multiplier", return_value=1.0),
                    patch("scripts.auto_tier.get_allocation", return_value=0.20),
                ):
                    _run(engine._generate_signals(city, target_date, "story18_test"))

            conn = sqlite3.connect(f.name)
            conn.row_factory = sqlite3.Row
            reason_rows = conn.execute(
                "SELECT reason, COUNT(*) AS count FROM v2_signal_blocks GROUP BY reason"
            ).fetchall()
            signal_count = conn.execute(
                "SELECT COUNT(*) FROM v2_signals WHERE city = ? AND market_date = ?",
                [city, target_date],
            ).fetchone()[0]
            conn.close()

    reason_map = {r["reason"]: r["count"] for r in reason_rows}
    assert signal_count == 0
    assert reason_map.get("guardrail_divergence_block", 0) >= 1


def _create_min_market_schema(conn: sqlite3.Connection, city: str, market_date: str) -> None:
    conn.execute(
        """CREATE TABLE market_snapshots (
            city TEXT,
            market_date TEXT,
            bucket_label TEXT,
            yes_price REAL,
            fetch_ts TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO market_snapshots
           (city, market_date, bucket_label, yes_price, fetch_ts)
           VALUES (?, ?, ?, ?, ?)""",
        [
            city,
            market_date,
            "Will the high be between 30-31\u00b0C on March 12?",
            0.60,
            datetime.now(timezone.utc).isoformat(),
        ],
    )
    conn.commit()


def _create_min_trading_schema_old(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_signals (
            ts TEXT,
            city TEXT,
            market_date TEXT,
            lead_hours INTEGER,
            bucket TEXT,
            side TEXT,
            our_prob REAL,
            mkt_prob REAL,
            edge REAL,
            signal_source TEXT,
            variant TEXT,
            posterior_mean REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            pnl REAL,
            status TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            edge REAL,
            price REAL,
            lead_hours INTEGER,
            created_at TEXT
        )"""
    )
    conn.commit()


def test_story18_bucket_probs_degrades_cleanly_for_older_schema():
    import dashboard_v2_api

    city = "Taipei"
    market_date = "2026-04-17"
    bucket_short = "30-31\u00b0C"

    with tempfile.TemporaryDirectory() as d:
        trading_db = f"{d}/trading.db"
        market_db = f"{d}/market.db"

        tconn = sqlite3.connect(trading_db)
        tconn.row_factory = sqlite3.Row
        _create_min_trading_schema_old(tconn)
        tconn.execute(
            """INSERT INTO v2_signals
               (ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, edge, signal_source, variant, posterior_mean)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)""",
            [
                datetime.now(timezone.utc).isoformat(),
                city,
                market_date,
                24,
                bucket_short,
                "NO",
                0.21,
                0.60,
                -0.39,
                "ols",
                28.0,
            ],
        )
        tconn.commit()
        tconn.close()

        mconn = sqlite3.connect(market_db)
        mconn.row_factory = sqlite3.Row
        _create_min_market_schema(mconn, city, market_date)
        mconn.close()

        def _get_trading():
            conn = sqlite3.connect(trading_db)
            conn.row_factory = sqlite3.Row
            return conn

        def _get_market():
            conn = sqlite3.connect(market_db)
            conn.row_factory = sqlite3.Row
            return conn

        with (
            patch("dashboard_v2_api._get_db", side_effect=_get_trading),
            patch("dashboard_v2_api._get_market_db", side_effect=_get_market),
        ):
            payload = _run(dashboard_v2_api.bucket_probs(city, market_date, lead="all", mode="dry"))

    assert payload["city"] == city
    assert payload["date"] == market_date
    assert payload["diagnostics"]["panel_mean"] is None
    assert payload["diagnostics"]["likelihood_mean"] is None
    assert payload["diagnostics"]["xgb_state"] == "unknown"
    assert payload["blocked_reasons"] == []
    assert payload["blocked_reasons_24h"] == []


def test_story18_bucket_probs_exposes_diagnostics_and_block_reasons():
    import dashboard_v2_api

    city = "Taipei"
    market_date = "2026-04-17"
    bucket_short = "30-31\u00b0C"

    with tempfile.TemporaryDirectory() as d:
        trading_db = f"{d}/trading.db"
        market_db = f"{d}/market.db"

        tconn = sqlite3.connect(trading_db)
        tconn.row_factory = sqlite3.Row
        _create_min_trading_schema_old(tconn)
        tconn.execute("ALTER TABLE v2_signals ADD COLUMN likelihood_mean REAL")
        tconn.execute("ALTER TABLE v2_signals ADD COLUMN panel_mean REAL")
        tconn.execute("ALTER TABLE v2_signals ADD COLUMN panel_gap REAL")
        tconn.execute("ALTER TABLE v2_signals ADD COLUMN xgb_confirmed INTEGER")
        tconn.execute("ALTER TABLE v2_signals ADD COLUMN xgb_disagree INTEGER")
        tconn.execute("ALTER TABLE v2_signals ADD COLUMN negative_weight_count INTEGER")
        tconn.execute(
            """INSERT INTO v2_signals
               (ts, city, market_date, lead_hours, bucket, side, our_prob, mkt_prob, edge, signal_source, variant, posterior_mean)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)""",
            [
                datetime.now(timezone.utc).isoformat(),
                city,
                market_date,
                24,
                bucket_short,
                "NO",
                0.21,
                0.60,
                -0.39,
                "ols",
                28.0,
            ],
        )
        tconn.execute(
            """UPDATE v2_signals
               SET likelihood_mean = 29.2,
                   panel_mean = 30.1,
                   panel_gap = 2.1,
                   xgb_confirmed = 1,
                   xgb_disagree = 0,
                   negative_weight_count = 2"""
        )
        tconn.execute(
            """CREATE TABLE v2_signal_blocks (
                id INTEGER PRIMARY KEY,
                ts TEXT,
                city TEXT,
                market_date TEXT,
                reason TEXT
            )"""
        )
        tconn.execute(
            "INSERT INTO v2_signal_blocks (ts, city, market_date, reason) VALUES (?, ?, ?, ?)",
            [
                datetime.now(timezone.utc).isoformat(),
                city,
                market_date,
                "guardrail_divergence_block",
            ],
        )
        tconn.execute(
            "INSERT INTO v2_signal_blocks (ts, city, market_date, reason) VALUES (?, ?, ?, ?)",
            [
                datetime.now(timezone.utc).isoformat(),
                city,
                market_date,
                "guardrail_divergence_block",
            ],
        )
        tconn.execute(
            "INSERT INTO v2_signal_blocks (ts, city, market_date, reason) VALUES (?, ?, ?, ?)",
            [datetime.now(timezone.utc).isoformat(), city, market_date, "morning_divergence"],
        )
        tconn.commit()
        tconn.close()

        mconn = sqlite3.connect(market_db)
        mconn.row_factory = sqlite3.Row
        _create_min_market_schema(mconn, city, market_date)
        mconn.close()

        def _get_trading():
            conn = sqlite3.connect(trading_db)
            conn.row_factory = sqlite3.Row
            return conn

        def _get_market():
            conn = sqlite3.connect(market_db)
            conn.row_factory = sqlite3.Row
            return conn

        with (
            patch("dashboard_v2_api._get_db", side_effect=_get_trading),
            patch("dashboard_v2_api._get_market_db", side_effect=_get_market),
        ):
            payload = _run(dashboard_v2_api.bucket_probs(city, market_date, lead="all", mode="dry"))

    assert payload["diagnostics"]["panel_mean"] == pytest.approx(30.1)
    assert payload["diagnostics"]["likelihood_mean"] == pytest.approx(29.2)
    assert payload["diagnostics"]["posterior_mean"] == pytest.approx(28.0)
    assert payload["diagnostics"]["panel_gap"] == pytest.approx(2.1)
    assert payload["diagnostics"]["negative_weight_count"] == 2
    assert payload["diagnostics"]["xgb_state"] == "confirmed"
    reason_map = {row["reason"]: row["count"] for row in payload["blocked_reasons"]}
    assert reason_map["guardrail_divergence_block"] == 2
    assert reason_map["morning_divergence"] == 1


def test_positions_exposes_tp_note_fields_for_open_positions():
    import dashboard_v2_api

    city = "Taipei"
    market_date = "2026-04-17"

    with tempfile.TemporaryDirectory() as d:
        trading_db = f"{d}/trading.db"

        conn = sqlite3.connect(trading_db)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """CREATE TABLE v2_orders (
                id INTEGER PRIMARY KEY,
                lead_hours INTEGER,
                signal_source TEXT,
                execution_algo TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY,
                order_id INTEGER,
                city TEXT,
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                entry_price REAL,
                shares REAL,
                cost_basis REAL,
                exit_strategy TEXT,
                tp_activation REAL,
                tp_pullback REAL,
                tp_take_pct REAL,
                tp_activated INTEGER,
                trail_peak REAL,
                pnl REAL,
                status TEXT,
                mode TEXT
            )"""
        )
        conn.execute(
            "INSERT INTO v2_orders (id, lead_hours, signal_source) VALUES (?, ?, ?)",
            [1, 24, "ols"],
        )
        conn.execute(
            """INSERT INTO v2_positions (
                id, order_id, city, market_date, bucket, side, entry_price, shares,
                cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
                tp_activated, trail_peak, pnl, status, mode
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                11,
                1,
                city,
                market_date,
                "30-31°C",
                "YES",
                0.04,
                100.0,
                4.0,
                "yes_lotto",
                3.0,
                0.15,
                0.75,
                0,
                0.04,
                0.0,
                "open",
                "live",
            ],
        )
        conn.commit()
        conn.close()

        def _get_trading():
            test_conn = sqlite3.connect(trading_db)
            test_conn.row_factory = sqlite3.Row
            return test_conn

        redis_mock = MagicMock()
        redis_mock.hgetall.return_value = {"Will the high be between 30-31°C on March 12?": "0.08"}

        with (
            patch("dashboard_v2_api._get_db", side_effect=_get_trading),
            patch("dashboard_v2_api._get_redis", return_value=redis_mock),
        ):
            payload = _run(dashboard_v2_api.positions(mode="live"))

    assert payload["count"] == 1
    row = payload["positions"][0]
    assert row["exit_strategy"] == "yes_lotto"
    assert row["tp_activation"] == pytest.approx(3.0)
    assert row["tp_pullback"] == pytest.approx(0.15)
    assert row["tp_take_pct"] == pytest.approx(0.75)
    assert row["tp_activation_price"] == pytest.approx(0.12)
    assert row["tp_activated"] is False


def test_ops_segment_gap_exposes_segment_reject_reasons_and_dry_only_keys():
    import dashboard_v2_api
    from scripts import validate_v2_execution

    now = datetime.now(timezone.utc).isoformat()

    with tempfile.TemporaryDirectory() as d:
        trading_db = f"{d}/trading.db"

        conn = sqlite3.connect(trading_db)
        conn.row_factory = sqlite3.Row
        _create_segment_gap_tables(conn)
        conn.execute(
            "INSERT INTO v2_signals VALUES (1, ?, 'Singapore', '2026-04-22', 24, '32°C', 'YES', 'ols', 0.08)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_signals VALUES (2, ?, 'Singapore', '2026-04-22', 24, '33°C', 'NO', 'ols', 0.55)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (10, 1, ?, ?, 'Singapore', '2026-04-22', '32°C', 'YES', 0.08, 'filled', NULL, NULL, 'dry')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (100, 10, 'Singapore', '2026-04-22', '32°C', 'YES', 'open', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (11, 2, ?, ?, 'Singapore', '2026-04-22', '33°C', 'NO', 0.45, 'filled', NULL, NULL, 'dry')",
            (now, now),
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (101, 11, 'Singapore', '2026-04-22', '33°C', 'NO', 'open', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO v2_orders VALUES (12, 2, ?, ?, 'Singapore', '2026-04-22', '33°C', 'NO', 0.46, 'rejected', 'trade_disabled', NULL, 'live')",
            (now, now),
        )
        conn.commit()
        conn.close()

        def _get_trading():
            test_conn = sqlite3.connect(trading_db)
            test_conn.row_factory = sqlite3.Row
            return test_conn

        with (
            patch("dashboard_v2_api._get_db", side_effect=_get_trading),
            patch.object(validate_v2_execution.v2cfg, "V2_LIVE_CITIES", {"Singapore"}),
            patch.object(validate_v2_execution.v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 36),
        ):
            payload = _run(dashboard_v2_api.ops_segment_gap(hours=24))

    assert payload["hours"] == 24
    segments = {(row["lead_hours"], row["side"], row["tier"]): row for row in payload["segments"]}
    assert segments[(24, "NO", "core")]["reject_reasons"] == [
        {"reason": "trade_disabled", "count": 1}
    ]
    assert payload["dry_only_keys"] == [
        {
            "city": "Singapore",
            "market_date": "2026-04-22",
            "bucket": "32°C",
            "side": "YES",
            "lead_hours": 24,
            "lead_label": "D-1",
            "tier": "lotto",
        }
    ]


def test_ops_xgb_shadow_exposes_lead_coverage_and_missing_keys():
    import dashboard_v2_api

    with tempfile.NamedTemporaryFile(suffix=".db") as handle:
        trading_db = handle.name
        conn = sqlite3.connect(trading_db)
        now = datetime.now(timezone.utc).isoformat()
        _create_xgb_shadow_tables(conn)
        conn.executemany(
            "INSERT INTO v2_signals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, now, "Singapore", "2026-04-22", 0, "32°C", "YES", "ols", None, None),
                (2, now, "Singapore", "2026-04-22", 24, "33°C", "NO", "ols", 1, 0),
                (3, now, "Singapore", "2026-04-22", 24, "33°C", "NO", "xgb", None, None),
                (4, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "ols", 0, 1),
                (5, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "xgb", None, None),
            ],
        )
        conn.executemany(
            "INSERT INTO v2_signal_blocks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (1, now, "Seoul", "2026-04-22", 24, "34°C", "NO", "xgb_disagree", "ols"),
                (2, now, "Singapore", "2026-04-22", 24, "33°C", "NO", "xgb_disagree_shadow", "ols"),
                (3, now, "Singapore", "2026-04-23", 48, "35°C", "YES", "xgb_disagree", "ols"),
            ],
        )
        conn.commit()
        conn.close()

        def _get_trading():
            test_conn = sqlite3.connect(trading_db)
            test_conn.row_factory = sqlite3.Row
            return test_conn

        with patch("dashboard_v2_api._get_db", side_effect=_get_trading):
            payload = _run(dashboard_v2_api.ops_xgb_shadow(hours=48))

    assert payload["hours"] == 48
    leads = {row["lead_hours"]: row for row in payload["leads"]}
    assert leads[0]["ols_signal_keys"] == 1
    assert leads[0]["xgb_signal_keys"] == 0
    assert leads[0]["ols_without_xgb_keys"] == 1
    assert leads[24]["matched_signal_keys"] == 2
    assert leads[24]["xgb_confirmed_keys"] == 1
    assert leads[24]["xgb_disagree_state_keys"] == 1
    assert leads[24]["active_block_keys"] == 1
    assert leads[24]["mis_scoped_active_block_keys"] == 0
    assert leads[24]["shadow_candidate_keys"] == 1
    assert leads[48]["mis_scoped_active_block_keys"] == 1
    assert payload["missing_shadow_keys"] == [
        {
            "city": "Singapore",
            "market_date": "2026-04-22",
            "bucket": "32°C",
            "side": "YES",
            "lead_hours": 0,
            "lead_label": "D-0",
        }
    ]


def test_d0_shadow_monitor_endpoint_returns_summary():
    import dashboard_v2_api
    from wallet_analytics.d0_shadow_store import (
        ensure_d0_shadow_schema,
        record_d0_shadow_run,
        upsert_d0_shadow_candidates,
    )

    with tempfile.NamedTemporaryFile(suffix=".db") as handle:
        trading_db = handle.name
        conn = sqlite3.connect(trading_db)
        conn.row_factory = sqlite3.Row
        ensure_d0_shadow_schema(conn)
        record_d0_shadow_run(
            conn,
            run_id="run-1",
            run_ts=datetime.now(timezone.utc).isoformat(),
            mode="paper_dry",
            strategy_version="d0_shadow_v1",
            city_count=1,
            candidate_count=1,
        )
        upsert_d0_shadow_candidates(
            conn,
            run_id="run-1",
            candidates=[
                {
                    "candidate_key": ("Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00"),
                    "replay_ts": datetime.now(timezone.utc).isoformat(),
                    "city": "Austin",
                    "market_date": "2026-05-10",
                    "bucket": ">=90",
                    "side": "YES",
                    "candidate_class": "d0_tail_threshold_lock",
                    "strategy_variant": "running_max_only",
                    "observed_running_max": 91.0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 20.0,
                    "remaining_cross_prob": 0.0,
                    "entry_price": 0.93,
                    "market_yield": 0.07,
                    "price_band": "85-95c",
                    "source_confidence": "ready",
                    "wallet_participation": "absent",
                    "tail_loss_flag": 0,
                    "decision_label": "pre-lock candidate",
                    "quote_fetch_ts": "2026-05-10T18:00:00+00:00",
                    "paper_status": "paper_filled",
                    "paper_fill_price": 0.93,
                    "paper_fill_shares": 100.0,
                    "paper_notional": 93.0,
                    "paper_fill_reason": "crossed_snapshot_ask",
                },
                {
                    "candidate_key": ("Dallas|2026-05-09|>=90|YES|2026-05-09T18:00:00+00:00"),
                    "replay_ts": (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(),
                    "city": "Dallas",
                    "market_date": "2026-05-09",
                    "bucket": ">=90",
                    "side": "YES",
                    "candidate_class": "d0_tail_threshold_lock",
                    "strategy_variant": "running_max_only",
                    "observed_running_max": 91.0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 20.0,
                    "remaining_cross_prob": 0.0,
                    "entry_price": 0.93,
                    "market_yield": 0.07,
                    "price_band": "85-95c",
                    "source_confidence": "ready",
                    "wallet_participation": "absent",
                    "tail_loss_flag": 0,
                    "decision_label": "pre-lock candidate",
                    "quote_fetch_ts": "2026-05-09T18:00:00+00:00",
                    "paper_status": "paper_filled",
                    "paper_fill_price": 0.93,
                    "paper_fill_shares": 100.0,
                    "paper_notional": 93.0,
                    "paper_fill_reason": "crossed_snapshot_ask",
                },
            ],
        )
        conn.close()

        def _get_trading():
            test_conn = sqlite3.connect(trading_db)
            test_conn.row_factory = sqlite3.Row
            return test_conn

        with patch("dashboard_v2_api._get_db", side_effect=_get_trading):
            payload = _run(dashboard_v2_api.d0_shadow_monitor(hours=24, limit=10))

    assert payload["hours"] == 24
    assert payload["summary"]["candidate_count"] == 1
    assert payload["summary"]["paper_filled_count"] == 1
    assert payload["candidates"][0]["city"] == "Austin"
    assert payload["candidates"][0]["paper_status"] == "paper_filled"
    assert {row["city"] for row in payload["candidates"]} == {"Austin"}


def test_d0_shadow_monitor_does_not_create_missing_shadow_tables():
    import dashboard_v2_api

    with tempfile.NamedTemporaryFile(suffix=".db") as f:

        def make_conn():
            conn = sqlite3.connect(f.name)
            conn.row_factory = sqlite3.Row
            return conn

        with patch("dashboard_v2_api._get_db", side_effect=make_conn):
            payload = _run(dashboard_v2_api.d0_shadow_monitor(hours=24, limit=10))

        conn = sqlite3.connect(f.name)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        conn.close()

    assert payload["summary"]["candidate_count"] == 0
    assert payload["candidates"] == []
    assert "d0_shadow_runs" not in tables
    assert "d0_shadow_candidates" not in tables
