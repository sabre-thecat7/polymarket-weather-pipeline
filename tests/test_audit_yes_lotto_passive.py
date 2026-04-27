"""Unit tests for the YES lotto passive-limit audit script."""

import os
import sqlite3
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _TradingDB:
    """Mirrors the wrapper used by other yes-lotto tests."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def close(self):
        pass


@pytest.fixture
def audit_db(tmp_path):
    """Empty trading DB with v2_orders + v2_positions schema."""
    db = tmp_path / "trading.db"
    raw = sqlite3.connect(db)
    raw.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id INTEGER,
            city TEXT, side TEXT, price REAL, size_usd REAL,
            status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT
        )"""
    )
    raw.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, entry_price REAL, cost_basis REAL,
            pnl REAL, status TEXT, mode TEXT, exit_ts TEXT, market_date TEXT
        )"""
    )
    raw.commit()
    yield _TradingDB(raw)
    raw.close()


def test_audit_routing_section_clean_when_no_regressions(audit_db):
    """No empty_book rejects on YES lotto in last 24h → routing audit OK."""
    from scripts.audit_yes_lotto_passive import routing_audit

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        result = routing_audit()
    assert result["empty_book_regressions"] == 0
    assert result["ok"] is True


def test_audit_routing_section_detects_regression(audit_db):
    """If a YES lotto order shows empty_book reject, audit flags regression."""
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'rejected', 'live', datetime('now'), 'algo_skip: empty_book')"
    )
    audit_db._conn.commit()
    from scripts.audit_yes_lotto_passive import routing_audit

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        result = routing_audit()
    assert result["empty_book_regressions"] == 1
    assert result["ok"] is False


def test_audit_empty_book_drop_calculation(audit_db):
    """count_empty_book_rejects_today only counts YES lotto (price < $0.10)."""
    # YES lotto empty_book today — counts
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'rejected', 'live', datetime('now'), 'algo_skip: empty_book')"
    )
    # YES core empty_book today — does NOT count (price >= $0.10)
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.30, 10, 'rejected', 'live', datetime('now'), 'algo_skip: empty_book')"
    )
    # NO empty_book today — does NOT count (wrong side)
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'NO', 0.04, 10, 'rejected', 'live', datetime('now'), 'algo_skip: empty_book')"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import count_empty_book_rejects_today

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        assert count_empty_book_rejects_today() == 1


def test_audit_per_city_distribution(audit_db):
    """Reports open + filled counts per city."""
    for c in ("Toronto", "Toronto", "Buenos Aires"):
        audit_db._conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 10, 'acked', 'live', datetime('now'))",
            (c,),
        )
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'filled', 'live', datetime('now'))"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import per_city_distribution

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        dist = per_city_distribution()
    assert dist["Toronto"]["open"] == 2
    assert dist["Toronto"]["filled"] == 1
    assert dist["Buenos Aires"]["open"] == 1
    assert dist["Buenos Aires"]["filled"] == 0


def test_audit_cap_fire_log(audit_db):
    """Lists cap-fire reject events."""
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.05, 10, 'rejected', 'live', datetime('now'), 'algo_skip: yes_lotto_per_city_cap')"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import cap_fire_events

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        events = cap_fire_events()
    assert len(events) == 1
    assert events[0]["city"] == "Toronto"


def test_audit_cap_fire_log_counts_prefixed_reject_reason(audit_db):
    """Regression test: OMS stores reject_reason with 'algo_skip: ' prefix.

    Spec 2026-04-27 — Code review caught this; audit must match what OMS writes.
    """
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.05, 10, 'rejected', 'live', datetime('now'), "
        "'algo_skip: yes_lotto_per_city_cap')"
    )
    audit_db._conn.commit()
    from scripts.audit_yes_lotto_passive import cap_fire_events

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        events = cap_fire_events()
    assert len(events) == 1
    assert events[0]["city"] == "Toronto"


def test_audit_pnl_7d(audit_db):
    """Sums closed YES lotto live position P&L within 7 days."""
    audit_db._conn.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, pnl, status, mode, exit_ts, market_date) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 50, 'closed', 'live', datetime('now'), '2026-04-26')"
    )
    audit_db._conn.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, pnl, status, mode, exit_ts, market_date) "
        "VALUES ('Buenos Aires', 'YES', 0.05, 10, -20, 'closed', 'live', datetime('now'), '2026-04-26')"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import pnl_7d

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        assert pnl_7d() == 30.0


def test_audit_pnl_7d_excludes_old_positions(audit_db):
    """Positions older than 7 days are not counted."""
    audit_db._conn.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, pnl, status, mode, exit_ts, market_date) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 500, 'closed', 'live', datetime('now', '-30 days'), '2026-03-26')"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import pnl_7d

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        assert pnl_7d() == 0.0


def test_audit_fill_rate(audit_db):
    """Filled / attempted in last 24h (status in placed/partial/filled/cancelled)."""
    # 2 attempted, 1 filled
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'filled', 'live', datetime('now'))"
    )
    audit_db._conn.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'cancelled', 'live', datetime('now'))"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import fill_rate

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        result = fill_rate()
    assert result["attempted"] == 2
    assert result["filled"] == 1
    assert result["pct"] == 50.0


def test_audit_adverse_selection_no_matched_signals(audit_db):
    """No matched signal_ids → returns zero baseline."""
    from scripts.audit_yes_lotto_passive import adverse_selection_check

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        result = adverse_selection_check()
    assert result["n_matched"] == 0
    assert result["median_delta_cents"] == 0.0


def test_audit_build_report_structure(audit_db):
    """build_report returns dict with all 7 sections + as_of timestamp."""
    from scripts.audit_yes_lotto_passive import build_report

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        report = build_report()
    assert "as_of" in report
    assert "section_1_routing" in report
    assert "section_2_empty_book_today" in report
    assert "section_3_per_city_distribution" in report
    assert "section_4_fill_rate_24h" in report
    assert "section_5_adverse_selection_7d" in report
    assert "section_6_cap_fire_events_24h" in report
    assert "section_7_pnl_7d" in report


def test_audit_render_markdown_returns_string(audit_db):
    """render_markdown produces a non-empty markdown string."""
    from scripts.audit_yes_lotto_passive import build_report, render_markdown

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        report = build_report()
    md = render_markdown(report)
    assert isinstance(md, str)
    assert "# YES Lotto Passive-Limit Daily Audit" in md
    assert "## 1. Routing audit" in md


def test_audit_section_8_fallback_stats(audit_db):
    """Section 8 returns activation + peak counts from v2_tp_events."""
    audit_db._conn.execute("""CREATE TABLE IF NOT EXISTS v2_tp_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, event_type TEXT,
        trigger_source TEXT, side TEXT)""")
    audit_db._conn.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-2 hours'), 'activation', 'snapshot_fallback', 'YES')"
    )
    audit_db._conn.execute(
        "INSERT INTO v2_tp_events (ts, event_type, trigger_source, side) "
        "VALUES (datetime('now', '-1 hour'), 'peak', 'snapshot_fallback', 'YES')"
    )
    audit_db._conn.commit()

    from scripts.audit_yes_lotto_passive import fallback_path_stats

    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        stats = fallback_path_stats()
    assert stats["activations_24h"] == 1
    assert stats["peaks_24h"] == 1
    assert stats["activations_7d"] == 1


def test_audit_section_9_stale_token_snapshot():
    """Section 9 reads Redis hash; returns zeros when Redis unavailable."""
    from scripts.audit_yes_lotto_passive import stale_token_snapshot

    # Without mocking Redis, function must return zeros gracefully
    snap = stale_token_snapshot()
    assert "stale_count" in snap
    assert "max_age_min" in snap
    assert "by_city" in snap
