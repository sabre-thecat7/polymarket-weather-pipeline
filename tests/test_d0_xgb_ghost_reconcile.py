from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from scripts.reconcile_d0_xgb_ghost_orders import (
    TERMINAL_REASON,
    fetch_ghost_orders,
    reconcile_ghost_orders,
)
from v2 import config as v2cfg


class FakeExchange:
    def __init__(self, responses, open_orders=None, on_get=None):
        self.responses = responses
        self.open_orders = open_orders
        self.on_get = on_get
        self.calls = []
        self.open_order_calls = 0

    async def get_order(self, order_hash):
        self.calls.append(order_hash)
        if self.on_get is not None:
            self.on_get(order_hash)
        return self.responses.get(order_hash)

    async def get_open_orders(self):
        self.open_order_calls += 1
        return self.open_orders


def _setup_db(tmp_path):
    db_path = tmp_path / "ghost_orders.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_hash TEXT,
            clob_order_id TEXT,
            status TEXT,
            mode TEXT,
            execution_algo TEXT,
            terminal_reason TEXT,
            updated_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            clob_token_id TEXT,
            posted_price REAL,
            posted_shares REAL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER,
            shares_filled REAL,
            fill_price REAL
        )
        """
    )
    return conn


def _insert_order(
    conn,
    *,
    order_hash="0xhash",
    clob_order_id=None,
    status="sent",
    mode="live",
    execution_algo=None,
    clob_token_id="token-no",
    posted_price=0.25,
    posted_shares=100.0,
):
    conn.execute(
        """
        INSERT INTO v2_orders (
            order_hash, clob_order_id, status, mode, execution_algo,
            city, market_date, bucket, side, updated_at,
            clob_token_id, posted_price, posted_shares
        )
        VALUES (?, ?, ?, ?, ?, 'NYC', '2026-05-14', '70-71', 'NO', 'old', ?, ?, ?)
        """,
        (
            order_hash,
            clob_order_id,
            status,
            mode,
            execution_algo or v2cfg.V2_D0_XGB_ALGO_NAME,
            clob_token_id,
            posted_price,
            posted_shares,
        ),
    )
    conn.commit()


def test_fetch_ghost_orders_filters_to_hash_only_live_d0_xgb(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xghost")
    _insert_order(conn, order_hash="0xhas-clob", clob_order_id="0xclob")
    _insert_order(conn, order_hash="", clob_order_id=None)
    _insert_order(conn, order_hash="0xdry", mode="dry")
    _insert_order(conn, order_hash="0xother", execution_algo="other_algo")
    _insert_order(conn, order_hash="0xfilled", status="filled")

    rows = fetch_ghost_orders(conn)

    assert [row["order_hash"] for row in rows] == ["0xghost"]


def test_shared_fetch_hash_only_orders_supports_age_window(tmp_path):
    from datetime import timedelta

    from v2.d0_xgb_ghosts import fetch_hash_only_orders

    conn = _setup_db(tmp_path)
    now = datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc)
    _insert_order(conn, order_hash="0xyoung")
    conn.execute(
        "UPDATE v2_orders SET updated_at = ? WHERE order_hash = ?",
        ((now - timedelta(seconds=30)).isoformat(), "0xyoung"),
    )
    _insert_order(conn, order_hash="0xold")
    conn.execute(
        "UPDATE v2_orders SET updated_at = ? WHERE order_hash = ?",
        ((now - timedelta(seconds=300)).isoformat(), "0xold"),
    )
    conn.commit()

    rows = fetch_hash_only_orders(conn, min_age_s=120, now=now)

    assert [row["order_hash"] for row in rows] == ["0xold"]


@pytest.mark.asyncio
async def test_reconcile_dry_run_treats_empty_order_status_as_lookup_failed(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {}}, open_orders=[])

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=False,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute("SELECT status, terminal_reason, updated_at FROM v2_orders").fetchone()
    assert summary["missing_on_clob"] == 0
    assert summary["lookup_failed"] == 1
    assert summary["mutated"] == 0
    assert dict(row) == {"status": "sent", "terminal_reason": None, "updated_at": "old"}


@pytest.mark.asyncio
async def test_reconcile_dry_run_does_not_mutate_explicit_missing_order(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {"status": "not found"}}, open_orders=[])

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=False,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute("SELECT status, terminal_reason, updated_at FROM v2_orders").fetchone()
    assert summary["missing_on_clob"] == 1
    assert summary["mutated"] == 0
    assert dict(row) == {"status": "sent", "terminal_reason": None, "updated_at": "old"}


@pytest.mark.asyncio
async def test_reconcile_apply_marks_missing_order_terminal(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {"status": "not found"}}, open_orders=[])

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=True,
        limit=20,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute("SELECT status, terminal_reason, updated_at FROM v2_orders").fetchone()
    assert summary["preflight_open_orders_ok"] is True
    assert summary["missing_on_clob"] == 1
    assert summary["order_ids"] == [1]
    assert summary["mutated"] == 1
    assert row["status"] == "cancelled"
    assert row["terminal_reason"] == TERMINAL_REASON
    assert row["updated_at"] == "2026-05-14T12:00:00+00:00"


@pytest.mark.asyncio
async def test_reconcile_apply_does_not_mark_missing_when_local_fill_exists(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xfilled-local")
    conn.execute("INSERT INTO v2_fills (order_id, shares_filled, fill_price) VALUES (1, 10, 0.5)")
    conn.commit()
    exchange = FakeExchange({"0xfilled-local": {"status": "not found"}}, open_orders=[])

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=True,
        limit=20,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders WHERE id = 1").fetchone()
    assert summary["missing_on_clob"] == 0
    assert summary["order_ids"] == []
    assert summary["mutated"] == 0
    assert summary["skipped_race"] == 1
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_does_not_mark_missing_when_status_is_partial(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xpartial", status="partial")
    exchange = FakeExchange({"0xpartial": {"status": "not found"}}, open_orders=[])

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=True,
        limit=20,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders WHERE id = 1").fetchone()
    assert summary["missing_on_clob"] == 0
    assert summary["mutated"] == 0
    assert summary["skipped_race"] == 1
    assert row["status"] == "partial"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_does_not_mark_missing_when_hash_is_open(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xopen")
    exchange = FakeExchange(
        {"0xopen": {}},
        open_orders=[{"orderID": "0xopen", "status": "LIVE"}],
    )

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, clob_order_id, terminal_reason FROM v2_orders").fetchone()
    assert summary["present_in_open_orders"] == 0
    assert summary["attached_clob_id"] == 1
    assert summary["missing_on_clob"] == 0
    assert summary["mutated"] == 1
    assert row["status"] == "acked"
    assert row["clob_order_id"] == "0xopen"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_dry_run_uses_open_order_snapshot(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xopen")
    exchange = FakeExchange(
        {"0xopen": {}},
        open_orders=[{"orderID": "0xopen", "status": "LIVE"}],
    )

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=False)

    assert exchange.open_order_calls == 1
    assert summary["attached_clob_id"] == 1
    assert summary["missing_on_clob"] == 0
    assert summary["mutated"] == 0


@pytest.mark.asyncio
async def test_reconcile_apply_does_not_mark_missing_when_fingerprint_matches(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(
        conn,
        order_hash="0xhash",
        clob_token_id="token-no",
        posted_price=0.25,
        posted_shares=100.0,
    )
    exchange = FakeExchange(
        {"0xhash": {}},
        open_orders=[
            {
                "orderID": "0xdifferent-order-id",
                "asset_id": "token-no",
                "side": "BUY",
                "price": "0.25",
                "originalSize": "100",
            }
        ],
    )

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, clob_order_id, terminal_reason FROM v2_orders").fetchone()
    assert summary["present_in_open_orders"] == 0
    assert summary["attached_clob_id"] == 1
    assert summary["fingerprint_match_count"] == 1
    assert summary["missing_on_clob"] == 0
    assert summary["mutated"] == 1
    assert row["status"] == "acked"
    assert row["clob_order_id"] == "0xdifferent-order-id"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_skips_race_when_row_changes_after_scan(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xrace")

    def attach_during_lookup(order_hash):
        conn.execute(
            "UPDATE v2_orders SET clob_order_id = '0xattached' WHERE order_hash = ?",
            (order_hash,),
        )
        conn.commit()

    exchange = FakeExchange({"0xrace": {}}, open_orders=[], on_get=attach_during_lookup)

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, clob_order_id, terminal_reason FROM v2_orders").fetchone()
    assert summary["missing_on_clob"] == 0
    assert summary["order_ids"] == []
    assert summary["lookup_failed"] == 1
    assert summary["skipped_race"] == 0
    assert summary["mutated"] == 0
    assert row["status"] == "sent"
    assert row["clob_order_id"] == "0xattached"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_rechecks_open_orders_before_missing_mutation(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xrace-open")

    def open_order_appears_during_lookup(order_hash):
        exchange.open_orders = [{"orderID": order_hash, "status": "LIVE"}]

    exchange = FakeExchange(
        {"0xrace-open": {"status": "not found"}},
        open_orders=[],
        on_get=open_order_appears_during_lookup,
    )

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=True,
        limit=20,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute(
        "SELECT status, clob_order_id, terminal_reason, updated_at FROM v2_orders"
    ).fetchone()
    assert exchange.open_order_calls == 2
    assert summary["attached_clob_id"] == 1
    assert summary["missing_on_clob"] == 0
    assert summary["order_ids"] == []
    assert summary["skipped_race"] == 1
    assert summary["mutated"] == 1
    assert dict(row) == {
        "status": "acked",
        "clob_order_id": "0xrace-open",
        "terminal_reason": None,
        "updated_at": "2026-05-14T12:00:00+00:00",
    }


@pytest.mark.asyncio
async def test_reconcile_apply_rechecks_hash_status_before_missing_mutation(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xrace-get")

    def order_appears_during_apply_recheck(order_hash):
        if len(exchange.calls) == 2:
            exchange.responses[order_hash] = {"orderID": "0xrace-get"}

    exchange = FakeExchange(
        {"0xrace-get": {"status": "not found"}},
        open_orders=[],
        on_get=order_appears_during_apply_recheck,
    )

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=True,
        limit=20,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute(
        "SELECT status, clob_order_id, terminal_reason, updated_at FROM v2_orders"
    ).fetchone()
    assert exchange.calls == ["0xrace-get", "0xrace-get"]
    assert summary["attached_clob_id"] == 1
    assert summary["missing_on_clob"] == 0
    assert summary["order_ids"] == []
    assert summary["skipped_race"] == 1
    assert summary["mutated"] == 1
    assert dict(row) == {
        "status": "acked",
        "clob_order_id": "0xrace-get",
        "terminal_reason": None,
        "updated_at": "2026-05-14T12:00:00+00:00",
    }


@pytest.mark.asyncio
async def test_reconcile_apply_ignores_incompatible_side_fingerprint(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(
        conn,
        order_hash="0xincompatible-side",
        clob_token_id="token-no",
        posted_price=0.25,
        posted_shares=100.0,
    )
    exchange = FakeExchange(
        {"0xincompatible-side": {"status": "not found"}},
        open_orders=[
            {
                "orderID": "0xdifferent-order-id",
                "asset_id": "token-no",
                "side": "SELL",
                "price": "0.25",
                "originalSize": "100",
            }
        ],
    )

    def clear_incompatible_order_before_apply(order_hash):
        exchange.open_orders = []

    exchange.on_get = clear_incompatible_order_before_apply

    summary = await reconcile_ghost_orders(
        conn,
        exchange=exchange,
        apply=True,
        limit=20,
        now=datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc),
    )

    row = conn.execute("SELECT status, terminal_reason, updated_at FROM v2_orders").fetchone()
    assert exchange.open_order_calls == 2
    assert summary["present_in_open_orders"] == 0
    assert summary["fingerprint_match_count"] == 0
    assert summary["missing_on_clob"] == 1
    assert summary["mutated"] == 1
    assert row["status"] == "cancelled"
    assert row["terminal_reason"] == TERMINAL_REASON
    assert row["updated_at"] == "2026-05-14T12:00:00+00:00"


@pytest.mark.asyncio
async def test_reconcile_apply_attaches_live_clob_id(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xlive")
    exchange = FakeExchange(
        {"0xlive": {"orderID": "0xclob-live", "status": "LIVE"}}, open_orders=[]
    )

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, clob_order_id, terminal_reason FROM v2_orders").fetchone()
    assert summary["attached_clob_id"] == 1
    assert summary["mutated"] == 1
    assert row["status"] == "acked"
    assert row["clob_order_id"] == "0xclob-live"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_attaches_live_clob_id_without_downgrading_partial(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xlive", status="partial")
    exchange = FakeExchange(
        {"0xlive": {"orderID": "0xclob-live", "status": "LIVE"}}, open_orders=[]
    )

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, clob_order_id, terminal_reason FROM v2_orders").fetchone()
    assert summary["attached_clob_id"] == 1
    assert summary["mutated"] == 1
    assert row["status"] == "partial"
    assert row["clob_order_id"] == "0xclob-live"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_none_lookup_does_not_cancel(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xerror")
    exchange = FakeExchange({"0xerror": None}, open_orders=[])

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders").fetchone()
    assert summary["lookup_failed"] == 1
    assert summary["mutated"] == 0
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_refuses_to_mutate_when_preflight_fails(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {}}, open_orders=None)

    with pytest.raises(RuntimeError, match="preflight failed"):
        await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=20)

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders").fetchone()
    assert exchange.open_order_calls == 1
    assert exchange.calls == []
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_requires_positive_limit(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {}}, open_orders=[])

    with pytest.raises(ValueError, match="positive --limit"):
        await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=None)

    with pytest.raises(ValueError, match="positive --limit"):
        await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=0)

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders").fetchone()
    assert exchange.open_order_calls == 0
    assert exchange.calls == []
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_apply_rejects_unbounded_large_limit(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {}}, open_orders=[])

    with pytest.raises(ValueError, match="limit must be <= 20"):
        await reconcile_ghost_orders(conn, exchange=exchange, apply=True, limit=10_000)

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders").fetchone()
    assert exchange.open_order_calls == 0
    assert exchange.calls == []
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None


@pytest.mark.asyncio
async def test_reconcile_dry_run_requires_open_order_snapshot_for_missing_proof(tmp_path):
    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")
    exchange = FakeExchange({"0xmissing": {"status": "not found"}}, open_orders=None)

    summary = await reconcile_ghost_orders(conn, exchange=exchange, apply=False)

    assert summary["preflight_open_orders_ok"] is False
    assert summary["lookup_failed"] == 1
    assert summary["missing_on_clob"] == 0
    assert summary["order_ids"] == []
    assert exchange.calls == []


@pytest.mark.asyncio
async def test_reconcile_apply_refuses_when_open_order_snapshot_unavailable(tmp_path):
    class NoOpenOrdersExchange:
        async def get_order(self, order_hash):
            return {}

    conn = _setup_db(tmp_path)
    _insert_order(conn, order_hash="0xmissing")

    with pytest.raises(RuntimeError, match="preflight unavailable"):
        await reconcile_ghost_orders(conn, exchange=NoOpenOrdersExchange(), apply=True, limit=20)

    row = conn.execute("SELECT status, terminal_reason FROM v2_orders").fetchone()
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None
