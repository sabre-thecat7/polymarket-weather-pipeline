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
    """Minimal stub for startup reconcile fill routing."""

    last_instance = None

    def __init__(self, *args, **kwargs):
        self.create_calls = []
        self.exit_fill_calls = []
        DummyPositionManager.last_instance = self

    def create_position(self, order_dict):
        self.create_calls.append(order_dict)
        return 999

    def apply_exit_fill(self, order_id, position_id, shares_filled, fill_price, exit_reason):
        self.exit_fill_calls.append((order_id, position_id, shares_filled, fill_price, exit_reason))
        return {"position_id": position_id}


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


class FillBeforePostCancelExchange(SequenceExchange):
    """Insert a DB fill between cancel_order and post-cancel get_order."""

    def __init__(self, db_path):
        super().__init__(open_orders=[])
        self._db_path = db_path

    async def get_order(self, order_id):
        self.get_order_calls.append(order_id)
        if len(self.get_order_calls) == 1:
            return {"size_matched": "0", "price": "0.44", "status": "LIVE"}

        conn = sqlite3.connect(self._db_path)
        conn.execute(
            """INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled)
            VALUES (?, ?, ?, ?, ?)""",
            [707, datetime.now(timezone.utc).isoformat(), 5.0, 0.44, 5.0],
        )
        conn.commit()
        conn.close()
        return {"size_matched": "0", "price": "0.44", "status": "CANCELLED"}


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
            order_action TEXT,
            source_position_id INTEGER,
            exit_reason TEXT,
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
            trail_peak REAL,
            tp_activated INTEGER,
            status TEXT,
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT,
            resolution_source TEXT,
            updated_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            fill_ts TEXT NOT NULL,
            shares_filled REAL NOT NULL,
            fill_price REAL NOT NULL,
            cumulative_filled REAL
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
    order_action="BUY",
    source_position_id=None,
    exit_reason=None,
    mode="live",
):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, clob_order_id, city, market_date, bucket, side, price,
            size_usd, shares, edge, signal_source, condition_id,
            clob_token_id, lead_hours, status, order_hash, posted_price,
            posted_shares, order_action, source_position_id, exit_reason,
            mode, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            order_action,
            source_position_id,
            exit_reason,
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


def test_hash_not_found_leaves_order_retryable(tmp_path):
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
    assert status == "sent"
    assert clob_order_id is None
    assert order_hash == "0xhash101"
    assert exchange.get_order_calls == ["0xhash101"]


def test_hash_lookup_exception_leaves_order_retryable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_hash_exception.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=102,
        clob_order_id=None,
        status="sent",
        order_hash="0xhash102",
    )

    exchange = SequenceExchange(get_order_results=[RuntimeError("clob timeout")], open_orders=[])

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 102)
    assert status == "sent"
    assert clob_order_id is None
    assert order_hash == "0xhash102"
    assert exchange.get_order_calls == ["0xhash102"]


def test_sell_fill_recovery_atomically_updates_position_fill_and_order(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_sell_fill.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=151,
        clob_order_id="0xsell151",
        status="acked",
        order_hash=None,
        order_action="SELL",
        source_position_id=42,
        exit_reason="tp_trailing",
    )
    conn = sqlite3.connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_positions (
        id, order_id, city, market_date, bucket, side, entry_price, shares,
        cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
        trail_peak, tp_activated, status, exit_price, exit_ts, pnl, mode,
        resolution_source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            42,
            999,
            "NYC",
            "2099-01-01",
            "60-61",
            "YES",
            0.40,
            30.0,
            12.0,
            "yes_lotto",
            4.0,
            0.15,
            0.75,
            0.40,
            1,
            "open",
            None,
            None,
            0.0,
            "live",
            None,
            now,
        ],
    )
    conn.commit()
    conn.close()

    DummyPositionManager.last_instance = None
    exchange = SequenceExchange(get_order_results=[{"size_matched": "30", "price": "0.64"}])

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, _, _, _ = _fetch_order_state(db_path, 151)
    assert status == "filled"
    assert clob_order_id == "0xsell151"
    conn = sqlite3.connect(db_path)
    position = conn.execute(
        "SELECT status, shares, cost_basis, exit_price, pnl, resolution_source FROM v2_positions WHERE id = 42"
    ).fetchone()
    fills = conn.execute(
        "SELECT shares_filled, fill_price, cumulative_filled FROM v2_fills WHERE order_id = 151"
    ).fetchall()
    conn.close()
    assert position == ("closed", 0.0, 0.0, 0.64, 7.2, "tp_trailing")
    assert fills == [(30.0, 0.64, 30.0)]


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
    assert status == "sent"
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


def test_fingerprint_no_match_and_missing_hash_leaves_order_retryable(tmp_path):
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
    assert exchange.get_order_calls == ["0xhash503"]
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
    # size_matched=5 < shares=25 → partial fill, not fully filled
    assert status == "partial"
    assert clob_order_id == "0xclob505"
    assert order_hash is None
    assert exchange.get_order_calls == ["0xclob505"]
    # Partial-filled order should NOT be ghost-cancelled — it's still active on CLOB
    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_offbook_partial_order_without_terminal_proof_stays_retryable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_offbook_partial.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=606,
        clob_order_id="0xpartial606",
        status="partial",
        order_hash=None,
    )

    conn = sqlite3.connect(db_path)
    conn.execute(
        """INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price, cumulative_filled)
        VALUES (?, ?, ?, ?, ?)""",
        [606, datetime.now(timezone.utc).isoformat(), 10.0, 0.40, 10.0],
    )
    conn.commit()
    conn.close()

    exchange = SequenceExchange(
        get_order_results=[None],
        open_orders=[{"id": "0xghost999"}],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 606)
    assert status == "partial"
    assert clob_order_id == "0xpartial606"
    assert order_hash is None
    assert exchange.cancel_all_calls == [["0xghost999"]]


def test_stale_clob_cancel_requires_terminal_post_cancel_status(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_stale_cancel_live.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=701,
        clob_order_id="0xstale701",
        status="acked",
        order_hash=None,
    )

    exchange = SequenceExchange(
        get_order_results=[
            {"size_matched": "0", "price": "0.44", "status": "LIVE"},
            {"size_matched": "0", "price": "0.44", "status": "LIVE"},
        ],
        open_orders=[],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 701)
    assert status == "acked"
    assert clob_order_id == "0xstale701"
    assert order_hash is None
    assert exchange.cancel_order_calls == ["0xstale701"]
    assert exchange.get_order_calls == ["0xstale701", "0xstale701"]


def test_stale_clob_cancel_persists_after_terminal_post_cancel_status(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_stale_cancel_terminal.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=702,
        clob_order_id="0xstale702",
        status="acked",
        order_hash=None,
    )

    exchange = SequenceExchange(
        get_order_results=[
            {"size_matched": "0", "price": "0.44", "status": "LIVE"},
            {"size_matched": "0", "price": "0.44", "status": "CANCELLED"},
        ],
        open_orders=[],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 702)
    assert status == "cancelled"
    assert clob_order_id == "0xstale702"
    assert order_hash is None
    assert exchange.cancel_order_calls == ["0xstale702"]
    assert exchange.get_order_calls == ["0xstale702", "0xstale702"]


def test_stale_clob_cancel_leaves_order_when_post_cancel_status_unavailable(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_stale_cancel_unavailable.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=703,
        clob_order_id="0xstale703",
        status="acked",
        order_hash=None,
    )

    exchange = SequenceExchange(
        get_order_results=[
            {"size_matched": "0", "price": "0.44", "status": "LIVE"},
            None,
        ],
        open_orders=[],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 703)
    assert status == "acked"
    assert clob_order_id == "0xstale703"
    assert order_hash is None
    assert exchange.cancel_order_calls == ["0xstale703"]
    assert exchange.get_order_calls == ["0xstale703", "0xstale703"]


def test_stale_clob_cancel_keeps_order_when_post_cancel_size_missing(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_stale_cancel_size_missing.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=708,
        clob_order_id="0xstale708",
        status="acked",
        order_hash=None,
    )

    exchange = SequenceExchange(
        get_order_results=[
            {"size_matched": "0", "price": "0.44", "status": "LIVE"},
            {"price": "0.44", "status": "CANCELLED"},
        ],
        open_orders=[],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 708)
    assert status == "acked"
    assert clob_order_id == "0xstale708"
    assert order_hash is None
    assert exchange.cancel_order_calls == ["0xstale708"]
    assert exchange.get_order_calls == ["0xstale708", "0xstale708"]


def test_stale_clob_cancel_keeps_order_when_post_cancel_match_appears(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_stale_cancel_match.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=704,
        clob_order_id="0xstale704",
        status="acked",
        order_hash=None,
    )

    exchange = SequenceExchange(
        get_order_results=[
            {"size_matched": "0", "price": "0.44", "status": "LIVE"},
            {"size_matched": "5", "price": "0.44", "status": "CANCELLED"},
        ],
        open_orders=[],
    )

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 704)
    assert status == "acked"
    assert clob_order_id == "0xstale704"
    assert order_hash is None
    assert exchange.cancel_order_calls == ["0xstale704"]
    assert exchange.get_order_calls == ["0xstale704", "0xstale704"]


def test_stale_clob_cancel_keeps_order_when_fill_records_during_cancel(tmp_path):
    import v2.main as main

    db_path = str(tmp_path / "reconcile_stale_cancel_fill_race.db")
    _init_db(db_path)
    _insert_order(
        db_path,
        order_id=707,
        clob_order_id="0xstale707",
        status="acked",
        order_hash=None,
    )

    exchange = FillBeforePostCancelExchange(db_path)

    with patch("db_router.get_conn", side_effect=lambda *args, **kwargs: sqlite3.connect(db_path)):
        with patch("v2.position_manager.PositionManager", DummyPositionManager):
            asyncio.run(main._reconcile_clob_on_startup(exchange))

    status, clob_order_id, order_hash, _, _ = _fetch_order_state(db_path, 707)
    assert status == "acked"
    assert clob_order_id == "0xstale707"
    assert order_hash is None
    assert exchange.cancel_order_calls == ["0xstale707"]
    assert exchange.get_order_calls == ["0xstale707", "0xstale707"]
