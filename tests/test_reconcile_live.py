from __future__ import annotations

import sqlite3

from scripts.reconcile_live import reconcile


class StubDataAPIClient:
    positions = []

    def get_positions(self):
        return list(self.positions)


class StubPositionManager:
    last_instance = None

    def __init__(self, *args, **kwargs):
        self.create_calls = []
        StubPositionManager.last_instance = self

    def create_position(self, order_dict):
        self.create_calls.append(order_dict)
        return 900 + len(self.create_calls)


def _init_db(db_path: str):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            condition_id TEXT,
            clob_token_id TEXT,
            lead_hours REAL,
            status TEXT,
            mode TEXT,
            clob_order_id TEXT,
            created_at TEXT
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
            status TEXT,
            mode TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            cumulative_filled REAL
        )
        """
    )
    conn.commit()
    conn.close()


def _conn_factory(db_path: str):
    def _connect(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    return _connect


def test_reconcile_live_does_not_recreate_closed_tracked_positions(tmp_path, capsys):
    from unittest.mock import patch

    db_path = str(tmp_path / "reconcile_live_closed.db")
    _init_db(db_path)

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            1,
            "Shanghai",
            "2026-04-23",
            "15°C",
            "NO",
            0.72,
            27.01,
            0.05,
            "ols",
            "cond-closed",
            "token-closed",
            24,
            "filled",
            "live",
            "clob-closed",
            "2026-04-23T00:00:00+00:00",
        ],
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [1, 1, "Shanghai", "2026-04-23", "15°C", "NO", "closed", "live"],
    )
    conn.commit()
    conn.close()

    StubDataAPIClient.positions = [
        {
            "conditionId": "cond-closed",
            "title": "Will the highest temperature in Shanghai be 15°C on April 23?",
            "outcome": "No",
            "size": 27.01,
            "currentValue": 27.0,
            "avgPrice": 0.72,
            "redeemable": False,
        }
    ]
    StubPositionManager.last_instance = None

    with patch("scripts.reconcile_live.get_conn", side_effect=_conn_factory(db_path)):
        with patch("scripts.reconcile_live.DataAPIClient", return_value=StubDataAPIClient()):
            with patch("v2.position_manager.PositionManager", StubPositionManager):
                reconcile(fix=True)

    captured = capsys.readouterr().out
    assert "Tracked but closed in DB: 1" in captured
    assert "Missing from DB: 0" in captured
    assert "No untracked live positions to create." in captured
    assert (
        StubPositionManager.last_instance is None
        or not StubPositionManager.last_instance.create_calls
    )

    conn = sqlite3.connect(db_path)
    pos_count = conn.execute("SELECT COUNT(*) FROM v2_positions").fetchone()[0]
    conn.close()
    assert pos_count == 1


def test_reconcile_live_fix_prefers_fill_backed_order(tmp_path):
    from unittest.mock import patch

    db_path = str(tmp_path / "reconcile_live_prefers_fill.db")
    _init_db(db_path)

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            10,
            "Shanghai",
            "2026-04-23",
            "15°C",
            "NO",
            0.72,
            27.01,
            0.05,
            "ols",
            "cond-fill",
            "token-rejected",
            24,
            "rejected",
            "live",
            None,
            "2026-04-23T08:07:45+00:00",
        ],
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            9,
            "Shanghai",
            "2026-04-23",
            "15°C",
            "NO",
            0.72,
            27.01,
            0.05,
            "ols",
            "cond-fill",
            "token-filled",
            24,
            "filled",
            "live",
            "clob-filled",
            "2026-04-23T07:38:14+00:00",
        ],
    )
    conn.execute("INSERT INTO v2_fills (order_id, cumulative_filled) VALUES (?, ?)", [9, 27.01])
    conn.commit()
    conn.close()

    StubDataAPIClient.positions = [
        {
            "conditionId": "cond-fill",
            "title": "Will the highest temperature in Shanghai be 15°C on April 23?",
            "outcome": "No",
            "size": 27.01,
            "currentValue": 27.0,
            "avgPrice": 0.72,
            "redeemable": False,
        }
    ]
    StubPositionManager.last_instance = None

    with patch("scripts.reconcile_live.get_conn", side_effect=_conn_factory(db_path)):
        with patch("scripts.reconcile_live.DataAPIClient", return_value=StubDataAPIClient()):
            with patch("v2.position_manager.PositionManager", StubPositionManager):
                reconcile(fix=True)

    assert StubPositionManager.last_instance is not None
    assert len(StubPositionManager.last_instance.create_calls) == 1
    assert StubPositionManager.last_instance.create_calls[0]["id"] == 9

    conn = sqlite3.connect(db_path)
    statuses = dict(conn.execute("SELECT id, status FROM v2_orders").fetchall())
    conn.close()
    assert statuses[9] == "filled"
    assert statuses[10] == "rejected"
