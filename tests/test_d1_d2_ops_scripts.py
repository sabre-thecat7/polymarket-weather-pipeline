from scripts import check_d1_d2_success_criteria as success
from scripts import monitor_d1_d2_no_live as monitor


def _base_summary():
    return {
        "lookback_hours": 24,
        "risk": {"open_exposure_total": 0.0, "same_key_over_cap": []},
        "violation_count": 0,
        "orders": {
            "reject_reasons": [],
            "reject_watch": [],
            "same_key_cap_pressure": {"orders": 0, "notional": 0.0},
            "no_empty_book_passive": {"open": {"orders": 0, "notional": 0.0}},
        },
    }


def test_check_success_budget_split_uses_config(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D1_D2_NO_LIVE_BUDGET_USD", 1800.0)
    monkeypatch.setattr(v2cfg, "V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT", 0.60)
    monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT", 0.40)
    monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_LIVE_MAX_LEAD_HOURS", 48)
    monkeypatch.setattr(v2cfg, "V2_D1_NO_LIVE_CITIES", set(list("ABCDEFGHIJ")))
    monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_CITIES", set(list("KLMNOPQRST")))

    payload = success.evaluate_success(_base_summary())
    checks = {item["name"]: item for item in payload["checks"]}
    assert checks["d1_d2_budget_split"]["passed"] is True
    assert checks["d2_live_enabled"]["passed"] is True
    assert "$1,080.00 (60.00%)" in checks["d1_d2_budget_split"]["detail"]
    assert "$720.00 (40.00%)" in checks["d1_d2_budget_split"]["detail"]


def test_monitor_counts_same_key_rejected_as_cap_pressure_only(monkeypatch):
    monkeypatch.setattr(
        monitor,
        "_fetch_recent_orders",
        lambda hours: [
            {
                "id": 7,
                "status": "rejected",
                "mode": "live",
                "order_action": "BUY",
                "reject_reason": "same_key_exposure_cap",
                "lead_hours": 24,
                "city": "Istanbul",
                "bucket": "65-66",
                "side": "NO",
                "price": 0.62,
                "edge": -0.09,
            }
        ],
    )
    monkeypatch.setattr(monitor, "_fetch_recent_signal_summary", lambda hours: [])
    monkeypatch.setattr(monitor, "_fetch_open_exposure", lambda: [])
    monkeypatch.setattr(monitor, "_fetch_same_key_over_cap", lambda: [])
    monkeypatch.setattr(
        monitor, "_fetch_no_empty_book_passive_open", lambda: {"orders": 0, "notional": 0.0}
    )

    summary = monitor.collect_monitor(hours=1)
    assert summary["violation_count"] == 0
    assert summary["violations"] == []
    assert summary["orders"]["same_key_cap_pressure"]["orders"] == 1
    assert summary["orders"]["same_key_cap_pressure"]["notional"] == 0.0


def test_monitor_reject_watch_tracks_operational_reasons(monkeypatch):
    monkeypatch.setattr(
        monitor,
        "_fetch_recent_orders",
        lambda hours: [
            {
                "id": 1,
                "status": "rejected",
                "mode": "live",
                "order_action": "BUY",
                "reject_reason": "below_min_shares",
            },
            {
                "id": 2,
                "status": "rejected",
                "mode": "live",
                "order_action": "BUY",
                "reject_reason": "clob_no_response",
            },
        ],
    )
    monkeypatch.setattr(monitor, "_fetch_recent_signal_summary", lambda hours: [])
    monkeypatch.setattr(monitor, "_fetch_open_exposure", lambda: [])
    monkeypatch.setattr(monitor, "_fetch_same_key_over_cap", lambda: [])
    monkeypatch.setattr(
        monitor, "_fetch_no_empty_book_passive_open", lambda: {"orders": 0, "notional": 0.0}
    )

    summary = monitor.collect_monitor(hours=1)
    watch = {row["reason"]: row for row in summary["orders"]["reject_watch"]}
    assert watch["below_min_shares"] == {
        "reason": "below_min_shares",
        "count": 1,
        "status": "WATCH",
    }
    assert watch["clob_no_response"] == {
        "reason": "clob_no_response",
        "count": 1,
        "status": "WATCH",
    }


def test_cancelled_live_order_is_not_accepted():
    is_accepted_buy = getattr(monitor, "_is_accepted_buy")
    assert (
        is_accepted_buy(
            {
                "mode": "live",
                "order_action": "BUY",
                "status": "cancelled",
            }
        )
        is False
    )


def test_monitor_accepts_rolling_d2_live_lead(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_CITIES", {"Madrid"})

    row = {
        "mode": "live",
        "order_action": "BUY",
        "status": "acked",
        "city": "Madrid",
        "side": "NO",
        "lead_hours": 39,
        "price": 0.675,
        "edge": -0.17,
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) is None


def test_monitor_exempts_valid_d1_yes_lotto_live_buy(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", True)
    row = {
        "mode": "live",
        "order_action": "BUY",
        "status": "acked",
        "side": "YES",
        "city": "Austin",
        "lead_hours": 24,
        "price": 0.09,
        "edge": 0.04,
        "signal_source": "ols",
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) is None


def test_monitor_flags_accepted_d1_yes_lotto_when_order_route_shadow_only(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    row = {
        "mode": "live",
        "order_action": "BUY",
        "status": "acked",
        "side": "YES",
        "city": "Austin",
        "lead_hours": 24,
        "price": 0.09,
        "edge": 0.04,
        "signal_source": "ols",
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) == "accepted_non_no_buy"


def test_monitor_allows_d0_xgb_yes_when_d1_yes_lotto_shadow_only(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    row = {
        "mode": "live",
        "order_action": "BUY",
        "status": "acked",
        "side": "YES",
        "city": "NYC",
        "lead_hours": 0,
        "price": 0.28,
        "edge": 0.12,
        "signal_source": "xgb",
        "variant": "xgb_base",
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) is None


def test_monitor_flags_accepted_85c_plus_no_as_blocked_band(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_NO_BLOCK_85C_PLUS", True)
    row = {
        "mode": "live",
        "order_action": "BUY",
        "status": "acked",
        "side": "NO",
        "city": "Buenos Aires",
        "lead_hours": 48,
        "price": 0.88,
        "edge": 0.20,
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) == "accepted_d2_blocked_band"


def test_monitor_flags_posted_85c_plus_no_when_order_price_below_85(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_NO_BLOCK_85C_PLUS", True)
    monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_CITIES", {"Buenos Aires"})
    row = {
        "id": 51301,
        "mode": "live",
        "order_action": "BUY",
        "status": "acked",
        "side": "NO",
        "city": "Buenos Aires",
        "lead_hours": 48,
        "price": 0.645,
        "posted_price": 0.99,
        "fill_price": None,
        "edge": 0.20,
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) == "accepted_d2_blocked_band"
    assert row["policy_price"] == 0.99
    assert row["policy_price_source"] == "posted_price"


def test_monitor_flags_filled_85c_plus_no_when_order_price_below_85(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_NO_BLOCK_85C_PLUS", True)
    monkeypatch.setattr(v2cfg, "V2_D2_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D2_NO_LIVE_CITIES", {"Buenos Aires"})
    row = {
        "id": 51302,
        "mode": "live",
        "order_action": "BUY",
        "status": "filled",
        "side": "NO",
        "city": "Buenos Aires",
        "lead_hours": 48,
        "price": 0.795,
        "posted_price": 0.84,
        "fill_price": 0.99,
        "edge": 0.18,
    }

    classify_violation = getattr(monitor, "_classify_violation")
    assert classify_violation(row) == "accepted_d2_blocked_band"
    assert row["policy_price"] == 0.99
    assert row["policy_price_source"] == "fill_price"


def test_monitor_fail_on_violation_checks_summary_count():
    def fake_collect(_hours):
        return {
            "generated_at": "2026-04-30T00:00:00Z",
            "lookback_hours": 1,
            "risk": {"same_key_over_cap": []},
            "violation_count": 1,
        }

    original_collect = monitor.collect_monitor
    try:
        monitor.collect_monitor = fake_collect
        assert monitor.main(["--hours", "1", "--json", "--fail-on-violation"]) == 1
    finally:
        monitor.collect_monitor = original_collect


def test_monitor_fail_on_violation_ignores_cap_pressure_only():
    def fake_collect(_hours):
        return {
            "generated_at": "2026-04-30T00:00:00Z",
            "lookback_hours": 1,
            "risk": {"same_key_over_cap": []},
            "violation_count": 0,
            "orders": {"same_key_cap_pressure": {"orders": 12, "notional": 100.0}},
        }

    original_collect = monitor.collect_monitor
    try:
        monitor.collect_monitor = fake_collect
        assert monitor.main(["--hours", "1", "--json", "--fail-on-violation"]) == 0
    finally:
        monitor.collect_monitor = original_collect


def test_success_reports_cap_pressure_as_watch_item():
    summary = _base_summary()
    summary["orders"]["same_key_cap_pressure"] = {"orders": 3, "notional": 42.0}
    summary["orders"]["reject_watch"] = [
        {"reason": "below_min_shares", "count": 2, "status": "WATCH"}
    ]

    payload = success.evaluate_success(summary)
    watch = {item["name"]: item for item in payload["watch_items"]}
    assert payload["passed"] is True
    assert watch["same_key_cap_pressure_rejections"]["status"] == "WATCH"
    assert watch["reject_reason_below_min_shares"]["detail"] == "count=2"
