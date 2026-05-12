import sqlite3
from datetime import datetime, timedelta, timezone

from wallet_analytics.d0_shadow_store import (
    compute_d0_shadow_settled_performance,
    compute_d0_shadow_summary,
    d0_shadow_tables_exist,
    ensure_d0_shadow_schema,
    load_recent_d0_shadow_candidates,
    record_d0_shadow_run,
    settle_d0_shadow_candidate,
    upsert_d0_shadow_candidates,
)


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _candidate(**overrides):
    row = {
        "candidate_key": "Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
        "replay_ts": "2026-05-10T18:00:00+00:00",
        "city": "Austin",
        "market_date": "2026-05-10",
        "bucket": ">=90",
        "side": "YES",
        "candidate_class": "d0_tail_threshold_lock",
        "strategy_variant": "running_max_only",
        "observed_running_max": 91.0,
        "observed_max_source": "metar",
        "observed_max_age_min": 18.0,
        "remaining_cross_prob": 0.0,
        "entry_price": 0.93,
        "market_yield": 0.07,
        "price_band": "85-95c",
        "source_confidence": "ready",
        "wallet_participation": "absent",
        "tail_loss_flag": 0,
        "decision_label": "pre-lock candidate",
        "quote_fetch_ts": "2026-05-10T17:59:55+00:00",
        "paper_status": "paper_filled",
        "paper_fill_price": 0.93,
        "paper_fill_shares": 100.0,
        "paper_notional": 93.0,
        "paper_fill_reason": "crossed_snapshot_ask",
    }
    row.update(overrides)
    return row


def test_shadow_schema_is_idempotent_and_uses_dedicated_tables():
    conn = _conn()

    ensure_d0_shadow_schema(conn)
    ensure_d0_shadow_schema(conn)

    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    assert tables == {"d0_shadow_runs", "d0_shadow_candidates"}


def test_table_existence_check_does_not_create_shadow_tables():
    conn = _conn()

    assert d0_shadow_tables_exist(conn) is False

    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    assert tables == set()


def test_record_run_and_upsert_candidates_are_idempotent():
    conn = _conn()
    ensure_d0_shadow_schema(conn)

    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    inserted = upsert_d0_shadow_candidates(conn, run_id="run-1", candidates=[_candidate()])
    repeated = upsert_d0_shadow_candidates(
        conn, run_id="run-1", candidates=[_candidate(entry_price=0.94)]
    )

    assert inserted == 1
    assert repeated == 0
    rows = load_recent_d0_shadow_candidates(conn, limit=10)
    assert len(rows) == 1
    assert rows[0]["entry_price"] == 0.93
    assert rows[0]["mode"] == "paper_dry"


def test_settle_candidate_updates_pnl_without_new_order_tables():
    conn = _conn()
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=1,
    )
    upsert_d0_shadow_candidates(conn, run_id="run-1", candidates=[_candidate()])

    settle_d0_shadow_candidate(
        conn,
        candidate_key="Austin|2026-05-10|>=90|YES|2026-05-10T18:00:00+00:00",
        final_wu_max=92.0,
        settled_win=True,
        gross_profit=7.0,
        gross_loss=0.0,
        net_pnl=7.0,
        settled_at="2026-05-11T05:00:00+00:00",
    )

    row = load_recent_d0_shadow_candidates(conn, limit=1)[0]
    assert row["settled_status"] == "settled"
    assert row["settled_win"] == 1
    assert row["net_pnl"] == 7.0
    assert (
        conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'v2_orders'").fetchone()[0]
        == 0
    )


def test_compute_summary_reports_coverage_and_paper_metrics():
    conn = _conn()
    ensure_d0_shadow_schema(conn)
    recent_ts = datetime.now(timezone.utc).isoformat()
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts=recent_ts,
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=2,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-1",
        candidates=[
            _candidate(
                candidate_key="a",
                replay_ts=recent_ts,
                source_confidence="ready",
                paper_status="paper_filled",
            ),
            _candidate(
                candidate_key="b",
                replay_ts=recent_ts,
                city="Dallas",
                observed_max_age_min=91.0,
                source_confidence="downgraded",
                paper_status="no_fill_stale_source",
            ),
        ],
    )

    summary = compute_d0_shadow_summary(conn, hours=24)

    assert summary["candidate_count"] == 2
    assert summary["paper_filled_count"] == 1
    assert summary["stale_source_count"] == 1
    assert summary["source_age_p95_min"] == 91.0
    assert summary["city_count"] == 2


def test_compute_d0_shadow_summary_returns_status_reason_city_and_fill_rate():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    recent_ts = datetime.now(timezone.utc).isoformat()
    record_d0_shadow_run(
        conn,
        run_id="run-kpi",
        run_ts=recent_ts,
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=3,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-kpi",
        candidates=[
            _candidate(
                candidate_key="hk-fill",
                replay_ts=recent_ts,
                city="Hong Kong",
                paper_status="paper_filled",
                paper_fill_reason="crossed_snapshot_ask",
                paper_notional=39.0,
            ),
            _candidate(
                candidate_key="hk-late",
                replay_ts=recent_ts,
                city="Hong Kong",
                paper_status="no_fill_late_price",
                paper_fill_reason="price_band_99c+",
            ),
            _candidate(
                candidate_key="ny-source",
                replay_ts=recent_ts,
                city="NYC",
                paper_status="no_fill_source_downgraded",
                paper_fill_reason="source_confidence_downgraded",
            ),
        ],
    )

    summary = compute_d0_shadow_summary(conn, hours=24)

    assert summary["candidate_count"] == 3
    assert summary["paper_filled_count"] == 1
    assert summary["no_fill_count"] == 2
    assert summary["paper_fill_rate"] == 0.3333
    assert summary["status_counts"] == {
        "no_fill_late_price": 1,
        "no_fill_source_downgraded": 1,
        "paper_filled": 1,
    }
    assert summary["reason_counts"] == {
        "crossed_snapshot_ask": 1,
        "price_band_99c+": 1,
        "source_confidence_downgraded": 1,
    }
    assert summary["no_fill_reason_counts"] == {
        "price_band_99c+": 1,
        "source_confidence_downgraded": 1,
    }
    assert summary["city_counts"] == {"Hong Kong": 2, "NYC": 1}


def test_load_recent_candidates_can_filter_by_hours():
    conn = _conn()
    ensure_d0_shadow_schema(conn)
    now = "2026-05-10T18:00:00+00:00"
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts=now,
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=2,
    )
    recent = datetime.now(timezone.utc).isoformat()
    stale = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-1",
        candidates=[
            _candidate(candidate_key="recent", replay_ts=recent),
            _candidate(candidate_key="stale", city="Dallas", replay_ts=stale),
        ],
    )

    rows = load_recent_d0_shadow_candidates(conn, limit=10, hours=24)

    assert [row["candidate_key"] for row in rows] == ["recent"]


def test_settled_performance_uses_settled_window_not_recent_replay_window():
    conn = _conn()
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts=datetime.now(timezone.utc).isoformat(),
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=1,
        candidate_count=20,
    )
    old_replay = datetime.now(timezone.utc) - timedelta(days=30)
    candidates = []
    for index in range(20):
        market_date = (old_replay.date() + timedelta(days=index)).isoformat()
        candidates.append(
            _candidate(
                candidate_key=f"settled-{index}",
                replay_ts=old_replay.isoformat(),
                market_date=market_date,
                paper_status="paper_filled",
            )
        )
    upsert_d0_shadow_candidates(conn, run_id="run-1", candidates=candidates)
    for index in range(20):
        settle_d0_shadow_candidate(
            conn,
            candidate_key=f"settled-{index}",
            final_wu_max=92.0,
            settled_win=index < 10,
            gross_profit=10.0 if index < 10 else 0.0,
            gross_loss=0.0 if index < 10 else 5.0,
            net_pnl=10.0 if index < 10 else -5.0,
            settled_at=datetime.now(timezone.utc).isoformat(),
        )

    recent_summary = compute_d0_shadow_summary(conn, hours=24)
    performance = compute_d0_shadow_settled_performance(conn)

    assert recent_summary["settled_count"] == 0
    assert performance["settled_count"] == 20
    assert performance["active_market_day_count"] == 20
    assert performance["sample_complete"] is True
    assert performance["pf"] == 2.0
