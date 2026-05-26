import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


def _run(coro):
    return asyncio.run(coro)


def _create_dashboard_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            shares REAL,
            edge REAL,
            simulated_fill_price REAL,
            status TEXT,
            size_usd REAL,
            lead_hours INTEGER,
            mode TEXT,
            signal_source TEXT,
            reject_reason TEXT,
            order_action TEXT,
            ts TEXT,
            created_at TEXT,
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
            mode TEXT,
            exit_ts TEXT,
            exit_price REAL,
            resolution_source TEXT,
            market_date_extra TEXT
        )"""
    )
    conn.commit()


def _connect(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _d0_test_price_band(price: float) -> str:
    if price < 0.85:
        return "<85c"
    if price < 0.95:
        return "85-95c"
    if price < 0.98:
        return "95-98c"
    if price < 0.99:
        return "98-99c"
    return "99c+"


def _seed_d0_shadow_candidate(
    conn: sqlite3.Connection,
    *,
    key_suffix: str,
    city: str = "Hong Kong",
    market_date: str = "2026-05-11",
    bucket: str = "25",
    side: str = "NO",
    paper_status: str = "paper_filled",
    paper_reason: str = "crossed_snapshot_ask",
    settled_status: str = "unresolved",
    entry_price: float = 0.39,
    notional: float | None = None,
    replay_ts: str | None = None,
) -> None:
    from wallet_analytics.d0_shadow_store import (
        ensure_d0_shadow_schema,
        record_d0_shadow_run,
        upsert_d0_shadow_candidates,
    )

    if replay_ts is None:
        replay_ts = datetime.now(timezone.utc).isoformat()
    is_fill = paper_status == "paper_filled"
    fill_shares = 100.0 if is_fill else None
    fill_notional = (
        notional
        if notional is not None
        else round(entry_price * fill_shares, 10)
        if is_fill and fill_shares is not None
        else None
    )
    run_id = "run-d0-dashboard"
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id=run_id,
        run_ts=replay_ts,
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    candidate_key = f"{city}|{market_date}|{bucket}|{side}|{key_suffix}"
    upsert_d0_shadow_candidates(
        conn,
        run_id=run_id,
        candidates=[
            {
                "candidate_key": candidate_key,
                "replay_ts": replay_ts,
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "side": side,
                "candidate_class": "d0_tail_threshold_lock",
                "strategy_variant": "running_max_only",
                "observed_running_max": 81.0,
                "observed_max_source": "metar",
                "observed_max_age_min": 12.0,
                "remaining_cross_prob": 0.0,
                "entry_price": entry_price,
                "market_yield": round(1.0 - entry_price, 4),
                "price_band": _d0_test_price_band(entry_price),
                "source_confidence": "ready",
                "wallet_participation": "absent",
                "tail_loss_flag": 0,
                "decision_label": "pre-lock candidate",
                "quote_fetch_ts": replay_ts,
                "paper_status": paper_status,
                "paper_fill_price": entry_price if is_fill else None,
                "paper_fill_shares": fill_shares,
                "paper_notional": fill_notional,
                "paper_fill_reason": paper_reason,
            }
        ],
    )
    if settled_status == "settled":
        conn.execute(
            """
            UPDATE d0_shadow_candidates
            SET settled_status = 'settled',
                final_wu_max = 27.0,
                settled_win = 1,
                gross_profit = 61.0,
                gross_loss = 0.0,
                net_pnl = 61.0,
                settled_at = '2026-05-12T12:00:00+00:00'
            WHERE candidate_key = ?
            """,
            [candidate_key],
        )
        conn.commit()


def test_seed_d0_shadow_candidate_supports_fill_no_fill_and_settlement(tmp_path):
    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(conn, key_suffix="fill", entry_price=0.93, settled_status="settled")
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    rows = conn.execute(
        "SELECT paper_status, paper_fill_reason, paper_fill_price, paper_notional, price_band, settled_status, net_pnl FROM d0_shadow_candidates ORDER BY bucket"
    ).fetchall()
    conn.close()

    assert len(rows) == 2
    assert rows[0][0] == "no_fill_late_price"
    assert rows[0][1] == "price_band_99c+"
    assert rows[0][2] is None
    assert rows[0][3] is None
    assert rows[0][4] == "99c+"
    assert rows[1][0] == "paper_filled"
    assert rows[1][2] == 0.93
    assert rows[1][3] == 93.0
    assert rows[1][4] == "85-95c"
    assert rows[1][5] == "settled"
    assert rows[1][6] == 61.0


def test_orders_include_d0_running_max_fills_and_no_fills(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="fill",
        paper_status="paper_filled",
        paper_reason="crossed_snapshot_ask",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="26",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.orders(mode="dry"))

    shadow_rows = [
        row for row in payload["orders"] if row.get("source_table") == "d0_shadow_candidates"
    ]
    assert len(shadow_rows) == 2
    assert {row["status"] for row in shadow_rows} == {"filled", "rejected"}
    assert {row["paper_status"] for row in shadow_rows} == {
        "paper_filled",
        "no_fill_late_price",
    }

    filled = next(row for row in shadow_rows if row["status"] == "filled")
    assert filled["signal_source"] == "running_max"
    assert filled["lead_label"] == "D-0"
    assert filled["synthetic"] is True
    assert filled["size_usd"] == 39.0
    assert filled["simulated_fill_price"] == 0.39

    rejected = next(row for row in shadow_rows if row["status"] == "rejected")
    assert rejected["reject_reason"] == "price_band_99c+"
    assert rejected["size_usd"] == 0.0
    assert payload["d0_shadow_order_counts"] == {"filled": 1, "rejected": 1, "total": 2}


def test_orders_include_reject_reason_for_oms_rows(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            reject_reason, order_action, ts, created_at
        ) VALUES (
            1, 'Austin', '2026-05-12', '80-81', 'YES', 0.10, 0.0, 0.05,
            NULL, 'rejected', 12.0, 18, 'dry', 'ols',
            'd1_yes_lotto_price_not_lotto', 'BUY', ?, ?
        )""",
        [now, now],
    )
    conn.commit()
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.orders(mode="dry"))

    row = payload["orders"][0]
    assert row["status"] == "rejected"
    assert row["reject_reason"] == "d1_yes_lotto_price_not_lotto"
    assert row["lead_label"] == "D-1"


def test_orders_include_cancelled_d1_yes_lotto_attempts(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            reject_reason, order_action, ts, created_at, execution_algo
        ) VALUES (
            1, 'Shanghai', '2026-05-14', '≤22°C', 'YES', 0.049, 12.0, 0.11,
            NULL, 'cancelled', 0.60, 19, 'live', 'ols',
            NULL, 'BUY', ?, ?, 'd1_yes_lotto_limit_escalation'
        )""",
        [now, now],
    )
    conn.commit()
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.orders(mode="live"))

    assert len(payload["orders"]) == 1
    row = payload["orders"][0]
    assert row["side"] == "YES"
    assert row["status"] == "cancelled"
    assert row["lead_label"] == "D-1"
    assert row["city"] == "Shanghai"
    assert row["bucket"] == "≤22°C"


def test_orders_mix_d0_shadow_rows_with_oms_rows_sorted_and_limited(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)

    base_ts = datetime.now(timezone.utc) - timedelta(minutes=1)
    for index in range(101):
        ts = (base_ts - timedelta(minutes=index)).isoformat()
        conn.execute(
            """INSERT INTO v2_orders (
                id, ts, city, market_date, bucket, side, price, size_usd,
                shares, edge, signal_source, status, mode, lead_hours,
                simulated_fill_price, order_action, created_at, execution_algo
            ) VALUES (?, ?, 'Austin', '2026-05-11', '80-81', 'YES', 0.2, 20.0,
                      100.0, 0.06, 'ols', 'filled', 'dry', 5, 0.2, 'BUY', ?, 'passive')""",
            [index + 1, ts, ts],
        )

    _seed_d0_shadow_candidate(
        conn,
        key_suffix="newest",
        paper_status="paper_filled",
        paper_reason="crossed_snapshot_ask",
        entry_price=0.39,
        notional=39.0,
    )
    conn.commit()
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.orders(mode="dry"))

    assert len(payload["orders"]) == 100
    assert payload["orders"][0]["source_table"] == "d0_shadow_candidates"
    ts_values = [row["ts"] for row in payload["orders"]]
    assert ts_values == sorted(ts_values, reverse=True)
    assert payload["d0_shadow_order_counts"]["total"] == 1


def test_orders_preserve_d0_shadow_rows_when_oms_rows_fill_recent_cap(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)

    now = datetime.now(timezone.utc)
    d0_ts = (now - timedelta(hours=1)).isoformat()
    for index in range(110):
        ts = (now - timedelta(seconds=index)).isoformat()
        conn.execute(
            """INSERT INTO v2_orders (
                id, ts, city, market_date, bucket, side, price, size_usd,
                shares, edge, signal_source, status, mode, lead_hours,
                simulated_fill_price, order_action, created_at, execution_algo
            ) VALUES (?, ?, 'Austin', '2026-05-11', '80-81', 'YES', 0.2, 20.0,
                      100.0, 0.06, 'ols', 'filled', 'dry', 5, 0.2, 'BUY', ?, 'passive')""",
            [index + 1, ts, ts],
        )

    _seed_d0_shadow_candidate(
        conn,
        key_suffix="crowded",
        paper_status="paper_filled",
        paper_reason="crossed_snapshot_ask",
        entry_price=0.39,
        notional=39.0,
        replay_ts=d0_ts,
    )
    conn.commit()
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.orders(mode="dry"))

    assert len(payload["orders"]) == 100
    assert any(row.get("source_table") == "d0_shadow_candidates" for row in payload["orders"])
    assert payload["d0_shadow_order_counts"]["total"] == 1


def _insert_open_buy(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    position_id: int,
    city: str,
    lead_hours: int,
    cost: float,
    source: str = "ols",
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            order_action, ts, created_at
        ) VALUES (?, ?, '2026-05-12', '80-81', 'YES', 0.2, ?, 0.08, 0.2,
                  'filled', ?, ?, 'dry', ?, 'BUY', ?, ?)""",
        [order_id, city, cost / 0.2, cost, lead_hours, source, now, now],
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            tp_activated, trail_peak, pnl, status, mode, exit_ts
        ) VALUES (?, ?, ?, '2026-05-12', '80-81', 'YES', 0.2, ?, ?, 'yes_lotto',
                  3.0, 0.15, 0.75, 0, 0.2, 0, 'open', 'dry', NULL)""",
        [position_id, order_id, city, cost / 0.2, cost],
    )


def test_risk_budget_excludes_sell_exits_and_splits_d0_d1_d2(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)

    _insert_open_buy(conn, order_id=1, position_id=101, city="Austin", lead_hours=5, cost=20.0)
    _insert_open_buy(conn, order_id=2, position_id=102, city="Seattle", lead_hours=18, cost=30.0)
    _insert_open_buy(conn, order_id=3, position_id=103, city="Warsaw", lead_hours=36, cost=40.0)

    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            order_action, ts, created_at
        ) VALUES (4, 'Seattle', '2026-05-12', '80-81', 'YES', 0.8, 1248.75,
                  0.0, 0.8, 'filled', 999.0, NULL, 'dry', 'tp_exit',
                  'SELL', ?, ?)""",
        [now, now],
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            tp_activated, trail_peak, pnl, status, mode, exit_ts
        ) VALUES (104, 4, 'Seattle', '2026-05-12', '80-81', 'YES', 0.8,
                  1248.75, 999.0, 'tp_exit', 3.0, 0.15, 0.75, 0, 0.8, 0,
                  'open', 'dry', NULL)"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            reject_reason, order_action, ts, created_at
        ) VALUES
          (5, 'Austin', '2026-05-12', '80-81', 'YES', 0.2, 0.0, 0.08, NULL,
           'rejected', 10.0, 5, 'dry', 'ols', 'duplicate_order_exists',
           'BUY', ?, ?),
          (6, 'Warsaw', '2026-05-12', '80-81', 'NO', 0.32, 0.0, 0.04, NULL,
           'rejected', 11.0, 36, 'dry', 'ols', 'below_min_shares', 'BUY',
           ?, ?)""",
        [now, now, now, now],
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            order_action, ts, created_at
        ) VALUES (7, 'Seattle', '2026-05-12', '82-83', 'YES', 0.2, 3885.0,
                  0.07, 0.2, 'filled', 777.0, 18, 'dry', 'ols',
                  'BUY', ?, ?)""",
        [now, now],
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            tp_activated, trail_peak, pnl, status, mode, exit_ts
        ) VALUES (107, 7, 'Seattle', '2026-05-12', '82-83', 'YES', 0.2, 100.0,
                  20.0, 'yes_lotto', 3.0, 0.15, 0.75, 0, 0.2, 0, 'open',
                  'legacy', NULL)"""
    )
    conn.commit()
    conn.close()

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("v2.bankroll.effective_bankroll", return_value=1000.0),
    ):
        payload = _run(dashboard_v2_api.risk(mode="dry"))

    assert payload["deployed"] == 90.0
    assert payload["deployed_d0"] == 20.0
    assert payload["deployed_d1"] == 30.0
    assert payload["deployed_d2"] == 40.0
    assert payload["daily_loss_cap"] == 0.0
    assert payload["daily_loss_cap_enabled"] is False
    assert payload["pnl_pct_of_cap"] == 0.0
    assert payload["positions_d0"] == 1
    assert payload["positions_d1"] == 1
    assert payload["positions_d2"] == 1
    assert payload["rejections_today"] == 2
    assert payload["reject_reasons_today"] == [
        {"reason": "below_min_shares", "count": 1, "size_usd": 11.0},
        {"reason": "duplicate_order_exists", "count": 1, "size_usd": 10.0},
    ]
    assert payload["rejects_by_lead_today"] == [
        {"lead": "D-0", "reason": "duplicate_order_exists", "count": 1, "size_usd": 10.0},
        {"lead": "D-2", "reason": "below_min_shares", "count": 1, "size_usd": 11.0},
    ]


def test_risk_daily_loss_cap_disabled_zeroes_loss_progress_with_negative_pnl(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)

    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            tp_activated, trail_peak, pnl, status, mode, exit_ts
        ) VALUES (201, 2001, 'Austin', '2026-05-22', '80-81', 'YES', 0.2,
                  100.0, 20.0, 'settled', 3.0, 0.15, 0.75, 0, 0.2, -250.0,
                  'closed', 'dry', ?)""",
        [now],
    )
    conn.commit()
    conn.close()

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("v2.bankroll.effective_bankroll", return_value=1000.0),
    ):
        payload = _run(dashboard_v2_api.risk(mode="dry"))

    assert payload["daily_pnl"] == -250.0
    assert payload["daily_loss_cap"] == 0.0
    assert payload["daily_loss_cap_enabled"] is False
    assert payload["pnl_pct_of_cap"] == 0.0


def test_loss_cap_dashboard_values_disabled():
    import dashboard_v2_api

    values = dashboard_v2_api._loss_cap_dashboard_values(daily_pnl=-900.0, bankroll=1000.0)

    assert values == {
        "daily_loss_cap_enabled": False,
        "loss_cap": 0.0,
        "daily_loss_cap": 0.0,
        "pnl_pct_of_cap": 0.0,
    }


def test_daily_pnl_health_check_removes_cap_wording_when_loss_cap_disabled():
    import dashboard_v2_api

    status, value, detail = dashboard_v2_api._daily_pnl_health_check(
        daily_pnl=-250.0,
        bankroll=1000.0,
    )

    assert status == "FAIL"
    assert value == "$-250"
    assert detail == "Daily loss 25% of bankroll"
    assert "cap" not in detail.lower()


def test_dashboard_daily_pnl_bar_does_not_divide_by_disabled_loss_cap():
    html = Path("static/dashboard.html").read_text()

    assert (
        "const dailyLossCapEnabled = data.daily_loss_cap_enabled !== false && dailyLossCap > 0;"
        in html
    )
    assert "cap disabled" in html
    assert "${fmt(data.daily_pnl)} / ${fmt(data.daily_loss_cap)}" in html
    assert 'style="width: ${dailyPnlWidth}%"' in html
    assert "Math.abs(data.daily_pnl) / Math.abs(data.daily_loss_cap)" not in html


def test_risk_supports_older_orders_schema_without_action_reason_or_lead(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading_old.db")
    conn = _connect(db_path)
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            shares REAL,
            edge REAL,
            simulated_fill_price REAL,
            status TEXT,
            size_usd REAL,
            mode TEXT,
            signal_source TEXT,
            ts TEXT,
            created_at TEXT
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
            mode TEXT,
            exit_ts TEXT
        )"""
    )

    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, mode, signal_source, ts, created_at
        ) VALUES (1, 'Austin', '2026-05-12', '80-81', 'YES', 0.25, 100.0,
                  0.06, 0.25, 'filled', 25.0, 'dry', 'ols', ?, ?)""",
        [now, now],
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, pnl, status, mode, exit_ts
        ) VALUES (101, 1, 'Austin', '2026-05-12', '80-81', 'YES', 0.25,
                  100.0, 25.0, 0, 'open', 'dry', NULL)"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, mode, signal_source, ts, created_at
        ) VALUES (2, 'Austin', '2026-05-12', '80-81', 'YES', 0.25, 0.0,
                  0.06, NULL, 'rejected', 10.0, 'dry', 'ols', ?, ?)""",
        [now, now],
    )
    conn.commit()
    conn.close()

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("v2.bankroll.effective_bankroll", return_value=1000.0),
    ):
        payload = _run(dashboard_v2_api.risk(mode="dry"))

    assert payload["deployed"] == 25.0
    assert payload["deployed_d0"] == 0.0
    assert payload["deployed_d1"] == 0.0
    assert payload["deployed_d2"] == 0.0
    assert payload["positions_d0"] == 0
    assert payload["positions_d1"] == 0
    assert payload["positions_d2"] == 0
    assert payload["rejections_today"] == 1
    assert payload["reject_reasons_today"] == [{"reason": "unknown", "count": 1, "size_usd": 10.0}]
    assert payload["rejects_by_lead_today"] == [
        {"lead": "unknown", "reason": "unknown", "count": 1, "size_usd": 10.0}
    ]


def test_positions_expose_entry_strategy_without_overwriting_exit_strategy(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _insert_open_buy(
        conn,
        order_id=10,
        position_id=110,
        city="Austin",
        lead_hours=5,
        cost=25.0,
        source="running_max",
    )
    _insert_open_buy(
        conn,
        order_id=11,
        position_id=111,
        city="Warsaw",
        lead_hours=36,
        cost=40.0,
        source="ols",
    )
    conn.commit()
    conn.close()

    class RedisStub:
        def hgetall(self, _key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=RedisStub()),
    ):
        payload = _run(dashboard_v2_api.positions(mode="dry"))

    rows = {row["id"]: row for row in payload["positions"]}
    assert rows[110]["entry_strategy"] == "running_max"
    assert rows[110]["signal_source"] == "running_max"
    assert rows[110]["exit_strategy"] == "yes_lotto"
    assert rows[110]["lead"] == "D-0"
    assert rows[111]["entry_strategy"] == "ols"
    assert rows[111]["lead"] == "D-2"


def test_positions_include_unresolved_d0_running_max_paper_fills(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="open",
        paper_status="paper_filled",
        settled_status="unresolved",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="skip",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    class EmptyRedis:
        def hgetall(self, _key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=EmptyRedis()),
    ):
        payload = _run(dashboard_v2_api.positions(mode="dry"))

    shadow_positions = [
        row for row in payload["positions"] if row.get("source_table") == "d0_shadow_candidates"
    ]
    assert len(shadow_positions) == 1
    pos = shadow_positions[0]
    assert pos["city"] == "Hong Kong"
    assert pos["lead"] == "D-0"
    assert pos["entry_strategy"] == "running_max"
    assert pos["exit_strategy"] == "running_max"
    assert pos["signal_source"] == "running_max"
    assert pos["cost_basis"] == 39.0
    assert pos["unrealized_pnl"] == 0
    assert pos["synthetic"] is True


def test_trades_include_d0_running_max_open_settled_and_skipped_rows(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="open",
        bucket="25",
        paper_status="paper_filled",
        settled_status="unresolved",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="settled",
        bucket="24",
        paper_status="paper_filled",
        settled_status="settled",
        entry_price=0.70,
        notional=70.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    class EmptyRedis:
        def hgetall(self, _key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=EmptyRedis()),
    ):
        payload = _run(dashboard_v2_api.trades(mode="dry"))

    shadow_trades = [
        row for row in payload["trades"] if row.get("source_table") == "d0_shadow_candidates"
    ]
    assert {row["status"] for row in shadow_trades} == {"open", "closed", "skipped"}
    skipped = next(row for row in shadow_trades if row["status"] == "skipped")
    closed = next(row for row in shadow_trades if row["status"] == "closed")
    assert skipped["paper_status"] == "no_fill_late_price"
    assert skipped["skip_reason"] == "price_band_99c+"
    assert skipped["cost_basis"] == 0.0
    assert closed["realized_pnl"] == 61.0
    assert payload["summary"]["shadow_candidates"] == 3
    assert payload["summary"]["shadow_paper_fills"] == 2
    assert payload["summary"]["shadow_no_fills"] == 1


def test_trades_use_rolling_lead_labels(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.executemany(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            order_action, ts, created_at
        ) VALUES (?, 'Austin', '2026-05-12', ?, 'YES', 0.2, 100.0, 0.06,
                  0.2, 'filled', 20.0, ?, 'dry', 'ols', 'BUY', ?, ?)""",
        [
            (1, "80-81", 18, now, now),
            (2, "82-83", 36, now, now),
        ],
    )
    conn.executemany(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            tp_activated, trail_peak, pnl, status, mode, exit_ts, exit_price,
            resolution_source
        ) VALUES (?, ?, 'Austin', '2026-05-12', ?, 'YES', 0.2, 100.0, 20.0,
                  'yes_lotto', 3.0, 0.15, 0.75, 0, 0.2, 0, 'open', 'dry',
                  NULL, NULL, NULL)""",
        [
            (101, 1, "80-81"),
            (102, 2, "82-83"),
        ],
    )
    conn.commit()
    conn.close()

    class EmptyRedis:
        def hgetall(self, _key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=EmptyRedis()),
    ):
        payload = _run(dashboard_v2_api.trades(mode="dry"))

    rows = {row["bucket"]: row for row in payload["trades"]}
    assert rows["80-81"]["lead"] == "D-1"
    assert rows["82-83"]["lead"] == "D-2"


def test_risk_exposes_d0_running_max_shadow_kpis_without_deployed_capital(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="fill",
        paper_status="paper_filled",
        paper_reason="crossed_snapshot_ask",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("v2.bankroll.effective_bankroll", return_value=1000.0),
    ):
        payload = _run(dashboard_v2_api.risk(mode="dry"))

    assert payload["deployed"] == 0.0
    assert payload["d0_shadow_candidates_24h"] == 2
    assert payload["d0_shadow_paper_fills_24h"] == 1
    assert payload["d0_shadow_no_fills_24h"] == 1
    assert payload["d0_shadow_fill_rate_24h"] == 0.5
    assert payload["d0_shadow_reason_counts_24h"] == [
        {"reason": "crossed_snapshot_ask", "count": 1},
        {"reason": "price_band_99c+", "count": 1},
    ]
    assert payload["d0_shadow_reject_reasons_24h"] == [{"reason": "price_band_99c+", "count": 1}]


def test_city_date_detail_exposes_rejected_order_reason(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, shares, edge,
            simulated_fill_price, status, size_usd, lead_hours, mode, signal_source,
            reject_reason, order_action, ts, created_at
        ) VALUES (
            1, 'Austin', '2026-05-12', '80-81', 'YES', 0.2, 0.0, 0.01,
            NULL, 'rejected', 10.0, 5, 'dry', 'ols', '<bad>&reason',
            'BUY', ?, ?
        )""",
        [now, now],
    )
    conn.commit()
    conn.close()

    class EmptyRedis:
        def hgetall(self, _key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=EmptyRedis()),
    ):
        payload = _run(dashboard_v2_api.city_date_detail("Austin", "2026-05-12", mode="dry"))

    assert payload["rejected"][0]["reason"] == "<bad>&reason"


def test_dashboard_static_labels_entry_budget_and_rejection_sections():
    html = open("static/dashboard.html", encoding="utf-8").read()

    assert "Entry" in html
    assert "entry_strategy" in html
    assert "RUNNING MAX" in html
    assert "d0_xgb_no_fixed_tp" in html
    assert "d0_xgb_yes_lotto_fixed_tp" in html
    assert "D-2" in html
    assert "us_d2_pos" in html
    assert "intl_d2_pos" in html
    assert "reject_reasons_today" in html
    assert "rejects_by_lead_today" in html
    assert "TP Strategy" in html
    assert "TP Status" in html
    assert "TP Sell Orders" in html
    assert "TP_TRACKED" in html
    assert "SELL_POSTED" in html
    assert "SELL_CANCELLED" in html
    assert "SELL_REJECTED" in html


def test_dashboard_static_labels_d0_running_max_fills_no_fills_and_kpis():
    html = Path("static/dashboard.html").read_text(encoding="utf-8")

    assert "D-0 Shadow Monitor" in html
    assert "No-Fills" in html
    assert "Fill Rate" in html
    assert "Late Price" in html
    assert "Source Downgrade" in html
    assert "RUNNING MAX" in html
    assert "paper_status" in html
    assert "skip_reason" in html
    assert "D0_SHADOW_DASHBOARD_HOURS = 48" in html
    assert 'id="d0-shadow-no-fills"' in html
    assert 'id="d0-shadow-fill-rate"' in html
    assert 'id="d0-shadow-late-price"' in html
    assert 'id="d0-shadow-source-downgrade"' in html
    assert "summary.no_fill_count" in html
    assert "summary.paper_fill_rate" in html
    assert "statusCounts.no_fill_late_price" in html
    assert "statusCounts.no_fill_source_downgraded" in html
    assert "escapeHtml(r.reason || r.rejection_reason || '—')" in html
    assert "d0_shadow_candidates_24h" in html
    assert "d0_shadow_paper_fills_24h" in html
    assert "d0_shadow_no_fills_24h" in html
    assert "d0_shadow_fill_rate_24h" in html
