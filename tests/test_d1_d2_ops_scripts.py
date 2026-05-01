from scripts import check_d1_d2_success_criteria as success
from scripts import monitor_d1_d2_no_live as monitor


def _base_summary():
    return {
        "lookback_hours": 24,
        "risk": {"open_exposure_total": 0.0, "same_key_over_cap": []},
        "violation_count": 0,
        "orders": {
            "reject_reasons": [],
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


def test_monitor_counts_same_key_rejected_as_violation(monkeypatch):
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

    summary = monitor.collect_monitor(hours=1)
    assert summary["violation_count"] == 1
    assert summary["violations"][0]["violation"] == "same_key_exposure_cap_rejected"


def test_cancelled_live_order_is_not_accepted():
    assert (
        monitor._is_accepted_buy(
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

    assert monitor._classify_violation(row) is None


def test_monitor_fail_on_violation_checks_summary_count():
    def fake_collect(hours):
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
