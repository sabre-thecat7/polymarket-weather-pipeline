"""Startup reconcile tests for Story 9 Chunk 4/5.

These tests focus on hash recovery, stale cancel persistence, and ghost sweep
ID matching behavior.
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch


class DummyPositionManager:
    """Minimal stub; startup reconcile only calls create_position on fills."""

    def __init__(self, *args, **kwargs):
        pass

    def create_position(self, order_dict):
        return 999


class SequenceExchange:
    """Deterministic async exchange stub for reconcile tests."""

    def __init__(self, get_order_results=None, open_orders=None, cancel_order_result=True):
        self._get_order_results = list(get_order_results or [])
        self._open_orders = (
            open_orders if isinstance(open_orders, Exception) else list(open_orders or [])
        )
        self._cancel_order_result = cancel_order_result
        self.get_order_calls = []
        self.cancel_order_calls = []
        self.cancel_all_calls = []

    async def get_order(self, order_id):
        self.get_order_calls.append(order_id)
        if self._get_order_results:
            result = self._get_order_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        return None

    async def cancel_order(self, order_id):
        self.cancel_order_calls.append(order_id)
        return self._cancel_order_result

    async def get_open_orders(self):
        if isinstance(self._open_orders, Exception):
            raise self._open_orders
        return self._open_orders

    async def cancel_all(self, order_ids):
        self.cancel_all_calls.append(order_ids)
        return len(order_ids)


class FlakyBackfillCommitConn:
    """Wrap sqlite conn and fail exactly the commit following clob_order_id backfill."""

    def __init__(self, real_conn):
        self._real = real_conn
        self._fail_next_commit = False

    def execute(self, sql, params=None):
        sql_norm = " ".join(sql.split())
        if "UPDATE v2_orders SET clob_order_id" in sql_norm:
            self._fail_next_commit = True
        if params is None:
            return self._real.execute(sql)
        return self._real.execute(sql, params)

    def commit(self):
        if self._fail_next_commit:
            self._fail_next_commit = False
            raise RuntimeError("simulated backfill commit failure")
        return self._real.commit()

    def close(self):
        return self._real.close()


def _init_db(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            clob_order_id TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            condition_id TEXT,
            clob_token_id TEXT,
            lead_hours REAL,
            status TEXT,
            order_hash TEXT,
            posted_price REAL,
            posted_shares REAL,
            mode TEXT,
            updated_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            mode TEXT
        )
        """
    )
    conn.commit()
    conn.close()


def _insert_order(
    db_path,
    *,
    order_id,
    clob_order_id,
    status,
    order_hash,
    posted_price=None,
    posted_shares=None,
    side="YES",
    mode="live",
):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, clob_order_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, condition_id,
            clob_token_id, lead_hours, status, order_hash, posted_price,
            posted_shares, mode, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            order_id,
            clob_order_id,
            "NYC",
            "2099-01-01",
            "60-61",
            side,
            0.40,
            10.0,
            25.0,
            0.10,
            "ols",
            "cond-1",
            "token-1",
            12.0,
            status,
            order_hash,
            posted_price,
            posted_shares,
            mode,
            datetime.now(timezone.utc).isoformat(),
        ],
    )
    conn.commit()
    conn.close()


def _fetch_order_state(db_path, order_id):
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT status, clob_order_id, order_hash, posted_price, posted_shares FROM v2_orders WHERE id = ?",
        [order_id],
    ).fetchone()
    conn.close()
    return row


def _set_runtime_flag(db_path, key, value):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS v2_runtime_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT OR REPLACE INTO v2_runtime_state (key, value, updated_at) VALUES (?, ?, ?)",
        [key, value, datetime.now(timezone.utc).isoformat()],
    )
    conn.commit()
    conn.close()


def test_hash_not_found_cancels_and_persists(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_hash_not_found.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=101,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash101",
    )

    exchange = SequenceExchange(get_order_results=[None], open_orders=[])

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 101)
    assert status == "cancelled"
    assert clob_order_id is None
    assert order_hash == "0xhash101"
    assert exchange.get_order_calls == ["0xhash101"]


def test_backfill_commit_failure_leaves_order_retryable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_backfill_failure.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=202,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash202",
    )

    exchange = SequenceExchange(
        get_order_results=[{"size_matched": "0", "price": "0.44"}], open_orders=[]
    )

    def _flaky_conn(*args, **kwargs):
        real = sqlite3.connect(db_path)
        return FlakyBackfillCommitConn(real)

    with patch("db_router.get_conn", side_effect=_flaky_conn):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 202)
    assert status == "sent"
    assert clob_order_id is None
    assert order_hash == "0xhash202"
    assert exchange.get_order_calls == ["0xhash202"]


def test_legacy_null_hash_cancels_and_persists(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_legacy.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=303,
        clob_order_id=None,
        status="sent",
        order_hash=None,
    )

    exchange = SequenceExchange(open_orders=[])

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 303)
    assert status == "cancelled"
    assert clob_order_id is None
    assert order_hash is None


def test_hash_lookup_skipped_when_recovery_persistently_disabled(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_hash_disabled.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=350,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash350",
    )
    _set_runtime_flag(db_path, "hash_recovery_disabled", "1")

    exchange = SequenceExchange(open_orders=[])

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 350)
    assert status == "cancelled"
    assert clob_order_id is None
    assert order_hash == "0xhash350"
    assert exchange.get_order_calls == []


def test_ghost_sweep_matches_both_clob_and_hash_ids(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_ghost_sweep.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=404,
        clob_order_id="0xclob404",
        status="sent",
        order_hash="0xhash404",
    )

    exchange = SequenceExchange(
        get_order_results=[None],
        open_orders=[{"id": "0xhash404"}, {"id": "0xghost999"}],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_fingerprint_unique_match_backfills_and_reserves_ghost_sweep(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_fingerprint_unique.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=501,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash501",
        posted_price=0.41,
        posted_shares=24.3902439,
    )

    exchange = SequenceExchange(
        get_order_results=[None],
        open_orders=[
            {
                "id": "0xopen501",
                "asset_id": "token-1",
                "side": "BUY",
                "price": "0.41",
                "original_size": "24.3902439",
            },
            {
                "id": "0xghost999",
                "asset_id": "token-other",
                "side": "BUY",
                "price": "0.55",
                "original_size": "10",
            },
        ],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, posted_price, posted_shares = _fetch_order_state(
        db_path, 501
    )
    assert status == "sent"
    assert clob_order_id == "0xopen501"
    assert order_hash == "0xhash501"
    assert posted_price == 0.41
    assert posted_shares == 24.3902439
    assert exchange.get_order_calls == ["0xopen501"]
    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_fingerprint_no_side_still_matches_buy_open_order(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_fingerprint_no_side.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=506,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash506",
        posted_price=0.41,
        posted_shares=24.3902439,
        side="NO",
    )

    exchange = SequenceExchange(
        get_order_results=[None],
        open_orders=[
            {
                "id": "0xopen506",
                "asset_id": "token-1",
                "side": "BUY",
                "price": "0.41",
                "original_size": "24.3902439",
            },
            {
                "id": "0xghost999",
                "asset_id": "token-other",
                "side": "BUY",
                "price": "0.55",
                "original_size": "10",
            },
        ],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, posted_price, posted_shares = _fetch_order_state(
        db_path, 506
    )
    assert status == "sent"
    assert clob_order_id == "0xopen506"
    assert order_hash == "0xhash506"
    assert posted_price == 0.41
    assert posted_shares == 24.3902439
    assert exchange.get_order_calls == ["0xopen506"]
    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_fingerprint_ambiguous_match_leaves_order_retryable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_fingerprint_ambiguous.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=502,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash502",
        posted_price=0.41,
        posted_shares=24.3902439,
    )

    exchange = SequenceExchange(
        open_orders=[
            {
                "id": "0xopen502a",
                "asset_id": "token-1",
                "side": "BUY",
                "price": "0.41",
                "original_size": "24.3902439",
            },
            {
                "id": "0xopen502b",
                "asset_id": "token-1",
                "side": "BUY",
                "price": "0.41",
                "original_size": "24.3902439",
            },
            {
                "id": "0xghost999",
                "asset_id": "token-other",
                "side": "BUY",
                "price": "0.55",
                "original_size": "10",
            },
        ]
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, posted_price, posted_shares = _fetch_order_state(
        db_path, 502
    )
    assert status == "sent"
    assert clob_order_id is None
    assert order_hash == "0xhash502"
    assert posted_price == 0.41
    assert posted_shares == 24.3902439
    assert exchange.get_order_calls == []
    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_fingerprint_no_match_leaves_order_retryable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_fingerprint_no_match.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=503,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash503",
        posted_price=0.41,
        posted_shares=24.3902439,
    )

    exchange = SequenceExchange(
        open_orders=[
            {
                "id": "0xghost999",
                "asset_id": "token-other",
                "side": "BUY",
                "price": "0.41",
                "original_size": "24.3902439",
            }
        ]
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, posted_price, posted_shares = _fetch_order_state(
        db_path, 503
    )
    assert status == "sent"
    assert clob_order_id is None
    assert order_hash == "0xhash503"
    assert posted_price == 0.41
    assert posted_shares == 24.3902439
    assert exchange.get_order_calls == []
    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_fingerprint_open_order_fetch_failure_leaves_order_retryable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_fingerprint_open_orders_error.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=504,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash504",
        posted_price=0.41,
        posted_shares=24.3902439,
    )

    exchange = SequenceExchange(open_orders=RuntimeError("open orders unavailable"))

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, posted_price, posted_shares = _fetch_order_state(
        db_path, 504
    )
    assert status == "sent"
    assert clob_order_id is None
    assert order_hash == "0xhash504"
    assert posted_price == 0.41
    assert posted_shares == 24.3902439
    assert exchange.get_order_calls == []
    assert exchange.cancel_all_calls == []


def test_filled_order_from_startup_snapshot_is_not_ghost_cancelled(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_filled_not_ghost.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=505,
        clob_order_id="0xclob505",
        status="acked",
        order_hash=None,
    )

    exchange = SequenceExchange(
        get_order_results=[{"size_matched": "5", "price": "0.44"}],
        open_orders=[
            {
                "id": "0xclob505",
                "asset_id": "token-1",
                "side": "BUY",
                "price": "0.44",
                "original_size": "5",
            },
            {
                "id": "0xghost999",
                "asset_id": "token-other",
                "side": "BUY",
                "price": "0.55",
                "original_size": "10",
            },
        ],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 505)
    assert status == "filled"
    assert clob_order_id == "0xclob505"
    assert order_hash is None
    assert exchange.get_order_calls == ["0xclob505"]
    assert exchange.cancel_all_calls == [["0xghost999"]]
