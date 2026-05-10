import sqlite3

from wallet_analytics.d0_shadow_store import (
    compute_d0_shadow_summary,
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
    record_d0_shadow_run(
        conn,
        run_id="run-1",
        run_ts="2026-05-10T18:00:00+00:00",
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
                source_confidence="ready",
                paper_status="paper_filled",
            ),
            _candidate(
                candidate_key="b",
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
