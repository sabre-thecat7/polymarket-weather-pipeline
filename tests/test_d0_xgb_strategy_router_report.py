import sqlite3

from scripts.report_d0_xgb_strategy_router import build_report_from_conn, format_markdown


def _setup(
    conn: sqlite3.Connection,
    *,
    include_router_columns: bool = True,
    include_order_created_at: bool = True,
) -> None:
    conn.row_factory = sqlite3.Row
    router_columns = (
        """
            d0_xgb_strategy_label TEXT,
            d0_xgb_strategy_reasons TEXT,
            d0_xgb_size_multiplier REAL,
            d0_xgb_router_version TEXT,
            d0_xgb_pre_router_size_usd REAL,
            d0_xgb_post_router_size_usd REAL,
        """
        if include_router_columns
        else ""
    )
    order_created_at_column = "created_at TEXT," if include_order_created_at else ""
    conn.executescript(
        f"""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            {order_created_at_column}
            mode TEXT,
            order_action TEXT,
            source_position_id INTEGER,
            exit_reason TEXT,
            status TEXT,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            side TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            price REAL,
            size_usd REAL,
            edge REAL,
            local_hour INTEGER,
            hours_to_peak REAL,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            condition_id TEXT,
            clob_token_id TEXT,
            clob_order_id TEXT,
            {router_columns}
            execution_algo TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            created_at TEXT,
            updated_at TEXT,
            exit_ts TEXT,
            mode TEXT,
            status TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            pnl REAL,
            exit_strategy TEXT,
            clob_token_id TEXT
        );
        CREATE TABLE market_snapshots (
            condition_id TEXT,
            clob_token_yes TEXT,
            clob_token_no TEXT,
            yes_price REAL,
            fetch_ts TEXT
        );
        CREATE TABLE v2_tp_events (
            position_id INTEGER,
            event_type TEXT,
            mode TEXT,
            exit_strategy TEXT,
            exit_reason TEXT
        );
        """
    )


def _insert_snapshot(
    conn: sqlite3.Connection,
    *,
    condition_id: str = "condition-1",
    yes_token: str = "yes-token-1",
    no_token: str = "no-token-1",
    yes_price: float | None = 0.40,
    fetch_ts: str = "2026-05-29T18:59:00+00:00",
) -> None:
    conn.execute(
        """
        INSERT INTO market_snapshots (
            condition_id, clob_token_yes, clob_token_no, yes_price, fetch_ts
        ) VALUES (?, ?, ?, ?, ?)
        """,
        [condition_id, yes_token, no_token, yes_price, fetch_ts],
    )


def _insert_position(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    label: str | None = None,
    side: str = "NO",
    city: str = "Madrid",
    source: str = "metar",
    price: float | None = 0.72,
    edge: float = -0.18,
    status: str = "closed",
    cost_basis: float = 10.0,
    shares: float = 10.0,
    pnl: float | None = 5.0,
    order_action: str = "BUY",
    condition_id: str = "condition-1",
    token_id: str | None = None,
    created_at: str = "2026-05-29T19:00:00+00:00",
    updated_at: str | None = None,
    exit_ts: str | None = None,
    size_multiplier: float = 1.0,
    pre_router_size_usd: float | None = None,
    post_router_size_usd: float | None = None,
) -> None:
    now = created_at
    token_id = token_id or ("yes-token-1" if side == "YES" else "no-token-1")
    order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(v2_orders)")}
    has_router_columns = "d0_xgb_strategy_label" in order_columns
    columns = [
        "id",
        "mode",
        "order_action",
        "source_position_id",
        "exit_reason",
        "status",
        "signal_source",
        "model_variant",
        "lead_hours",
        "side",
        "city",
        "market_date",
        "bucket",
        "price",
        "edge",
        "local_hour",
        "hours_to_peak",
        "observed_max_source",
        "observed_max_age_min",
        "condition_id",
        "clob_token_id",
    ]
    values: list[object] = [
        order_id,
        "live",
        order_action,
        None,
        None,
        "filled",
        "xgb",
        "xgb_base",
        0,
        side,
        city,
        "2026-05-29",
        "33C",
        price,
        edge,
        14,
        6.0,
        source,
        5.0,
        condition_id,
        token_id,
    ]
    if "created_at" in order_columns:
        columns.insert(1, "created_at")
        values.insert(1, now)
    if has_router_columns:
        columns.extend(
            [
                "d0_xgb_strategy_label",
                "d0_xgb_strategy_reasons",
                "d0_xgb_size_multiplier",
                "d0_xgb_router_version",
                "d0_xgb_pre_router_size_usd",
                "d0_xgb_post_router_size_usd",
            ]
        )
        values.extend(
            [
                label,
                "no_standard",
                size_multiplier,
                "v1_2026_05_29",
                pre_router_size_usd,
                post_router_size_usd,
            ]
        )
    columns.append("execution_algo")
    values.append("d0_xgb_running_max_limit_escalation")
    placeholders = ", ".join("?" for _ in values)
    conn.execute(
        f"INSERT INTO v2_orders ({', '.join(columns)}) VALUES ({placeholders})",
        values,
    )
    conn.execute(
        """
        INSERT INTO v2_positions (
            id, order_id, created_at, updated_at, exit_ts, mode, status, city, market_date, bucket,
            side, entry_price, shares, cost_basis, pnl, exit_strategy, clob_token_id
        ) VALUES (?, ?, ?, ?, ?, 'live', ?, ?, '2026-05-29', '33C', ?, ?, ?, ?, ?, 'd0_xgb_no_fixed_tp', ?)
        """,
        [
            order_id,
            order_id,
            now,
            updated_at or now,
            exit_ts,
            status,
            city,
            side,
            price,
            shares,
            cost_basis,
            pnl,
            token_id,
        ],
    )


def _insert_tp_sell_order(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    source_position_id: int,
    status: str = "acked",
    exit_reason: str = "tp_fixed_harvest",
    clob_order_id: str | None = "0xtp-sell",
) -> None:
    now = "2026-05-29T19:05:00+00:00"
    columns = [
        "id",
        "mode",
        "order_action",
        "source_position_id",
        "exit_reason",
        "status",
        "signal_source",
        "model_variant",
        "lead_hours",
        "side",
        "city",
        "market_date",
        "bucket",
        "price",
        "edge",
        "local_hour",
        "hours_to_peak",
        "observed_max_source",
        "observed_max_age_min",
        "condition_id",
        "clob_token_id",
        "clob_order_id",
        "execution_algo",
    ]
    values: list[object] = [
        order_id,
        "live",
        "SELL",
        source_position_id,
        exit_reason,
        status,
        "xgb",
        "xgb_base",
        0,
        "NO",
        "Madrid",
        "2026-05-29",
        "33C",
        0.40,
        0.0,
        14,
        6.0,
        "metar",
        5.0,
        "condition-1",
        "no-token-1",
        clob_order_id,
        "d0_xgb_running_max_limit_escalation",
    ]
    order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(v2_orders)")}
    if "created_at" in order_columns:
        columns.insert(1, "created_at")
        values.insert(1, now)
    placeholders = ", ".join("?" for _ in values)
    conn.execute(
        f"INSERT INTO v2_orders ({', '.join(columns)}) VALUES ({placeholders})",
        values,
    )


def _insert_tp_event(
    conn: sqlite3.Connection,
    *,
    position_id: int,
    event_type: str = "exit_attempt",
    exit_reason: str = "tp_fixed_harvest",
) -> None:
    conn.execute(
        """
        INSERT INTO v2_tp_events (
            position_id, event_type, mode, exit_strategy, exit_reason
        ) VALUES (?, ?, 'live', 'd0_xgb_no_fixed_tp', ?)
        """,
        [position_id, event_type, exit_reason],
    )


def test_report_summarizes_realized_and_snapshot_mtm_by_router_label() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_snapshot(conn, yes_price=0.40)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        status="closed",
        pnl=5.0,
    )
    _insert_position(
        conn,
        order_id=2,
        label="d0_xgb_no_standard",
        status="closed",
        price=0.70,
        edge=-0.16,
        pnl=-4.0,
    )
    _insert_position(
        conn,
        order_id=3,
        label="d0_xgb_yes_defensive_min",
        side="YES",
        city="Ankara",
        price=0.08,
        edge=0.18,
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=None,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["orders"] == 3
    assert report["summary"]["closed_count"] == 2
    assert report["summary"]["open_count"] == 1
    assert report["summary"]["missing_open_price_count"] == 0
    assert report["summary"]["closed_pnl"] == 1.0
    assert report["summary"]["open_mtm"] == -6.0
    assert report["summary"]["total_pnl"] == -5.0
    assert report["summary"]["realized_pf"] == 1.25
    assert report["summary"]["mtm_pf"] == 0.5
    assert report["by_tp_state"][0]["value"] == "d0_xgb_no_fixed_tp"
    by_label = {row["value"]: row for row in report["by_strategy_label"]}
    assert by_label["d0_xgb_no_standard"]["closed_pnl"] == 1.0
    assert by_label["d0_xgb_no_standard"]["realized_pf"] == 1.25
    assert by_label["d0_xgb_yes_defensive_min"]["open_mtm"] == -6.0
    assert by_label["d0_xgb_yes_defensive_min"]["mtm_pf"] == 0.0


def test_report_filters_to_d0_xgb_execution_algo() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(conn, order_id=1, status="closed", pnl=5.0)
    conn.execute("UPDATE v2_orders SET execution_algo = 'some_other_d0_xgb_algo' WHERE id = 1")
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["orders"] == 0


def test_report_uses_live_tp_state_from_sell_orders_and_events() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        status="open",
        pnl=None,
    )
    _insert_tp_event(conn, position_id=1)
    _insert_tp_sell_order(conn, order_id=2, source_position_id=1, status="acked")
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["by_tp_state"][0]["value"] == "SELL_POSTED"
    assert report["tp_breakdown_by_strategy_label"][0]["value"] == "d0_xgb_no_standard"
    assert report["tp_breakdown_by_strategy_label"][0]["sell_posted"] == 1


def test_report_counts_filled_tp_sell_orders_as_sell_filled() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        status="open",
        pnl=None,
    )
    _insert_tp_event(conn, position_id=1)
    _insert_tp_sell_order(conn, order_id=2, source_position_id=1, status="filled")
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["by_tp_state"][0]["value"] == "SELL_FILLED"
    assert report["tp_breakdown_by_strategy_label"][0]["sell_filled"] == 1


def test_report_requires_clob_proof_for_live_tp_posted_state() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        status="open",
        pnl=None,
    )
    _insert_tp_event(conn, position_id=1)
    _insert_tp_sell_order(
        conn,
        order_id=2,
        source_position_id=1,
        status="acked",
        clob_order_id=None,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["by_tp_state"][0]["value"] == "SELL_SUBMITTED"
    assert report["tp_breakdown_by_strategy_label"][0]["sell_submitted"] == 1
    assert report["tp_breakdown_by_strategy_label"][0]["sell_posted"] == 0


def test_report_includes_open_positions_older_than_cutoff_in_mtm() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_snapshot(conn, yes_price=0.40)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        side="NO",
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=None,
        created_at="2026-05-27T19:00:00+00:00",
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["orders"] == 1
    assert report["summary"]["open_count"] == 1
    assert report["summary"]["open_mtm"] == -4.0


def test_report_includes_old_positions_closed_inside_window_by_exit_time() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        status="closed",
        pnl=9.0,
        created_at="2026-05-27T19:00:00+00:00",
        updated_at="2026-05-29T18:30:00+00:00",
        exit_ts="2026-05-29T18:30:00+00:00",
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=24,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["orders"] == 1
    assert report["summary"]["closed_count"] == 1
    assert report["summary"]["closed_pnl"] == 9.0


def test_report_adds_realized_partial_tp_pnl_to_open_position_total_pnl() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_snapshot(conn, yes_price=0.40)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        side="NO",
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=4.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["open_mtm"] == -4.0
    assert report["summary"]["total_pnl"] == 0.0
    assert report["top_gainers"][0]["pnl"] == 0.0


def test_report_counts_open_realized_pnl_when_current_price_is_missing() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        side="YES",
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=4.0,
        condition_id="missing-condition",
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["open_count"] == 1
    assert report["summary"]["missing_open_price_count"] == 1
    assert report["summary"]["open_realized_pnl"] == 4.0
    assert report["summary"]["total_pnl"] == 4.0
    assert report["summary"]["mtm_pf"] == "inf"
    assert report["top_gainers"][0]["pnl"] == 4.0


def test_router_size_impact_uses_persisted_pre_and_post_router_sizes() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_yes_defensive_min",
        side="YES",
        status="closed",
        cost_basis=25.0,
        pnl=-10.0,
        size_multiplier=0.25,
        pre_router_size_usd=100.0,
        post_router_size_usd=25.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )
    impact = report["router_size_impact"]

    assert impact["actual_cost_basis"] == 25.0
    assert impact["actual_total_pnl"] == -10.0
    assert impact["estimated_without_router_cost_basis"] == 100.0
    assert impact["estimated_without_router_total_pnl"] == -40.0
    assert impact["router_saved_pnl"] == 30.0


def test_router_size_impact_uses_entry_order_size_when_closed_position_cost_is_zero() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_yes_defensive_min",
        side="YES",
        status="closed",
        cost_basis=0.0,
        pnl=12.0,
        size_multiplier=0.25,
        pre_router_size_usd=100.0,
        post_router_size_usd=25.0,
    )
    conn.execute("UPDATE v2_orders SET size_usd = 25.0 WHERE id = 1")
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )
    impact = report["router_size_impact"]

    assert impact["actual_cost_basis"] == 25.0
    assert impact["estimated_without_router_cost_basis"] == 100.0
    assert impact["actual_total_pnl"] == 12.0
    assert impact["estimated_without_router_total_pnl"] == 48.0


def test_markdown_includes_operational_router_and_tp_sections() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(conn, order_id=1, label="d0_xgb_no_standard", status="closed", pnl=5.0)
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )
    markdown = format_markdown(report)

    assert "## Router Label Coverage" in markdown
    assert "## Router Size Impact" in markdown
    assert "## Top Gainers" in markdown
    assert "## Top Losers" in markdown
    assert "## TP Breakdown By Strategy Label" in markdown


def test_report_prices_no_open_mtm_from_yes_snapshot_complement() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_snapshot(conn, yes_price=0.40)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        side="NO",
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=None,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["open_mtm"] == -4.0
    assert report["summary"]["missing_open_price_count"] == 0


def test_report_tracks_missing_open_prices_without_zeroing_mtm() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        side="YES",
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=None,
        condition_id="missing-condition",
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["open_count"] == 1
    assert report["summary"]["missing_open_price_count"] == 1
    assert report["summary"]["open_mtm"] == 0.0
    assert report["summary"]["mtm_pf"] is None


def test_report_treats_null_snapshot_yes_price_as_missing() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_snapshot(conn, yes_price=None)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        side="YES",
        status="open",
        cost_basis=10.0,
        shares=10.0,
        pnl=None,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["open_count"] == 1
    assert report["summary"]["missing_open_price_count"] == 1
    assert report["summary"]["open_mtm"] == 0.0


def test_report_uses_unknown_price_tier_when_entry_and_order_prices_missing() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    _insert_position(
        conn,
        order_id=1,
        label="d0_xgb_no_standard",
        status="closed",
        price=None,
        pnl=5.0,
    )
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert {row["value"] for row in report["by_price_tier"]} == {"unknown"}


def test_report_uses_missing_router_label_when_router_columns_absent() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn, include_router_columns=False)
    _insert_position(conn, order_id=1, status="closed", pnl=5.0)
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["orders"] == 1
    assert report["by_strategy_label"][0]["value"] == "missing_router_label"


def test_report_handles_old_orders_without_created_at_column() -> None:
    conn = sqlite3.connect(":memory:")
    _setup(conn, include_order_created_at=False)
    _insert_position(conn, order_id=1, status="closed", pnl=5.0)
    conn.commit()

    report = build_report_from_conn(
        conn,
        mode="live",
        hours=48,
        now="2026-05-29T19:00:00+00:00",
    )

    assert report["summary"]["orders"] == 1
    assert report["summary"]["closed_pnl"] == 5.0
