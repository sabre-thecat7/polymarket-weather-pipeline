"""Tests for scripts/auto_tier.py — tier resolution, metrics, evaluation logic."""

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.auto_tier import (
    _qualifies_for_tier,
    _tier_rank,
    compute_city_metrics,
    ensure_tables,
    evaluate,
    get_allocation,
    get_tier,
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    """In-memory DB with tier tables + sample v2_positions."""
    db_path = str(tmp_path / "test.db")
    conn = sqlite3.connect(db_path)
    ensure_tables(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS v2_positions (
            id INTEGER PRIMARY KEY, city TEXT, market_date TEXT, bucket TEXT,
            side TEXT, entry_price REAL, shares REAL, cost_basis REAL,
            exit_strategy TEXT, status TEXT, pnl REAL, mode TEXT,
            created_at TEXT, updated_at TEXT
        )
    """)
    conn.commit()

    # Patch config.DB_PATH for this test
    import config
    import scripts.auto_tier as at

    original = config.DB_PATH
    config.DB_PATH = db_path
    monkeypatch.setattr(
        at,
        "get_conn",
        lambda tier="trading", **kwargs: sqlite3.connect(db_path, **kwargs),
    )
    yield conn, db_path
    config.DB_PATH = original
    conn.close()


def _insert_positions(
    conn,
    city,
    wins,
    losses,
    avg_win=10.0,
    avg_loss=-5.0,
    *,
    market_date="2026-04-08",
    created_at="datetime('now', '-5 days')",
):
    """Helper: insert N winning + M losing closed positions."""
    for i in range(wins):
        conn.execute(
            "INSERT INTO v2_positions (city, market_date, bucket, side, entry_price, shares, "
            "cost_basis, status, pnl, mode, created_at, updated_at) "
            f"VALUES (?, ?, '70-71', 'NO', 0.7, 10, 7.0, 'closed', ?, 'dry', {created_at}, datetime('now'))",
            [city, market_date, avg_win],
        )
    for i in range(losses):
        conn.execute(
            "INSERT INTO v2_positions (city, market_date, bucket, side, entry_price, shares, "
            "cost_basis, status, pnl, mode, created_at, updated_at) "
            f"VALUES (?, ?, '72-73', 'YES', 0.05, 100, 5.0, 'closed', ?, 'dry', {created_at}, datetime('now'))",
            [city, market_date, avg_loss],
        )
    conn.commit()


# ── Tier resolution tests ────────────────────────────────────────────────────


class TestTierResolution:
    def test_fallback_to_config_when_table_empty(self, db):
        """Empty tier_overrides → falls back to config.CITY_ALLOCATIONS."""
        # Reset cache
        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        tier = get_tier("NYC")
        assert tier in ("T1", "T2", "T3", "T4")

    def test_db_overrides_config(self, db):
        conn, db_path = db
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('NYC', 0.08, 'T1', 'test', datetime('now'))"
        )
        conn.commit()

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        assert get_tier("NYC") == "T1"
        assert get_allocation("NYC") == 0.08

    def test_unknown_city_defaults_t4(self, db):
        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        tier = get_tier("UnknownCity12345")
        assert tier == "T4"
        assert get_allocation("UnknownCity12345") == 0.02


# ── Threshold qualification tests ────────────────────────────────────────────


class TestThresholds:
    def test_t1_requires_all_metrics(self):
        m = {"pf": 3.0, "wr": 70.0, "trades": 35}
        assert _qualifies_for_tier(m, "T1") is True

        # Fail on trades (need ≥30)
        m["trades"] = 25
        assert _qualifies_for_tier(m, "T1") is False

        # Fail on WR (need ≥60%)
        m["trades"] = 35
        m["wr"] = 55.0
        assert _qualifies_for_tier(m, "T1") is False

        # Fail on PF (need ≥2.0)
        m["wr"] = 70.0
        m["pf"] = 1.5
        assert _qualifies_for_tier(m, "T1") is False

    def test_t2_boundary(self):
        m = {"pf": 1.5, "wr": 50.0, "trades": 20}
        assert _qualifies_for_tier(m, "T2") is True

        m["pf"] = 1.49
        assert _qualifies_for_tier(m, "T2") is False

    def test_t3_boundary(self):
        m = {"pf": 1.0, "wr": 45.0, "trades": 10}
        assert _qualifies_for_tier(m, "T3") is True

        m["wr"] = 44.9
        assert _qualifies_for_tier(m, "T3") is False

    def test_tier_rank_ordering(self):
        assert _tier_rank("T1") < _tier_rank("T2") < _tier_rank("T3") < _tier_rank("T4")


# ── Metric computation tests ────────────────────────────────────────────────


class TestMetrics:
    def test_computes_pf_wr_correctly(self, db):
        conn, _ = db
        _insert_positions(conn, "TestCity", wins=7, losses=3, avg_win=10.0, avg_loss=-5.0)

        metrics = compute_city_metrics(conn)
        m = next(m for m in metrics if m["city"] == "TestCity")

        assert m["trades"] == 10
        assert m["wins"] == 7
        assert m["wr"] == 70.0
        assert m["pf"] == pytest.approx(70.0 / 15.0, rel=0.01)  # 70/15 = 4.67
        assert m["net_pnl"] == pytest.approx(55.0)

    def test_no_losses_pf_capped(self, db):
        conn, _ = db
        _insert_positions(conn, "PerfectCity", wins=10, losses=0)

        metrics = compute_city_metrics(conn)
        m = next(m for m in metrics if m["city"] == "PerfectCity")

        assert m["pf"] == 99.0  # capped when no losses

    def test_ignores_open_positions(self, db):
        conn, _ = db
        _insert_positions(conn, "OpenCity", wins=5, losses=2)
        # Add an open position (should not be counted)
        conn.execute(
            "INSERT INTO v2_positions (city, market_date, bucket, side, entry_price, shares, "
            "cost_basis, status, pnl, mode, created_at, updated_at) "
            "VALUES ('OpenCity', '2026-03-30', '74-75', 'NO', 0.7, 10, 7.0, 'open', NULL, 'dry', "
            "datetime('now'), datetime('now'))"
        )
        conn.commit()

        metrics = compute_city_metrics(conn)
        m = next(m for m in metrics if m["city"] == "OpenCity")
        assert m["trades"] == 7  # only closed


# ── Evaluation logic tests ───────────────────────────────────────────────────


class TestEvaluation:
    def test_demotion_on_low_pf(self, db):
        conn, _ = db
        # Seed city at T2
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('BadCity', 0.05, 'T2', 'test', datetime('now'))"
        )
        # PF ~0.67: 4 wins × $10 = $40, 6 losses × $10 = $60 → PF = 0.67
        _insert_positions(conn, "BadCity", wins=4, losses=6, avg_win=10.0, avg_loss=-10.0)

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        changes = evaluate(dry_run=True)
        bad = next(c for c in changes if c["city"] == "BadCity")

        assert bad["action"] == "demoted"
        assert bad["new_tier"] == "T3"  # one tier down, not T4

    def test_emergency_demote_on_very_low_pf(self, db):
        conn, _ = db
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('TerribleCity', 0.05, 'T2', 'test', datetime('now'))"
        )
        # PF ~0.2: 2 wins × $5, 20 losses × $5 → PF = 10/100 = 0.1
        _insert_positions(conn, "TerribleCity", wins=2, losses=20, avg_win=5.0, avg_loss=-5.0)

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        changes = evaluate(dry_run=True)
        bad = next(c for c in changes if c["city"] == "TerribleCity")

        assert bad["action"] == "emergency_demoted"
        assert bad["new_tier"] == "T4"

    def test_kill_requires_t4_and_low_pf(self, db):
        conn, _ = db
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('DeadCity', 0.02, 'T4', 'test', datetime('now', '-8 days'))"
        )
        # PF ~0.25
        _insert_positions(conn, "DeadCity", wins=3, losses=21, avg_win=5.0, avg_loss=-6.0)

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        changes = evaluate(dry_run=True)
        dead = next(c for c in changes if c["city"] == "DeadCity")

        assert dead["action"] == "killed"
        assert dead["new_tier"] == "kill"
        assert dead["new_alloc"] == 0.0

    def test_promotion_requires_two_weeks(self, db):
        conn, _ = db
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('GoodCity', 0.03, 'T3', 'test', datetime('now'))"
        )
        # PF = 3.0, WR = 80%, 30 trades → qualifies for T1
        _insert_positions(conn, "GoodCity", wins=24, losses=6, avg_win=10.0, avg_loss=-5.0)

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        # First week → suggested only
        changes = evaluate(dry_run=True)
        good = next(c for c in changes if c["city"] == "GoodCity")
        assert good["action"] == "suggested"

    def test_promotion_applies_after_two_suggestions(self, db):
        conn, _ = db
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('GoodCity2', 0.03, 'T3', 'test', datetime('now'))"
        )
        # Insert a prior suggestion from last week
        conn.execute(
            "INSERT INTO tier_audit_log (city, old_tier, new_tier, old_alloc, new_alloc, "
            "pf, wr, trades, action, applied_at, market_date_floor, evaluated_mode, context_json) "
            "VALUES ('GoodCity2', 'T3', 'T2', 0.03, 0.05, 2.0, 70.0, 30, 'suggested', "
            "datetime('now', '-7 days'), '2026-04-07', 'dry', '{}')"
        )
        _insert_positions(conn, "GoodCity2", wins=24, losses=6, avg_win=10.0, avg_loss=-5.0)
        conn.commit()

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        changes = evaluate(dry_run=True)
        good = next(c for c in changes if c["city"] == "GoodCity2")
        assert good["action"] == "promoted"
        assert good["new_tier"] == "T2"  # one tier up from T3

    def test_hold_when_meeting_current_tier(self, db):
        conn, _ = db
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('StableCity', 0.05, 'T2', 'test', datetime('now'))"
        )
        # PF ~1.67, WR ~71%, 28 trades → meets T2 but not T1 (trades < 40)
        _insert_positions(conn, "StableCity", wins=20, losses=8, avg_win=5.0, avg_loss=-6.0)

        import scripts.auto_tier as at

        at._tier_cache = {}
        at._cache_ts = 0.0

        changes = evaluate(dry_run=True)
        stable = next(c for c in changes if c["city"] == "StableCity")
        assert stable["action"] == "held"

    def test_epoch_floor_excludes_pre_epoch_positions(self, db, monkeypatch):
        conn, _ = db
        import scripts.auto_tier as at

        monkeypatch.setattr(at.v2cfg, "DRY_EPOCH_DATE", "2026-04-07")
        _insert_positions(
            conn,
            "EpochCity",
            wins=2,
            losses=2,
            market_date="2026-04-05",
        )
        _insert_positions(
            conn,
            "EpochCity",
            wins=4,
            losses=1,
            market_date="2026-04-08",
        )

        metrics = compute_city_metrics(conn)
        epoch_city = next(m for m in metrics if m["city"] == "EpochCity")

        assert epoch_city["trades"] == 5
        assert epoch_city["wins"] == 4
        assert epoch_city["wr"] == 80.0

    def test_dry_run_persists_city_tier_state_context(self, db, monkeypatch):
        conn, _ = db
        import scripts.auto_tier as at

        monkeypatch.setattr(at.v2cfg, "DRY_EPOCH_DATE", "2026-04-07")
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('AuditCity', 0.03, 'T3', 'test', datetime('now'))"
        )
        _insert_positions(conn, "AuditCity", wins=24, losses=6, avg_win=10.0, avg_loss=-5.0)
        conn.commit()

        changes = evaluate(dry_run=True)
        audit_change = next(c for c in changes if c["city"] == "AuditCity")
        assert audit_change["action"] == "suggested"

        row = conn.execute(
            "SELECT active_tier, active_allocation, recommended_tier, recommended_action, "
            "market_date_floor, evaluated_mode, context_json "
            "FROM city_tier_state WHERE city = 'AuditCity'"
        ).fetchone()

        assert row is not None
        assert row[0] == "T3"
        assert row[1] == pytest.approx(0.03)
        assert row[2] == "T2"
        assert row[3] == "suggested"
        assert row[4] == "2026-04-07"
        assert row[5] == "dry"
        assert '"market_date_floor": "2026-04-07"' in row[6]

    def test_pre_epoch_suggestion_does_not_trigger_promotion(self, db, monkeypatch):
        conn, _ = db
        import scripts.auto_tier as at

        monkeypatch.setattr(at.v2cfg, "DRY_EPOCH_DATE", "2026-04-07")
        conn.execute(
            "INSERT INTO tier_overrides (city, allocation, tier, reason, updated_at) "
            "VALUES ('EpochPromoCity', 0.03, 'T3', 'test', datetime('now'))"
        )
        conn.execute(
            "INSERT INTO tier_audit_log (city, old_tier, new_tier, old_alloc, new_alloc, "
            "pf, wr, trades, action, applied_at, market_date_floor, evaluated_mode, context_json) "
            "VALUES ('EpochPromoCity', 'T3', 'T2', 0.03, 0.05, 2.0, 70.0, 30, 'suggested', "
            "datetime('now', '-7 days'), '2026-03-01', 'dry', '{}')"
        )
        _insert_positions(conn, "EpochPromoCity", wins=24, losses=6, avg_win=10.0, avg_loss=-5.0)
        conn.commit()

        changes = evaluate(dry_run=True)
        city = next(c for c in changes if c["city"] == "EpochPromoCity")

        assert city["action"] == "suggested"
        assert city["new_tier"] == "T2"
