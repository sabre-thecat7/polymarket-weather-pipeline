"""ops_monitor YES lotto metrics tests."""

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
