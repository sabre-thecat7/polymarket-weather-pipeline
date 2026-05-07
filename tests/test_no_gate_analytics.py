import sqlite3
from pathlib import Path

import pytest

from scripts import build_no_gate_analytics as analytics


def test_resolve_window_returns_preset_and_custom():
    assert analytics.resolve_window("tightened_gates", None) == (
        "tightened_gates",
        "2026-05-05 00:00:00",
    )
    assert analytics.resolve_window("tightened_gates", "2026-05-06 00:00:00") == (
        "custom",
        "2026-05-06 00:00:00",
    )


def test_connect_readonly_tier_does_not_create_missing_db(tmp_path, monkeypatch):
    missing = tmp_path / "missing_trading.sqlite"
    monkeypatch.setitem(analytics.DB_PATHS, "trading", str(missing))
    monkeypatch.setattr(analytics, "is_split", lambda: False)

    with pytest.raises(sqlite3.OperationalError):
        analytics.connect_readonly_tier("trading")

    assert not missing.exists()


def test_connect_readonly_tier_blocks_writes(tmp_path, monkeypatch):
    db_path = tmp_path / "trading.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
    monkeypatch.setitem(analytics.DB_PATHS, "trading", str(db_path))
    monkeypatch.setattr(analytics, "is_split", lambda: False)

    with analytics.connect_readonly_tier("trading") as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO sample (id) VALUES (1)")


def test_score_candidate_blocks_d2_below_min_edge():
    row = analytics._score_candidate(
        city="Istanbul",
        market_date="2026-05-10",
        bucket="70-71",
        signal_source="ols",
        lead_hours=38,
        entry_price=0.25,
        size_usd=10.0,
        edge=0.08,
        xgb_confirmed=None,
        xgb_disagree=None,
        max_temp=75.0,
    )

    assert row is None


def test_score_candidate_blocks_d2_xgb_live_candidate():
    row = analytics._score_candidate(
        city="Istanbul",
        market_date="2026-05-10",
        bucket="70-71",
        signal_source="xgb",
        lead_hours=38,
        entry_price=0.25,
        size_usd=10.0,
        edge=0.12,
        xgb_confirmed=1,
        xgb_disagree=0,
        max_temp=75.0,
    )

    assert row is None


def test_score_candidate_blocks_d2_xgb_disagreement_when_confirmation_required(monkeypatch):
    monkeypatch.setattr(analytics.v2cfg, "V2_D2_NO_REQUIRE_XGB_CONFIRM", True)

    row = analytics._score_candidate(
        city="Istanbul",
        market_date="2026-05-10",
        bucket="70-71",
        signal_source="ols",
        lead_hours=38,
        entry_price=0.25,
        size_usd=10.0,
        edge=0.12,
        xgb_confirmed=1,
        xgb_disagree=1,
        max_temp=75.0,
    )

    assert row is None


def test_score_candidate_requires_d1_xgb_confirmation_for_ols():
    row = analytics._score_candidate(
        city="Seattle",
        market_date="2026-05-10",
        bucket="70-71",
        signal_source="ols",
        lead_hours=18,
        entry_price=0.25,
        size_usd=10.0,
        edge=0.12,
        xgb_confirmed=0,
        xgb_disagree=0,
        max_temp=75.0,
    )

    assert row is None


def test_score_candidate_blocks_global_very_expensive_no():
    row = analytics._score_candidate(
        city="Istanbul",
        market_date="2026-05-10",
        bucket="70-71",
        signal_source="ols",
        lead_hours=38,
        entry_price=0.86,
        size_usd=10.0,
        edge=0.20,
        xgb_confirmed=None,
        xgb_disagree=None,
        max_temp=75.0,
    )

    assert row is None


def test_score_candidate_accepts_valid_d2_ols_no_candidate():
    row = analytics._score_candidate(
        city="Istanbul",
        market_date="2026-05-10",
        bucket="70-71",
        signal_source="ols",
        lead_hours=38,
        entry_price=0.25,
        size_usd=10.0,
        edge=0.12,
        xgb_confirmed=None,
        xgb_disagree=None,
        max_temp=75.0,
    )

    assert row is not None
    assert row.city == "Istanbul"
    assert row.lead == "D2"
    assert row.tier == "core"
    assert row.edge_bucket == "10-15%"


def test_render_markdown_mentions_counterfactual_sections():
    payload = {
        "generated_at": "2026-05-07T00:00:00+00:00",
        "window": "tightened_gates",
        "since": "2026-05-05 00:00:00",
        "policy_notes": ["D2 live NO minimum edge is 10%."],
        "monitor": {
            "passed": True,
            "open_exposure_total": 123.45,
            "same_key_cap_pressure": {"orders": 4, "notional": 56.7},
            "reject_reasons": [],
        },
        "live_no_performance": {
            "overall": {"closed": 10, "resolved_dates": 3, "pf": 1.2, "pnl": 12.3, "roi": 0.1},
            "by_lead": {
                "D1": {"closed": 4, "resolved_dates": 2, "pf": 1.1, "pnl": 3.0, "roi": 0.05},
                "D2": {"closed": 6, "resolved_dates": 3, "pf": 1.3, "pnl": 9.3, "roi": 0.12},
            },
            "by_tier": {
                "mid": {"closed": 5, "resolved_dates": 2, "pf": 1.5, "pnl": 4.0, "roi": 0.08},
            },
            "by_edge": {
                "10-15%": {"closed": 3, "resolved_dates": 2, "pf": 1.4, "pnl": 2.0, "roi": 0.07},
            },
            "top_winners": [],
            "top_losers": [],
            "open_exposure": {
                "total": 50.0,
                "positions": 2,
                "by_lead": {"D1": 20.0},
                "by_tier": {"mid": 30.0},
            },
        },
        "all_city_counterfactual": {
            "D1": {
                "overall": {"closed": 20, "resolved_dates": 4, "pf": 1.6, "pnl": 40.0, "roi": 0.2},
                "top_cities": [
                    {
                        "city": "Singapore",
                        "closed": 4,
                        "resolved_dates": 2,
                        "pf": 2.0,
                        "pnl": 10.0,
                        "roi": 0.3,
                    }
                ],
                "bottom_cities": [],
            },
            "D2": {
                "overall": {"closed": 24, "resolved_dates": 5, "pf": 1.3, "pnl": 30.0, "roi": 0.15},
                "top_cities": [
                    {
                        "city": "Taipei",
                        "closed": 5,
                        "resolved_dates": 3,
                        "pf": 1.8,
                        "pnl": 12.0,
                        "roi": 0.25,
                    }
                ],
                "bottom_cities": [],
                "with_xgb_confirm_counterfactual": {
                    "closed": 10,
                    "resolved_dates": 3,
                    "pf": 1.1,
                    "pnl": 4.0,
                    "roi": 0.04,
                },
            },
        },
        "xgb_shadow_coverage": {
            "leads": [
                {
                    "lead_label": "D1",
                    "ols_signal_keys": 100,
                    "xgb_signal_keys": 110,
                    "matched_signal_keys": 80,
                    "shadow_coverage_ratio": 0.8,
                    "ols_without_xgb_keys": 20,
                }
            ]
        },
    }

    markdown = analytics.render_markdown(payload)
    assert "# NO Gate Analytics" in markdown
    assert "## Counterfactual All-City D1" in markdown
    assert "## Counterfactual All-City D2" in markdown
    assert "D2 with XGB confirmation counterfactual" in markdown
    assert "Singapore" in markdown


def test_write_outputs_creates_report_and_json(tmp_path: Path):
    payload = {
        "generated_at": "2026-05-07T00:00:00+00:00",
        "window": "tightened_gates",
        "since": "2026-05-05 00:00:00",
        "policy_notes": [],
        "monitor": {
            "passed": True,
            "open_exposure_total": 0.0,
            "same_key_cap_pressure": {"orders": 0, "notional": 0.0},
            "reject_reasons": [],
        },
        "live_no_performance": {
            "overall": {"closed": 0, "resolved_dates": 0, "pf": None, "pnl": 0.0, "roi": None},
            "by_lead": {},
            "by_tier": {},
            "by_edge": {},
            "top_winners": [],
            "top_losers": [],
            "open_exposure": {"total": 0.0, "positions": 0, "by_lead": {}, "by_tier": {}},
        },
        "all_city_counterfactual": {
            "D1": {
                "overall": {"closed": 0, "resolved_dates": 0, "pf": None, "pnl": 0.0, "roi": None},
                "top_cities": [],
                "bottom_cities": [],
            },
            "D2": {
                "overall": {"closed": 0, "resolved_dates": 0, "pf": None, "pnl": 0.0, "roi": None},
                "top_cities": [],
                "bottom_cities": [],
                "with_xgb_confirm_counterfactual": {
                    "closed": 0,
                    "resolved_dates": 0,
                    "pf": None,
                    "pnl": 0.0,
                    "roi": None,
                },
            },
        },
        "xgb_shadow_coverage": {"leads": []},
    }

    md_path, json_path = analytics.write_outputs(payload, tmp_path)

    assert md_path.exists()
    assert json_path.exists()
    assert md_path.name.startswith("no_gate_analytics_")
    assert json_path.name.startswith("no_gate_analytics_")
