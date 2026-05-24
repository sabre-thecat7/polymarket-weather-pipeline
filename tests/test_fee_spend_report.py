import json
import sqlite3
from datetime import datetime, timezone

import scripts.report_fee_spend as fee_spend
from scripts.report_fee_spend import build_report_from_conn, classify_trade_roles, render_markdown


def _make_conn(tmp_path):
    conn = sqlite3.connect(tmp_path / "trading.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            mode TEXT,
            clob_order_id TEXT,
            order_hash TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            status TEXT,
            order_action TEXT,
            signal_source TEXT,
            execution_algo TEXT,
            lead_hours INTEGER,
            exit_reason TEXT,
            created_at TEXT
        );
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            shares_filled REAL,
            fill_price REAL,
            fill_ts TEXT
        );
        """
    )
    return conn


def _insert_order_and_fill(
    conn,
    *,
    order_id,
    clob_order_id,
    order_hash=None,
    shares=10.0,
    price=0.4,
    fill_ts="2026-05-24T11:00:00Z",
):
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, mode, clob_order_id, order_hash, city, market_date,
            bucket, side, status, order_action, signal_source, execution_algo,
            lead_hours, exit_reason, created_at
        ) VALUES (
            ?, 'live', ?, ?, 'NYC', '2026-05-24', '80-81', 'YES', 'filled',
            'BUY', 'xgb', 'd0_xgb_running_max_limit_escalation', 0, NULL, ?
        )
        """,
        (order_id, clob_order_id, order_hash, fill_ts),
    )
    conn.execute(
        """
        INSERT INTO v2_fills (order_id, shares_filled, fill_price, fill_ts)
        VALUES (?, ?, ?, ?)
        """,
        (order_id, shares, price, fill_ts),
    )


def test_build_report_classifies_taker_maker_and_unknown(tmp_path):
    conn = _make_conn(tmp_path)
    _insert_order_and_fill(conn, order_id=1, clob_order_id="taker-1", shares=10, price=0.4)
    _insert_order_and_fill(conn, order_id=2, clob_order_id="maker-1", shares=20, price=0.6)
    _insert_order_and_fill(conn, order_id=3, clob_order_id="unknown-1", shares=30, price=0.7)

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-24T12:00:00Z",
        clob_trades=[
            {"taker_order_id": "taker-1"},
            {"maker_orders": [{"order_id": "maker-1"}]},
        ],
    )

    assert report["summary"]["fill_count"] == 3
    assert report["summary"]["order_count"] == 3
    assert report["summary"]["fee_role_counts"] == {"maker": 1, "taker": 1, "unknown": 1}
    assert report["summary"]["classified_taker_fee"] == 10 * 0.05 * 0.4 * (1 - 0.4)
    assert report["summary"]["classified_total_fee"] == report["summary"]["classified_taker_fee"]
    assert report["summary"]["total_conservative_fee"] == (
        report["summary"]["classified_taker_fee"] + report["summary"]["unknown_conservative_fee"]
    )
    assert report["summary"]["maker_notional"] == 20 * 0.6
    assert report["summary"]["taker_notional"] == 10 * 0.4
    assert report["summary"]["unknown_notional"] == 30 * 0.7
    assert report["summary"]["unknown_conservative_fee"] == 30 * 0.05 * 0.7 * (1 - 0.7)
    assert report["summary"]["matched_order_count"] == 2
    assert report["summary"]["unmatched_order_count"] == 1
    assert "fee_role" in report["groups"]
    role_groups = {row["value"]: row for row in report["groups"]["fee_role"]}
    assert role_groups["maker"]["classified_taker_fee"] == 0
    assert role_groups["maker"]["total_conservative_fee"] == 0
    assert role_groups["maker"]["maker_notional"] == 20 * 0.6
    assert role_groups["unknown"]["unknown_conservative_fee"] == 30 * 0.05 * 0.7 * (1 - 0.7)


def test_build_report_handles_clob_unavailable(tmp_path):
    conn = _make_conn(tmp_path)
    _insert_order_and_fill(conn, order_id=1, clob_order_id="clob-1", shares=5, price=0.2)

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-24T12:00:00Z",
        clob_trades=None,
        clob_error="RuntimeError",
    )

    assert report["summary"]["fee_role_counts"] == {"unknown": 1}
    assert report["summary"]["unknown_conservative_fee"] == 5 * 0.05 * 0.2 * (1 - 0.2)
    assert report["clob_error"] == "RuntimeError"


def test_build_report_does_not_classify_by_order_hash_only(tmp_path):
    conn = _make_conn(tmp_path)
    _insert_order_and_fill(
        conn,
        order_id=1,
        clob_order_id=None,
        order_hash="hash-1",
        shares=5,
        price=0.2,
    )

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-24T12:00:00Z",
        clob_trades=[{"taker_order_id": "hash-1"}],
    )

    assert report["summary"]["fee_role_counts"] == {"unknown": 1}
    assert report["summary"]["classified_taker_fee"] == 0
    assert report["summary"]["unknown_conservative_fee"] == 5 * 0.05 * 0.2 * (1 - 0.2)


def test_build_report_fails_closed_without_mode_column(tmp_path):
    conn = sqlite3.connect(tmp_path / "trading.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            clob_order_id TEXT
        );
        CREATE TABLE v2_fills (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            shares_filled REAL,
            fill_price REAL,
            fill_ts TEXT
        );
        INSERT INTO v2_orders (id, clob_order_id) VALUES (1, 'clob-1');
        INSERT INTO v2_fills (order_id, shares_filled, fill_price, fill_ts)
        VALUES (1, 5, 0.2, '2026-05-24T11:00:00Z');
        """
    )

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-24T12:00:00Z",
        clob_trades=[{"taker_order_id": "clob-1"}],
    )

    assert report["summary"]["fill_count"] == 0
    assert "v2_orders.mode" in report["schema_missing"]


def test_json_and_markdown_outputs_include_fee_fields(tmp_path):
    conn = _make_conn(tmp_path)
    _insert_order_and_fill(conn, order_id=1, clob_order_id="taker-1", shares=10, price=0.4)

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-24T12:00:00Z",
        clob_trades=[{"taker_order_id": "taker-1"}],
    )

    payload = json.loads(json.dumps(report))
    markdown = render_markdown(report)

    assert payload["summary"]["classified_taker_fee"] == 10 * 0.05 * 0.4 * (1 - 0.4)
    assert "Classified Taker Fee" in markdown
    assert "Unknown Conservative Fee" in markdown


def test_classify_trade_roles_ignores_unsupported_top_level_order_id():
    roles = classify_trade_roles(
        [
            {"order_id": "top-level-should-not-count"},
            {"orderID": "top-level-camel-should-not-count"},
            {
                "taker_order_id": "taker-1",
                "maker_orders": [{"order_id": "maker-1"}, {"orderID": "maker-2"}],
            },
        ]
    )

    assert roles == {
        "taker-1": "taker",
        "maker-1": "maker",
        "maker-2": "maker",
    }


def test_classify_trade_roles_demotes_mixed_role_order_to_unknown():
    roles = classify_trade_roles(
        [
            {
                "taker_order_id": "mixed-1",
                "maker_orders": [{"order_id": "mixed-1"}],
            },
        ]
    )

    assert roles == {"mixed-1": "unknown"}


def test_fetch_clob_trades_uses_readonly_derivation_and_cutoff(monkeypatch):
    calls = {}

    class FakeClient:
        def create_or_derive_api_key(self):
            raise AssertionError("create_or_derive_api_key should not be called")

        def derive_api_key(self):
            calls["derived"] = True
            return {"api_key": "readonly"}

        def set_api_creds(self, creds):
            calls["creds"] = creds

        def get_trades(self, params=None):
            calls["after"] = params.after
            return [{"taker_order_id": "order-1"}, "bad-row"]

    def fake_create_clob_client(**kwargs):
        calls["create_kwargs"] = kwargs
        return FakeClient()

    monkeypatch.setattr("v2.clob_client.create_clob_client", fake_create_clob_client)

    trades, error = fee_spend._fetch_clob_trades(datetime(2026, 5, 24, 12, 0, tzinfo=timezone.utc))

    assert error is None
    assert trades == [{"taker_order_id": "order-1"}]
    assert calls["create_kwargs"] == {"set_api_creds": False}
    assert calls["derived"] is True
    assert calls["creds"] == {"api_key": "readonly"}
    assert calls["after"] == 1779624000
