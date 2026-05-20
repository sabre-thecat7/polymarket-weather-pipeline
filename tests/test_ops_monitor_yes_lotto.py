"""ops_monitor YES lotto metrics tests."""

import logging
import os
import sqlite3
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _TradingDB:
    """Mirrors the wrapper from test_execution_yes_lotto.py."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def close(self):
        pass


@pytest.fixture
def trading_db_with_yes_lotto(tmp_path):
    """Trading DB seeded with a mix of YES lotto orders + positions."""
    db_path = tmp_path / "trading.db"
    raw = sqlite3.connect(db_path)
    raw.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, price REAL, size_usd REAL,
            status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT
        )
        """
    )
    raw.execute(
        """
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, entry_price REAL, cost_basis REAL,
            status TEXT, mode TEXT, pnl REAL, exit_ts TEXT
        )
        """
    )
    # Seed: 5 open YES lotto live orders (acked), $50 total
    for i in range(5):
        raw.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 10, 'acked', 'live', '2026-04-27T12:00:00')",
            (f"City{i}",),
        )
    # 3 filled positions, $30 cost basis
    for i in range(3):
        raw.execute(
            "INSERT INTO v2_positions (city, side, entry_price, cost_basis, status, mode, pnl) "
            "VALUES (?, 'YES', 0.05, 10, 'open', 'live', 0)",
            (f"City{i}",),
        )
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


def test_yes_lotto_open_count_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics

    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_count"] == 5


def test_yes_lotto_open_usd_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics

    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_usd"] == 50.0


def test_yes_lotto_open_positions_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics

    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_positions"] == 3


def test_yes_lotto_open_positions_usd_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics

    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_positions_usd"] == 30.0


def test_yes_lotto_per_city_max_metric(trading_db_with_yes_lotto):
    """Each seeded city has 1 open YES lotto → max=1."""
    from v2.ops_monitor import _compute_yes_lotto_metrics

    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_per_city_max"] == 1


def test_yes_lotto_posts_1h(trading_db_with_yes_lotto):
    """Seed orders are timestamped recently — should count in 1h window."""
    from v2.ops_monitor import _compute_yes_lotto_metrics

    # Reseed with current timestamp
    trading_db_with_yes_lotto._conn.execute(
        "UPDATE v2_orders SET created_at = datetime('now', '-30 minutes')"
    )
    trading_db_with_yes_lotto._conn.commit()
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_posts_1h"] == 5


def test_yes_lotto_metrics_zero_when_no_lotto(tmp_path):
    """Empty DB returns zeros for all metrics."""
    from v2.ops_monitor import _compute_yes_lotto_metrics

    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE v2_orders (city TEXT, side TEXT, price REAL, size_usd REAL, "
        "status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT)"
    )
    raw.execute(
        "CREATE TABLE v2_positions (city TEXT, side TEXT, entry_price REAL, cost_basis REAL, "
        "status TEXT, mode TEXT, pnl REAL, exit_ts TEXT)"
    )
    raw.commit()
    wrapped = _TradingDB(raw)
    with patch("v2.ops_monitor.get_conn", return_value=wrapped):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_count"] == 0
    assert metrics["yes_lotto_open_usd"] == 0.0
    assert metrics["yes_lotto_per_city_max"] == 0
    raw.close()


def test_yes_lotto_excludes_dry_orders(trading_db_with_yes_lotto):
    """Dry orders never count in any live metric."""
    from v2.ops_monitor import _compute_yes_lotto_metrics

    # Add 100 dry orders
    for i in range(100):
        trading_db_with_yes_lotto._conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 100, 'acked', 'dry', datetime('now'))",
            (f"DryCity{i}",),
        )
    trading_db_with_yes_lotto._conn.commit()
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    # Still only 5 live orders, $50 — dry was excluded
    assert metrics["yes_lotto_open_count"] == 5
    assert metrics["yes_lotto_open_usd"] == 50.0


def test_yes_lotto_excludes_no_side(trading_db_with_yes_lotto):
    """NO side never counts in YES lotto metrics."""
    from v2.ops_monitor import _compute_yes_lotto_metrics

    for i in range(20):
        trading_db_with_yes_lotto._conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'NO', 0.04, 100, 'acked', 'live', datetime('now'))",
            (f"NoCity{i}",),
        )
    trading_db_with_yes_lotto._conn.commit()
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    # Still only 5 YES orders
    assert metrics["yes_lotto_open_count"] == 5


def test_yes_lotto_pnl_7d_aggregates_closed(tmp_path):
    """pnl_7d sums closed YES lotto positions in the 7-day window."""
    from v2.ops_monitor import _compute_yes_lotto_metrics

    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE v2_orders (city TEXT, side TEXT, price REAL, size_usd REAL, "
        "status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT)"
    )
    raw.execute(
        "CREATE TABLE v2_positions (city TEXT, side TEXT, entry_price REAL, cost_basis REAL, "
        "status TEXT, mode TEXT, pnl REAL, exit_ts TEXT)"
    )
    raw.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, status, mode, pnl, exit_ts) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'closed', 'live', 50, datetime('now', '-2 days'))"
    )
    raw.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, status, mode, pnl, exit_ts) "
        "VALUES ('Buenos Aires', 'YES', 0.05, 10, 'closed', 'live', -20, datetime('now', '-3 days'))"
    )
    raw.commit()
    wrapped = _TradingDB(raw)
    with patch("v2.ops_monitor.get_conn", return_value=wrapped):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_pnl_7d"] == 30.0
    raw.close()


# ── Task 10: YES_LOTTO_WARN soft-warning tests ────────────────────


def test_warn_count_high_fires_above_20(caplog):
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 21,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 0,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert any("YES_LOTTO_WARN" in msg and "lotto_count_high" in msg for msg in caplog.messages)


def test_warn_count_does_not_fire_at_20(caplog):
    """Boundary: count == 20 (the threshold value) → no warning (strict >)."""
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 20,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 0,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert not any("lotto_count_high" in msg for msg in caplog.messages)


def test_warn_exposure_high_fires_above_150(caplog):
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 0,
        "yes_lotto_open_usd": 200.0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 0,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert any("YES_LOTTO_WARN" in msg and "lotto_exposure_high" in msg for msg in caplog.messages)


def test_warn_per_city_high_fires_at_2(caplog):
    """Per-city >= 2 fires warning one order before the hard cap at 3."""
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 0,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 2,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 0,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert any("lotto_per_city_high" in msg for msg in caplog.messages)


def test_warn_cap_skips_burst_above_5(caplog):
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 0,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 6,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 0,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert any("lotto_cap_skips_burst" in msg for msg in caplog.messages)


def test_warn_cancel_rate_above_80pct(caplog):
    """9 cancels / 10 posts = 90% > 80% → warn."""
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 0,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 10,
        "yes_lotto_cancels_1h": 9,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert any("lotto_cancel_rate_high" in msg for msg in caplog.messages)


def test_warn_cancel_rate_no_division_by_zero_when_posts_is_zero(caplog):
    """0 posts, 5 cancels → no division attempt, no warn."""
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 0,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 5,
        "yes_lotto_pnl_7d": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert not any("lotto_cancel_rate_high" in msg for msg in caplog.messages)


def test_warn_pnl_drag_below_neg100(caplog):
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 0,
        "yes_lotto_open_usd": 0,
        "yes_lotto_per_city_max": 0,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 0,
        "yes_lotto_cancels_1h": 0,
        "yes_lotto_pnl_7d": -150.0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert any("lotto_pnl_drag" in msg for msg in caplog.messages)


def test_yes_lotto_cap_skips_1h_counts_prefixed_reject_reason(tmp_path):
    """Regression test: OMS stores reject_reason with 'algo_skip: ' prefix.

    Spec 2026-04-27 — Code review caught this on the metrics + audit queries.
    """
    from unittest.mock import patch

    from v2.ops_monitor import _compute_yes_lotto_metrics

    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE v2_orders (city TEXT, side TEXT, price REAL, size_usd REAL, "
        "status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT)"
    )
    raw.execute(
        "CREATE TABLE v2_positions (city TEXT, side TEXT, entry_price REAL, "
        "cost_basis REAL, status TEXT, mode TEXT, pnl REAL, exit_ts TEXT)"
    )
    # Insert a row with the EXACT format OMS uses
    raw.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'rejected', 'live', datetime('now'), "
        "'algo_skip: yes_lotto_per_city_cap')"
    )
    raw.commit()
    wrapped = _TradingDB(raw)
    with patch("v2.ops_monitor.get_conn", return_value=wrapped):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_cap_skips_1h"] == 1, (
        "Metric must count rows with the OMS-prefixed reject_reason"
    )
    raw.close()


def test_no_warnings_when_under_thresholds(caplog):
    """Healthy metrics → no warnings."""
    from v2.ops_monitor import _check_yes_lotto_warnings

    metrics = {
        "yes_lotto_open_count": 5,
        "yes_lotto_open_usd": 50.0,
        "yes_lotto_per_city_max": 1,
        "yes_lotto_cap_skips_1h": 0,
        "yes_lotto_posts_1h": 10,
        "yes_lotto_cancels_1h": 1,
        "yes_lotto_pnl_7d": 25.0,
    }
    with caplog.at_level(logging.WARNING):
        _check_yes_lotto_warnings(metrics)
    assert not any("YES_LOTTO_WARN" in msg for msg in caplog.messages)


# ── Task 8: exit_fallback_* metrics ──────────────────────────────────


@pytest.fixture
def trading_db_with_fallback_events(tmp_path):
    """Trading DB seeded with mixed-source v2_tp_events for fallback metrics."""
    db_path = tmp_path / "trading.db"
    raw = sqlite3.connect(db_path)
    raw.execute("""CREATE TABLE v2_tp_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT, position_id INTEGER, event_type TEXT, trigger_source TEXT,
        side TEXT
    )""")
    raw.execute("""CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY, city TEXT, side TEXT, entry_price REAL,
        cost_basis REAL, status TEXT, mode TEXT, pnl REAL, exit_ts TEXT,
        clob_token_id TEXT, market_date TEXT
    )""")
    # 3 fallback activations in last hour, 1 peak, mixed with realtime + outside-window
    for _ in range(3):
        raw.execute(
            "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
            "VALUES (datetime('now', '-30 minutes'), 'activation', 'snapshot_fallback', 'YES')"
        )
    raw.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-15 minutes'), 'peak', 'snapshot_fallback', 'YES')"
    )
    raw.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-30 minutes'), 'activation', 'realtime', 'YES')"  # NOT counted
    )
    raw.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-2 hours'), 'activation', 'snapshot_fallback', 'YES')"  # outside 1h window
    )
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


def test_exit_fallback_activations_1h_metric(trading_db_with_fallback_events):
    from v2.ops_monitor import _compute_exit_fallback_metrics

    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_fallback_events):
        metrics = _compute_exit_fallback_metrics()
    assert metrics["exit_fallback_activations_1h"] == 3
    assert metrics["exit_fallback_peaks_1h"] == 1


def test_exit_stale_token_metrics_zero_when_no_positions(tmp_path):
    """No open YES positions / no Redis hash → both stale metrics are 0."""
    from v2.ops_monitor import _compute_exit_fallback_metrics

    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute("""CREATE TABLE v2_tp_events (id INTEGER PRIMARY KEY, ts TEXT,
        event_type TEXT, trigger_source TEXT, side TEXT)""")
    raw.execute("""CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, city TEXT,
        side TEXT, entry_price REAL, cost_basis REAL, status TEXT, mode TEXT,
        pnl REAL, exit_ts TEXT, clob_token_id TEXT, market_date TEXT)""")
    raw.commit()
    with patch("v2.ops_monitor.get_conn", return_value=_TradingDB(raw)):
        metrics = _compute_exit_fallback_metrics()
    assert metrics["exit_stale_token_count"] == 0
    assert metrics["exit_stale_token_max_age_min"] == 0
    raw.close()


def test_exit_stale_token_metrics_only_count_open_live_yes_tokens(tmp_path):
    """Redis stale-token metrics are scoped to open live YES positions."""
    from v2.ops_monitor import _compute_exit_fallback_metrics

    class FakeRedis:
        def hgetall(self, _key):
            return {
                "open_yes": "300.0",
                "closed_yes": "100.0",
                "open_no": "50.0",
            }

    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute("""CREATE TABLE v2_tp_events (id INTEGER PRIMARY KEY, ts TEXT,
        event_type TEXT, trigger_source TEXT, side TEXT)""")
    raw.execute("""CREATE TABLE v2_positions (id INTEGER PRIMARY KEY, city TEXT,
        side TEXT, entry_price REAL, cost_basis REAL, status TEXT, mode TEXT,
        pnl REAL, exit_ts TEXT, clob_token_id TEXT, market_date TEXT)""")
    raw.execute(
        """INSERT INTO v2_positions
           (city, side, status, mode, clob_token_id)
           VALUES ('NYC', 'YES', 'open', 'live', 'open_yes')"""
    )
    raw.execute(
        """INSERT INTO v2_positions
           (city, side, status, mode, clob_token_id)
           VALUES ('NYC', 'YES', 'closed', 'live', 'closed_yes')"""
    )
    raw.execute(
        """INSERT INTO v2_positions
           (city, side, status, mode, clob_token_id)
           VALUES ('NYC', 'NO', 'open', 'live', 'open_no')"""
    )
    raw.commit()
    with (
        patch("v2.ops_monitor.get_conn", return_value=_TradingDB(raw)),
        patch("redis.Redis", return_value=FakeRedis()),
        patch("time.monotonic", return_value=1000.0),
    ):
        metrics = _compute_exit_fallback_metrics()

    assert metrics["exit_stale_token_count"] == 1
    assert metrics["exit_stale_token_max_age_min"] == 11
    raw.close()


def test_warn_stale_yes_positions_fires_above_5(caplog):
    """exit_stale_token_count > 5 → log warning."""
    from v2.ops_monitor import _check_exit_fallback_warnings

    metrics = {
        "exit_stale_token_count": 6,
        "exit_stale_token_max_age_min": 30,
        "exit_fallback_activations_1h": 0,
        "exit_fallback_peaks_1h": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_exit_fallback_warnings(metrics)
    assert any("EXIT_FALLBACK_WARN" in m and "stale_yes_positions" in m for m in caplog.messages)


def test_warn_persistent_stale_fires_above_60min(caplog):
    """max_age_min > 60 → persistent_stale warning."""
    from v2.ops_monitor import _check_exit_fallback_warnings

    metrics = {
        "exit_stale_token_count": 1,
        "exit_stale_token_max_age_min": 90,
        "exit_fallback_activations_1h": 0,
        "exit_fallback_peaks_1h": 0,
    }
    with caplog.at_level(logging.WARNING):
        _check_exit_fallback_warnings(metrics)
    assert any("EXIT_FALLBACK_WARN" in m and "persistent_stale" in m for m in caplog.messages)


def test_no_exit_fallback_warnings_when_healthy(caplog):
    from v2.ops_monitor import _check_exit_fallback_warnings

    metrics = {
        "exit_stale_token_count": 2,
        "exit_stale_token_max_age_min": 15,
        "exit_fallback_activations_1h": 1,
        "exit_fallback_peaks_1h": 3,
    }
    with caplog.at_level(logging.WARNING):
        _check_exit_fallback_warnings(metrics)
    assert not any("EXIT_FALLBACK_WARN" in m for m in caplog.messages)
