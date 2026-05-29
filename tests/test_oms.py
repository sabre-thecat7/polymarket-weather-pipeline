"""OMS unit tests — state machine transitions + dry mode safety.

Two things worth testing:
1. State machine: wrong transitions are silent bugs (discovered hours later)
2. Dry mode: wrong mode = real money placed (most expensive failure possible)
"""

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.oms import OrderState, transition


def test_d1_yes_lotto_revalidation_interval_uses_config():
    from v2 import config as v2cfg

    assert v2cfg.V2_D1_YES_LOTTO_REVAL_INTERVAL_S == 30


@pytest.mark.asyncio
async def test_get_executable_exit_price_uses_live_bid(monkeypatch):
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")

    async def fake_depth(token_id):
        assert token_id == "TOK_YES"
        return {"bid": 0.25, "ask": 0.27, "bid_depth": 100, "ask_depth": 120}

    monkeypatch.setattr(oms, "_read_book_depth", fake_depth)
    quote = await oms.get_executable_exit_price(
        {"id": 1, "clob_token_id": "TOK_YES", "side": "YES"}
    )

    assert quote == {
        "price": 0.25,
        "source": "redis_depth",
        "reason": None,
    }


@pytest.mark.asyncio
async def test_get_executable_exit_price_blocks_missing_bid(monkeypatch):
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")

    async def fake_depth(token_id):
        return {"bid": 0.0, "ask": 0.0, "bid_depth": 0, "ask_depth": 0}

    monkeypatch.setattr(oms, "_read_book_depth", fake_depth)
    quote = await oms.get_executable_exit_price(
        {"id": 1, "clob_token_id": "TOK_YES", "side": "YES"}
    )

    assert quote == {
        "price": None,
        "source": "redis_depth",
        "reason": "missing_bid",
    }


@pytest.mark.asyncio
async def test_get_executable_exit_price_falls_back_to_bbo_price_when_depth_missing(
    monkeypatch,
):
    from v2 import config as v2cfg
    from v2.oms import OMS

    class FakeRedis:
        async def hgetall(self, key):
            assert key == v2cfg.KEY_PRICES.format(token_id="TOK_YES")
            return {
                "best_bid": "0.62",
                "best_ask": "0.65",
                "ts": "2026-05-26T05:48:57.317275+00:00",
            }

    oms = OMS(exchange=None, mode="live", redis=FakeRedis())

    async def fake_depth(token_id):
        assert token_id == "TOK_YES"
        return {"bid": 0.0, "ask": 0.0, "bid_depth": 0, "ask_depth": 0}

    monkeypatch.setattr(oms, "_read_book_depth", fake_depth)
    quote = await oms.get_executable_exit_price(
        {"id": 1, "clob_token_id": "TOK_YES", "side": "YES"}
    )

    assert quote == {
        "price": 0.62,
        "source": "redis_bbo",
        "reason": None,
    }


@pytest.mark.asyncio
async def test_d0_xgb_source_metadata_blocks_stale_recorded_market_local_date(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    import v2.oms as oms_module
    from v2.oms import OMS

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    market_date = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    stale_date = (datetime.fromisoformat(market_date) - timedelta(days=1)).date().isoformat()

    class _FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class _Redis:
        async def hgetall(self, key):
            return {
                "observed_max_source": "metar",
                "latest_source": "metar",
                "latest_time": (now - timedelta(minutes=5)).isoformat(),
                "observed_market_local_date": stale_date,
            }

    monkeypatch.setattr(oms_module, "datetime", _FixedDateTime)
    oms = object.__new__(OMS)
    oms.mode = "live"
    oms.redis = _Redis()

    metadata = await oms._d0_xgb_current_source_metadata(
        {"city": "NYC", "market_date": market_date}
    )

    assert metadata == {"observed_max_source": None, "observed_max_age_min": None}


@pytest.mark.asyncio
async def test_d0_xgb_source_metadata_allows_matching_recorded_market_local_date(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    import v2.oms as oms_module
    from v2.oms import OMS

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    market_date = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()

    class _FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class _Redis:
        async def hgetall(self, key):
            return {
                "observed_max_source": "metar",
                "latest_source": "metar",
                "latest_time": (now - timedelta(minutes=5)).isoformat(),
                "observed_market_local_date": market_date,
            }

    monkeypatch.setattr(oms_module, "datetime", _FixedDateTime)
    oms = object.__new__(OMS)
    oms.mode = "live"
    oms.redis = _Redis()

    metadata = await oms._d0_xgb_current_source_metadata(
        {"city": "NYC", "market_date": market_date}
    )

    assert metadata["observed_max_source"] == "metar"
    assert metadata["observed_max_age_min"] == pytest.approx(5.0)


@pytest.fixture(autouse=True)
def _enable_live_order_placement_for_existing_oms_tests(monkeypatch):
    """Existing live OMS tests predate the Apr 28 cutover freeze gate."""
    from v2 import config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", True)


def test_d0_xgb_wallet_pattern_gate_blocks_avoid(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict", raising=False)
    oms = OMS(exchange=None, mode="live")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "wallet_pattern_label": "wallet_pattern_avoid",
        }
    )

    assert reason == "d0_xgb_wallet_pattern_avoid"


def test_d0_xgb_wallet_pattern_gate_allows_strong(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict", raising=False)
    oms = OMS(exchange=None, mode="live")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "wallet_pattern_label": "wallet_pattern_strong",
        }
    )

    assert reason is None


def test_d0_xgb_wallet_pattern_gate_blocks_neutral_in_strict(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict", raising=False)
    oms = OMS(exchange=None, mode="live")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "wallet_pattern_label": "wallet_pattern_neutral",
        }
    )

    assert reason == "d0_xgb_wallet_pattern_unknown"


def test_d0_xgb_wallet_pattern_gate_ignores_dry_mode(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict", raising=False)
    oms = OMS(exchange=None, mode="dry")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "wallet_pattern_label": "wallet_pattern_avoid",
        }
    )

    assert reason is None


def test_d0_xgb_wallet_pattern_gate_ignores_non_d0_xgb(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict", raising=False)
    oms = OMS(exchange=None, mode="live")

    reason = oms._d0_xgb_wallet_pattern_reject_reason(
        {
            "signal_source": "ols",
            "variant": "xgb_base",
            "lead_hours": 24,
            "wallet_pattern_label": "wallet_pattern_avoid",
        }
    )

    assert reason is None


def test_live_buy_policy_applies_d0_xgb_wallet_pattern_gate(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_WALLET_PATTERN_MODE", "strict", raising=False)
    oms = OMS(exchange=None, mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_signal_matches_current_local_date", lambda signal: True)

    signal = {
        "signal_id": 229,
        "city": "Toronto",
        "market_date": "2099-01-03",
        "bucket": "test_d0_xgb_wallet_pattern",
        "side": "NO",
        "price": 0.76,
        "size_usd": 20.0,
        "edge": -0.16,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "observed_max_source": "metar",
        "observed_max_age_min": 5.0,
        "wallet_pattern_label": "wallet_pattern_avoid",
    }

    assert (
        oms._live_buy_policy_reject_reason(signal)
        == v2cfg.V2_D0_XGB_WALLET_PATTERN_AVOID_REJECT_REASON
    )


def test_oms_schema_adds_d1_yes_lotto_execution_metadata(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())

    OMS(redis=_Redis(), mode="live")

    columns = {row[1] for row in raw.execute("PRAGMA table_info(v2_orders)").fetchall()}
    exit_dedup_sql = raw.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_v2_orders_exit_dedup'"
    ).fetchone()[0]
    now = "2026-05-23T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
        ts, city, market_date, bucket, side, price, size_usd, mode, order_action,
        source_position_id, exit_reason, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            now,
            "NYC",
            "2099-01-01",
            "60-61",
            "YES",
            0.12,
            9.0,
            "live",
            "SELL",
            77,
            "tp_fixed_harvest",
            "new",
            now,
            now,
        ],
    )
    with pytest.raises(sqlite3.IntegrityError):
        raw.execute(
            """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, mode, order_action,
            source_position_id, exit_reason, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                now,
                "NYC",
                "2099-01-01",
                "60-61",
                "YES",
                0.12,
                9.0,
                "live",
                "SELL",
                77,
                "tp_trailing",
                "acked",
                now,
                now,
            ],
        )
    raw.close()

    assert "attempt_started_at" in columns
    assert "repost_count" in columns
    assert "execution_stage" in columns
    assert "terminal_reason" in columns
    assert "source_position_id, mode" in exit_dedup_sql
    assert "exit_reason" not in exit_dedup_sql


def test_oms_schema_adds_wallet_pattern_metadata(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())

    oms = OMS(redis=_Redis(), mode="live")

    columns = {
        row[1]: row[2].upper() for row in raw.execute("PRAGMA table_info(v2_orders)").fetchall()
    }
    assert columns["wallet_pattern_label"] == "TEXT"
    assert columns["wallet_pattern_reasons"] == "TEXT"
    assert columns["wallet_pattern_sample_count"] == "INTEGER"
    assert columns["wallet_pattern_pf"] == "REAL"

    now = "2026-05-27T12:00:00+00:00"
    signal = {
        "signal_id": 123,
        "city": "NYC",
        "market_date": "2026-05-27",
        "bucket": "80-81",
        "side": "NO",
        "price": 0.72,
        "size_usd": 12.0,
        "edge": 0.14,
        "signal_source": "xgb",
        "lead_hours": 0,
        "local_hour": 14,
        "hours_to_peak": 1.0,
        "condition_id": "cond-wallet",
        "clob_token_id": "token-wallet",
        "wallet_pattern_label": "wallet_pattern_strong",
        "wallet_pattern_reasons": ("historical_pf>=1.50", "historical_pnl>0"),
        "wallet_pattern_sample_count": 22,
        "wallet_pattern_pf": 1.8,
    }
    rejected = oms._build_rejected_order(
        signal,
        now=now,
        size_usd=12.0,
        shares=0,
        reject_reason="risk_gate",
        price=0.72,
    )
    rejected_id = oms._insert_order(rejected)
    normal = {
        "signal_id": 124,
        "parent_order_id": None,
        "root_signal_id": 124,
        "model_variant": "xgb_base",
        "city": "NYC",
        "market_date": "2026-05-27",
        "bucket": "82-83",
        "side": "NO",
        "price": 0.7,
        "size_usd": 10.0,
        "shares": 14.2857,
        "edge": 0.12,
        "signal_source": "xgb",
        "status": "new",
        "condition_id": "cond-wallet-2",
        "clob_token_id": "token-wallet-2",
        "lead_hours": 0,
        "local_hour": 14,
        "hours_to_peak": 1.0,
        "mode": "live",
        "wallet_pattern_label": "wallet_pattern_avoid",
        "wallet_pattern_reasons": "avoid_count>=3",
        "wallet_pattern_sample_count": 30,
        "wallet_pattern_pf": 0.6,
        "created_at": now,
        "updated_at": now,
    }
    normal_id = oms._insert_order(normal)

    rows = raw.execute(
        """
        SELECT id, wallet_pattern_label, wallet_pattern_reasons,
               wallet_pattern_sample_count, wallet_pattern_pf
        FROM v2_orders
        ORDER BY id
        """
    ).fetchall()

    assert rejected_id is not None
    assert normal_id is not None
    assert rows == [
        (
            rejected_id,
            "wallet_pattern_strong",
            "historical_pf>=1.50;historical_pnl>0",
            22,
            1.8,
        ),
        (normal_id, "wallet_pattern_avoid", "avoid_count>=3", 30, 0.6),
    ]
    raw.close()


def test_oms_schema_adds_d0_xgb_strategy_router_metadata(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())

    oms = OMS(redis=_Redis(), mode="live")

    columns = {
        row[1]: row[2].upper() for row in raw.execute("PRAGMA table_info(v2_orders)").fetchall()
    }
    assert columns["d0_xgb_strategy_label"] == "TEXT"
    assert columns["d0_xgb_strategy_reasons"] == "TEXT"
    assert columns["d0_xgb_size_multiplier"] == "REAL"
    assert columns["d0_xgb_max_position_usd"] == "REAL"
    assert columns["d0_xgb_router_version"] == "TEXT"
    assert columns["d0_xgb_pre_router_size_usd"] == "REAL"
    assert columns["d0_xgb_post_router_size_usd"] == "REAL"

    now = "2026-05-29T12:00:00+00:00"
    order = {
        "signal_id": 125,
        "parent_order_id": None,
        "root_signal_id": 125,
        "model_variant": "xgb_base",
        "city": "NYC",
        "market_date": "2026-05-29",
        "bucket": "82-83",
        "side": "NO",
        "price": 0.72,
        "size_usd": 10.0,
        "shares": 13.8889,
        "edge": -0.18,
        "signal_source": "xgb",
        "status": "new",
        "condition_id": "cond-router",
        "clob_token_id": "token-router",
        "lead_hours": 0,
        "local_hour": 12,
        "hours_to_peak": 3.0,
        "mode": "live",
        "execution_algo": "d0_xgb_running_max_limit_escalation",
        "d0_xgb_strategy_label": "d0_xgb_no_short_peak_defensive",
        "d0_xgb_strategy_reasons": "hours_to_peak<=4.0;local_hour_10_13",
        "d0_xgb_size_multiplier": 0.5,
        "d0_xgb_max_position_usd": None,
        "d0_xgb_router_version": "v1_2026_05_29",
        "d0_xgb_pre_router_size_usd": 20.0,
        "d0_xgb_post_router_size_usd": 10.0,
        "created_at": now,
        "updated_at": now,
    }
    order_id = oms._insert_order(order)

    row = raw.execute(
        """
        SELECT d0_xgb_strategy_label, d0_xgb_strategy_reasons,
               d0_xgb_size_multiplier, d0_xgb_max_position_usd,
               d0_xgb_router_version, d0_xgb_pre_router_size_usd,
               d0_xgb_post_router_size_usd
        FROM v2_orders
        WHERE id = ?
        """,
        [order_id],
    ).fetchone()

    assert row == (
        "d0_xgb_no_short_peak_defensive",
        "hours_to_peak<=4.0;local_hour_10_13",
        0.5,
        None,
        "v1_2026_05_29",
        20.0,
        10.0,
    )
    raw.close()


def test_d0_xgb_strategy_router_context_uses_current_city_date_mtm(monkeypatch):
    from datetime import datetime, timezone

    from v2.oms import OMS

    now_dt = datetime(2026, 5, 29, 12, 0, tzinfo=timezone.utc)

    class _FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_dt if tz else now_dt.replace(tzinfo=None)

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.datetime", _FixedDateTime)
    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    raw.execute(
        """
        CREATE TABLE market_snapshots (
            condition_id TEXT,
            clob_token_yes TEXT,
            clob_token_no TEXT,
            yes_price REAL,
            fetch_ts TEXT
        )
        """
    )
    now = "2026-05-29T12:00:00+00:00"
    raw.execute(
        """
        INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, condition_id, clob_token_id,
            lead_hours, order_action, execution_algo, model_variant, created_at, updated_at
        ) VALUES (
            200, ?, 'NYC', '2026-05-29', '82-83', 'YES', 0.50, 50.0, 100.0,
            0.18, 'xgb', 'filled', 'live', 'cond-yes', 'yes-token',
            0, 'BUY', 'd0_xgb_running_max_limit_escalation', 'xgb_base', ?, ?
        )
        """,
        [now, now, now],
    )
    raw.execute(
        """
        INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, condition_id, clob_token_id,
            lead_hours, order_action, execution_algo, model_variant, created_at, updated_at
        ) VALUES (
            201, ?, 'NYC', '2026-05-29', '84-85', 'NO', 0.20, 20.0, 100.0,
            -0.18, 'xgb', 'filled', 'live', 'cond-no', 'no-token',
            0, 'BUY', 'd0_xgb_running_max_limit_escalation', 'xgb_base', ?, ?
        )
        """,
        [now, now, now],
    )
    raw.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, status, mode, clob_token_id, created_at, updated_at
        ) VALUES (
            300, 200, 'NYC', '2026-05-29', '82-83', 'YES', 0.50, 100.0,
            50.0, 'd0_xgb_yes_lotto_fixed_tp', 'open', 'live', 'yes-token', ?, ?
        )
        """,
        [now, now],
    )
    raw.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, status, mode, clob_token_id, created_at, updated_at
        ) VALUES (
            301, 201, 'NYC', '2026-05-29', '84-85', 'NO', 0.20, 100.0,
            20.0, 'd0_xgb_no_fixed_tp', 'open', 'live', 'no-token', ?, ?
        )
        """,
        [now, now],
    )
    raw.executemany(
        """
        INSERT INTO market_snapshots (
            condition_id, clob_token_yes, clob_token_no, yes_price, fetch_ts
        ) VALUES (?, ?, ?, ?, ?)
        """,
        [
            ("cond-yes", "yes-token", "other-no", 0.01, now),
            ("cond-no", "other-yes", "no-token", 0.99, now),
        ],
    )
    raw.commit()

    context = oms._d0_xgb_city_date_open_context(
        {
            "city": "NYC",
            "market_date": "2026-05-29",
            "side": "NO",
            "bucket": "86-87",
            "price": 0.75,
        }
    )

    assert context["city_date_open_mtm"] == pytest.approx(-68.0)
    assert context["city_date_near_zero_open_count"] == 2
    raw.close()


def test_d0_xgb_strategy_router_context_fails_defensive_on_stale_snapshot(monkeypatch):
    from datetime import datetime, timezone

    from v2 import config as v2cfg
    from v2.oms import OMS

    now_dt = datetime(2026, 5, 29, 12, 0, tzinfo=timezone.utc)

    class _FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_dt if tz else now_dt.replace(tzinfo=None)

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.datetime", _FixedDateTime)
    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    raw.execute(
        """
        CREATE TABLE market_snapshots (
            condition_id TEXT,
            clob_token_yes TEXT,
            clob_token_no TEXT,
            yes_price REAL,
            fetch_ts TEXT
        )
        """
    )
    raw.execute(
        """
        INSERT INTO v2_orders (
            id, ts, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, condition_id, clob_token_id,
            lead_hours, order_action, execution_algo, model_variant, created_at, updated_at
        ) VALUES (
            220, '2026-05-29T11:55:00+00:00', 'NYC', '2026-05-29', '82-83',
            'YES', 0.50, 50.0, 100.0, 0.18, 'xgb', 'filled', 'live',
            'cond-stale', 'yes-token-stale', 0, 'BUY',
            'd0_xgb_running_max_limit_escalation', 'xgb_base',
            '2026-05-29T11:55:00+00:00', '2026-05-29T11:55:00+00:00'
        )
        """
    )
    raw.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, status, mode, clob_token_id, created_at, updated_at
        ) VALUES (
            320, 220, 'NYC', '2026-05-29', '82-83', 'YES', 0.50, 100.0,
            50.0, 'd0_xgb_yes_lotto_fixed_tp', 'open', 'live', 'yes-token-stale',
            '2026-05-29T11:55:00+00:00', '2026-05-29T11:55:00+00:00'
        )
        """
    )
    raw.execute(
        """
        INSERT INTO market_snapshots (
            condition_id, clob_token_yes, clob_token_no, yes_price, fetch_ts
        ) VALUES (
            'cond-stale', 'yes-token-stale', 'other-no', 0.99,
            '2026-05-29T11:00:00+00:00'
        )
        """
    )
    raw.commit()

    context = oms._d0_xgb_city_date_open_context({"city": "NYC", "market_date": "2026-05-29"})

    assert context["city_date_open_mtm"] == v2cfg.V2_D0_XGB_CITY_DRAWDOWN_USD
    assert context["city_date_near_zero_open_count"] == v2cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT
    raw.close()


@pytest.mark.asyncio
async def test_d0_xgb_strategy_router_reduces_size_and_persists_metadata(monkeypatch):
    from unittest.mock import AsyncMock

    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    monkeypatch.setattr("v2.bankroll.effective_bankroll", lambda mode="dry": 1000.0)

    oms = OMS(exchange=object(), redis=_Redis(), mode="live")
    monkeypatch.setattr(oms, "_d0_xgb_signal_matches_current_local_date", lambda signal: True)
    monkeypatch.setattr(oms, "_is_trade_enabled", lambda city: (True, None))
    monkeypatch.setattr(oms, "_is_duplicate", lambda signal: False)
    monkeypatch.setattr(oms, "_live_order_placement_enabled", lambda: True)
    monkeypatch.setattr(oms, "_d0_xgb_budget_reject_reason", lambda signal, size: None)
    monkeypatch.setattr(oms, "_tiny_live_cap_allows", lambda size: (True, None))
    monkeypatch.setattr(
        oms,
        "_read_book_depth",
        AsyncMock(return_value={"ask_depth": 100.0, "bid_depth": 100.0}),
    )
    monkeypatch.setattr(oms, "_place_live_order", AsyncMock())

    signal = {
        "signal_id": 126,
        "city": "NYC",
        "market_date": "2026-05-29",
        "bucket": "82-83",
        "side": "NO",
        "price": 0.72,
        "size_usd": 20.0,
        "edge": -0.18,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": "0.0",
        "local_hour": 12,
        "hours_to_peak": 3.0,
        "condition_id": "cond-router-live",
        "clob_token_id": "token-router-live",
        "observed_max_source": "metar",
        "observed_max_age_min": 1.0,
        "wallet_pattern_label": "wallet_pattern_strong",
    }

    order = await oms.on_signal(signal)

    assert order is not None
    assert order["size_usd"] == 10.0
    assert order["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
    assert order["d0_xgb_size_multiplier"] == 0.5
    assert order["d0_xgb_pre_router_size_usd"] == 20.0
    assert order["d0_xgb_post_router_size_usd"] == 10.0

    row = raw.execute(
        """
        SELECT size_usd, d0_xgb_strategy_label, d0_xgb_strategy_reasons,
               d0_xgb_size_multiplier, d0_xgb_router_version,
               d0_xgb_pre_router_size_usd, d0_xgb_post_router_size_usd
        FROM v2_orders
        WHERE id = ?
        """,
        [order["id"]],
    ).fetchone()

    assert row[0] == 10.0
    assert row[1] == "d0_xgb_no_short_peak_defensive"
    assert "hours_to_peak<=4.0" in row[2]
    assert "local_hour_10_13" in row[2]
    assert row[3] == 0.5
    assert row[4] == "v1_2026_05_29"
    assert row[5] == 20.0
    assert row[6] == 10.0
    raw.close()


def test_get_open_d1_yes_lotto_orders_filters_to_live_lotto_rows(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    now = "2026-05-12T12:00:00+00:00"
    rows = [
        (
            "Toronto",
            "2026-05-13",
            "18°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "acked",
            "live",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "19°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "sent",
            "live",
            "passive_limit_yes_lotto",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "20°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "partial",
            "live",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "21°C",
            "NO",
            0.05,
            5.0,
            0.08,
            "acked",
            "live",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "22°C",
            "YES",
            0.12,
            5.0,
            0.08,
            "acked",
            "live",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "23°C",
            "YES",
            0.0,
            5.0,
            0.08,
            "acked",
            "live",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "24°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "acked",
            "live",
            "passive_limit",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "25°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "filled",
            "live",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-13",
            "26°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "acked",
            "dry",
            "d1_yes_lotto_limit_escalation",
            18,
        ),
        (
            "Toronto",
            "2026-05-14",
            "27°C",
            "YES",
            0.05,
            5.0,
            0.08,
            "acked",
            "live",
            "d1_yes_lotto_limit_escalation",
            42,
        ),
    ]
    raw.executemany(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, shares, edge,
            status, mode, execution_algo, lead_hours, created_at, updated_at,
            attempt_started_at, repost_count, execution_stage
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 100, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'passive')""",
        [(now, *row, now, now, now) for row in rows],
    )
    raw.execute(
        "UPDATE v2_orders SET posted_price = 0.06, posted_shares = 83.3333 WHERE bucket = '18°C'"
    )
    raw.commit()

    orders = oms._get_open_d1_yes_lotto_orders()

    orders_by_bucket = {order["bucket"]: order for order in orders}
    assert set(orders_by_bucket) == {"18°C", "19°C", "20°C"}
    assert orders_by_bucket["18°C"]["status"] == "acked"
    assert orders_by_bucket["18°C"]["execution_algo"] == "d1_yes_lotto_limit_escalation"
    assert orders_by_bucket["18°C"]["posted_price"] == pytest.approx(0.06)
    assert orders_by_bucket["18°C"]["posted_shares"] == pytest.approx(83.3333)
    assert orders_by_bucket["19°C"]["status"] == "sent"
    assert orders_by_bucket["19°C"]["execution_algo"] == "passive_limit_yes_lotto"
    assert orders_by_bucket["20°C"]["status"] == "partial"
    assert orders_by_bucket["20°C"]["execution_algo"] == "d1_yes_lotto_limit_escalation"
    assert {order["execution_stage"] for order in orders} == {"passive"}

    raw.close()


def test_oms_schema_raises_non_duplicate_d1_yes_lotto_metadata_migration_error(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, sql, *args, **kwargs):
            if str(sql).startswith("ALTER TABLE v2_orders ADD COLUMN attempt_started_at "):
                raise sqlite3.OperationalError("database is locked")
            return raw.execute(sql, *args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        OMS(redis=_Redis(), mode="live")

    raw.close()


def test_d1_yes_lotto_replacement_signal_preserves_attempt_metadata():
    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    order = {
        "id": 123,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "signal_source": "ols",
        "lead_hours": 18,
        "condition_id": "cond",
        "clob_token_id": "token",
        "clob_order_id": "0xold",
        "attempt_started_at": "2026-05-12T12:00:00+00:00",
        "repost_count": 2,
    }

    replacement = oms._build_d1_yes_lotto_replacement_signal(
        order=order,
        current_edge=0.07,
        model_prob=0.13,
        next_price=0.06,
        remaining_usd=8.0,
        execution_stage="improve_3",
    )

    assert replacement["price"] == 0.06
    assert replacement["size_usd"] == 8.0
    assert replacement["model_prob"] == 0.13
    assert replacement["_attempt_started_at"] == "2026-05-12T12:00:00+00:00"
    assert replacement["_repost_count"] == 3
    assert replacement["_execution_stage"] == "improve_3"
    assert replacement["_reprice_cancel_clob_id"] == "0xold"
    assert replacement["_reprice_cancel_db_id"] == 123


def test_d0_xgb_replacement_signal_carries_strategy_router_metadata():
    from v2.oms import OMS

    oms = object.__new__(OMS)
    order = {
        "id": 123,
        "signal_id": 456,
        "root_signal_id": 456,
        "model_variant": "xgb_base",
        "city": "NYC",
        "market_date": "2026-05-29",
        "bucket": "82-83",
        "side": "NO",
        "price": 0.72,
        "edge": -0.18,
        "signal_source": "xgb",
        "lead_hours": 0,
        "local_hour": 12,
        "hours_to_peak": 3.0,
        "condition_id": "cond",
        "clob_token_id": "token",
        "clob_order_id": "0xold",
        "observed_max_source": "metar",
        "observed_max_age_min": 1.0,
        "attempt_started_at": "2026-05-29T12:00:00+00:00",
        "repost_count": 2,
        "d0_xgb_strategy_label": "d0_xgb_no_short_peak_defensive",
        "d0_xgb_strategy_reasons": "hours_to_peak<=4.0;local_hour_10_13",
        "d0_xgb_size_multiplier": 0.5,
        "d0_xgb_max_position_usd": None,
        "d0_xgb_router_version": "v1_2026_05_29",
        "d0_xgb_pre_router_size_usd": 20.0,
        "d0_xgb_post_router_size_usd": 10.0,
    }

    replacement = oms._build_d0_xgb_replacement_signal(
        order=order,
        current_edge=-0.17,
        model_prob=0.13,
        next_price=0.74,
        remaining_usd=8.0,
        execution_stage="improve_3",
    )

    assert replacement["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
    assert replacement["d0_xgb_strategy_reasons"] == "hours_to_peak<=4.0;local_hour_10_13"
    assert replacement["d0_xgb_size_multiplier"] == 0.5
    assert replacement["d0_xgb_max_position_usd"] is None
    assert replacement["d0_xgb_router_version"] == "v1_2026_05_29"
    assert replacement["d0_xgb_pre_router_size_usd"] == 20.0
    assert replacement["d0_xgb_post_router_size_usd"] == 10.0
    assert replacement["local_hour"] == 12
    assert replacement["hours_to_peak"] == 3.0


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_reposts_before_final_cross(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.08, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["reposted"] == 1
    assert posted[0]["price"] == 0.06
    assert posted[0]["_execution_stage"] == "improve_1"


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_carries_model_prob_to_replacement(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.08, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["reposted"] == 1
    assert posted[0]["model_prob"] == 0.13


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_uses_all_in_execution_edge_floor(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2 import config as v2cfg
    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MIN_EDGE", 0.0)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE", 0.07)
    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.08, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["reposted"] == 1
    assert posted[0]["price"] == 0.05


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_uses_posted_price_to_avoid_same_price_repost(
    monkeypatch,
):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "posted_price": 0.06,
        "posted_shares": 166.6667,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.09, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.07, "ask_depth": 100, "bid_depth": 100}

    async def on_signal(signal):
        raise AssertionError("same posted price must be kept, not reposted")

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["kept"] == 1
    assert stats["reposted"] == 0
    assert stats["errors"] == 0


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_uses_posted_price_for_remaining_usd(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "posted_price": 0.06,
        "posted_shares": 166.6667,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "partial",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 25.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.12, "model_prob": 0.18, "market_price": 0.06}

    async def depth(token_id):
        return {"bid": 0.06, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["reposted"] == 1
    assert posted[0]["price"] == 0.07
    assert posted[0]["size_usd"] == pytest.approx(8.5)


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_caps_remaining_usd_by_posted_shares(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "posted_price": 0.06,
        "posted_shares": 100.0,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "partial",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 25.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.12, "model_prob": 0.18, "market_price": 0.06}

    async def depth(token_id):
        return {"bid": 0.06, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["reposted"] == 1
    assert posted[0]["price"] == 0.07
    assert posted[0]["size_usd"] == pytest.approx(5.25)


def test_d1_yes_lotto_remaining_usd_uses_legacy_shares_when_posted_missing():
    from v2.oms import OMS

    oms = OMS(mode="live")

    assert oms._d1_yes_lotto_remaining_usd(
        {
            "size_usd": 10.0,
            "shares": 111.1111,
            "status": "partial",
        },
        filled_shares=100.0,
        current_price=0.04,
        target_price=0.05,
    ) == pytest.approx(0.56)


def test_d1_yes_lotto_remaining_usd_fails_closed_for_partial_without_share_anchor():
    from v2.oms import OMS

    oms = OMS(mode="live")

    assert (
        oms._d1_yes_lotto_remaining_usd(
            {"size_usd": 10.0, "status": "partial"},
            filled_shares=100.0,
            current_price=0.04,
            target_price=0.05,
        )
        == 0.0
    )


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_cancels_stale_when_cross_not_above_posted(
    monkeypatch,
):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.08,
        "posted_price": 0.09,
        "posted_shares": 111.1111,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 125.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.08}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    cancel = AsyncMock(return_value=True)
    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "_cancel_order", cancel)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["cancelled"] == 1
    assert stats["kept"] == 0
    cancel.assert_awaited_once()
    assert cancel.await_args.args[1] == "cancel_stale"


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_cancels_when_budget_recheck_blocks(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "posted_price": 0.06,
        "posted_shares": 166.6667,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    monkeypatch.setattr(
        oms,
        "_d1_yes_lotto_replacement_reject_reason",
        lambda order, remaining_usd: "cancel_budget",
    )

    async def edge_context(*args, **kwargs):
        return {"edge": 0.12, "model_prob": 0.18, "market_price": 0.06}

    async def depth(token_id):
        return {"bid": 0.06, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    cancel = AsyncMock(return_value=True)
    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "_cancel_order", cancel)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["cancelled"] == 1
    cancel.assert_awaited_once()
    assert cancel.await_args.args[1] == "cancel_budget"


def test_d1_yes_lotto_replacement_budget_fails_closed_when_load_fails(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    oms = OMS(mode="live")
    order = {"id": 12, "city": "Toronto", "market_date": "2099-02-05", "lead_hours": 18}

    monkeypatch.setattr(v2cfg, "live_yes_lotto_budget_for_lead", lambda lead: 10.0)
    monkeypatch.setattr(v2cfg, "live_yes_lotto_allocation_for_city", lambda city: 1.0)
    monkeypatch.setattr(oms, "_load_d1_yes_lotto_deployed_for_replacement", lambda **kwargs: None)

    assert oms._d1_yes_lotto_replacement_reject_reason(order, remaining_usd=1.0) == "cancel_budget"


def test_d1_yes_lotto_replacement_budget_counts_retained_partial_exposure(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    oms = OMS(mode="live")
    order = {"id": 12, "city": "Toronto", "market_date": "2099-02-05", "lead_hours": 18}

    monkeypatch.setattr(v2cfg, "live_yes_lotto_budget_for_lead", lambda lead: 10.0)
    monkeypatch.setattr(v2cfg, "live_yes_lotto_allocation_for_city", lambda city: 1.0)
    monkeypatch.setattr(
        oms,
        "_load_d1_yes_lotto_deployed_for_replacement",
        lambda **kwargs: (0.0, 0.0),
    )
    monkeypatch.setattr(oms, "_d1_yes_lotto_retained_exposure_usd", lambda old_order: 2.01)

    assert oms._d1_yes_lotto_replacement_reject_reason(order, remaining_usd=8.0) == "cancel_budget"


def test_d1_yes_lotto_replacement_budget_counts_prior_cancelled_partial_fills(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)
    raw.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            status TEXT,
            mode TEXT,
            execution_algo TEXT,
            signal_source TEXT,
            lead_hours INTEGER
        )"""
    )
    raw.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            cost_basis REAL,
            mode TEXT,
            status TEXT
        )"""
    )
    raw.execute(
        """CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            shares_filled REAL,
            fill_price REAL
        )"""
    )
    raw.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, size_usd, status, mode,
            execution_algo, signal_source, lead_hours
        ) VALUES (
            11, 'Toronto', '2099-02-05', '21°C', 'YES', 0.08, 10.0,
            'cancelled', 'live', 'd1_yes_lotto_limit_escalation', 'ols', 18
        )"""
    )
    raw.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, size_usd, status, mode,
            execution_algo, signal_source, lead_hours
        ) VALUES (
            12, 'Toronto', '2099-02-05', '21°C', 'YES', 0.08, 8.0,
            'acked', 'live', 'd1_yes_lotto_limit_escalation', 'ols', 18
        )"""
    )
    raw.execute(
        "INSERT INTO v2_fills (order_id, shares_filled, fill_price) VALUES (11, 25.125, 0.08)"
    )
    raw.commit()

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_CITIES", {"Toronto"})
    monkeypatch.setattr(v2cfg, "live_yes_lotto_budget_for_lead", lambda lead: 10.0)
    monkeypatch.setattr(v2cfg, "live_yes_lotto_allocation_for_city", lambda city: 1.0)
    oms = OMS(mode="live")

    reason = oms._d1_yes_lotto_replacement_reject_reason(
        {"id": 12, "city": "Toronto", "market_date": "2099-02-05", "lead_hours": 18},
        remaining_usd=8.0,
    )
    raw.close()

    assert reason == "cancel_budget"


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_loop_noops_when_escalation_disabled(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", False)

    def load_orders():
        raise AssertionError("disabled revalidation must not load orders")

    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", load_orders)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats == {
        "checked": 0,
        "reposted": 0,
        "crossed": 0,
        "cancelled": 0,
        "kept": 0,
        "errors": 0,
    }


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_crosses_after_attempt_window(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.08,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 125.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.08}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["crossed"] == 1
    assert posted[0]["price"] == 0.09
    assert posted[0]["_execution_stage"] == "cross"


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_keeps_sent_order_without_clob_id(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": None,
        "status": "sent",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.08, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["kept"] == 1
    assert stats["reposted"] == 0
    assert stats["crossed"] == 0
    assert stats["cancelled"] == 0
    assert posted == []


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_keeps_when_clob_fill_ahead_of_db(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock, MagicMock

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    exchange = MagicMock()
    exchange.get_order = AsyncMock(return_value={"size_matched": "1.0", "status": "LIVE"})
    oms = OMS(redis=_Redis(), exchange=exchange, mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.08, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["kept"] == 1
    assert stats["reposted"] == 0
    assert stats["crossed"] == 0
    assert stats["cancelled"] == 0
    assert posted == []
    exchange.get_order.assert_awaited_once_with("0xold")


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_checks_clob_fill_before_edge_cancel(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock, MagicMock

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    exchange = MagicMock()
    exchange.get_order = AsyncMock(return_value={"size_matched": "1.0", "status": "LIVE"})
    oms = OMS(redis=_Redis(), exchange=exchange, mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)
    cancel_order = AsyncMock(return_value=True)

    async def edge_context(*args, **kwargs):
        return None

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_cancel_order", cancel_order)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["kept"] == 1
    assert stats["cancelled"] == 0
    assert stats["errors"] == 0
    assert posted == []
    cancel_order.assert_not_awaited()
    exchange.get_order.assert_awaited_once_with("0xold")


@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_cancels_stale_cross_when_price_not_improved(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.09,
        "edge": 0.04,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 111.11,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.04, "model_prob": 0.13, "market_price": 0.09}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)
    cancel_order = AsyncMock(return_value=True)
    monkeypatch.setattr(oms, "_cancel_order", cancel_order)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["kept"] == 0
    assert stats["cancelled"] == 1
    assert stats["crossed"] == 0
    assert stats["errors"] == 0
    assert posted == []
    cancel_order.assert_awaited_once()
    assert cancel_order.await_args.args[1] == "cancel_stale"


def test_mark_order_cancelled_persists_terminal_reason(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:")

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.commit()

    assert oms._mark_order_cancelled(order_id, "reprice") is True

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert status == "cancelled"
    assert terminal_reason == "reprice"


def test_mark_order_cancelled_if_no_new_fill_cancels_when_fill_unchanged(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:")

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def rollback(self):
            return raw.rollback()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.commit()

    result = oms._mark_order_cancelled_if_no_new_fill(
        order_id,
        "cancel_shadow_only",
        baseline_cumulative=0.0,
    )

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert result == "cancelled"
    assert status == "cancelled"
    assert terminal_reason == "cancel_shadow_only"


def test_mark_order_cancelled_if_no_new_fill_keeps_when_fill_advanced(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:")

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def rollback(self):
            return raw.rollback()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.execute(
        """INSERT INTO v2_fills (
            order_id, fill_ts, shares_filled, fill_price, cumulative_filled
        ) VALUES (?, ?, 2.0, 0.04, 2.0)""",
        [order_id, now],
    )
    raw.commit()

    result = oms._mark_order_cancelled_if_no_new_fill(
        order_id,
        "cancel_shadow_only",
        baseline_cumulative=0.0,
    )

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert result == "kept"
    assert status == "acked"
    assert terminal_reason is None


@pytest.mark.asyncio
async def test_cancel_order_live_clob_without_exchange_does_not_update_db(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:")

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), exchange=None, mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            clob_order_id, created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', '0xold', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.commit()

    cancelled = await oms._cancel_order(
        {
            "id": order_id,
            "city": "Toronto",
            "bucket": "18°C",
            "side": "YES",
            "edge": 0.08,
            "created_at": now,
            "clob_order_id": "0xold",
        },
        "cancel_stale",
    )

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert cancelled is False
    assert status == "acked"
    assert terminal_reason is None


@pytest.mark.asyncio
async def test_cancel_order_live_without_clob_id_leaves_db_open(monkeypatch):
    from unittest.mock import MagicMock

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    exchange = MagicMock()
    oms = OMS(redis=_Redis(), exchange=exchange, mode="live")

    cancelled = await oms._cancel_order(
        {
            "id": 123,
            "city": "Toronto",
            "bucket": "18°C",
            "side": "YES",
            "edge": 0.08,
            "created_at": "2026-05-12T12:00:00+00:00",
            "clob_order_id": None,
        },
        "cancel_stale",
    )

    assert cancelled is False
    exchange.cancel_order.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_order_live_requires_terminal_post_cancel_status(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def rollback(self):
            return raw.rollback()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value=True)
    exchange.get_order = AsyncMock(return_value={"size_matched": "0", "status": "LIVE"})
    oms = OMS(redis=_Redis(), exchange=exchange, mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            clob_order_id, created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', '0xold', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.commit()

    cancelled = await oms._cancel_order(
        {
            "id": order_id,
            "city": "Toronto",
            "bucket": "18°C",
            "side": "YES",
            "edge": 0.08,
            "created_at": now,
            "clob_order_id": "0xold",
        },
        "cancel_stale",
    )

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert cancelled is False
    assert status == "acked"
    assert terminal_reason is None
    exchange.cancel_order.assert_awaited_once_with("0xold")
    exchange.get_order.assert_awaited_once_with("0xold")


@pytest.mark.asyncio
async def test_cancel_order_live_persists_after_terminal_post_cancel(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def rollback(self):
            return raw.rollback()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value=True)
    exchange.get_order = AsyncMock(return_value={"size_matched": "0", "status": "CANCELLED"})
    oms = OMS(redis=_Redis(), exchange=exchange, mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            clob_order_id, created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', '0xold', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.commit()

    cancelled = await oms._cancel_order(
        {
            "id": order_id,
            "city": "Toronto",
            "bucket": "18°C",
            "side": "YES",
            "edge": 0.08,
            "created_at": now,
            "clob_order_id": "0xold",
        },
        "cancel_stale",
    )

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert cancelled is True
    assert status == "cancelled"
    assert terminal_reason == "cancel_stale"
    exchange.cancel_order.assert_awaited_once_with("0xold")
    exchange.get_order.assert_awaited_once_with("0xold")


@pytest.mark.asyncio
async def test_cancel_order_live_requires_post_cancel_matched_size(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from v2.oms import OMS

    raw = sqlite3.connect(":memory:", check_same_thread=False)

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def rollback(self):
            return raw.rollback()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value=True)
    exchange.get_order = AsyncMock(return_value={"status": "CANCELLED"})
    oms = OMS(redis=_Redis(), exchange=exchange, mode="live")
    now = "2026-05-12T12:00:00+00:00"
    raw.execute(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, status, mode,
            clob_order_id, created_at, updated_at
        ) VALUES (?, 'Toronto', '2026-05-13', '18°C', 'YES', 0.04, 10.0,
                  'acked', 'live', '0xold', ?, ?)""",
        [now, now, now],
    )
    order_id = raw.execute("SELECT id FROM v2_orders").fetchone()[0]
    raw.commit()

    cancelled = await oms._cancel_order(
        {
            "id": order_id,
            "city": "Toronto",
            "bucket": "18°C",
            "side": "YES",
            "edge": 0.08,
            "created_at": now,
            "clob_order_id": "0xold",
        },
        "cancel_stale",
    )

    status, terminal_reason = raw.execute(
        "SELECT status, terminal_reason FROM v2_orders WHERE id = ?", [order_id]
    ).fetchone()
    raw.close()

    assert cancelled is False
    assert status == "acked"
    assert terminal_reason is None
    exchange.cancel_order.assert_awaited_once_with("0xold")
    exchange.get_order.assert_awaited_once_with("0xold")


# ── State Machine Transitions ────────────────────────────────


class TestStateTransitions:
    """Valid transitions pass, invalid transitions raise."""

    def test_new_to_sent(self):
        assert transition(OrderState.NEW, OrderState.SENT) == OrderState.SENT

    def test_new_to_rejected(self):
        assert transition(OrderState.NEW, OrderState.REJECTED) == OrderState.REJECTED

    def test_sent_to_acked(self):
        assert transition(OrderState.SENT, OrderState.ACKED) == OrderState.ACKED

    def test_sent_to_cancelled(self):
        assert transition(OrderState.SENT, OrderState.CANCELLED) == OrderState.CANCELLED

    def test_acked_to_partial(self):
        assert transition(OrderState.ACKED, OrderState.PARTIAL) == OrderState.PARTIAL

    def test_acked_to_filled(self):
        assert transition(OrderState.ACKED, OrderState.FILLED) == OrderState.FILLED

    def test_partial_to_filled(self):
        assert transition(OrderState.PARTIAL, OrderState.FILLED) == OrderState.FILLED

    def test_filled_to_resolved(self):
        assert transition(OrderState.FILLED, OrderState.RESOLVED) == OrderState.RESOLVED

    # Invalid transitions — these MUST raise
    def test_filled_to_new_raises(self):
        with pytest.raises(ValueError, match="Invalid transition"):
            transition(OrderState.FILLED, OrderState.NEW)

    def test_resolved_is_terminal(self):
        with pytest.raises(ValueError):
            transition(OrderState.RESOLVED, OrderState.NEW)

    def test_rejected_is_terminal(self):
        with pytest.raises(ValueError):
            transition(OrderState.REJECTED, OrderState.SENT)

    def test_cancelled_is_terminal(self):
        with pytest.raises(ValueError):
            transition(OrderState.CANCELLED, OrderState.ACKED)

    def test_new_to_filled_skips_steps(self):
        """Can't jump from NEW directly to FILLED — must go through SENT/ACKED."""
        with pytest.raises(ValueError):
            transition(OrderState.NEW, OrderState.FILLED)

    def test_acked_to_resolved_skips_filled(self):
        """Can't jump from ACKED to RESOLVED — must go through FILLED."""
        with pytest.raises(ValueError):
            transition(OrderState.ACKED, OrderState.RESOLVED)


# ── Dry Mode Safety ──────────────────────────────────────────


class TestDryModeSafety:
    """Verify dry mode NEVER calls post_order."""

    def test_dry_mode_does_not_call_exchange(self):
        """OMS in dry mode must not call exchange.place_order()."""
        from unittest.mock import AsyncMock, MagicMock, patch

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock()

        from v2.oms import OMS

        oms = OMS(exchange=mock_exchange, mode="dry")

        import asyncio
        import uuid

        signal = {
            "signal_id": 1,
            "city": "Tokyo",
            "market_date": "2099-01-01",
            "bucket": f"test_dry_{uuid.uuid4().hex[:6]}",
            "side": "YES",
            "price": 0.25,
            "size_usd": 50.0,
            "edge": 0.08,
            "signal_source": "xgb",
            "lead_hours": 0,
            "local_hour": 10,
            "hours_to_peak": 5.0,
        }

        # Mock DB operations to avoid production DB lock
        with (
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_insert_order", return_value=999),
            patch.object(oms, "_update_order_status"),
            patch.object(oms, "_insert_fill"),
        ):
            result = asyncio.run(oms.on_signal(signal))

        mock_exchange.place_order.assert_not_called()
        assert result is not None
        assert result["status"] == "filled"
        assert result["mode"] == "dry"

    def test_live_mode_calls_exchange(self):
        """OMS single-order live path must create and post a signed order directly."""
        from unittest.mock import AsyncMock, MagicMock, patch

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock()
        mock_exchange.create_signed_order = MagicMock(
            return_value={
                "signed_order": object(),
                "order_hash": "0xtesthash123",
                "rounded_price": 0.60,
                "shares": 50.0,
            }
        )
        mock_exchange.post_signed_order = AsyncMock(return_value={"orderID": "test-order-123"})

        from v2.oms import OMS

        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 2,
            "city": "Tokyo",
            "market_date": "2099-01-02",
            "bucket": f"test_live_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 30.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 14,
            "hours_to_peak": 1.0,
            "clob_token_id": "token_abc",
        }

        class DummyPassiveAlgo:
            name = "passive_limit"

            async def execute(self, exchange, order, bid, ask, book_depth=0):
                del exchange, order, bid, ask, book_depth
                return {
                    "algo": self.name,
                    "target_price": 0.60,
                    "chunks": 1,
                    "clob_response": None,
                }

        async def _run():
            with (
                patch("v2.execution.select_algo", return_value=DummyPassiveAlgo()),
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=999),
                patch.object(oms, "_update_order_status"),
                patch.object(oms, "_update_order_acked"),
                patch.object(oms, "_persist_pre_post_order_identity", return_value=True),
                patch.object(oms, "_validate_order_hash"),
                patch.object(oms, "_insert_fill"),
                patch("v2.bankroll.effective_bankroll", return_value=1000.0),
            ):
                result = await oms.on_signal(signal)
                # C2: live orders are fire-and-forget — give event loop time to run
                await asyncio.sleep(0.1)
                return result

        result = asyncio.run(_run())

        mock_exchange.place_order.assert_not_called()
        mock_exchange.create_signed_order.assert_called_once_with(
            "token_abc", "NO", 0.60, 30.0, condition_id=None
        )
        mock_exchange.post_signed_order.assert_awaited_once()
        assert result is not None
        # C2: status is 'new' immediately (fire-and-forget hasn't completed yet)
        assert result["mode"] == "live"

    def test_live_order_placement_gate_rejects_before_exchange(self, monkeypatch):
        """Apr 28 freeze: live BUY placement fails closed until V2 SDK is ready."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", False)

        mock_exchange = MagicMock()
        mock_exchange.create_signed_order = MagicMock()
        mock_exchange.post_signed_order = AsyncMock()

        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 20,
            "city": "Tokyo",
            "market_date": "2099-01-02",
            "bucket": f"test_gate_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_gate_test",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=2028) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_ORDER_PLACEMENT_REJECT_REASON

    def test_live_exit_placement_gate_blocks_sell_order(self, monkeypatch):
        """Apr 28 freeze: live SELL exits cannot post while the readiness gate is closed."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", False)

        mock_exchange = MagicMock()
        mock_exchange.create_signed_order = MagicMock()
        mock_exchange.post_signed_order = AsyncMock()

        oms = OMS(exchange=mock_exchange, mode="live")
        position = {
            "id": 42,
            "signal_id": 2,
            "city": "Taipei",
            "market_date": "2099-01-02",
            "bucket": "31°C",
            "side": "YES",
            "shares": 20.0,
            "condition_id": "cond_gate_exit",
            "clob_token_id": "token_gate_exit",
            "lead_hours": 24,
        }

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_active_exit_order", return_value=None),
                patch.object(oms, "_insert_order", return_value=3030) as mock_insert,
            ):
                return await oms.submit_position_exit(
                    position,
                    exit_price=0.50,
                    take_pct=0.75,
                    exit_reason="tp_trailing",
                ), mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_insert.assert_not_called()
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()

    def test_live_yes_buy_is_rejected_with_policy_reason(self):
        """Non-lotto live YES BUYs fail closed but stay auditable."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        mock_exchange = MagicMock()
        mock_exchange.create_signed_order = MagicMock()
        mock_exchange.post_signed_order = AsyncMock()
        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 210,
            "city": "Seattle",
            "market_date": "2099-01-02",
            "bucket": f"test_yes_disabled_{uuid.uuid4().hex[:6]}",
            "side": "YES",
            "price": 0.20,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_yes_disabled",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4210) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == v2cfg.V2_D1_YES_LOTTO_PRICE_REJECT_REASON

    def test_live_d1_yes_lotto_shadow_only_rejects_before_live_post(self, monkeypatch):
        """Shadow-only D1 YES lotto signals must never reach live CLOB placement."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)

        mock_exchange = MagicMock()
        mock_exchange.create_signed_order = MagicMock()
        mock_exchange.post_signed_order = AsyncMock()
        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 212,
            "city": "Austin",
            "market_date": "2099-01-02",
            "bucket": f"test_d1_yes_shadow_{uuid.uuid4().hex[:6]}",
            "side": "YES",
            "price": 0.09,
            "size_usd": 20.0,
            "edge": 0.10,
            "signal_source": "ols",
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_d1_yes_shadow_only",
        }

        async def _run():
            with (
                patch.object(oms, "_insert_order", return_value=4212) as mock_insert,
                patch.object(oms, "_place_live_order", new_callable=AsyncMock) as mock_place,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert, mock_place

        result, mock_insert, mock_place = asyncio.run(_run())

        assert result is None
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()
        mock_place.assert_not_awaited()
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == v2cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON

    def test_live_buy_rejects_d0_no(self):
        """D-0 live BUYs stay blocked even when they are NO."""
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 211,
            "city": "Seattle",
            "market_date": "2099-01-02",
            "bucket": f"test_not_d1_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 0,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_not_d1",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4211) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_BUY_UNSUPPORTED_LEAD_REJECT_REASON

    def test_live_buy_rejects_unsupported_lead(self):
        """Unsupported lead values beyond D1/D2 are blocked with unsupported lead reject."""
        import asyncio
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        signal = {
            "signal_id": 222,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "test_unsupported_lead",
            "side": "NO",
            "price": 0.60,
            "size_usd": 10.0,
            "edge": 0.12,
            "signal_source": "ols",
            "lead_hours": 72,
            "local_hour": 10,
            "hours_to_peak": 29.0,
            "clob_token_id": "token_unsupported_lead",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4212) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_BUY_UNSUPPORTED_LEAD_REJECT_REASON

    def test_live_buy_allows_d2_top10_no_policy(self):
        """D2 top-10 NO BUYs pass the live policy when D2 live is enabled."""
        from unittest.mock import MagicMock

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        signal = {
            "signal_id": 219,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_d2_allowed",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": -0.11,
            "signal_source": "ols",
            "lead_hours": 48,
            "local_hour": 10,
            "hours_to_peak": 29.0,
            "clob_token_id": "token_d2_allowed",
        }

        assert oms._live_buy_policy_reject_reason(signal) is None

    def test_no_empty_book_passive_candidate_requires_strong_live_ols_no(self, monkeypatch):
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_ENABLED", True)
        oms = OMS(exchange=MagicMock(), mode="live")
        base = {
            "signal_id": 230,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "size_usd": 80.0,
            "edge": -0.20,
            "signal_source": "ols",
            "lead_hours": 24,
            "bid": 0,
            "ask": 0,
        }

        assert oms._is_no_empty_book_passive_candidate(base) is True
        assert oms._is_no_empty_book_passive_candidate({**base, "edge": -0.08}) is False
        assert oms._is_no_empty_book_passive_candidate({**base, "side": "YES"}) is False
        assert oms._is_no_empty_book_passive_candidate({**base, "signal_source": "xgb"}) is False
        assert oms._is_no_empty_book_passive_candidate({**base, "bid": 0.57}) is False
        assert oms._is_no_empty_book_passive_candidate({**base, "city": "Buenos Aires"}) is False

    @pytest.mark.asyncio
    async def test_no_empty_book_passive_sizes_and_tags_live_order(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER", 0.25)
        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD", 25.0)

        oms = OMS(exchange=MagicMock(), mode="live")
        inserted = []
        signal = {
            "signal_id": 231,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "size_usd": 80.0,
            "edge": -0.22,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 14.0,
            "bid": 0,
            "ask": 0,
            "clob_token_id": "token-empty-no",
        }

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_no_empty_book_passive_usage", return_value=(0, 0.0)),
            patch.object(
                oms, "_insert_order", side_effect=lambda order: inserted.append(order) or 999
            ),
            patch.object(
                oms,
                "_read_book_depth",
                new=AsyncMock(return_value={"ask_depth": 0, "bid_depth": 0}),
            ),
            patch("v2.bankroll.effective_bankroll", return_value=2500.0),
            patch.object(oms, "_place_live_order", new=AsyncMock()) as mock_place,
        ):
            result = await oms.on_signal(signal)

        assert result is not None
        assert inserted[0]["execution_algo"] == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
        assert inserted[0]["size_usd"] == pytest.approx(20.0)
        assert inserted[0]["shares"] == pytest.approx(20.0 / 0.58)
        mock_place.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_empty_book_passive_sizing_keeps_min_share_floor(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER", 0.25)
        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD", 25.0)

        oms = OMS(exchange=MagicMock(), mode="live")
        inserted = []
        signal = {
            "signal_id": 233,
            "city": "Busan",
            "market_date": "2099-01-03",
            "bucket": "32°C",
            "side": "NO",
            "price": 0.75,
            "size_usd": 8.0,
            "edge": -0.20,
            "signal_source": "ols",
            "lead_hours": 48,
            "bid": 0,
            "ask": 0,
            "clob_token_id": "token-empty-no-small",
        }

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_no_empty_book_passive_usage", return_value=(0, 0.0)),
            patch.object(
                oms, "_insert_order", side_effect=lambda order: inserted.append(order) or 1001
            ),
            patch.object(
                oms,
                "_read_book_depth",
                new=AsyncMock(return_value={"ask_depth": 0, "bid_depth": 0}),
            ),
            patch.object(oms, "_place_live_order", new=AsyncMock()) as mock_place,
        ):
            result = await oms.on_signal(signal)

        assert result is not None
        assert inserted[0]["execution_algo"] == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
        assert inserted[0]["size_usd"] == pytest.approx(3.75)
        assert inserted[0]["shares"] == pytest.approx(5.0)
        mock_place.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_empty_book_passive_cap_rejects_before_post(self, monkeypatch):
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS", 1)
        oms = OMS(exchange=MagicMock(), mode="live")
        inserted = []
        signal = {
            "signal_id": 232,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "17°C",
            "side": "NO",
            "price": 0.67,
            "size_usd": 80.0,
            "edge": -0.22,
            "signal_source": "ols",
            "lead_hours": 48,
            "bid": 0,
            "ask": 0,
            "clob_token_id": "token-d2-empty-no",
        }

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_no_empty_book_passive_usage", return_value=(1, 20.0)),
            patch.object(
                oms, "_insert_order", side_effect=lambda order: inserted.append(order) or 1000
            ),
        ):
            result = await oms.on_signal(signal)

        assert result is None
        assert inserted[0]["status"] == OrderState.REJECTED.value
        assert inserted[0]["execution_algo"] == v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME
        assert inserted[0]["reject_reason"] == "no_empty_book_passive_cap:orders"

    @pytest.mark.asyncio
    async def test_no_empty_book_passive_uses_short_revalidation_ttl(self, monkeypatch):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_TTL_S", 120)
        oms = OMS(exchange=MagicMock(), mode="live")
        old_created_at = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
        order = {
            "id": 333,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "edge": -0.22,
            "clob_order_id": "clob-passive-no",
            "status": OrderState.ACKED.value,
            "created_at": old_created_at,
            "lead_hours": 24,
            "size_usd": 20.0,
            "execution_algo": v2cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME,
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["cancelled"] == 1
        mock_cancel.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_live_passive_limit_revalidation_uses_60_min_fill_age_guard(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        old_created_at = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()
        order = {
            "id": 334,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "edge": -0.22,
            "clob_order_id": "clob-passive-limit",
            "status": OrderState.ACKED.value,
            "created_at": old_created_at,
            "lead_hours": 24,
            "size_usd": 20.0,
            "execution_algo": "passive_limit",
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["cancelled"] == 1
        mock_cancel.assert_awaited_once()
        assert "ttl_expired" in mock_cancel.call_args[0][1]

    @pytest.mark.asyncio
    async def test_live_passive_limit_revalidation_keeps_under_60_min_with_good_edge(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        recent_created_at = (datetime.now(timezone.utc) - timedelta(minutes=59)).isoformat()
        order = {
            "id": 335,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "edge": 0.22,
            "clob_order_id": "clob-passive-limit",
            "status": OrderState.ACKED.value,
            "created_at": recent_created_at,
            "lead_hours": 24,
            "size_usd": 20.0,
            "execution_algo": "passive_limit",
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
            patch.object(oms, "_get_current_edge", new=AsyncMock(return_value=0.22)),
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["kept"] == 1
        assert stats["cancelled"] == 0
        mock_cancel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_live_d2_no_revalidation_cancels_below_tightened_edge(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        recent_created_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        order = {
            "id": 336,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "edge": 0.22,
            "clob_order_id": "clob-d2-live-no",
            "status": OrderState.ACKED.value,
            "created_at": recent_created_at,
            "lead_hours": 48,
            "size_usd": 20.0,
            "execution_algo": "passive_limit",
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
            patch.object(oms, "_get_current_edge", new=AsyncMock(return_value=0.09)),
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["cancelled"] == 1
        mock_cancel.assert_awaited_once()
        assert "edge_gone" in mock_cancel.call_args[0][1]

    @pytest.mark.asyncio
    async def test_live_d1_no_revalidation_cancels_when_edge_unavailable(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        recent_created_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        order = {
            "id": 337,
            "city": "Istanbul",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "edge": 0.22,
            "clob_order_id": "clob-d1-live-no",
            "status": OrderState.ACKED.value,
            "created_at": recent_created_at,
            "lead_hours": 24,
            "size_usd": 20.0,
            "execution_algo": "passive_limit",
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
            patch.object(oms, "_get_current_edge", new=AsyncMock(return_value=None)),
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["cancelled"] == 1
        mock_cancel.assert_awaited_once()
        assert mock_cancel.call_args[0][1] == "edge_unavailable_live_no"

    @pytest.mark.asyncio
    async def test_live_d1_no_revalidation_cancels_when_edge_non_finite(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        recent_created_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        order = {
            "id": 339,
            "city": "Istanbul",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": 0.58,
            "edge": 0.22,
            "clob_order_id": "clob-d1-live-no",
            "status": OrderState.ACKED.value,
            "created_at": recent_created_at,
            "lead_hours": 24,
            "size_usd": 20.0,
            "execution_algo": "passive_limit",
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
            patch.object(oms, "_get_current_edge", new=AsyncMock(return_value=float("nan"))),
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["cancelled"] == 1
        mock_cancel.assert_awaited_once()
        assert mock_cancel.call_args[0][1] == "edge_unavailable_live_no"

    @pytest.mark.asyncio
    async def test_live_d1_no_revalidation_cancels_when_order_price_missing(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        recent_created_at = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        order = {
            "id": 338,
            "city": "Istanbul",
            "market_date": "2099-01-03",
            "bucket": "12°C",
            "side": "NO",
            "price": None,
            "edge": 0.22,
            "clob_order_id": "clob-d1-live-no",
            "status": OrderState.ACKED.value,
            "created_at": recent_created_at,
            "lead_hours": 24,
            "size_usd": 20.0,
            "execution_algo": "passive_limit",
        }

        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_cancel_order", new=AsyncMock(return_value=True)) as mock_cancel,
            patch.object(oms, "_get_current_edge", new=AsyncMock()) as mock_edge,
        ):
            stats = await oms.revalidate_open_orders()

        assert stats["cancelled"] == 1
        mock_cancel.assert_awaited_once()
        assert mock_cancel.call_args[0][1] == "price_unavailable_live_no"
        mock_edge.assert_not_awaited()

    def test_live_buy_rejects_d2_when_disabled(self, monkeypatch):
        """D2 can still fail closed through the explicit rollout toggle."""
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", False)
        oms = OMS(exchange=MagicMock(), mode="live")

        signal = {
            "signal_id": 220,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_d2_disabled",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": -0.09,
            "signal_source": "ols",
            "lead_hours": 48,
        }

        assert (
            oms._live_buy_policy_reject_reason(signal) == v2cfg.V2_D2_NO_LIVE_DISABLED_REJECT_REASON
        )

    def test_live_buy_rejects_lead_specific_off_roster_city(self):
        """A city can be live for D1 but still blocked for D2, and vice versa."""
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        d2_dallas = {
            "signal_id": 221,
            "city": "Dallas",
            "market_date": "2099-01-03",
            "bucket": "test_d2_off_roster",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": -0.09,
            "signal_source": "ols",
            "lead_hours": 48,
        }
        d1_buenos_aires = {**d2_dallas, "city": "Buenos Aires", "lead_hours": 24}

        assert oms._live_buy_policy_reject_reason(d2_dallas) == v2cfg.V2_D2_NO_CITY_REJECT_REASON
        assert (
            oms._live_buy_policy_reject_reason(d1_buenos_aires) == v2cfg.V2_D1_NO_CITY_REJECT_REASON
        )

    def test_live_buy_rejects_no_85c_plus_for_d1_and_d2(self):
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        policy_reject_reason = getattr(oms, "_live_buy_policy_reject_reason")
        d1_signal = {
            "signal_id": 222,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": "test_85c_plus_d1",
            "side": "NO",
            "price": 0.88,
            "size_usd": 20.0,
            "edge": 0.20,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
        }
        d2_signal = {
            **d1_signal,
            "signal_id": 223,
            "city": "Buenos Aires",
            "lead_hours": 48,
        }

        assert policy_reject_reason(d1_signal) == v2cfg.V2_LIVE_NO_85C_PLUS_REJECT_REASON
        assert policy_reject_reason(d2_signal) == v2cfg.V2_LIVE_NO_85C_PLUS_REJECT_REASON

    def test_live_buy_rejects_d2_below_tightened_min_edge(self):
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        policy_reject_reason = getattr(oms, "_live_buy_policy_reject_reason")
        signal = {
            "signal_id": 224,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_d2_low_edge",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "lead_hours": 48,
        }

        assert policy_reject_reason(signal) == v2cfg.V2_D2_NO_EDGE_REJECT_REASON

    def test_d2_ols_xgb_confirmation_gate_is_config_controlled(self, monkeypatch):
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        policy_reject_reason = getattr(oms, "_live_buy_policy_reject_reason")
        signal = {
            "signal_id": 225,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_d2_xgb_confirm",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.11,
            "signal_source": "ols",
            "lead_hours": 48,
        }

        monkeypatch.setattr(v2cfg, "V2_D2_NO_REQUIRE_XGB_CONFIRM", False)
        assert policy_reject_reason(signal) is None

        monkeypatch.setattr(v2cfg, "V2_D2_NO_REQUIRE_XGB_CONFIRM", True)
        assert policy_reject_reason(signal) == v2cfg.V2_D2_OLS_XGB_CONFIRMATION_REJECT_REASON

    def test_d2_xgb_live_buy_is_rejected_even_when_pilot_enabled(self, monkeypatch):
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_PILOT_ENABLED", True)
        oms = OMS(exchange=MagicMock(), mode="live")
        signal = {
            "signal_id": 226,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_d2_xgb_reject",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.11,
            "signal_source": "xgb",
            "lead_hours": 48,
        }

        assert oms._live_buy_policy_reject_reason(signal) == v2cfg.V2_XGB_D2_LIVE_REJECT_REASON

    def test_live_buy_missing_price_or_edge_fails_closed(self):
        from unittest.mock import MagicMock

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        policy_reject_reason = getattr(oms, "_live_buy_policy_reject_reason")
        base_signal = {
            "signal_id": 226,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_missing_live_policy_inputs",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.11,
            "signal_source": "ols",
            "lead_hours": 48,
        }

        assert (
            policy_reject_reason({**base_signal, "price": None})
            == v2cfg.V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
        )
        assert (
            policy_reject_reason({**base_signal, "price": float("nan")})
            == v2cfg.V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
        )
        assert (
            policy_reject_reason({**base_signal, "price": float("inf")})
            == v2cfg.V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
        )
        assert (
            policy_reject_reason({**base_signal, "edge": None})
            == v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
        )
        assert (
            policy_reject_reason({**base_signal, "edge": float("nan")})
            == v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
        )
        assert (
            policy_reject_reason({**base_signal, "edge": float("-inf")})
            == v2cfg.V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
        )

    def test_live_missing_price_rejection_records_safe_audit_price(self):
        import asyncio
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        signal = {
            "signal_id": 227,
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_missing_price_audit",
            "side": "NO",
            "price": None,
            "size_usd": 20.0,
            "edge": 0.11,
            "signal_source": "ols",
            "lead_hours": 48,
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=227) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
        assert rejected["price"] == 0.0

    def test_live_duplicate_check_failure_fails_closed(self):
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        signal = {
            "city": "Buenos Aires",
            "market_date": "2099-01-03",
            "bucket": "test_dedup_error",
            "side": "NO",
            "price": 0.60,
            "lead_hours": 48,
        }

        with patch("v2.oms.get_conn", side_effect=RuntimeError("db unavailable")):
            assert oms._is_duplicate(signal) is True

        assert signal["_oms_skip_reason"] == "dedup_check_failed"

    def test_ols_live_no_requires_xgb_confirmation(self):
        """NR-3: OLS D-1 NO fails closed when same-key XGB confirmation is missing."""
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 212,
            "city": "Seattle",
            "market_date": "2099-01-02",
            "bucket": f"test_ols_xgb_missing_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_ols_xgb_missing",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4212) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_OLS_XGB_CONFIRMATION_REJECT_REASON

    def test_probation_city_live_buy_requires_readiness_flag(self, monkeypatch):
        """NR-5: probation cities cannot route live BUYs until readiness is explicit."""
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_LIVE_PROBATION_READY_CITIES", set())
        monkeypatch.setattr(v2cfg, "V2_LIVE_CITIES", set(v2cfg.V2_LIVE_CITIES) | {"Lagos"})
        monkeypatch.setattr(
            v2cfg,
            "V2_D1_NO_LIVE_CITIES",
            set(v2cfg.V2_D1_NO_LIVE_CITIES) | {"Lagos"},
        )
        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 216,
            "city": "Lagos",
            "market_date": "2099-01-02",
            "bucket": f"test_probation_block_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_probation_block",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4216) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_PROBATION_READINESS_REJECT_REASON

    def test_probation_city_readiness_flag_allows_policy_to_continue(self, monkeypatch):
        """NR-5: explicit readiness lets a probation-city NO candidate reach normal gates."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_LIVE_PROBATION_READY_CITIES", {"Lagos"})
        monkeypatch.setattr(v2cfg, "V2_LIVE_CITIES", set(v2cfg.V2_LIVE_CITIES) | {"Lagos"})
        monkeypatch.setattr(
            v2cfg,
            "V2_D1_NO_LIVE_CITIES",
            set(v2cfg.V2_D1_NO_LIVE_CITIES) | {"Lagos"},
        )
        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 217,
            "city": "Lagos",
            "market_date": "2099-01-02",
            "bucket": f"test_probation_ready_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_probation_ready",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=4217) as mock_insert,
                patch.object(
                    oms,
                    "_read_book_depth",
                    new_callable=AsyncMock,
                    return_value={"ask_depth": 0, "bid_depth": 0},
                ),
                patch.object(oms, "_place_live_order", new_callable=AsyncMock),
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is not None
        inserted = mock_insert.call_args.args[0]
        assert inserted["status"] == OrderState.NEW.value
        assert inserted["city"] == "Lagos"

    def test_xgb_live_pilot_disabled_rejects_before_exchange(self):
        """NR-4: XGB live candidates require an explicit pilot toggle."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_PILOT_ENABLED", False)
        try:
            mock_exchange = MagicMock()
            mock_exchange.create_signed_order = MagicMock()
            mock_exchange.post_signed_order = AsyncMock()
            oms = OMS(exchange=mock_exchange, mode="live")

            import asyncio
            import uuid

            signal = {
                "signal_id": 213,
                "city": "Seattle",
                "market_date": "2099-01-02",
                "bucket": f"test_xgb_disabled_{uuid.uuid4().hex[:6]}",
                "side": "NO",
                "price": 0.60,
                "size_usd": 20.0,
                "edge": 0.09,
                "signal_source": "xgb",
                "lead_hours": 24,
                "local_hour": 10,
                "hours_to_peak": 5.0,
                "clob_token_id": "token_xgb_disabled",
            }

            async def _run():
                with patch.object(oms, "_insert_order", return_value=4213) as mock_insert:
                    result = await oms.on_signal(signal)
                return result, mock_insert

            result, mock_insert = asyncio.run(_run())
        finally:
            monkeypatch.undo()

        assert result is None
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_XGB_LIVE_PILOT_REJECT_REASON

    def test_xgb_live_no_70_85c_band_is_rejected(self, monkeypatch):
        """NR-3: XGB D-1 NO in the 70-85c entry band stays out of live."""
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_PILOT_ENABLED", True)
        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 214,
            "city": "Seattle",
            "market_date": "2099-01-02",
            "bucket": f"test_xgb_band_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.75,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "xgb",
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_xgb_band",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4214) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_NO_70_85C_REJECT_REASON

    def test_ols_live_no_70_85c_band_is_rejected(self):
        """NR-6: target PF policy drops the NO 70-85c band for OLS too."""
        from unittest.mock import MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 218,
            "city": "Seattle",
            "market_date": "2099-01-02",
            "bucket": f"test_ols_band_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.75,
            "size_usd": 20.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_ols_band",
        }

        async def _run():
            with patch.object(oms, "_insert_order", return_value=4218) as mock_insert:
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        rejected = mock_insert.call_args.args[0]
        assert rejected["reject_reason"] == v2cfg.V2_LIVE_NO_70_85C_REJECT_REASON

    def test_xgb_live_pilot_applies_size_cap(self, monkeypatch):
        """NR-4: XGB live sizing is capped separately from logged shadow size."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_PILOT_ENABLED", True)
        monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_SIZE_MULTIPLIER", 0.50)
        monkeypatch.setattr(v2cfg, "V2_XGB_LIVE_MAX_SIZE_USD", 7.0)
        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 215,
            "city": "Seattle",
            "market_date": "2099-01-02",
            "bucket": f"test_xgb_cap_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.65,
            "size_usd": 100.0,
            "edge": 0.09,
            "signal_source": "xgb",
            "lead_hours": 24,
            "local_hour": 10,
            "hours_to_peak": 5.0,
            "clob_token_id": "token_xgb_cap",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=4215) as mock_insert,
                patch.object(
                    oms,
                    "_read_book_depth",
                    new_callable=AsyncMock,
                    return_value={"ask_depth": 0, "bid_depth": 0},
                ),
                patch.object(oms, "_place_live_order", new_callable=AsyncMock),
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is not None
        inserted = mock_insert.call_args.args[0]
        assert inserted["size_usd"] == pytest.approx(7.0)
        assert inserted["shares"] == pytest.approx(7.0 / 0.65)

    def test_trade_disabled_persists_rejected_order(self):
        """Live signals blocked by trade_enabled should leave a rejected audit row."""
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 3,
            "city": "Tokyo",
            "market_date": "2099-01-03",
            "bucket": f"test_trade_disabled_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 5.0,
            "edge": 0.11,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 9,
            "hours_to_peak": 6.0,
            "clob_token_id": "token_trade_disabled",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(False, "trade_disabled")),
                patch.object(oms, "_insert_order", return_value=111) as mock_insert,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == "trade_disabled"

    def test_tiny_live_cap_rejects_before_exchange(self):
        """Tiny-live caps should bound the approved live window before CLOB post."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()
        mock_exchange.create_signed_order = MagicMock()
        mock_exchange.post_signed_order = AsyncMock()
        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 31,
            "city": "Tokyo",
            "market_date": "2099-01-03",
            "bucket": f"test_tiny_live_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 12.0,
            "edge": 0.11,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 9,
            "hours_to_peak": 6.0,
            "clob_token_id": "token_tiny_live",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(
                    oms, "_tiny_live_cap_allows", return_value=(False, "tiny_live_cap:orders")
                ),
                patch.object(oms, "_insert_order", return_value=3131) as mock_insert,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == "tiny_live_cap:orders"

    def test_tiny_live_cap_blocks_exit_before_insert(self):
        """Tiny-live caps also cover live SELL exits."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()
        mock_exchange.create_signed_order = MagicMock()
        mock_exchange.post_signed_order = AsyncMock()
        oms = OMS(exchange=mock_exchange, mode="live")
        position = {
            "id": 77,
            "signal_id": 2,
            "city": "Jakarta",
            "market_date": "2099-01-02",
            "bucket": "31°C",
            "side": "YES",
            "shares": 20.0,
            "condition_id": "cond_tiny_exit",
            "clob_token_id": "token_tiny_exit",
            "lead_hours": 24,
        }

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_active_exit_order", return_value=None),
                patch.object(
                    oms, "_tiny_live_cap_allows", return_value=(False, "tiny_live_cap:notional")
                ),
                patch.object(oms, "_insert_order", return_value=7777) as mock_insert,
            ):
                result = await oms.submit_position_exit(
                    position,
                    exit_price=0.50,
                    take_pct=0.75,
                    exit_reason="tp_trailing",
                )
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_insert.assert_not_called()
        mock_exchange.create_signed_order.assert_not_called()
        mock_exchange.post_signed_order.assert_not_called()

    def test_duplicate_signal_persists_rejected_order(self):
        """Live signals blocked by dedup should leave a rejected audit row."""
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 4,
            "city": "Tokyo",
            "market_date": "2099-01-03",
            "bucket": f"test_duplicate_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 5.0,
            "edge": 0.11,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 9,
            "hours_to_peak": 6.0,
            "clob_token_id": "token_duplicate",
            "_oms_skip_reason": "duplicate_order_exists",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=True),
                patch.object(oms, "_insert_order", return_value=222) as mock_insert,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_insert.assert_called_once()
        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == "duplicate_order_exists"


# ── Order Revalidation ─────────────────────────────────────


class TestOrderRevalidation:
    """Revalidation: cancel orders where edge evaporated."""

    def test_ttl_expired_cancels(self):
        """Order older than TTL gets cancelled."""
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=None, mode="dry")

        old_time = (datetime.now(timezone.utc) - timedelta(hours=15)).isoformat()
        orders = [
            {
                "id": 1,
                "city": "NYC",
                "market_date": "2026-04-10",
                "bucket": "56-57",
                "side": "YES",
                "price": 0.05,
                "edge": 0.08,
                "clob_order_id": None,
                "status": "sent",
                "created_at": old_time,
                "lead_hours": 24,
                "size_usd": 5.0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(
                    oms, "_cancel_order", new_callable=AsyncMock, return_value=True
                ) as mock_cancel,
            ):
                stats = await oms.revalidate_open_orders()
            return stats, mock_cancel

        stats, mock_cancel = asyncio.run(_run())
        assert stats["cancelled"] == 1
        assert stats["kept"] == 0
        mock_cancel.assert_called_once()
        assert "ttl_expired" in mock_cancel.call_args[0][1]

    def test_live_d1_yes_lotto_sent_without_clob_id_is_kept(self):
        """Unresolved live D1 YES lotto sent rows cannot be safely CLOB-cancelled."""
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        old_time = (
            datetime.now(timezone.utc) - timedelta(seconds=v2cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S + 60)
        ).isoformat()
        orders = [
            {
                "id": 11,
                "city": "Toronto",
                "market_date": "2099-02-05",
                "bucket": "20°C",
                "side": "YES",
                "price": 0.08,
                "edge": 0.08,
                "clob_order_id": None,
                "status": "sent",
                "created_at": old_time,
                "lead_hours": 18,
                "size_usd": 10.0,
                "execution_algo": "d1_yes_lotto_limit_escalation",
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(
                    oms, "_get_current_edge_context", new_callable=AsyncMock, return_value=None
                ),
                patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=None),
                patch.object(
                    oms, "_cancel_order", new_callable=AsyncMock, return_value=True
                ) as mock_cancel,
            ):
                stats = await oms.revalidate_open_orders()
            return stats, mock_cancel

        stats, mock_cancel = asyncio.run(_run())

        assert stats["kept"] == 1
        assert stats["cancelled"] == 0
        assert stats["errors"] == 0
        mock_cancel.assert_not_called()

    def test_live_d1_yes_lotto_generic_revalidation_skips_escalation_orders(self):
        """Dedicated D1 YES lotto revalidation owns balanced-fill replacements."""
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        old_time = (
            datetime.now(timezone.utc) - timedelta(seconds=v2cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S + 60)
        ).isoformat()
        orders = [
            {
                "id": 12,
                "city": "Toronto",
                "market_date": "2099-02-05",
                "bucket": "21°C",
                "side": "YES",
                "price": 0.07,
                "posted_price": 0.06,
                "edge": 0.12,
                "clob_order_id": "clob-d1-lotto-posted",
                "status": "partial",
                "created_at": old_time,
                "lead_hours": 18,
                "size_usd": 10.0,
                "execution_algo": "d1_yes_lotto_limit_escalation",
                "signal_source": "ols",
                "condition_id": "cond",
                "clob_token_id": "token",
                "attempt_started_at": old_time,
                "repost_count": 0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(
                    oms,
                    "_get_current_edge_context",
                    new_callable=AsyncMock,
                    return_value={"edge": 0.12, "market_price": 0.06, "model_prob": 0.18},
                ),
                patch.object(
                    oms,
                    "_read_book_depth",
                    new_callable=AsyncMock,
                    return_value={"bid": 0.06, "ask": 0.09, "ask_depth": 100, "bid_depth": 100},
                ),
                patch.object(oms, "_get_recorded_cumulative_fill", return_value=25.0),
                patch.object(oms, "_live_buy_policy_reject_reason", return_value=None),
                patch.object(
                    oms, "on_signal", new_callable=AsyncMock, return_value={"id": 13}
                ) as mock_signal,
                patch.object(
                    oms, "_cancel_order", new_callable=AsyncMock, return_value=True
                ) as mock_cancel,
            ):
                stats = await oms.revalidate_open_orders()
            return stats, mock_signal, mock_cancel

        stats, mock_signal, mock_cancel = asyncio.run(_run())

        assert stats["kept"] == 1
        assert stats["reposted"] == 0
        assert stats["cancelled"] == 0
        assert stats["errors"] == 0
        mock_signal.assert_not_awaited()
        mock_cancel.assert_not_called()

    def test_live_d1_yes_lotto_generic_revalidation_does_not_use_stale_fill_state(self):
        """Generic TTL revalidation must not manage D1 YES lotto escalation orders."""
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2 import config as v2cfg
        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")
        old_time = (
            datetime.now(timezone.utc) - timedelta(seconds=v2cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S + 60)
        ).isoformat()
        orders = [
            {
                "id": 12,
                "city": "Toronto",
                "market_date": "2099-02-05",
                "bucket": "21°C",
                "side": "YES",
                "price": 0.07,
                "posted_price": 0.06,
                "posted_shares": 100.0,
                "edge": 0.12,
                "clob_order_id": "clob-d1-lotto-posted",
                "status": "partial",
                "created_at": old_time,
                "lead_hours": 18,
                "size_usd": 10.0,
                "execution_algo": "d1_yes_lotto_limit_escalation",
                "signal_source": "ols",
                "condition_id": "cond",
                "clob_token_id": "token",
                "attempt_started_at": old_time,
                "repost_count": 0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(
                    oms,
                    "_get_current_edge_context",
                    new_callable=AsyncMock,
                    return_value={"edge": 0.12, "market_price": 0.06, "model_prob": 0.18},
                ),
                patch.object(
                    oms,
                    "_read_book_depth",
                    new_callable=AsyncMock,
                    return_value={"bid": 0.06, "ask": 0.09, "ask_depth": 100, "bid_depth": 100},
                ),
                patch.object(oms, "_get_recorded_cumulative_fill", return_value=25.0),
                patch.object(oms, "_live_buy_policy_reject_reason", return_value=None),
                patch.object(
                    oms, "on_signal", new_callable=AsyncMock, return_value={"id": 13}
                ) as mock_signal,
                patch.object(oms, "_cancel_order", new_callable=AsyncMock, return_value=True),
            ):
                stats = await oms.revalidate_open_orders()
            return stats, mock_signal

        stats, mock_signal = asyncio.run(_run())

        assert stats["kept"] == 1
        assert stats["reposted"] == 0
        mock_signal.assert_not_awaited()

    def test_edge_gone_cancels(self):
        """Order with edge < MIN_EDGE gets cancelled."""
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=None, mode="dry")

        now = datetime.now(timezone.utc).isoformat()
        orders = [
            {
                "id": 2,
                "city": "Tokyo",
                "market_date": "2026-04-10",
                "bucket": "20°C",
                "side": "NO",
                "price": 0.75,
                "edge": 0.08,
                "clob_order_id": None,
                "status": "acked",
                "created_at": now,
                "lead_hours": 24,
                "size_usd": 10.0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(
                    oms, "_cancel_order", new_callable=AsyncMock, return_value=True
                ) as mock_cancel,
                patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=0.01),
            ):
                stats = await oms.revalidate_open_orders()
            return stats, mock_cancel

        stats, mock_cancel = asyncio.run(_run())
        assert stats["cancelled"] == 1
        mock_cancel.assert_called_once()
        assert "edge_gone" in mock_cancel.call_args[0][1]

    def test_edge_flipped_cancels(self):
        """Order where edge flipped sign gets cancelled."""
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=None, mode="dry")

        now = datetime.now(timezone.utc).isoformat()
        orders = [
            {
                "id": 3,
                "city": "Shanghai",
                "market_date": "2026-04-10",
                "bucket": "20°C",
                "side": "YES",
                "price": 0.15,
                "edge": 0.06,
                "clob_order_id": None,
                "status": "acked",
                "created_at": now,
                "lead_hours": 24,
                "size_usd": 8.0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(
                    oms, "_cancel_order", new_callable=AsyncMock, return_value=True
                ) as mock_cancel,
                # Edge was +6%, now -3% (flipped)
                patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=-0.03),
            ):
                stats = await oms.revalidate_open_orders()
            return stats, mock_cancel

        stats, mock_cancel = asyncio.run(_run())
        assert stats["cancelled"] == 1
        assert "edge_flipped" in mock_cancel.call_args[0][1]

    def test_valid_order_kept(self):
        """Order with good edge is kept."""
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=None, mode="dry")

        now = datetime.now(timezone.utc).isoformat()
        orders = [
            {
                "id": 4,
                "city": "Istanbul",
                "market_date": "2026-04-10",
                "bucket": "10°C",
                "side": "NO",
                "price": 0.80,
                "edge": 0.10,
                "clob_order_id": None,
                "status": "acked",
                "created_at": now,
                "lead_hours": 24,
                "size_usd": 12.0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                # Edge still 8% — above MIN_EDGE, same direction
                patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=0.08),
            ):
                stats = await oms.revalidate_open_orders()
            return stats

        stats = asyncio.run(_run())
        assert stats["kept"] == 1
        assert stats["cancelled"] == 0

    def test_cancel_failure_counts_error_not_cancelled(self):
        """Failed live CLOB cancel should not over-report a successful cancellation."""
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=None, mode="live")

        now = datetime.now(timezone.utc).isoformat()
        orders = [
            {
                "id": 5,
                "city": "Istanbul",
                "market_date": "2026-04-10",
                "bucket": "10°C",
                "side": "NO",
                "price": 0.80,
                "edge": 0.10,
                "clob_order_id": "clob-cancel-fails",
                "status": "acked",
                "created_at": now,
                "lead_hours": 24,
                "size_usd": 12.0,
            }
        ]

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
                patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=0.01),
                patch.object(oms, "_cancel_order", new_callable=AsyncMock, return_value=False),
            ):
                return await oms.revalidate_open_orders()

        stats = asyncio.run(_run())
        assert stats["cancelled"] == 0
        assert stats["errors"] == 1

    def test_update_order_status_sets_filled_terminal_reason(self):
        import sqlite3
        from unittest.mock import patch

        from v2.oms import OMS

        raw = sqlite3.connect(":memory:")

        class _ConnProxy:
            def execute(self, *args, **kwargs):
                return raw.execute(*args, **kwargs)

            def commit(self):
                return raw.commit()

            def close(self):
                pass

        with patch("v2.oms.get_conn", lambda name="trading": _ConnProxy()):
            oms = OMS(mode="live")
            raw.execute(
                "INSERT INTO v2_orders ("
                "id, ts, city, market_date, bucket, side, price, size_usd, status, mode, "
                "created_at, updated_at"
                ") VALUES ("
                "44, '2099-02-04T12:00:00+00:00', 'Toronto', '2099-02-05', "
                "'21°C', 'YES', 0.04, 10.0, 'acked', 'live', "
                "'2099-02-04T12:00:00+00:00', '2099-02-04T12:00:00+00:00'"
                ")"
            )
            raw.commit()

            oms._update_order_status(44, OrderState.FILLED)

        status, terminal_reason = raw.execute(
            "SELECT status, terminal_reason FROM v2_orders WHERE id = 44"
        ).fetchone()
        raw.close()

        assert status == "filled"
        assert terminal_reason == "filled"

    def test_no_orders_noop(self):
        """No open orders → zero stats."""
        from unittest.mock import patch

        from v2.oms import OMS

        oms = OMS(exchange=None, mode="dry")

        import asyncio

        async def _run():
            with patch.object(oms, "_get_open_unfilled_orders", return_value=[]):
                return await oms.revalidate_open_orders()

        stats = asyncio.run(_run())
        assert stats["checked"] == 0
        assert stats["cancelled"] == 0


class TestMinimumOrderHandling:
    """OMS should reject undersized orders before they hit the exchange."""

    def test_rejects_post_risk_gate_subminimum_before_exchange(self):
        """Risk-gate downsizing below 5 shares should reject locally."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock()

        mock_risk_gate = MagicMock()
        mock_risk_gate.check.return_value = (True, "", 0.25)

        oms = OMS(exchange=mock_exchange, mode="live", risk_gate=mock_risk_gate)

        import asyncio
        import uuid

        signal = {
            "signal_id": 101,
            "city": "Seattle",
            "market_date": "2099-01-03",
            "bucket": f"test_min_reject_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 10.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 12,
            "hours_to_peak": 18.0,
            "clob_token_id": "token_min_reject",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=321) as mock_insert,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_exchange.place_order.assert_not_called()
        mock_insert.assert_called_once()

        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == "below_min_shares"
        assert rejected["shares"] == pytest.approx(2.50 / 0.60)
        assert rejected["size_usd"] == pytest.approx(2.50)

    def test_allows_exact_min_shares_boundary(self):
        """Exactly 5 shares after all sizing should still place the order."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_risk_gate = MagicMock()
        mock_risk_gate.check.return_value = (True, "", 0.50)

        oms = OMS(exchange=None, mode="dry", risk_gate=mock_risk_gate)

        import asyncio
        import uuid

        signal = {
            "signal_id": 102,
            "city": "Tokyo",
            "market_date": "2099-01-04",
            "bucket": f"test_min_pass_{uuid.uuid4().hex[:6]}",
            "side": "YES",
            "price": 0.80,
            "size_usd": 8.0,
            "edge": 0.08,
            "signal_source": "xgb",
            "lead_hours": 0,
            "local_hour": 10,
            "hours_to_peak": 5.0,
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=999),
                patch.object(oms, "_simulate_dry_fill", new_callable=AsyncMock) as mock_fill,
            ):
                result = await oms.on_signal(signal)
            return result, mock_fill

        result, mock_fill = asyncio.run(_run())

        assert result is not None
        assert result["shares"] == pytest.approx(5.0)
        mock_fill.assert_awaited_once()

    def test_uses_signal_min_order_size_override(self):
        """If a market-specific minimum is provided, OMS should honor it."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock()

        oms = OMS(exchange=mock_exchange, mode="live")

        import asyncio
        import uuid

        signal = {
            "signal_id": 103,
            "city": "Seattle",
            "market_date": "2099-01-05",
            "bucket": f"test_min_override_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.60,
            "size_usd": 5.40,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 11,
            "hours_to_peak": 17.0,
            "clob_token_id": "token_min_override",
            "min_order_size": "10",
        }

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=654) as mock_insert,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert

        result, mock_insert = asyncio.run(_run())

        assert result is None
        mock_exchange.place_order.assert_not_called()

        rejected = mock_insert.call_args.args[0]
        assert rejected["status"] == OrderState.REJECTED.value
        assert rejected["reject_reason"] == "below_min_shares"
        assert rejected["shares"] == pytest.approx(9.0)


class TestRepriceRaceCondition:
    """H11: CLOB cancel must succeed before replacement order is created."""

    def _make_reprice_signal(self):
        import uuid

        return {
            "signal_id": 200,
            "city": "Seattle",
            "market_date": "2099-02-01",
            "bucket": f"test_reprice_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.65,
            "size_usd": 12.0,
            "edge": 0.09,
            "signal_source": "ols",
            "xgb_confirmed": 1,
            "xgb_disagree": 0,
            "lead_hours": 24,
            "local_hour": 14,
            "hours_to_peak": 1.0,
            "clob_token_id": "token_reprice_test",
            # Reprice flags (set by _is_duplicate when price changed >1%)
            "_reprice_cancel_clob_id": "old_clob_order_abc123",
            "_reprice_cancel_db_id": 42,
        }

    def test_cancel_success_places_new_order(self):
        """Verified CLOB cancel → new order placed on CLOB."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()
        mock_exchange.place_order = AsyncMock(return_value={"orderID": "new_123"})

        oms = OMS(exchange=mock_exchange, mode="live")
        signal = self._make_reprice_signal()

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=999) as mock_insert,
                patch.object(
                    oms,
                    "_cancel_live_clob_order_verified",
                    new_callable=AsyncMock,
                    return_value="cancelled",
                ) as mock_cancel_clob,
                patch.object(
                    oms,
                    "_read_book_depth",
                    new_callable=AsyncMock,
                    return_value={"ask_depth": 100, "bid_depth": 100},
                ),
                patch.object(oms, "_place_live_order", new_callable=AsyncMock) as mock_place,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert, mock_cancel_clob, mock_place

        result, mock_insert, mock_cancel_clob, mock_place = asyncio.run(_run())

        # New order was created
        assert result is not None
        assert result["id"] == 999
        mock_insert.assert_called_once()

        # Replacement order was placed on CLOB
        mock_place.assert_awaited_once()

        mock_cancel_clob.assert_awaited_once_with(
            order_id=42,
            clob_oid="old_clob_order_abc123",
            reason="reprice",
        )

    def test_cancel_failure_aborts_reprice(self):
        """Verified CLOB cancel failure → no new order, implicit retry."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()

        oms = OMS(exchange=mock_exchange, mode="live")
        signal = self._make_reprice_signal()

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=999) as mock_insert,
                patch.object(
                    oms,
                    "_cancel_live_clob_order_verified",
                    new_callable=AsyncMock,
                    return_value="kept",
                ) as mock_cancel_clob,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert, mock_cancel_clob

        result, mock_insert, mock_cancel_clob = asyncio.run(_run())

        # No new order created
        assert result is None
        mock_insert.assert_not_called()

        mock_cancel_clob.assert_awaited_once()

    def test_cancel_exception_aborts_reprice(self):
        """Verified CLOB cancel error → no new order."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_exchange = MagicMock()

        oms = OMS(exchange=mock_exchange, mode="live")
        signal = self._make_reprice_signal()

        import asyncio

        async def _run():
            with (
                patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
                patch.object(oms, "_is_duplicate", return_value=False),
                patch.object(oms, "_insert_order", return_value=999) as mock_insert,
                patch.object(
                    oms,
                    "_cancel_live_clob_order_verified",
                    new_callable=AsyncMock,
                    return_value="error",
                ) as mock_cancel_clob,
            ):
                result = await oms.on_signal(signal)
            return result, mock_insert, mock_cancel_clob

        result, mock_insert, mock_cancel_clob = asyncio.run(_run())

        # No new order created
        assert result is None
        mock_insert.assert_not_called()

        mock_cancel_clob.assert_awaited_once()

    def test_sent_without_clob_id_blocks_reprice(self):
        """Sent order with no clob_order_id yet → dedup blocks, no reprice attempted."""
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        import uuid

        signal = {
            "city": "Istanbul",
            "market_date": "2099-02-02",
            "bucket": f"test_sent_noid_{uuid.uuid4().hex[:6]}",
            "side": "NO",
            "price": 0.80,
        }

        # Simulate _is_duplicate finding a 'sent' row with NULL clob_order_id
        # row = (id, price, clob_order_id, status)
        sent_row_no_id = (50, 0.70, None, "sent")

        def _run():
            with patch("v2.oms.get_conn") as mock_conn:
                mock_db = MagicMock()
                mock_conn.return_value = mock_db
                # First query (same-side dedup) returns sent row without CLOB ID
                mock_db.execute.return_value.fetchone.return_value = sent_row_no_id
                result = oms._is_duplicate(signal)
            return result, signal

        result, signal = _run()

        # Dedup blocks — sent without ID is not repriceable
        assert result is True
        # No reprice flags set
        assert "_reprice_cancel_clob_id" not in signal
        assert "_reprice_cancel_db_id" not in signal

    def test_cross_lead_same_key_blocks_reprice(self):
        """Different lead_hours on same key should stay blocked for same-key cap check."""
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        signal = {
            "city": "Istanbul",
            "market_date": "2099-02-03",
            "bucket": "test_cross_lead_1",
            "side": "NO",
            "price": 0.70,
            "lead_hours": 24,
        }

        # Same key exists at lead 48, price drift is >1%, but lead mismatch must block.
        # row = (id, price, clob_order_id, status, lead_hours)
        cross_lead_row = (81, 0.60, "old_clob_order_48", "acked", 48)

        def _run():
            with patch("v2.oms.get_conn") as mock_conn:
                mock_db = MagicMock()
                mock_conn.return_value = mock_db
                mock_db.execute.return_value.fetchone.return_value = cross_lead_row
                result = oms._is_duplicate(signal)
            return result, signal

        result, signal = _run()

        assert result is True
        assert signal.get("_oms_skip_reason") == "same_key_exposure_cap"
        assert "_reprice_cancel_clob_id" not in signal
        assert "_reprice_cancel_db_id" not in signal

    def test_same_lead_reprice_keeps_fast_path(self):
        """Same lead with >1% price drift should enter reprice path."""
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        oms = OMS(exchange=MagicMock(), mode="live")

        signal = {
            "city": "Istanbul",
            "market_date": "2099-02-03",
            "bucket": "test_same_lead_1",
            "side": "NO",
            "price": 0.70,
            "lead_hours": 24,
        }

        # Same key and same lead_hours with >1% price drift should be repathed.
        # row = (id, price, clob_order_id, status, lead_hours)
        same_lead_row = (82, 0.60, "old_clob_order_24", "acked", 24)

        def _run():
            with patch("v2.oms.get_conn") as mock_conn:
                mock_db = MagicMock()
                mock_conn.return_value = mock_db
                mock_db.execute.return_value.fetchone.return_value = same_lead_row
                result = oms._is_duplicate(signal)
            return result, signal

        result, signal = _run()

        assert result is False
        assert signal["_reprice_cancel_clob_id"] == "old_clob_order_24"
        assert signal["_reprice_cancel_db_id"] == 82

    def test_same_lead_partial_with_clob_id_allows_reprice(self):
        """D1 YES lotto replacement can reprice a partial live order."""
        import sqlite3
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        conn = sqlite3.connect(":memory:")
        conn.execute(
            """CREATE TABLE v2_orders (
                id INTEGER PRIMARY KEY,
                city TEXT,
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                mode TEXT,
                status TEXT,
                price REAL,
                posted_price REAL,
                clob_order_id TEXT,
                lead_hours INTEGER
            )"""
        )
        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY,
                order_id INTEGER,
                status TEXT
            )"""
        )
        conn.execute(
            """INSERT INTO v2_orders (
                id, city, market_date, bucket, side, mode, status,
                price, posted_price, clob_order_id, lead_hours
            ) VALUES (
                91, 'Istanbul', '2099-02-04', 'test_partial_reprice',
                'YES', 'live', 'partial', 0.04, NULL, 'old_partial_clob_24', 18
            )"""
        )
        conn.commit()

        oms = OMS(exchange=MagicMock(), mode="live")
        signal = {
            "city": "Istanbul",
            "market_date": "2099-02-04",
            "bucket": "test_partial_reprice",
            "side": "YES",
            "price": 0.06,
            "edge": 0.08,
            "lead_hours": 18,
            "signal_source": "ols",
            "_execution_algo_hint": "d1_yes_lotto_limit_escalation",
        }

        with patch("v2.oms.get_conn", return_value=conn):
            result = oms._is_duplicate(signal)

        assert result is False
        assert signal["_reprice_cancel_clob_id"] == "old_partial_clob_24"
        assert signal["_reprice_cancel_db_id"] == 91

    def test_same_lead_partial_no_still_blocks_reprice(self):
        """Partial NO rows are outside D1 YES lotto balanced-fill scope."""
        import sqlite3
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        conn = sqlite3.connect(":memory:")
        conn.execute(
            """CREATE TABLE v2_orders (
                id INTEGER PRIMARY KEY,
                city TEXT,
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                mode TEXT,
                status TEXT,
                price REAL,
                posted_price REAL,
                clob_order_id TEXT,
                lead_hours INTEGER
            )"""
        )
        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY,
                order_id INTEGER,
                status TEXT
            )"""
        )
        conn.execute(
            """INSERT INTO v2_orders (
                id, city, market_date, bucket, side, mode, status,
                price, posted_price, clob_order_id, lead_hours
            ) VALUES (
                93, 'Istanbul', '2099-02-04', 'test_partial_no_reprice',
                'NO', 'live', 'partial', 0.04, NULL, 'old_no_partial_clob_24', 24
            )"""
        )
        conn.commit()

        oms = OMS(exchange=MagicMock(), mode="live")
        signal = {
            "city": "Istanbul",
            "market_date": "2099-02-04",
            "bucket": "test_partial_no_reprice",
            "side": "NO",
            "price": 0.06,
            "lead_hours": 24,
        }

        with patch("v2.oms.get_conn", return_value=conn):
            result = oms._is_duplicate(signal)

        assert result is True
        assert signal["_oms_skip_reason"] == "duplicate_order_exists"
        assert "_reprice_cancel_clob_id" not in signal
        assert "_reprice_cancel_db_id" not in signal

    def test_same_lead_reprice_uses_posted_price_not_original_signal_price(self):
        """Reprice compares against actual posted price, not stale signal price."""
        import sqlite3
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        conn = sqlite3.connect(":memory:")
        conn.execute(
            """CREATE TABLE v2_orders (
                id INTEGER PRIMARY KEY,
                city TEXT,
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                mode TEXT,
                status TEXT,
                price REAL,
                posted_price REAL,
                clob_order_id TEXT,
                lead_hours INTEGER
            )"""
        )
        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY,
                order_id INTEGER,
                status TEXT
            )"""
        )
        conn.execute(
            """INSERT INTO v2_orders (
                id, city, market_date, bucket, side, mode, status,
                price, posted_price, clob_order_id, lead_hours
            ) VALUES (
                92, 'Toronto', '2099-02-04', 'test_posted_reprice',
                'YES', 'live', 'partial', 0.07, 0.06, 'old_posted_clob_24', 24
            )"""
        )
        conn.commit()

        oms = OMS(exchange=MagicMock(), mode="live")
        signal = {
            "city": "Toronto",
            "market_date": "2099-02-04",
            "bucket": "test_posted_reprice",
            "side": "YES",
            "price": 0.07,
            "edge": 0.08,
            "lead_hours": 24,
            "signal_source": "ols",
            "_execution_algo_hint": "d1_yes_lotto_limit_escalation",
        }

        with patch("v2.oms.get_conn", return_value=conn):
            result = oms._is_duplicate(signal)

        assert result is False
        assert signal["_reprice_cancel_clob_id"] == "old_posted_clob_24"
        assert signal["_reprice_cancel_db_id"] == 92


# ── Story 9: Hash validation gate ────────────────────────────────────


class TestHashValidation:
    """Story 9 Chunk 3: rollout validation gate + mismatch disable."""

    def _make_oms(self):
        from unittest.mock import patch

        from v2.oms import OMS

        with patch("v2.oms.get_bool", return_value=False):
            return OMS(mode="live")

    def test_mismatch_then_match_never_reports_complete(self):
        """Once disabled by mismatch, subsequent matches must not log PASS or COMPLETE."""
        from unittest.mock import patch

        oms = self._make_oms()

        with patch("v2.oms.set_bool", return_value=True):
            # One match, then mismatch
            oms._validate_order_hash("0xaaa", "0xaaa", 1)
            assert oms._hash_validated_count == 1
            assert oms.hash_recovery_enabled is True

            oms._validate_order_hash("0xbbb", "0xccc", 2)  # mismatch
            assert oms.hash_recovery_enabled is False
            assert oms._hash_mismatch_count == 1

            # Five more matches — count must NOT increment, recovery stays disabled
            for i in range(5):
                oms._validate_order_hash(f"0x{i}", f"0x{i}", 10 + i)

        assert oms._hash_validated_count == 1, (
            f"Validated count should stay frozen at 1, got {oms._hash_validated_count}"
        )
        assert oms.hash_recovery_enabled is False

    def test_match_to_threshold_reports_complete_only_while_enabled(self):
        """COMPLETE is only reachable when all N validations pass without mismatch."""
        from v2 import config as v2cfg

        oms = self._make_oms()

        # Validate exactly N matches — should reach COMPLETE
        for i in range(v2cfg.HASH_VALIDATION_COUNT):
            oms._validate_order_hash(f"0x{i:04x}", f"0x{i:04x}", i)

        assert oms._hash_validated_count == v2cfg.HASH_VALIDATION_COUNT
        assert oms.hash_recovery_enabled is True

        # One more match after threshold — no state change, still enabled
        oms._validate_order_hash("0xextra", "0xextra", 999)
        assert oms._hash_validated_count == v2cfg.HASH_VALIDATION_COUNT + 1
        assert oms.hash_recovery_enabled is True

    def test_mismatch_persists_disable_across_restart(self, tmp_path):
        """Story 9: mismatch disable must survive OMS restart."""
        import sqlite3
        from unittest.mock import patch

        from v2.oms import OMS

        db_path = str(tmp_path / "hash_runtime_state.db")

        def _conn(*args, **kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                oms = OMS(mode="live")
                oms._validate_order_hash("0xabc", "0xdef", 77)

        conn = _conn()
        row = conn.execute(
            "SELECT value FROM v2_runtime_state WHERE key = 'hash_recovery_disabled'"
        ).fetchone()
        conn.close()

        assert row == ("1",)

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                restarted = OMS(mode="live")

        assert restarted.hash_recovery_enabled is False


class TestLiveOrderSkipHandling:
    @pytest.mark.asyncio
    async def test_passive_skip_reason_rejects_before_order_create(self):
        """Passive algo skip should reject locally without attempting order creation."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS, OrderState

        class DummyPassiveAlgo:
            name = "passive_limit"

            async def execute(self, exchange, order, bid, ask, book_depth=0):
                return {
                    "algo": self.name,
                    "target_price": 0,
                    "chunks": 0,
                    "skipped": True,
                    "skip_reason": "bid_queue_depth $600 > $500",
                    "clob_response": None,
                }

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        exchange = MagicMock()
        exchange.create_signed_order = MagicMock()
        exchange.post_signed_order = AsyncMock()

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=exchange)

        order = {
            "id": 901,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "price": 0.40,
            "size_usd": 10.0,
            "clob_token_id": "token-901",
            "bid": 0.10,
            "ask": 0.50,
            "status": OrderState.NEW.value,
        }

        with patch("v2.execution.select_algo", return_value=DummyPassiveAlgo()):
            with (
                patch.object(oms, "_update_order_status") as mock_update_status,
                patch.object(oms, "_mark_order_rejected") as mock_mark_rejected,
            ):
                await oms._place_live_order(order)

        exchange.create_signed_order.assert_not_called()
        exchange.post_signed_order.assert_not_called()
        mock_update_status.assert_any_call(order["id"], OrderState.SENT)
        mock_mark_rejected.assert_called_once()
        rejected_id, rejected_reason = mock_mark_rejected.call_args[0]
        assert rejected_id == order["id"]
        assert "algo_skip" in rejected_reason
        assert order["status"] == OrderState.REJECTED.value


class TestPrePostOrderIdentity:
    def test_schema_includes_posted_identity_columns(self, tmp_path):
        """U12 Chunk 1: OMS schema should expose posted identity fields on new DBs."""
        import sqlite3
        from unittest.mock import patch

        from v2.oms import OMS

        db_path = str(tmp_path / "u12_pre_post_identity.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                OMS(mode="live")

        conn = _conn()
        cols = {row[1] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}
        conn.close()

        assert "order_hash" in cols
        assert "posted_price" in cols
        assert "posted_shares" in cols
        assert "execution_algo" in cols

    @pytest.mark.asyncio
    async def test_single_order_path_persists_identity_before_post(self):
        """U12 Chunk 1: persist exact posted price/shares before the first CLOB post."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        class DummyPassiveAlgo:
            name = "passive_limit"

            async def execute(self, exchange, order, bid, ask, book_depth=0):
                del exchange, order, bid, ask, book_depth
                return {
                    "algo": self.name,
                    "target_price": 0.41,
                    "chunks": 1,
                    "clob_response": None,
                }

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        exchange = MagicMock()
        exchange.create_signed_order = MagicMock(
            return_value={
                "signed_order": object(),
                "order_hash": "0xprepost123",
                "rounded_price": 0.41,
                "shares": 24.3902439024,
            }
        )
        events = []

        async def _post_signed_order(*args, **kwargs):
            events.append(("post", kwargs["price"], kwargs["size"]))
            return {"orderID": "clob-123"}

        exchange.post_signed_order = AsyncMock(side_effect=_post_signed_order)

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=exchange)

        order = {
            "id": 902,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "price": 0.40,
            "size_usd": 10.0,
            "clob_token_id": "token-902",
            "bid": 0.10,
            "ask": 0.50,
            "status": OrderState.NEW.value,
        }

        def _persist(order_id, order_hash, posted_price, posted_shares):
            events.append(("persist", order_id, order_hash, posted_price, posted_shares))
            return True

        with patch("v2.execution.select_algo", return_value=DummyPassiveAlgo()):
            with (
                patch.object(
                    oms,
                    "_persist_pre_post_order_identity",
                    side_effect=_persist,
                ) as mock_persist,
                patch.object(oms, "_update_order_status"),
                patch.object(oms, "_update_order_acked"),
                patch.object(oms, "_validate_order_hash"),
            ):
                await oms._place_live_order(order)

        mock_persist.assert_called_once_with(902, "0xprepost123", 0.41, 24.3902439024)
        assert events[0][0] == "persist"
        assert events[1][0] == "post"
        assert order["order_hash"] == "0xprepost123"
        assert order["posted_price"] == pytest.approx(0.41)
        assert order["posted_shares"] == pytest.approx(24.3902439024)

    @pytest.mark.asyncio
    async def test_single_order_path_rejects_when_identity_persist_fails(self):
        """U12: do not post a live order if restart recovery identity was not persisted."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        class DummyPassiveAlgo:
            name = "passive_limit"

            async def execute(self, exchange, order, bid, ask, book_depth=0):
                del exchange, order, bid, ask, book_depth
                return {
                    "algo": self.name,
                    "target_price": 0.41,
                    "chunks": 1,
                    "clob_response": None,
                }

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        exchange = MagicMock()
        exchange.create_signed_order = MagicMock(
            return_value={
                "signed_order": object(),
                "order_hash": "0xprepost124",
                "rounded_price": 0.41,
                "shares": 24.3902439024,
            }
        )
        exchange.post_signed_order = AsyncMock()

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=exchange)

        order = {
            "id": 903,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "price": 0.40,
            "size_usd": 10.0,
            "clob_token_id": "token-903",
            "bid": 0.10,
            "ask": 0.50,
            "status": OrderState.NEW.value,
        }

        with patch("v2.execution.select_algo", return_value=DummyPassiveAlgo()):
            with (
                patch.object(
                    oms,
                    "_persist_pre_post_order_identity",
                    return_value=False,
                ) as mock_persist,
                patch.object(oms, "_update_order_status") as mock_update_status,
                patch.object(oms, "_mark_order_rejected") as mock_mark_rejected,
                patch.object(oms, "_update_order_acked"),
                patch.object(oms, "_validate_order_hash"),
            ):
                await oms._place_live_order(order)

        mock_persist.assert_called_once_with(903, "0xprepost124", 0.41, 24.3902439024)
        exchange.post_signed_order.assert_not_awaited()
        mock_update_status.assert_any_call(903, OrderState.SENT)
        mock_mark_rejected.assert_called_once_with(903, "persist_identity_failed")
        assert order["status"] == OrderState.REJECTED.value
        assert "order_hash" not in order
        assert "posted_price" not in order
        assert "posted_shares" not in order

    @pytest.mark.asyncio
    async def test_single_order_path_rejects_missing_order_hash_before_post(self):
        """Live single-order BUYs need a pre-post hash for restart recovery."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        class DummyPassiveAlgo:
            name = "passive_limit"

            async def execute(self, exchange, order, bid, ask, book_depth=0):
                del exchange, order, bid, ask, book_depth
                return {
                    "algo": self.name,
                    "target_price": 0.41,
                    "chunks": 1,
                    "clob_response": None,
                }

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        exchange = MagicMock()
        exchange.create_signed_order = MagicMock(
            return_value={
                "signed_order": object(),
                "order_hash": None,
                "rounded_price": 0.41,
                "shares": 24.3902439024,
            }
        )
        exchange.post_signed_order = AsyncMock()

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=exchange)

        order = {
            "id": 904,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "price": 0.40,
            "size_usd": 10.0,
            "clob_token_id": "token-904",
            "bid": 0.10,
            "ask": 0.50,
            "status": OrderState.NEW.value,
        }

        with patch("v2.execution.select_algo", return_value=DummyPassiveAlgo()):
            with (
                patch.object(oms, "_persist_pre_post_order_identity") as mock_persist,
                patch.object(oms, "_update_order_status") as mock_update_status,
                patch.object(oms, "_mark_order_rejected") as mock_mark_rejected,
                patch.object(oms, "_update_order_acked"),
                patch.object(oms, "_validate_order_hash"),
            ):
                await oms._place_live_order(order)

        mock_persist.assert_not_called()
        exchange.post_signed_order.assert_not_awaited()
        mock_update_status.assert_any_call(904, OrderState.SENT)
        mock_mark_rejected.assert_called_once_with(904, "missing_order_hash")
        assert order["status"] == OrderState.REJECTED.value
        assert "order_hash" not in order


class TestTrackedExitOrders:
    @pytest.mark.asyncio
    async def test_submit_position_exit_creates_tracked_sell_order(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 77,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "shares": 100.0,
            "clob_token_id": "token-77",
            "d0_xgb_strategy_label": "d0_xgb_yes_lotto_convex_small",
            "d0_xgb_strategy_reasons": "yes_lotto",
            "d0_xgb_size_multiplier": 0.5,
            "d0_xgb_router_version": "v1_2026_05_29",
            "d0_xgb_pre_router_size_usd": 10.0,
            "d0_xgb_post_router_size_usd": 5.0,
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order", return_value=123) as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(position, exit_price=0.80, take_pct=0.75)
            await asyncio.sleep(0.01)

        assert result is not None
        assert result["id"] == 123
        inserted = mock_insert.call_args.args[0]
        assert inserted["order_action"] == "SELL"
        assert inserted["source_position_id"] == 77
        assert inserted["exit_reason"] == "tp_trailing"
        assert inserted["side"] == "YES"
        assert inserted["shares"] == pytest.approx(75.0)
        assert inserted["size_usd"] == pytest.approx(60.0)
        assert inserted["d0_xgb_strategy_label"] == "d0_xgb_yes_lotto_convex_small"
        assert inserted["d0_xgb_strategy_reasons"] == "yes_lotto"
        assert inserted["d0_xgb_size_multiplier"] == pytest.approx(0.5)
        assert inserted["d0_xgb_router_version"] == "v1_2026_05_29"
        assert inserted["d0_xgb_pre_router_size_usd"] == pytest.approx(10.0)
        assert inserted["d0_xgb_post_router_size_usd"] == pytest.approx(5.0)
        mock_place.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_submit_position_exit_copies_d0_xgb_router_metadata_from_entry_order(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            d0_xgb_strategy_label TEXT,
            d0_xgb_strategy_reasons TEXT,
            d0_xgb_size_multiplier REAL,
            d0_xgb_max_position_usd REAL,
            d0_xgb_router_version TEXT,
            d0_xgb_pre_router_size_usd REAL,
            d0_xgb_post_router_size_usd REAL
        )"""
        )
        db.execute(
            """INSERT INTO v2_orders (
            id, d0_xgb_strategy_label, d0_xgb_strategy_reasons,
            d0_xgb_size_multiplier, d0_xgb_max_position_usd,
            d0_xgb_router_version, d0_xgb_pre_router_size_usd,
            d0_xgb_post_router_size_usd
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                9001,
                "d0_xgb_no_short_peak_defensive",
                "hours_to_peak<=4.0",
                0.5,
                None,
                "v1_2026_05_29",
                20.0,
                10.0,
            ],
        )
        db.commit()

        class _ConnProxy:
            def execute(self, *args, **kwargs):
                return db.execute(*args, **kwargs)

            def close(self):
                pass

        with patch.object(OMS, "_ensure_tables", return_value=None):
            with patch("v2.oms.get_conn", return_value=_ConnProxy()):
                with patch("v2.runtime_state.get_conn", return_value=_ConnProxy()):
                    oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 9002,
            "order_id": 9001,
            "city": "Madrid",
            "market_date": "2099-01-01",
            "bucket": "33°C",
            "side": "NO",
            "shares": 20.0,
            "clob_token_id": "token-9002",
        }

        with (
            patch("v2.oms.get_conn", return_value=_ConnProxy()),
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_tiny_live_cap_allows", return_value=(True, None)),
            patch.object(oms, "_insert_order", return_value=9003) as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock),
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.70,
                take_pct=0.75,
                wait_for_post=True,
            )

        assert result is not None
        inserted = mock_insert.call_args.args[0]
        assert inserted["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
        assert inserted["d0_xgb_strategy_reasons"] == "hours_to_peak<=4.0"
        assert inserted["d0_xgb_size_multiplier"] == pytest.approx(0.5)
        assert inserted["d0_xgb_router_version"] == "v1_2026_05_29"
        assert inserted["d0_xgb_pre_router_size_usd"] == pytest.approx(20.0)
        assert inserted["d0_xgb_post_router_size_usd"] == pytest.approx(10.0)
        db.close()

    @pytest.mark.asyncio
    async def test_submit_position_exit_floors_small_partial_exit_to_five_shares(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 881,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": 5.99,
            "clob_token_id": "token-881",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order", return_value=88101) as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
            )
            await asyncio.sleep(0.01)

        assert result is not None
        inserted = mock_insert.call_args.args[0]
        assert inserted["shares"] == pytest.approx(5.0)
        assert inserted["size_usd"] == pytest.approx(4.15)
        mock_place.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_submit_position_exit_blocks_position_below_five_shares(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 882,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": 4.99,
            "clob_token_id": "token-882",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order") as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
            )

        assert result is None
        mock_insert.assert_not_called()
        mock_place.assert_not_called()

    @pytest.mark.asyncio
    async def test_submit_position_exit_blocks_live_missing_token_before_insert(self, caplog):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        caplog.set_level("WARNING", logger="v2.oms")
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 885,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": 10.0,
            "clob_token_id": "",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order") as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
            )

        assert result is None
        assert "missing clob_token_id" in caplog.text
        mock_insert.assert_not_called()
        mock_place.assert_not_called()

    @pytest.mark.asyncio
    async def test_submit_position_exit_invalid_shares_does_not_raise(self, caplog):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        caplog.set_level("ERROR", logger="v2.oms")
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 883,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": "bad",
            "clob_token_id": "token-883",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order") as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
            )

        assert result is None
        assert "SELL rejected" in caplog.text
        mock_insert.assert_not_called()
        mock_place.assert_not_called()

    @pytest.mark.asyncio
    async def test_submit_position_exit_zero_take_pct_does_not_raise(self, caplog):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        caplog.set_level("ERROR", logger="v2.oms")
        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 884,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": 10.0,
            "clob_token_id": "token-884",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order") as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.0,
                exit_reason="tp_fixed_harvest",
            )

        assert result is None
        assert "SELL rejected" in caplog.text
        mock_insert.assert_not_called()
        mock_place.assert_not_called()

    @pytest.mark.asyncio
    async def test_submit_position_exit_waits_for_live_post_when_requested(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 77,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "shares": 100.0,
            "clob_token_id": "token-77",
        }

        async def mark_acked(order):
            order["status"] = "acked"
            order["order_hash"] = "0xhash"
            order["clob_order_id"] = "0xorder"

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order", return_value=123),
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            mock_place.side_effect = mark_acked
            result = await oms.submit_position_exit(
                position,
                exit_price=0.80,
                take_pct=0.75,
                wait_for_post=True,
            )

        assert result is not None
        assert result["id"] == 123
        assert result["status"] == "acked"
        assert result["order_hash"] == "0xhash"
        assert result["clob_order_id"] == "0xorder"
        mock_place.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_submit_position_exit_wait_for_post_returns_sent_hash_when_post_unclear(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None
        exchange = MagicMock()
        exchange.create_signed_order.return_value = {
            "signed_order": object(),
            "order_hash": "0xhash",
            "rounded_price": 0.80,
            "shares": 75.0,
        }
        exchange.post_signed_order = AsyncMock(return_value=None)

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=exchange)

        position = {
            "id": 77,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "shares": 100.0,
            "clob_token_id": "token-77",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order", return_value=123),
            patch.object(oms, "_update_order_status") as mock_update_status,
            patch.object(oms, "_persist_pre_post_order_identity", return_value=True),
            patch.object(oms, "_mark_order_rejected") as mock_mark_rejected,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.80,
                take_pct=0.75,
                wait_for_post=True,
            )

        assert result is not None
        assert result["status"] == "sent"
        assert result["order_hash"] == "0xhash"
        assert result["posted_price"] == 0.80
        assert result["posted_shares"] == 75.0
        mock_update_status.assert_any_call(123, OrderState.SENT)
        mock_mark_rejected.assert_not_called()

    @pytest.mark.asyncio
    async def test_submit_position_exit_reuses_any_active_sell_for_position(self):
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            source_position_id INTEGER,
            exit_reason TEXT,
            mode TEXT,
            order_action TEXT,
            status TEXT,
            price REAL,
            shares REAL,
            clob_order_id TEXT,
            order_hash TEXT,
            posted_price REAL,
            posted_shares REAL
        )"""
        )
        db.execute(
            """INSERT INTO v2_orders (
            id, source_position_id, exit_reason, mode, order_action, status, price, shares,
            clob_order_id, order_hash, posted_price, posted_shares
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                123,
                77,
                "tp_trailing",
                "live",
                "SELL",
                "acked",
                0.80,
                75.0,
                "0xorder",
                "0xhash",
                0.80,
                75.0,
            ],
        )
        db.commit()

        class _ConnProxy:
            def execute(self, *args, **kwargs):
                return db.execute(*args, **kwargs)

            def close(self):
                pass

        with patch.object(OMS, "_ensure_tables", return_value=None):
            with patch("v2.oms.get_conn", return_value=_ConnProxy()):
                with patch("v2.runtime_state.get_conn", return_value=_ConnProxy()):
                    oms = OMS(mode="live", exchange=MagicMock())

        with patch("v2.oms.get_conn", return_value=_ConnProxy()):
            with patch("v2.runtime_state.get_conn", return_value=_ConnProxy()):
                with patch.object(oms, "_insert_order") as mock_insert:
                    result = await oms.submit_position_exit(
                        {"id": 77, "shares": 100.0, "side": "YES"},
                        exit_price=0.90,
                        take_pct=0.75,
                        exit_reason="tp_fixed_harvest",
                    )

        assert result["id"] == 123
        assert result["exit_reason"] == "tp_trailing"
        assert result["clob_order_id"] == "0xorder"
        assert result["order_hash"] == "0xhash"
        assert result["posted_price"] == 0.80
        assert result["posted_shares"] == 75.0
        mock_insert.assert_not_called()

    @pytest.mark.asyncio
    async def test_submit_position_exit_ignores_live_sent_sell_without_clob_proof(self):
        from unittest.mock import MagicMock, patch

        from v2.oms import OMS

        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            source_position_id INTEGER,
            exit_reason TEXT,
            mode TEXT,
            order_action TEXT,
            status TEXT,
            price REAL,
            shares REAL,
            clob_order_id TEXT,
            order_hash TEXT,
            posted_price REAL,
            posted_shares REAL
        )"""
        )
        db.execute(
            """INSERT INTO v2_orders (
            id, source_position_id, exit_reason, mode, order_action, status, price, shares,
            clob_order_id, order_hash, posted_price, posted_shares
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                123,
                77,
                "tp_trailing",
                "live",
                "SELL",
                "sent",
                0.80,
                75.0,
                None,
                "0xhash",
                0.80,
                75.0,
            ],
        )
        db.commit()

        class _ConnProxy:
            def execute(self, *args, **kwargs):
                return db.execute(*args, **kwargs)

            def close(self):
                pass

        with patch.object(OMS, "_ensure_tables", return_value=None):
            with patch("v2.oms.get_conn", return_value=_ConnProxy()):
                with patch("v2.runtime_state.get_conn", return_value=_ConnProxy()):
                    oms = OMS(mode="live", exchange=MagicMock())

        async def mark_acked(order):
            order["status"] = "acked"
            order["order_hash"] = "0xnewhash"
            order["clob_order_id"] = "0xneworder"

        with (
            patch("v2.oms.get_conn", return_value=_ConnProxy()),
            patch("v2.runtime_state.get_conn", return_value=_ConnProxy()),
            patch.object(oms, "_insert_order", return_value=456) as mock_insert,
            patch.object(oms, "_place_live_exit_order", side_effect=mark_acked),
        ):
            result = await oms.submit_position_exit(
                {"id": 77, "shares": 100.0, "side": "YES", "clob_token_id": "token-77"},
                exit_price=0.90,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
                wait_for_post=True,
            )

        assert result["id"] == 456
        assert result["clob_order_id"] == "0xneworder"
        mock_insert.assert_called_once()

    @pytest.mark.asyncio
    async def test_poll_live_fills_applies_tracked_sell_fills_incrementally(self, tmp_path):
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "tracked_exit_orders.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            side_effect=[
                {"size_matched": "25", "price": "0.62", "status": "LIVE"},
                {"size_matched": "50", "price": "0.63", "status": "FILLED"},
            ]
        )
        position_manager = MagicMock()

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                        edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                        lead_hours, local_hour, hours_to_peak, mode, order_action, source_position_id,
                        exit_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "Taipei",
                            "2099-01-01",
                            "31°C",
                            "YES",
                            0.60,
                            30.0,
                            50.0,
                            None,
                            "tp_exit",
                            "acked",
                            "clob-exit-1",
                            None,
                            "token-77",
                            None,
                            None,
                            None,
                            "live",
                            "SELL",
                            77,
                            "tp_trailing",
                            now,
                            now,
                        ],
                    )
                    conn.execute(
                        """INSERT INTO v2_positions (
                        id, order_id, city, market_date, bucket, side, entry_price, shares,
                        cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
                        trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
                        resolution_source, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            77,
                            999,
                            "Taipei",
                            "2099-01-01",
                            "31°C",
                            "YES",
                            0.60,
                            50.0,
                            30.0,
                            "d0_xgb_yes_lotto_fixed_tp",
                            3.0,
                            0.0,
                            0.75,
                            0.60,
                            1,
                            "open",
                            None,
                            None,
                            0.0,
                            "live",
                            None,
                            now,
                            now,
                        ],
                    )
                    conn.commit()
                    conn.close()

                    await oms._poll_live_fills()

                    conn = _conn()
                    status_1 = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-exit-1'"
                    ).fetchone()[0]
                    fills_1 = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    position_1 = conn.execute(
                        "SELECT shares, cost_basis, exit_strategy, tp_activation, pnl FROM v2_positions WHERE id = 77"
                    ).fetchone()
                    conn.close()

                    assert status_1 == "partial"
                    assert fills_1 == [(25.0, 25.0)]
                    assert position_1[0] == pytest.approx(25.0)
                    assert position_1[1] == pytest.approx(15.0)
                    assert position_1[2] == "tp_hold"
                    assert position_1[3] is None
                    assert position_1[4] == pytest.approx(0.5)

                    await oms._poll_live_fills()

                    conn = _conn()
                    status_2 = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-exit-1'"
                    ).fetchone()[0]
                    fills_2 = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    position_2 = conn.execute(
                        "SELECT shares, cost_basis, status, exit_price, pnl, resolution_source FROM v2_positions WHERE id = 77"
                    ).fetchone()
                    conn.close()

                    assert status_2 == "filled"
                    assert fills_2 == [(25.0, 25.0), (25.0, 50.0)]
                    assert position_2[0] == pytest.approx(0.0)
                    assert position_2[1] == pytest.approx(0.0)
                    assert position_2[2] == "closed"
                    assert position_2[3] == pytest.approx(0.63)
                    assert position_2[4] == pytest.approx(1.25)
                    assert position_2[5] == "tp_trailing"
                    position_manager.apply_exit_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_poll_live_fills_keeps_exit_order_retryable_when_position_missing(self, tmp_path):
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "tracked_exit_missing_position.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            return_value={"size_matched": "25", "price": "0.62", "status": "LIVE"}
        )

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=MagicMock())

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                        edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                        lead_hours, local_hour, hours_to_peak, mode, order_action, source_position_id,
                        exit_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "Taipei",
                            "2099-01-01",
                            "31°C",
                            "YES",
                            0.60,
                            30.0,
                            50.0,
                            None,
                            "tp_exit",
                            "acked",
                            "clob-exit-missing",
                            None,
                            "token-77",
                            None,
                            None,
                            None,
                            "live",
                            "SELL",
                            777,
                            "tp_trailing",
                            now,
                            now,
                        ],
                    )
                    conn.commit()
                    conn.close()

                    await oms._poll_live_fills()

                    conn = _conn()
                    status = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-exit-missing'"
                    ).fetchone()[0]
                    fill_count = conn.execute(
                        "SELECT COUNT(*) FROM v2_fills WHERE order_id = 1"
                    ).fetchone()[0]
                    conn.close()

                    assert status == "acked"
                    assert fill_count == 0

    @pytest.mark.asyncio
    async def test_poll_live_fills_buy_partial_then_filled(self, tmp_path):
        """BUY path: partial fill then full fill uses cumulative tracking."""
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "buy_partial_then_filled.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            side_effect=[
                {"size_matched": "5.56", "price": "0.81", "status": "LIVE"},
                {"size_matched": "43.6", "price": "0.81", "status": "MATCHED"},
            ]
        )
        position_manager = MagicMock()
        position_manager.create_position.return_value = 10
        position_manager.augment_position = MagicMock()

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, model_variant, city, market_date, bucket, side,
                        price, size_usd, shares, edge, signal_source, status, clob_order_id,
                        condition_id, clob_token_id, lead_hours, local_hour, hours_to_peak,
                        mode, order_action, source_position_id, exit_reason,
                        observed_max_source, observed_max_age_min, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "ols_base",
                            "Seoul",
                            "2099-01-01",
                            "17°C",
                            "NO",
                            0.81,
                            35.78,
                            44.17,
                            0.06,
                            "ols",
                            "acked",
                            "clob-buy-1",
                            None,
                            "token-seoul-1",
                            None,
                            None,
                            None,
                            "live",
                            "BUY",
                            None,
                            None,
                            "metar",
                            8.0,
                            now,
                            now,
                        ],
                    )
                    conn.commit()
                    conn.close()

                    # Poll 1: partial fill (5.56 of 44.17)
                    await oms._poll_live_fills()

                    conn = _conn()
                    status_1 = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-1'"
                    ).fetchone()[0]
                    fills_1 = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    conn.close()

                    assert status_1 == "partial"
                    assert len(fills_1) == 1
                    assert fills_1[0] == pytest.approx((5.56, 5.56), abs=0.01)
                    position_manager.create_position.assert_called_once()
                    create_arg = position_manager.create_position.call_args.args[0]
                    assert create_arg["shares"] == pytest.approx(5.56)

                    # Simulate what create_position would have done: insert position row
                    conn = _conn()
                    conn.execute(
                        """INSERT INTO v2_positions (id, order_id, city, market_date, bucket,
                           side, entry_price, shares, cost_basis, status, mode, created_at, updated_at)
                        VALUES (10, 1, 'Seoul', '2026-04-17', '17°C', 'NO',
                                0.81, 5.56, 4.50, 'open', 'live', ?, ?)""",
                        [now, now],
                    )
                    conn.commit()
                    conn.close()

                    # Poll 2: full fill (43.6 total matched)
                    await oms._poll_live_fills()

                    conn = _conn()
                    status_2 = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-1'"
                    ).fetchone()[0]
                    fills_2 = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    conn.close()

                    assert status_2 == "filled"
                    assert len(fills_2) == 2
                    # Second fill: delta = 43.6 - 5.56 = 38.04
                    assert fills_2[1][0] == pytest.approx(38.04, abs=0.01)
                    assert fills_2[1][1] == pytest.approx(43.6, abs=0.01)
                    position_manager.augment_position.assert_called_once_with(
                        10, pytest.approx(38.04, abs=0.01), 0.81
                    )

    @pytest.mark.asyncio
    async def test_poll_live_fills_buy_single_full_fill(self, tmp_path):
        """BUY path: single full fill creates position without augment."""
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "buy_single_full.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            return_value={"size_matched": "44.0", "price": "0.81", "status": "MATCHED"}
        )
        position_manager = MagicMock()
        position_manager.create_position.return_value = 20
        position_manager.augment_position = MagicMock()

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, model_variant, city, market_date, bucket, side,
                        price, size_usd, shares, edge, signal_source, status, clob_order_id,
                        condition_id, clob_token_id, lead_hours, local_hour, hours_to_peak,
                        mode, order_action, source_position_id, exit_reason,
                        observed_max_source, observed_max_age_min, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "xgb_base",
                            "Seoul",
                            "2099-01-01",
                            "17°C",
                            "NO",
                            0.81,
                            35.64,
                            44.0,
                            0.06,
                            "xgb",
                            "acked",
                            "clob-buy-2",
                            None,
                            "token-seoul-2",
                            0,
                            None,
                            None,
                            "live",
                            "BUY",
                            None,
                            None,
                            "metar",
                            8.0,
                            now,
                            now,
                        ],
                    )
                    conn.commit()
                    conn.close()

                    await oms._poll_live_fills()

                    conn = _conn()
                    status = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-2'"
                    ).fetchone()[0]
                    fills = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    conn.close()

                    assert status == "filled"
                    assert len(fills) == 1
                    assert fills[0][0] == pytest.approx(44.0)
                    position_manager.create_position.assert_called_once()
                    create_arg = position_manager.create_position.call_args.args[0]
                    assert create_arg["shares"] == pytest.approx(44.0)
                    assert create_arg["model_variant"] == "xgb_base"
                    assert create_arg["observed_max_source"] == "metar"
                    assert create_arg["observed_max_age_min"] == 8.0
                    position_manager.augment_position.assert_not_called()

    @pytest.mark.asyncio
    async def test_poll_live_fills_buy_create_position_failure_leaves_order_retryable(
        self, tmp_path
    ):
        """BUY first fill must not persist fill or status if position creation fails."""
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "buy_create_position_failure.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            return_value={"size_matched": "44.0", "price": "0.81", "status": "MATCHED"}
        )
        position_manager = MagicMock()
        position_manager.create_position.return_value = None
        position_manager.augment_position = MagicMock()

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                        edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                        lead_hours, local_hour, hours_to_peak, mode, order_action, source_position_id,
                        exit_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "Seoul",
                            "2099-01-01",
                            "17°C",
                            "NO",
                            0.81,
                            35.64,
                            44.0,
                            0.06,
                            "ols",
                            "acked",
                            "clob-buy-fail-1",
                            None,
                            "token-seoul-fail-1",
                            None,
                            None,
                            None,
                            "live",
                            "BUY",
                            None,
                            None,
                            now,
                            now,
                        ],
                    )
                    conn.commit()
                    conn.close()

                    await oms._poll_live_fills()

                    conn = _conn()
                    status = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-fail-1'"
                    ).fetchone()[0]
                    fills = conn.execute(
                        "SELECT COUNT(*) FROM v2_fills WHERE order_id = 1"
                    ).fetchone()[0]
                    positions = conn.execute(
                        "SELECT COUNT(*) FROM v2_positions WHERE order_id = 1 AND mode = 'live'"
                    ).fetchone()[0]
                    conn.close()

                    assert status == "acked"
                    assert fills == 0
                    assert positions == 0
                    position_manager.create_position.assert_called_once()
                    position_manager.augment_position.assert_not_called()

    @pytest.mark.asyncio
    async def test_poll_live_fills_buy_no_duplicate_position(self, tmp_path):
        """BUY path: same size_matched on two polls must not create duplicate fills or positions."""
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "buy_no_dup.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            side_effect=[
                {"size_matched": "10.0", "price": "0.81", "status": "LIVE"},
                {"size_matched": "10.0", "price": "0.81", "status": "LIVE"},
            ]
        )
        position_manager = MagicMock()
        position_manager.create_position.return_value = 30
        position_manager.augment_position = MagicMock()

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                        edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                        lead_hours, local_hour, hours_to_peak, mode, order_action, source_position_id,
                        exit_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "Seoul",
                            "2099-01-01",
                            "17°C",
                            "NO",
                            0.81,
                            8.10,
                            10.0,
                            0.06,
                            "ols",
                            "acked",
                            "clob-buy-3",
                            None,
                            "token-seoul-3",
                            None,
                            None,
                            None,
                            "live",
                            "BUY",
                            None,
                            None,
                            now,
                            now,
                        ],
                    )
                    conn.commit()
                    conn.close()

                    # Poll 1: first fill
                    await oms._poll_live_fills()

                    # Poll 2: same size_matched — no new fill
                    await oms._poll_live_fills()

                    conn = _conn()
                    fills = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    conn.close()

                    assert len(fills) == 1
                    assert fills[0][0] == pytest.approx(10.0)
                    position_manager.create_position.assert_called_once()
                    position_manager.augment_position.assert_not_called()

    @pytest.mark.asyncio
    async def test_poll_live_fills_keeps_offbook_partial_buy_without_terminal_proof(self, tmp_path):
        """Absent partial BUY orders stay open without explicit CLOB terminal proof."""
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "buy_offbook_partial.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(return_value=None)
        exchange.get_open_orders = AsyncMock(return_value=[])

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=MagicMock())

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                        edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                        lead_hours, local_hour, hours_to_peak, mode, order_action, source_position_id,
                        exit_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "Taipei",
                            "2099-01-01",
                            "31°C",
                            "YES",
                            0.60,
                            30.0,
                            50.0,
                            None,
                            "ols",
                            "partial",
                            "clob-offbook-buy-1",
                            None,
                            "token-77",
                            None,
                            None,
                            None,
                            "live",
                            "BUY",
                            None,
                            None,
                            now,
                            now,
                        ],
                    )
                    conn.execute(
                        """INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled)
                        VALUES (?, ?, ?, ?, ?)""",
                        [1, now, 25.0, 0.60, 25.0],
                    )
                    conn.commit()
                    conn.close()

                    await oms._poll_live_fills()

                    conn = _conn()
                    status = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-offbook-buy-1'"
                    ).fetchone()[0]
                    fills = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    conn.close()

                    assert status == "partial"
                    assert fills == [(25.0, 25.0)]

                    exchange.get_open_orders.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_poll_live_fills_terminalizes_canceled_partial_buy(self, tmp_path):
        """Partial BUY orders should be cancelled when CLOB reports CANCELED with residual unfilled size."""
        import sqlite3
        from datetime import datetime, timezone
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        db_path = str(tmp_path / "buy_canceled_partial.db")

        def _conn(*_args, **_kwargs):
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA busy_timeout=5000")
            return conn

        exchange = MagicMock()
        exchange.get_order = AsyncMock(
            return_value={
                "id": "clob-canceled-buy-1",
                "status": "CANCELED",
                "price": 0.60,
                "size_matched": 25.0,
            }
        )

        with patch("v2.oms.get_conn", side_effect=_conn):
            with patch("v2.runtime_state.get_conn", side_effect=_conn):
                with patch("v2.oms.get_bool", return_value=False):
                    oms = OMS(mode="live", exchange=exchange, position_manager=MagicMock())

                    conn = _conn()
                    now = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        """INSERT INTO v2_orders (
                        ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                        edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                        lead_hours, local_hour, hours_to_peak, mode, order_action, source_position_id,
                        exit_reason, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [
                            now,
                            None,
                            "Taipei",
                            "2099-01-01",
                            "31°C",
                            "YES",
                            0.60,
                            30.0,
                            50.0,
                            None,
                            "ols",
                            "partial",
                            "clob-canceled-buy-1",
                            None,
                            "token-77",
                            None,
                            None,
                            None,
                            "live",
                            "BUY",
                            None,
                            None,
                            now,
                            now,
                        ],
                    )
                    conn.execute(
                        """INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled)
                        VALUES (?, ?, ?, ?, ?)""",
                        [1, now, 25.0, 0.60, 25.0],
                    )
                    conn.commit()
                    conn.close()

                    await oms._poll_live_fills()

                    conn = _conn()
                    status = conn.execute(
                        "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-canceled-buy-1'"
                    ).fetchone()[0]
                    fills = conn.execute(
                        "SELECT shares_filled, cumulative_filled FROM v2_fills WHERE order_id = 1 ORDER BY id"
                    ).fetchall()
                    conn.close()

                    assert status == "cancelled"
                    assert fills == [(25.0, 25.0)]
