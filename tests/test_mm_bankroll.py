"""Tests for MM bankroll — effective_mm_bankroll()."""

import sqlite3

import pytest


@pytest.fixture()
def mm_db(tmp_path, monkeypatch):
    """Create a temp trading DB with mm_positions table."""
    db_path = str(tmp_path / "trading.db")
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE mm_positions (
            id INTEGER PRIMARY KEY, status TEXT, pnl REAL, mode TEXT, market_date TEXT
        )
    """)
    conn.commit()

    # Patch db_router to use temp DB
    def mock_get_conn(tier="trading"):
        c = sqlite3.connect(db_path)
        c.execute("PRAGMA busy_timeout=5000")
        return c

    monkeypatch.setattr("v2.mm_bankroll.get_conn", mock_get_conn)
    yield conn
    conn.close()


def test_fixed_bankroll(mm_db, monkeypatch):
    """Non-compounding returns start amount regardless of P&L."""
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
    from v2.mm_bankroll import effective_mm_bankroll

    # Add some realized P&L
    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', 500, 'dry')")
    mm_db.commit()

    result = effective_mm_bankroll(compounding=False, mode="dry")
    assert result == 2000.0


def test_compounding_adds_pnl(mm_db, monkeypatch):
    """Compounding = start + realized P&L."""
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
    from v2.mm_bankroll import effective_mm_bankroll

    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', 300, 'dry')")
    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', -50, 'dry')")
    mm_db.commit()

    result = effective_mm_bankroll(compounding=True, mode="dry")
    assert result == 2250.0  # 2000 + 300 - 50


def test_floor_enforced(mm_db, monkeypatch):
    """Bankroll never drops below floor (10% of start)."""
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_FLOOR_PCT", 0.10)
    from v2.mm_bankroll import effective_mm_bankroll

    # Big loss: -1900 → effective would be $100, but floor is $200
    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', -1900, 'dry')")
    mm_db.commit()

    result = effective_mm_bankroll(compounding=True, mode="dry")
    assert result == 200.0  # floor


def test_mode_isolation(mm_db, monkeypatch):
    """Dry and live P&L don't mix."""
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
    from v2.mm_bankroll import effective_mm_bankroll

    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', 500, 'dry')")
    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', -100, 'live')")
    mm_db.commit()

    dry = effective_mm_bankroll(compounding=True, mode="dry")
    live = effective_mm_bankroll(compounding=True, mode="live")

    assert dry == 2500.0  # 2000 + 500
    assert live == 1900.0  # 2000 - 100


def test_open_positions_excluded(mm_db, monkeypatch):
    """Only closed positions count toward realized P&L."""
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
    from v2.mm_bankroll import effective_mm_bankroll

    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', 200, 'dry')")
    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('open', 999, 'dry')")
    mm_db.commit()

    result = effective_mm_bankroll(compounding=True, mode="dry")
    assert result == 2200.0  # only closed counts


def test_summary_dict(mm_db, monkeypatch):
    """mm_bankroll_summary returns correct structure."""
    monkeypatch.setattr("v2.mm_config.MM_BANKROLL_START", 2000.0)
    from v2.mm_bankroll import mm_bankroll_summary

    mm_db.execute("INSERT INTO mm_positions (status, pnl, mode) VALUES ('closed', 100, 'dry')")
    mm_db.commit()

    s = mm_bankroll_summary(mode="dry")
    assert s["start"] == 2000.0
    assert s["realized_pnl"] == 100.0
    assert s["effective"] == 2100.0
    assert s["at_floor"] is False
    assert "compounding" in s
