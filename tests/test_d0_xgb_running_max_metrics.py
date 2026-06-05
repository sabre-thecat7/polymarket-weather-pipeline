import sqlite3

from scripts.report_d0_xgb_running_max_metrics import build_report_from_conn


def setup_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            execution_algo TEXT,
            execution_stage TEXT,
            terminal_reason TEXT,
            reject_reason TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            parent_order_id INTEGER,
            root_signal_id INTEGER,
            model_variant TEXT,
            clob_order_id TEXT,
            order_hash TEXT,
            ghost_proof_count INTEGER,
            ghost_last_proof_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            status TEXT,
            realized_pnl REAL,
            pnl REAL,
            mode TEXT
        )"""
    )
    return conn


def test_report_counts_d0_xgb_orders_by_status_and_side():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-13T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.25,
                25,
                100,
                -0.08,
                "xgb",
                "filled",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "cross",
                "filled",
                None,
                "metar",
                12.0,
            ),
            (
                2,
                "2026-05-13T12:01:00+00:00",
                "NYC",
                "2026-05-13",
                "72-73",
                "YES",
                0.12,
                20,
                166,
                0.10,
                "xgb",
                "cancelled",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "improve_1",
                "cancel_stale",
                None,
                "open_meteo_proxy",
                40.0,
            ),
            (
                3,
                "2026-05-13T12:02:00+00:00",
                "NYC",
                "2026-05-13",
                "74-75",
                "YES",
                0.08,
                0,
                0,
                0.16,
                "xgb",
                "rejected",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "d0_xgb_yes_lotto_15_plus_block",
                None,
                None,
            ),
            (
                4,
                "2026-05-13T12:03:00+00:00",
                "NYC",
                "2026-05-13",
                "76-77",
                "NO",
                0.60,
                40,
                67,
                -0.04,
                "xgb",
                "acked",
                "dry",
                3,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "metar",
                12.0,
            ),
            (
                5,
                "2026-05-13T12:04:00+00:00",
                "NYC",
                "2026-05-13",
                "78-79",
                "NO",
                0.60,
                40,
                67,
                -0.04,
                "xgb",
                "acked",
                "live",
                3,
                "other_algo",
                "passive",
                None,
                None,
                "metar",
                12.0,
            ),
            (
                6,
                "2026-05-11T12:00:00+00:00",
                "NYC",
                "2026-05-11",
                "80-81",
                "NO",
                0.60,
                40,
                67,
                -0.04,
                "xgb",
                "acked",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "metar",
                12.0,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")

    assert report["summary"]["order_count"] == 3
    assert report["summary"]["filled_count"] == 1
    assert report["summary"]["cancelled_count"] == 1
    assert report["summary"]["rejected_count"] == 1
    assert report["summary"]["side_counts"]["NO"] == 1
    assert report["summary"]["side_counts"]["YES"] == 2
    assert report["summary"]["tier_counts"] == {"lotto": 1, "core": 2}
    assert report["summary"]["edge_bucket_counts"] == {"5-10%": 1, "10-15%": 1, "15%+": 1}
    assert report["summary"]["execution_stage_counts"] == {
        "cross": 1,
        "improve_1": 1,
        "unknown": 1,
    }
    assert report["summary"]["terminal_reason_counts"] == {
        "filled": 1,
        "cancel_stale": 1,
        "d0_xgb_yes_lotto_15_plus_block": 1,
    }
    assert report["summary"]["city_counts"] == {"NYC": 3}
    assert report["summary"]["source_counts"] == {"metar": 1, "open_meteo_proxy": 1, "unknown": 1}
    assert report["summary"]["source_quality_counts"] == {"full": 1, "reduced": 1, "blocked": 1}
    assert report["summary"]["source_age_p95_min"] == 40.0
    assert report["summary"]["min_order_shares_floor"] == 5.0
    assert report["summary"]["accepted_below_min_share_count"] == 0
    assert report["summary"]["accepted_open_meteo_live_d0_xgb_count"] == 1
    assert report["summary"]["accepted_edge_5_10_live_d0_xgb_count"] == 1
    assert report["summary"]["accepted_policy_violation_count"] == 2


def test_report_counts_source_freshness_and_rejects():
    from v2 import config as v2cfg

    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-28T12:00:00+00:00",
                "NYC",
                "2026-05-28",
                "70-71",
                "NO",
                0.60,
                25,
                42,
                -0.12,
                "xgb",
                "acked",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "metar",
                14.9,
            ),
            (
                2,
                "2026-05-28T12:01:00+00:00",
                "NYC",
                "2026-05-28",
                "72-73",
                "NO",
                0.60,
                25,
                42,
                -0.12,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "d0_xgb_observed_source_disallowed_nws",
                "nws",
                5.0,
            ),
            (
                3,
                "2026-05-28T12:02:00+00:00",
                "NYC",
                "2026-05-28",
                "74-75",
                "NO",
                0.60,
                25,
                42,
                -0.12,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_LEGACY_REJECT_REASON,
                "metar",
                15.1,
            ),
            (
                4,
                "2026-05-28T12:03:00+00:00",
                "NYC",
                "2026-05-28",
                "76-77",
                "NO",
                0.60,
                25,
                42,
                -0.12,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
                "metar",
                20.1,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-28T13:00:00+00:00")
    summary = report["summary"]

    assert summary["source_age_bucket_counts"]["fresh_le_15m"] == 2
    assert summary["source_age_bucket_counts"]["metar_15_20m_live"] == 1
    assert summary["source_age_bucket_counts"]["stale_gt_source_limit"] == 1
    assert summary["accepted_source_age_bucket_counts"] == {"fresh_le_15m": 1}
    assert summary["fresh_allowed_source_accepted_count"] == 1
    assert summary["disallowed_source_reject_count"] == 1
    assert summary["stale_source_reject_count"] == 2


def test_report_counts_shadow_30m_source_age_candidates():
    from v2 import config as v2cfg

    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-06-03T12:00:00+00:00",
                "NYC",
                "2026-06-03",
                "70-71",
                "YES",
                0.20,
                5.0,
                25.0,
                0.12,
                "xgb",
                "rejected",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                "rejected",
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
                "metar",
                20.0,
            ),
            (
                2,
                "2026-06-03T12:01:00+00:00",
                "Dallas",
                "2026-06-03",
                "90-91",
                "NO",
                0.62,
                6.0,
                10.0,
                -0.13,
                "xgb",
                "rejected",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                "rejected",
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
                "IEM_ASOS",
                25.0,
            ),
            (
                3,
                "2026-06-03T12:02:00+00:00",
                "London",
                "2026-06-03",
                "74-75",
                "YES",
                0.30,
                4.0,
                14.0,
                0.11,
                "xgb",
                "rejected",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                "rejected",
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
                "metar",
                45.0,
            ),
            (
                4,
                "2026-06-03T12:03:00+00:00",
                "NYC",
                "2026-06-03",
                "72-73",
                "YES",
                0.20,
                5.0,
                25.0,
                0.12,
                "xgb",
                "rejected",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                "rejected",
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
                "nws_latest",
                20.0,
            ),
            (
                5,
                "2026-06-03T12:04:00+00:00",
                "NYC",
                "2026-06-03",
                "74-75",
                "YES",
                0.20,
                5.0,
                25.0,
                0.12,
                "xgb",
                "acked",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                None,
                None,
                "metar",
                20.0,
            ),
            (
                6,
                "2026-06-03T12:05:00+00:00",
                "NYC",
                "2026-06-03",
                "76-77",
                "YES",
                0.20,
                5.0,
                25.0,
                0.12,
                "xgb",
                "rejected",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                "rejected",
                v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON,
                "metar",
                v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN,
            ),
            (
                7,
                "2026-06-03T12:06:00+00:00",
                "NYC",
                "2026-06-03",
                "78-79",
                "YES",
                0.20,
                5.0,
                25.0,
                0.12,
                "xgb",
                "rejected",
                "live",
                0,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                "passive",
                "rejected",
                "below_min_shares",
                "metar",
                14.0,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-06-03T13:00:00+00:00")

    assert report["summary"]["shadow_30m_candidate_count"] == 1
    assert report["summary"]["shadow_30m_candidate_by_source"] == {
        "iem_asos": 1,
    }
    assert report["summary"]["metar_15_20_live_policy_count"] == 2
    assert report["summary"]["accepted_metar_15_20_live_policy_count"] == 1
    assert report["summary"]["source_age_policy_bucket_counts"]["metar_live_15_20m"] == 2
    assert report["summary"]["source_age_policy_bucket_counts"]["shadow_20_30m"] == 1
    assert report["summary"]["source_age_policy_bucket_counts"]["disallowed_source"] == 1
    assert report["summary"]["accepted_source_age_bucket_counts"]["metar_15_20m_live"] == 1
    assert report["summary"]["accepted_source_age_policy_bucket_counts"]["metar_live_15_20m"] == 1


def test_report_summarizes_d0_xgb_pf_by_side_edge_tier_and_source():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-20T12:00:00+00:00",
                "NYC",
                "2026-05-20",
                "70-71",
                "NO",
                0.60,
                30,
                50,
                -0.12,
                "xgb",
                "filled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "cross",
                "filled",
                None,
                "metar",
                12.0,
            ),
            (
                2,
                "2026-05-20T12:01:00+00:00",
                "NYC",
                "2026-05-20",
                "72-73",
                "NO",
                0.60,
                30,
                50,
                -0.12,
                "xgb",
                "filled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "cross",
                "filled",
                None,
                "metar",
                12.0,
            ),
            (
                3,
                "2026-05-20T12:02:00+00:00",
                "NYC",
                "2026-05-20",
                "74-75",
                "YES",
                0.08,
                4,
                50,
                0.16,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "d0_xgb_yes_lotto_15_plus_block",
                "metar",
                12.0,
            ),
            (
                4,
                "2026-05-20T12:03:00+00:00",
                "NYC",
                "2026-05-20",
                "76-77",
                "YES",
                0.20,
                4,
                20,
                0.06,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "below_min_shares",
                "metar",
                12.0,
            ),
            (
                5,
                "2026-05-20T12:04:00+00:00",
                "NYC",
                "2026-05-20",
                "78-79",
                "NO",
                0.55,
                25,
                45,
                -0.11,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "d0_xgb_open_meteo_live_block",
                "open_meteo_proxy",
                10.0,
            ),
        ],
    )
    conn.executemany(
        """INSERT INTO v2_positions (id, order_id, status, realized_pnl, pnl, mode)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            (1, 1, "closed", 12.0, 12.0, "live"),
            (2, 2, "closed", -6.0, -6.0, "live"),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-20T13:00:00+00:00")

    assert report["summary"]["below_min_shares_count"] == 1
    assert report["summary"]["min_order_shares_floor"] == 5.0
    assert report["summary"]["accepted_below_min_share_count"] == 0
    assert report["summary"]["open_meteo_block_count"] == 1
    assert report["summary"]["accepted_open_meteo_live_d0_xgb_count"] == 0
    assert report["summary"]["accepted_edge_5_10_live_d0_xgb_count"] == 0
    assert report["summary"]["accepted_policy_violation_count"] == 0
    assert report["summary"]["reject_reason_counts"]["d0_xgb_yes_lotto_15_plus_block"] == 1
    key = "NO|10-15%|expensive|metar"
    assert report["summary"]["pf_by_side_edge_tier_source"][key] == {
        "count": 2,
        "gross_loss": 6.0,
        "gross_profit": 12.0,
        "pf": 2.0,
        "pnl": 6.0,
    }


def test_report_flags_accepted_rows_below_configured_min_share_floor():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-20T12:00:00+00:00",
                "NYC",
                "2026-05-20",
                "70-71",
                "NO",
                0.60,
                2.94,
                4.9,
                -0.12,
                "xgb",
                "acked",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "metar",
                12.0,
            ),
            (
                2,
                "2026-05-20T12:01:00+00:00",
                "NYC",
                "2026-05-20",
                "72-73",
                "NO",
                0.60,
                1.8,
                3.0,
                -0.12,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                None,
                None,
                "below_min_shares",
                "metar",
                12.0,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-20T13:00:00+00:00")

    assert report["summary"]["min_order_shares_floor"] == 5.0
    assert report["summary"]["below_min_shares_count"] == 1
    assert report["summary"]["accepted_below_min_share_count"] == 1


def test_report_counts_lineage_and_non_exact_d0_rows():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min,
            parent_order_id, root_signal_id, model_variant)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-13T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.25,
                25,
                100,
                -0.08,
                "xgb",
                "filled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "filled",
                None,
                "metar",
                12.0,
                None,
                1749133,
                "xgb_base",
            ),
            (
                2,
                "2026-05-13T12:01:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.27,
                20,
                74,
                -0.08,
                "xgb",
                "cancelled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "improve_1",
                "reprice",
                None,
                "metar",
                12.0,
                1,
                1749133,
                "xgb_base",
            ),
            (
                3,
                "2026-05-13T12:02:00+00:00",
                "NYC",
                "2026-05-13",
                "72-73",
                "YES",
                0.20,
                20,
                100,
                0.08,
                "xgb",
                "cancelled",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "cancel_stale",
                None,
                "metar",
                12.0,
                None,
                None,
                None,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")

    assert report["summary"]["replacement_count"] == 1
    assert report["summary"]["lineage_missing_count"] == 1
    assert report["summary"]["non_exact_d0_count"] == 1
    assert report["summary"]["model_variant_counts"] == {"xgb_base": 2, "unknown": 1}


def test_report_includes_pnl_and_profit_factor():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-13T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.25,
                25,
                100,
                -0.08,
                "xgb",
                "filled",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "cross",
                "filled",
                None,
            ),
            (
                2,
                "2026-05-13T12:01:00+00:00",
                "NYC",
                "2026-05-13",
                "72-73",
                "YES",
                0.12,
                20,
                166,
                0.10,
                "xgb",
                "filled",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "cross",
                "filled",
                None,
            ),
        ],
    )
    conn.executemany(
        "INSERT INTO v2_positions (order_id, status, realized_pnl, pnl, mode) VALUES (?, ?, ?, ?, ?)",
        [
            (1, "closed", 12.0, 12.0, "live"),
            (1, "open", 100.0, 100.0, "live"),
            (2, "closed", -4.0, -4.0, "live"),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")

    assert report["summary"]["realized_pnl"] == 8.0
    assert report["summary"]["profit_factor"] == 3.0


def test_report_does_not_invent_stale_sources_for_legacy_schema():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            execution_algo TEXT,
            execution_stage TEXT,
            terminal_reason TEXT,
            reject_reason TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            status TEXT,
            realized_pnl REAL,
            pnl REAL,
            mode TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            1,
            "2026-05-13T12:00:00+00:00",
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            0.25,
            25,
            100,
            -0.08,
            "xgb",
            "acked",
            "live",
            3,
            "d0_xgb_running_max_limit_escalation",
            "passive",
            None,
            None,
        ),
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")

    assert report["summary"]["order_count"] == 1
    assert report["summary"]["source_counts"] == {}
    assert report["summary"]["source_quality_counts"] == {}
    assert report["summary"]["source_age_p95_min"] is None
    assert report["summary"]["stale_source_count"] == 0
    assert report["summary"]["accepted_open_meteo_live_d0_xgb_count"] == 0
    assert report["summary"]["accepted_edge_5_10_live_d0_xgb_count"] == 1
    assert report["summary"]["accepted_policy_violation_count"] == 1
    assert report["summary"]["hash_only_working_count"] == 0
    assert report["summary"]["confirmed_working_count"] == 0
    assert report["summary"]["ghost_rate"] == 0
    assert report["summary"]["confirmed_working_rate"] == 0


def test_report_handles_legacy_schema_without_execution_algo():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            1,
            "2026-05-13T12:00:00+00:00",
            "NYC",
            "2026-05-13",
            "70-71",
            "NO",
            0.25,
            25,
            100,
            -0.08,
            "xgb",
            "acked",
            "live",
            3,
        ),
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")

    assert report["summary"]["order_count"] == 0
    assert report["orders"] == []


def test_report_counts_d0_xgb_order_health_and_ghost_blocks():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, clob_order_id, order_hash, ghost_proof_count,
            ghost_last_proof_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-13T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "YES",
                0.25,
                25,
                100,
                0.08,
                "xgb",
                "sent",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "",
                "0xhash-only",
                2,
                "2026-05-13T12:04:00+00:00",
            ),
            (
                2,
                "2026-05-13T12:01:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.30,
                30,
                100,
                -0.08,
                "xgb",
                "acked",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "clob-123",
                "0xconfirmed",
                0,
                None,
            ),
            (
                3,
                "2026-05-13T12:02:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "YES",
                0.26,
                25,
                96,
                0.07,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "duplicate_order_exists",
                None,
                "",
                "",
                0,
                None,
            ),
            (
                4,
                "2026-05-13T12:03:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.31,
                25,
                80,
                -0.07,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "opposing_order_exists",
                None,
                "",
                "",
                0,
                None,
            ),
            (
                5,
                "2026-05-13T12:05:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "YES",
                0.27,
                25,
                93,
                0.06,
                "xgb",
                "filled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "cross",
                "filled",
                None,
                "clob-terminal",
                "0xterminal",
                0,
                None,
            ),
            (
                6,
                "2026-05-11T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "YES",
                0.28,
                25,
                89,
                0.05,
                "xgb",
                "sent",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "",
                "0xout-of-window",
                0,
                None,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")
    summary = report["summary"]

    assert summary["order_count"] == 5
    assert summary["working_count"] == 3
    assert summary["window_working_count"] == 2
    assert summary["active_working_count"] == 3
    assert summary["hash_only_working_count"] == 2
    assert summary["sent_without_clob_id_count"] == 2
    assert summary["confirmed_working_count"] == 1
    assert summary["ghost_blocked_duplicate_count"] == 1
    assert summary["ghost_blocked_opposing_count"] == 1
    assert summary["ghost_rate"] == 0.667
    assert summary["confirmed_working_rate"] == 0.333
    first_order = next(row for row in report["orders"] if row["id"] == 1)
    assert first_order["clob_order_id"] == ""
    assert first_order["order_hash"] == "0xhash-only"
    assert first_order["ghost_proof_count"] == 2
    assert first_order["ghost_last_proof_at"] == "2026-05-13T12:04:00+00:00"


def test_report_counts_fresh_reject_blocked_by_old_hash_only_ghost():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, clob_order_id, order_hash, ghost_proof_count,
            ghost_last_proof_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-11T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "YES",
                0.25,
                25,
                100,
                0.08,
                "xgb",
                "sent",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                None,
                None,
                "",
                "0xold-ghost",
                0,
                None,
            ),
            (
                2,
                "2026-05-13T12:10:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "YES",
                0.26,
                25,
                96,
                0.07,
                "xgb",
                "rejected",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "duplicate_order_exists",
                None,
                "",
                "",
                0,
                None,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=2, now="2026-05-13T13:00:00+00:00")
    summary = report["summary"]

    assert summary["order_count"] == 1
    assert summary["working_count"] == 1
    assert summary["window_working_count"] == 0
    assert summary["active_working_count"] == 1
    assert summary["hash_only_working_count"] == 1
    assert summary["sent_without_clob_id_count"] == 1
    assert summary["ghost_rate"] == 1.0
    assert summary["ghost_blocked_duplicate_count"] == 1
    assert [row["id"] for row in report["orders"]] == [2]
    assert [row["id"] for row in report["active_hash_only_orders"]] == [1]
    assert report["active_hash_only_orders"][0]["order_hash"] == "0xold-ghost"


def test_d0_xgb_metrics_cli_accepts_output_and_json(tmp_path, monkeypatch):
    from scripts import report_d0_xgb_running_max_metrics as metrics

    conn = setup_conn()
    monkeypatch.setattr(metrics, "get_conn", lambda name: conn)
    output = tmp_path / "d0_xgb.json"

    exit_code = metrics.main(["--mode", "live", "--hours", "24", "--json", "--output", str(output)])

    assert exit_code == 0
    assert output.exists()
    assert '"summary"' in output.read_text()
