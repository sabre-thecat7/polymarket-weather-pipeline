from __future__ import annotations

from datetime import datetime, timezone

from scripts.report_d0_source_freshness import (
    age_from_latest_time,
    bucket_age,
    bucket_source_age,
    load_collector_status,
    load_db_fresh_sources,
    load_redis_obs,
    main,
    render_md,
    source_issue,
    summarize_redis_obs,
)
from v2 import config as v2cfg


def test_bucket_age(monkeypatch) -> None:
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)

    assert bucket_age(None) == "unknown"
    assert bucket_age(10.0) == "fresh_le_15m"
    assert bucket_age(15.0) == "fresh_le_15m"
    assert bucket_age(15.1) == "near_fresh_15_30m"
    assert bucket_age(30.0) == "near_fresh_15_30m"
    assert bucket_age(30.1) == "stale_gt_30m"
    assert bucket_age(-1.0) == "invalid_future"


def test_bucket_source_age_uses_source_specific_live_policy(monkeypatch) -> None:
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 15.0)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", 20.0)

    assert bucket_source_age("metar", 20.0) == "metar_live_15_20m"
    assert bucket_source_age("metar", 20.1) == "near_fresh_15_30m"
    assert bucket_source_age("iem_asos", 15.1) == "near_fresh_15_30m"
    assert bucket_source_age("wu_intraday", 15.0) == "fresh_le_15m"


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
    assert summary["age_bucket_counts"]["near_fresh_15_30m"] == 1
    assert summary["age_bucket_counts"]["stale_gt_30m"] == 1
    assert summary["stale_pct"] == 2 / 3
    assert summary["alert"] is True


def test_summarize_redis_obs_counts_shadow_30m_candidates() -> None:
    rows = [
        {
            "city": "A",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 12.0,
        },
        {
            "city": "B",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 18.0,
        },
        {
            "city": "B2",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 22.0,
        },
        {
            "city": "C",
            "observed_max_source": "iem_asos",
            "latest_source": "iem_asos",
            "observed_max_age_min": 25.0,
        },
        {
            "city": "D",
            "observed_max_source": "nws_latest",
            "latest_source": "nws_latest",
            "observed_max_age_min": 20.0,
        },
        {
            "city": "E",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 45.0,
        },
    ]

    summary = summarize_redis_obs(rows)

    assert summary["age_bucket_counts"]["fresh_le_15m"] == 1
    assert summary["age_bucket_counts"]["metar_live_15_20m"] == 1
    assert summary["age_bucket_counts"]["near_fresh_15_30m"] == 3
    assert summary["age_bucket_counts"]["stale_gt_30m"] == 1
    assert summary["shadow_30m_candidate_count"] == 2
    assert summary["shadow_30m_candidate_rows"] == [
        {"city": "B2", "observed_max_source": "metar", "observed_max_age_min": 22.0},
        {"city": "C", "observed_max_source": "iem_asos", "observed_max_age_min": 25.0},
    ]
    assert summary["metar_15_30m_count"] == 2
    assert summary["metar_20_30m_shadow_count"] == 1
    assert summary["metar_15_20m_live_count"] == 1
    assert summary["iem_asos_15_30m_count"] == 1


def test_summarize_redis_obs_includes_collector_status() -> None:
    summary = summarize_redis_obs(
        [],
        collector_status={
            "metar_fast": {
                "status": "ok",
                "last_cycle_ts_utc": "2026-06-03T12:00:00+00:00",
            },
            "iem_batch": {
                "status": "cooldown",
                "network_status_json": '{"TX_ASOS": "429_cooldown"}',
            },
        },
    )

    assert summary["collector_status"]["metar_fast"]["status"] == "ok"
    assert summary["collector_status"]["iem_batch"]["status"] == "cooldown"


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


def test_summarize_redis_obs_counts_db_fresh_replacement() -> None:
    rows = [
        {
            "city": "Dallas",
            "observed_max_source": "iem_asos",
            "latest_source": "iem_asos",
            "observed_max_age_min": 65.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 5.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T20:00:00+00:00",
        },
        {
            "city": "London",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 5.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 5.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T20:00:00+00:00",
        },
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["redis_stale_but_db_fresh_count"] == 1
    assert summary["redis_stale_but_db_fresh_rows"] == [
        {
            "city": "Dallas",
            "redis_source": "iem_asos",
            "redis_age_min": 65.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 5.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T20:00:00+00:00",
        }
    ]


def test_summarize_redis_obs_treats_metar_18m_db_row_as_fresh() -> None:
    rows = [
        {
            "city": "Dallas",
            "observed_max_source": "iem_asos",
            "latest_source": "iem_asos",
            "observed_max_age_min": 65.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 18.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T19:42:00+00:00",
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["redis_stale_but_db_fresh_count"] == 1
    assert summary["redis_stale_but_db_fresh_rows"][0]["db_best_fresh_source"] == "metar"


def test_summarize_redis_obs_does_not_shadow_live_metar_18m() -> None:
    rows = [
        {
            "city": "Madrid",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 18.0,
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["shadow_30m_candidate_count"] == 0
    assert summary["metar_15_30m_count"] == 1
    assert summary["metar_20_30m_shadow_count"] == 0
    assert summary["metar_15_20m_live_count"] == 1
    assert summary["unhealthy_pct"] == 0.0
    assert summary["alert"] is False


def test_summarize_redis_obs_ignores_malformed_db_age() -> None:
    rows = [
        {
            "city": "Dallas",
            "observed_max_source": "iem_asos",
            "latest_source": "iem_asos",
            "observed_max_age_min": 65.0,
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": "bad-age",
            "db_best_fresh_latest_time_utc": "not-a-time",
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["redis_stale_but_db_fresh_count"] == 0
    assert summary["redis_stale_but_db_fresh_rows"] == []


def test_summarize_redis_obs_alerts_on_db_lookup_error() -> None:
    rows = [
        {
            "city": "Dallas",
            "observed_max_source": "metar",
            "latest_source": "metar",
            "observed_max_age_min": 5.0,
            "db_lookup_error": "OperationalError: no such table: station_obs_hourly",
        }
    ]

    summary = summarize_redis_obs(rows, alert_pct=0.40)

    assert summary["db_lookup_error_count"] == 1
    assert summary["db_lookup_error_counts"] == {
        "OperationalError: no such table: station_obs_hourly": 1
    }
    assert summary["unhealthy_pct"] == 1.0
    assert summary["alert"] is True


def test_age_from_latest_time_rejects_future_timestamp() -> None:
    now = datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc)

    assert age_from_latest_time("2026-05-28T12:10:00+00:00", now=now) is None


def test_load_db_fresh_sources_skips_missing_and_malformed_obs_time(monkeypatch, tmp_path) -> None:
    import sqlite3

    db_path = tmp_path / "obs.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, source TEXT)")
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?)",
        [
            ("KDAL", None, "metar"),
            ("KDAL", "not-a-time", "metar"),
            ("KDAL", "2026-06-01T19:42:00+00:00", "metar"),
            ("KDAL", "2026-06-01T19:44:00+00:00", "iem"),
        ],
    )
    conn.commit()
    conn.close()

    tiers_seen = []

    def fake_get_tier_conn(tier):
        tiers_seen.append(tier)
        return sqlite3.connect(db_path)

    monkeypatch.setattr("scripts.report_d0_source_freshness.get_tier_conn", fake_get_tier_conn)
    monkeypatch.setattr(
        "scripts.report_d0_source_freshness.app_cfg.CITIES",
        {"Dallas": {"primary_station": "KDAL", "stations": {}}},
    )
    monkeypatch.setattr(v2cfg, "ROOT_CITIES", {"Dallas"})

    sources = load_db_fresh_sources(datetime(2026, 6, 1, 20, 0, tzinfo=timezone.utc))

    assert sources == {
        "Dallas": {
            "db_best_fresh_source": "metar",
            "db_best_fresh_age_min": 18.0,
            "db_best_fresh_latest_time_utc": "2026-06-01T19:42:00+00:00",
        }
    }
    assert tiers_seen == ["weather"]


def test_load_redis_obs_surfaces_weather_db_lookup_error(monkeypatch) -> None:
    import sqlite3

    class FakeRedis:
        def hgetall(self, _key):
            return {
                "observed_max_source": "metar",
                "latest_source": "metar",
                "latest_time": "2026-06-01T19:55:00+00:00",
            }

    monkeypatch.setattr(
        "scripts.report_d0_source_freshness.redis.Redis.from_url",
        lambda *_args, **_kwargs: FakeRedis(),
    )
    monkeypatch.setattr(
        "scripts.report_d0_source_freshness.load_db_fresh_sources",
        lambda _now: (_ for _ in ()).throw(sqlite3.OperationalError("weather DB missing")),
    )
    monkeypatch.setattr(v2cfg, "ROOT_CITIES", {"Dallas"})

    rows = load_redis_obs("redis://unused")

    assert len(rows) == 1
    assert rows[0]["city"] == "Dallas"
    assert rows[0]["db_lookup_error"] == "OperationalError: weather DB missing"


def test_load_collector_status_reads_metar_and_iem_hashes(monkeypatch) -> None:
    class FakeRedis:
        def hgetall(self, key):
            if key == "pm:d0_source_collector_status:metar_fast":
                return {b"status": b"ok", b"collector": b"metar_fast"}
            if key == "pm:d0_source_collector_status:iem_batch":
                return {"status": "cooldown", "collector": "iem_batch"}
            return {}

    monkeypatch.setattr(
        "scripts.report_d0_source_freshness.redis.Redis.from_url",
        lambda *_args, **_kwargs: FakeRedis(),
    )

    status = load_collector_status("redis://unused")

    assert status == {
        "metar_fast": {"status": "ok", "collector": "metar_fast"},
        "iem_batch": {"status": "cooldown", "collector": "iem_batch"},
    }


def test_main_passes_collector_status_into_summary(monkeypatch, capsys) -> None:
    collector_status = {"metar_fast": {"status": "ok"}, "iem_batch": {"status": "cooldown"}}
    captured = {}

    monkeypatch.setattr(
        "scripts.report_d0_source_freshness.load_redis_obs",
        lambda redis_url: [
            {"city": "A", "observed_max_source": "metar", "observed_max_age_min": 5.0}
        ],
    )
    monkeypatch.setattr(
        "scripts.report_d0_source_freshness.load_collector_status",
        lambda redis_url: collector_status,
    )

    real_summarize = summarize_redis_obs

    def fake_summarize(rows, *, alert_pct=None, collector_status=None):
        captured["collector_status"] = collector_status
        return real_summarize(
            rows,
            alert_pct=alert_pct,
            collector_status=collector_status,
        )

    monkeypatch.setattr("scripts.report_d0_source_freshness.summarize_redis_obs", fake_summarize)

    assert main(["--redis-url", "redis://unused", "--format", "json"]) == 0

    out = capsys.readouterr().out
    assert captured["collector_status"] == collector_status
    assert '"collector_status"' in out


def test_render_md_uses_configured_threshold_label(monkeypatch) -> None:
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", 20.0)
    summary = summarize_redis_obs(
        [{"city": "A", "observed_max_source": "metar", "observed_max_age_min": 10.0}],
        alert_pct=0.40,
    )

    md = render_md(summary)

    assert "Unhealthy source pct" in md
    assert "Source-policy stale pct" in md
    assert "Live source fresh" in md
    assert "Source issue" in md
    assert "Redis stale but DB fresh count: 0" in md
    assert "Shadow <=30m candidate count: 0" in md
    assert "METAR live 15-20m count: 0" in md
    assert "METAR 15-30m total count: 0" in md
    assert "METAR shadow >20-30m count: 0" in md
    assert "IEM ASOS 15-30m count: 0" in md
    assert "Collector Status" in md
    assert "DB lookup error count: 0" in md
