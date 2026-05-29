from __future__ import annotations

from datetime import datetime, timezone

from scripts.report_d0_source_freshness import (
    age_from_latest_time,
    bucket_age,
    render_md,
    source_issue,
    summarize_redis_obs,
)
from v2 import config as v2cfg


def test_bucket_age() -> None:
    assert bucket_age(None) == "unknown"
    assert bucket_age(10.0) == "fresh_le_15m"
    assert bucket_age(15.0) == "fresh_le_15m"
    assert bucket_age(15.1) == "stale_gt_15m"
    assert bucket_age(-1.0) == "invalid_future"


def test_summarize_redis_obs_counts_sources_and_alert() -> None:
    rows = [
        {"city": "A", "observed_max_source": "metar", "observed_max_age_min": 10.0},
        {"city": "B", "observed_max_source": "iem_asos", "observed_max_age_min": 16.0},
        {"city": "C", "observed_max_source": "metar", "observed_max_age_min": 45.0},
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["total_cities"] == 3
    assert summary["source_counts"]["metar"] == 2
    assert summary["age_bucket_counts"]["fresh_le_15m"] == 1
    assert summary["age_bucket_counts"]["stale_gt_15m"] == 2
    assert summary["stale_pct"] == 2 / 3
    assert summary["alert"] is True


def test_summarize_redis_obs_alerts_on_unknown_and_future_age() -> None:
    rows = [
        {
            "city": "A",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": None,
        },
        {
            "city": "B",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": -2.0,
        },
        {
            "city": "C",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 10.0,
        },
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["age_bucket_counts"]["unknown"] == 1
    assert summary["age_bucket_counts"]["invalid_future"] == 1
    assert summary["unhealthy_pct"] == 2 / 3
    assert summary["alert"] is True


def test_summarize_redis_obs_alerts_on_disallowed_source() -> None:
    rows = [
        {
            "city": "A",
            "observed_max_source": "nws_latest",
            "latest_source": "nws_latest",
            "observed_max_age_min": 5.0,
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["source_counts"]["nws_latest"] == 1
    assert summary["source_issue_counts"]["d0_xgb_observed_source_disallowed_nws"] == 1
    assert summary["unhealthy_pct"] == 1.0
    assert summary["alert"] is True


def test_summarize_redis_obs_alerts_on_open_meteo_observed_source() -> None:
    rows = [
        {
            "city": "A",
            "observed_max_source": "open_meteo_proxy",
            "latest_source": "open_meteo_proxy",
            "observed_max_age_min": 5.0,
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["source_counts"]["open_meteo_proxy"] == 1
    assert summary["source_issue_counts"]["d0_xgb_observed_source_disallowed_open_meteo"] == 1
    assert summary["unhealthy_pct"] == 1.0
    assert summary["alert"] is True


def test_summarize_redis_obs_alerts_on_latest_source_mismatch() -> None:
    rows = [
        {
            "city": "A",
            "observed_max_source": "metar",
            "latest_source": "open_meteo_proxy",
            "observed_max_age_min": 5.0,
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert source_issue(rows[0]) == "latest_source_mismatch"
    assert summary["source_issue_counts"]["latest_source_mismatch"] == 1
    assert summary["unhealthy_pct"] == 1.0
    assert summary["alert"] is True


def test_summarize_redis_obs_alerts_on_missing_latest_source() -> None:
    rows = [
        {
            "city": "A",
            "observed_max_source": "metar",
            "latest_source": None,
            "observed_max_age_min": 5.0,
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert source_issue(rows[0]) == "latest_source_mismatch"
    assert summary["source_issue_counts"]["latest_source_mismatch"] == 1
    assert summary["unhealthy_pct"] == 1.0
    assert summary["alert"] is True


def test_age_from_latest_time_rejects_future_timestamp() -> None:
    now = datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc)

    assert age_from_latest_time("2026-05-28T12:10:00+00:00", now=now) is None


def test_render_md_uses_configured_threshold_label(monkeypatch) -> None:
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 20.0)
    summary = summarize_redis_obs(
        [{"city": "A", "observed_max_source": "metar", "observed_max_age_min": 10.0}],
        alert_pct=0.40,
    )

    md = render_md(summary)

    assert "Unhealthy source pct" in md
    assert "Stale >20m pct" in md
    assert "Fresh <=20m" in md
    assert "Source issue" in md
