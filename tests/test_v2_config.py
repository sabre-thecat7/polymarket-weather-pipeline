import importlib

import pytest

import config as root_config


def _reload_v2_config():
    import v2.config as cfg

    return importlib.reload(cfg)


def test_default_live_allocations_match_reviewed_city_set(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_D1_NO_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_D2_NO_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    expected_d1 = {
        "Karachi": 0.11,
        "Seattle": 0.10,
        "Paris": 0.09,
        "San Francisco": 0.08,
        "Miami": 0.08,
        "Shenzhen": 0.07,
        "Madrid": 0.07,
        "Toronto": 0.06,
        "Tokyo": 0.06,
        "Warsaw": 0.06,
        "Shanghai": 0.05,
        "Mexico City": 0.05,
        "NYC": 0.04,
        "Istanbul": 0.04,
        "Houston": 0.04,
    }
    expected_d2 = {
        "Istanbul": 0.15,
        "Warsaw": 0.14,
        "Hong Kong": 0.12,
        "Busan": 0.11,
        "Chengdu": 0.10,
        "Moscow": 0.10,
        "Austin": 0.09,
        "Helsinki": 0.08,
        "Wuhan": 0.06,
        "Buenos Aires": 0.05,
    }
    removed = {"Ankara", "Jakarta", "Sao Paulo", "Lagos", "Guangzhou", "Kuala Lumpur"}

    assert cfg.V2_D1_NO_LIVE_ALLOCATIONS == expected_d1
    assert cfg.V2_D2_NO_LIVE_ALLOCATIONS == expected_d2
    assert cfg.V2_LIVE_CITIES == set(expected_d1) | set(expected_d2) | set(
        cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    )
    assert sum(cfg.V2_LIVE_ALLOCATIONS.values()) == pytest.approx(1.0)
    assert not (removed & set(cfg.V2_LIVE_ALLOCATIONS))
    assert set(cfg.V2_LIVE_ALLOCATIONS) <= set(root_config.CITIES)
    assert cfg.V2_D2_LIVE_ENABLED is True
    assert cfg.V2_LIVE_MAX_LEAD_HOURS == 48
    assert cfg.V2_D1_D2_NO_LIVE_BUDGET_USD == pytest.approx(2200.0)
    assert cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT == pytest.approx(0.50)
    assert cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT == pytest.approx(0.50)
    assert cfg.V2_D2_NO_MIN_EDGE == pytest.approx(0.10)
    assert cfg.V2_NO_BLOCK_85C_PLUS is True
    assert cfg.V2_D2_NO_REQUIRE_XGB_CONFIRM is False
    assert cfg.live_no_blocked_entry_bands_for_lead(24) == {"70-85c", "85c+"}
    assert cfg.live_no_blocked_entry_bands_for_lead(48) == {"85c+"}
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_ENABLED is True
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME == "passive_no_empty_book"
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE == pytest.approx(0.15)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER == pytest.approx(0.25)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD == pytest.approx(25.0)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS == 10
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD == pytest.approx(200.0)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_TTL_S == 120
    assert cfg.is_d1_no_live_lead_hours(22) is True
    assert cfg.is_d2_no_live_lead_hours(46) is True
    assert cfg.is_live_no_lead_hours(11) is False
    assert cfg.live_no_budget_for_lead(22) == pytest.approx(1100.0)
    assert cfg.live_no_budget_for_lead(24) == pytest.approx(1100.0)
    assert cfg.live_no_budget_for_lead(46) == pytest.approx(1100.0)
    assert cfg.live_no_budget_for_lead(48) == pytest.approx(1100.0)
    assert cfg.live_no_budget_for_lead(0) == pytest.approx(0.0)


def test_d1_yes_lotto_default_city_set_and_allocations(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    expected = {
        "Austin",
        "Buenos Aires",
        "Chengdu",
        "Chicago",
        "Chongqing",
        "Dallas",
        "Denver",
        "Hong Kong",
        "Istanbul",
        "Jakarta",
        "Mexico City",
        "Moscow",
        "Paris",
        "Shanghai",
        "Shenzhen",
        "Singapore",
        "Taipei",
        "Tel Aviv",
        "Toronto",
    }

    assert cfg.V2_D1_YES_LOTTO_LIVE_CITIES == expected
    assert "NYC" not in cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    assert "Wuhan" not in cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    assert set(cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS) == expected
    assert sum(cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS.values()) == pytest.approx(1.0)
    for city in expected:
        assert cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS[city] == pytest.approx(1.0 / 19.0)
    assert expected <= cfg.V2_LIVE_CITIES
    assert cfg.V2_D1_YES_LOTTO_LIVE_BUDGET_USD == pytest.approx(1500.0)
    assert cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD == pytest.approx(100.0)
    assert cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE == pytest.approx(0.10)
    assert cfg.V2_D1_YES_LOTTO_MIN_EDGE == pytest.approx(0.00)
    assert cfg.V2_D1_YES_LOTTO_MAX_ABS_EDGE == pytest.approx(0.15)
    assert cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S == 120
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED is True
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S == 30
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS == 4
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP == pytest.approx(0.01)
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE == pytest.approx(0.00)
    assert cfg.live_yes_lotto_budget_for_lead(24) == pytest.approx(1500.0)
    assert cfg.live_yes_lotto_budget_for_lead(48) == pytest.approx(0.0)


def test_d1_yes_lotto_balanced_fill_defaults(monkeypatch):
    monkeypatch.delenv("V2_D1_YES_LOTTO_REVAL_INTERVAL_S", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_MIN_TICKET_USD", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_REVAL_INTERVAL_S == 30
    assert cfg.V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S == 300
    assert cfg.V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE == pytest.approx(0.015)
    assert cfg.V2_D1_YES_LOTTO_MIN_TICKET_USD == pytest.approx(5.0)
    assert cfg.V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS == 4
    assert cfg.V2_D1_YES_LOTTO_STAGE_PASSIVE == "passive"
    assert cfg.V2_D1_YES_LOTTO_STAGE_IMPROVE == "improve"
    assert cfg.V2_D1_YES_LOTTO_STAGE_CROSS == "cross"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_FILLED == "filled"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_STALE == "cancel_stale"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE == "cancel_edge_gone"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_PRICE_NOT_LOTTO == "cancel_price_not_lotto"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET == "cancel_budget"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_CLOB_ERROR == "cancel_clob_error"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL == "partial_then_cancel"


def test_d1_yes_lotto_live_orders_default_shadow_only(monkeypatch):
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED is False
    assert cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON == "d1_yes_lotto_shadow_only"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY == "cancel_shadow_only"


def test_d1_yes_lotto_live_orders_can_be_explicitly_enabled(monkeypatch):
    monkeypatch.setenv("V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", "true")

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED is True


def test_d1_yes_lotto_env_city_override_uses_equal_weights(monkeypatch):
    monkeypatch.setenv("V2_D1_YES_LOTTO_LIVE_CITIES", "Austin,Toronto")

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS == {
        "Austin": pytest.approx(0.5),
        "Toronto": pytest.approx(0.5),
    }
    assert cfg.V2_D1_YES_LOTTO_LIVE_CITIES == {"Austin", "Toronto"}


def test_d1_yes_lotto_policy_helper(monkeypatch):
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    assert (
        cfg.live_yes_lotto_reject_reason(
            city="Austin",
            lead_hours=24,
            side="YES",
            price=0.09,
            edge=0.10,
            signal_source="ols",
        )
        is None
    )
    assert (
        cfg.live_yes_lotto_reject_reason(
            city="NYC",
            lead_hours=24,
            side="YES",
            price=0.09,
            edge=0.10,
            signal_source="ols",
        )
        == cfg.V2_D1_YES_LOTTO_CITY_REJECT_REASON
    )
    assert (
        cfg.live_yes_lotto_reject_reason(
            city="Austin",
            lead_hours=48,
            side="YES",
            price=0.09,
            edge=0.10,
            signal_source="ols",
        )
        == cfg.V2_LIVE_BUY_NOT_D1_REJECT_REASON
    )
    assert (
        cfg.live_yes_lotto_reject_reason(
            city="Austin",
            lead_hours=24,
            side="YES",
            price=0.10,
            edge=0.10,
            signal_source="ols",
        )
        == cfg.V2_D1_YES_LOTTO_PRICE_REJECT_REASON
    )
    assert (
        cfg.live_yes_lotto_reject_reason(
            city="Austin",
            lead_hours=24,
            side="YES",
            price=0.09,
            edge=0.0,
            signal_source="ols",
        )
        == cfg.V2_D1_YES_LOTTO_EDGE_REJECT_REASON
    )
    assert (
        cfg.live_yes_lotto_reject_reason(
            city="Austin",
            lead_hours=24,
            side="YES",
            price=0.09,
            edge=0.15,
            signal_source="ols",
        )
        == cfg.V2_D1_YES_LOTTO_EDGE_REJECT_REASON
    )
    assert (
        cfg.live_yes_lotto_reject_reason(
            city="Austin",
            lead_hours=24,
            side="YES",
            price=0.09,
            edge=0.10,
            signal_source="unknown",
        )
        == cfg.V2_D1_YES_LOTTO_SOURCE_REJECT_REASON
    )


def test_d1_d2_budget_overrides_validate(monkeypatch):
    monkeypatch.setenv("V2_D1_D2_NO_LIVE_BUDGET_USD", "1800")
    monkeypatch.setenv("V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT", "0.60")
    monkeypatch.setenv("V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT", "0.40")

    cfg = _reload_v2_config()

    assert cfg.V2_D1_D2_NO_LIVE_BUDGET_USD == pytest.approx(1800.0)
    assert cfg.live_no_budget_for_lead(24) == pytest.approx(1080.0)
    assert cfg.live_no_budget_for_lead(48) == pytest.approx(720.0)

    monkeypatch.setenv("V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT", "0.70")
    monkeypatch.setenv("V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT", "0.40")
    with pytest.raises(ValueError, match="sum to <= 1.0"):
        _reload_v2_config()


def test_d0_xgb_side_budgets_must_fit_total_budget(monkeypatch):
    monkeypatch.setenv("V2_D0_XGB_LIVE_BUDGET_USD", "100")
    monkeypatch.setenv("V2_D0_XGB_NO_BUDGET_USD", "70")
    monkeypatch.setenv("V2_D0_XGB_YES_BUDGET_USD", "30")

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_LIVE_BUDGET_USD == pytest.approx(100.0)
    assert cfg.V2_D0_XGB_NO_BUDGET_USD == pytest.approx(70.0)
    assert cfg.V2_D0_XGB_YES_BUDGET_USD == pytest.approx(30.0)

    monkeypatch.setenv("V2_D0_XGB_NO_BUDGET_USD", "80")
    monkeypatch.setenv("V2_D0_XGB_YES_BUDGET_USD", "30")
    with pytest.raises(ValueError, match="D0 XGB side budgets"):
        _reload_v2_config()


def test_d0_xgb_metar_15_20m_live_source_age_policy(monkeypatch):
    monkeypatch.delenv("V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", raising=False)
    monkeypatch.delenv("V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN == pytest.approx(15.0)
    assert cfg.V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN == pytest.approx(20.0)
    assert (
        cfg.V2_D0_XGB_OBSERVED_AGE_STALE_LEGACY_REJECT_REASON == "d0_xgb_observed_age_stale_gt_15m"
    )
    assert (
        cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
        == "d0_xgb_observed_age_stale_gt_source_limit"
    )
    assert cfg.d0_xgb_live_source_age_limit_min("metar") == pytest.approx(20.0)
    assert cfg.d0_xgb_live_source_age_limit_min("METAR") == pytest.approx(20.0)
    assert cfg.d0_xgb_live_source_age_limit_min("iem_asos") == pytest.approx(15.0)
    assert cfg.d0_xgb_live_source_age_limit_min("wu_intraday") == pytest.approx(15.0)

    assert cfg.live_d0_xgb_observed_source_reject_reason("metar", 19.9) is None
    assert cfg.live_d0_xgb_observed_source_reject_reason("metar", 20.0) is None
    assert (
        cfg.live_d0_xgb_observed_source_reject_reason("metar", 20.1)
        == cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        cfg.live_d0_xgb_observed_source_reject_reason("iem_asos", 15.1)
        == cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )


def test_d0_xgb_metar_live_source_age_policy_env_override(monkeypatch):
    with monkeypatch.context() as scoped:
        scoped.setenv("V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", "12")
        scoped.setenv("V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", "18")

        cfg = _reload_v2_config()

        assert cfg.d0_xgb_live_source_age_limit_min("metar") == pytest.approx(18.0)
        assert cfg.d0_xgb_live_source_age_limit_min("iem_asos") == pytest.approx(12.0)
        assert cfg.live_d0_xgb_observed_source_reject_reason("metar", 18.0) is None
        assert (
            cfg.live_d0_xgb_observed_source_reject_reason("metar", 18.1)
            == cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
        )
    _reload_v2_config()


def test_d0_xgb_ignore_drawdown_throttle_default_and_override(monkeypatch):
    monkeypatch.delenv("V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE", raising=False)
    cfg = _reload_v2_config()
    assert cfg.V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE is True

    with monkeypatch.context() as scoped:
        scoped.setenv("V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE", "false")
        cfg = _reload_v2_config()
        assert cfg.V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE is False
    _reload_v2_config()


def test_d0_xgb_strategy_router_defaults(monkeypatch):
    for name in (
        "V2_D0_XGB_STRATEGY_ROUTER_ENABLED",
        "V2_D0_XGB_STRATEGY_ROUTER_VERSION",
        "V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER",
        "V2_D0_XGB_YES_LOTTO_MULTIPLIER",
        "V2_D0_XGB_SHORT_PEAK_MULTIPLIER",
        "V2_D0_XGB_LOCAL_NOON_MULTIPLIER",
        "V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER",
        "V2_D0_XGB_IEM_MULTIPLIER",
        "V2_D0_XGB_CITY_DRAWDOWN_USD",
        "V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT",
    ):
        monkeypatch.delenv(name, raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_ENABLED is True
    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_VERSION == "v1_2026_05_29"
    assert cfg.V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER == pytest.approx(0.25)
    assert cfg.V2_D0_XGB_YES_LOTTO_MULTIPLIER == pytest.approx(0.50)
    assert cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER == pytest.approx(0.50)
    assert cfg.V2_D0_XGB_LOCAL_NOON_MULTIPLIER == pytest.approx(0.50)
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER == pytest.approx(0.25)
    assert cfg.V2_D0_XGB_IEM_MULTIPLIER == pytest.approx(0.50)
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_USD == pytest.approx(-40.0)
    assert cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT == 2


def test_d0_xgb_strategy_router_env_overrides(monkeypatch):
    monkeypatch.setenv("V2_D0_XGB_STRATEGY_ROUTER_ENABLED", "false")
    monkeypatch.setenv("V2_D0_XGB_STRATEGY_ROUTER_VERSION", "test_router")
    monkeypatch.setenv("V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER", "0.20")
    monkeypatch.setenv("V2_D0_XGB_YES_LOTTO_MULTIPLIER", "0.40")
    monkeypatch.setenv("V2_D0_XGB_SHORT_PEAK_MULTIPLIER", "0.30")
    monkeypatch.setenv("V2_D0_XGB_LOCAL_NOON_MULTIPLIER", "0.60")
    monkeypatch.setenv("V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER", "0.10")
    monkeypatch.setenv("V2_D0_XGB_IEM_MULTIPLIER", "0.70")
    monkeypatch.setenv("V2_D0_XGB_CITY_DRAWDOWN_USD", "-55")
    monkeypatch.setenv("V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT", "4")

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_ENABLED is False
    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_VERSION == "test_router"
    assert cfg.V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER == pytest.approx(0.20)
    assert cfg.V2_D0_XGB_YES_LOTTO_MULTIPLIER == pytest.approx(0.40)
    assert cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER == pytest.approx(0.30)
    assert cfg.V2_D0_XGB_LOCAL_NOON_MULTIPLIER == pytest.approx(0.60)
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER == pytest.approx(0.10)
    assert cfg.V2_D0_XGB_IEM_MULTIPLIER == pytest.approx(0.70)
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_USD == pytest.approx(-55.0)
    assert cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT == 4


@pytest.mark.parametrize(
    ("env_name", "env_value", "match"),
    [
        ("V2_D0_XGB_STRATEGY_ROUTER_ENABLED", "treu", "must be a bool"),
        ("V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER", "1.01", "must be <="),
        ("V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER", "nan", "must be finite"),
        ("V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER", "inf", "must be finite"),
        ("V2_D0_XGB_CITY_DRAWDOWN_USD", "bad", "must be a float"),
        ("V2_D0_XGB_CITY_DRAWDOWN_USD", "1.0", "must be <="),
    ],
)
def test_d0_xgb_strategy_router_rejects_invalid_env(monkeypatch, env_name, env_value, match):
    monkeypatch.setenv(env_name, env_value)

    with pytest.raises(ValueError, match=match):
        _reload_v2_config()


def test_d0_xgb_live_cities_default_to_all_root_cities(monkeypatch):
    import config as root_config

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_LIVE_CITIES == set(root_config.CITIES)


def test_d0_xgb_live_lead_hours_requires_exact_zero(monkeypatch):
    cfg = _reload_v2_config()

    assert cfg.is_d0_xgb_live_lead_hours(0) is True
    assert cfg.is_d0_xgb_live_lead_hours(0.0) is True
    assert cfg.is_d0_xgb_live_lead_hours("0.0") is True
    assert cfg.is_d0_xgb_live_lead_hours(0.5) is False
    assert cfg.is_d0_xgb_live_lead_hours("0.5") is False
    assert cfg.is_d0_xgb_live_lead_hours(-0.5) is False


def test_d0_xgb_wallet_pattern_reject_reason_shadow_by_default(monkeypatch):
    monkeypatch.delenv("V2_D0_XGB_WALLET_PATTERN_MODE", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_WALLET_PATTERN_MODE == "shadow"
    assert cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_unknown") is None


def test_d0_xgb_wallet_pattern_reject_reason_strict(monkeypatch):
    monkeypatch.setenv("V2_D0_XGB_WALLET_PATTERN_MODE", " strict ")

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_WALLET_PATTERN_MODE == "strict"
    assert cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_strong") is None
    assert (
        cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_neutral")
        == "d0_xgb_wallet_pattern_unknown"
    )
    assert (
        cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_unknown")
        == "d0_xgb_wallet_pattern_unknown"
    )
    assert (
        cfg.d0_xgb_wallet_pattern_reject_reason("wallet_pattern_avoid")
        == "d0_xgb_wallet_pattern_avoid"
    )
    assert cfg.d0_xgb_wallet_pattern_reject_reason(None) == "d0_xgb_wallet_pattern_unknown"

    monkeypatch.delenv("V2_D0_XGB_WALLET_PATTERN_MODE", raising=False)
    _reload_v2_config()


def test_d0_xgb_wallet_pattern_mode_rejects_invalid_value(monkeypatch):
    monkeypatch.setenv("V2_D0_XGB_WALLET_PATTERN_MODE", "enforce")

    with pytest.raises(ValueError, match="V2_D0_XGB_WALLET_PATTERN_MODE"):
        _reload_v2_config()

    monkeypatch.delenv("V2_D0_XGB_WALLET_PATTERN_MODE", raising=False)
    _reload_v2_config()


def test_no_risk_tightening_config_overrides(monkeypatch):
    monkeypatch.setenv("V2_D2_NO_MIN_EDGE", "0.12")
    monkeypatch.setenv("V2_NO_BLOCK_85C_PLUS", "false")
    monkeypatch.setenv("V2_D2_NO_REQUIRE_XGB_CONFIRM", "true")
    monkeypatch.setenv("V2_D2_NO_BLOCKED_ENTRY_BANDS", "50-70c")

    cfg = _reload_v2_config()

    assert cfg.V2_D2_NO_MIN_EDGE == pytest.approx(0.12)
    assert cfg.V2_NO_BLOCK_85C_PLUS is False
    assert cfg.V2_D2_NO_REQUIRE_XGB_CONFIRM is True
    assert cfg.live_no_blocked_entry_bands_for_lead(24) == {"70-85c"}
    assert cfg.live_no_blocked_entry_bands_for_lead(48) == {"50-70c"}


def test_probation_cities_remain_env_gated_when_reintroduced(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_LIVE_PROBATION_READY_CITIES", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_LIVE_PROBATION_CITIES == {"Lagos", "Guangzhou", "Kuala Lumpur"}
    assert not (cfg.V2_LIVE_PROBATION_CITIES & cfg.V2_LIVE_CITIES)
    assert cfg.V2_LIVE_PROBATION_READY_CITIES == set()
    for city in cfg.V2_LIVE_PROBATION_CITIES:
        assert cfg.V2_LIVE_ALLOCATIONS.get(city, 0.0) <= cfg.V2_LIVE_PROBATION_MAX_ALLOCATION


def test_probation_ready_cities_must_be_explicit_probation_members(monkeypatch):
    monkeypatch.setenv("V2_LIVE_PROBATION_READY_CITIES", "Lagos,Chicago")

    with pytest.raises(ValueError, match="non-probation cities"):
        _reload_v2_config()

    monkeypatch.setenv("V2_LIVE_PROBATION_READY_CITIES", "Lagos,Guangzhou")
    cfg = _reload_v2_config()
    assert cfg.V2_LIVE_PROBATION_READY_CITIES == {"Lagos", "Guangzhou"}


def test_live_city_env_override_uses_equal_weights(monkeypatch):
    monkeypatch.setenv("V2_LIVE_CITIES", "Taipei,,Istanbul")

    cfg = _reload_v2_config()

    assert cfg.V2_LIVE_CITIES == {"Taipei", "Istanbul"}
    assert cfg.V2_LIVE_ALLOCATIONS == {
        "Taipei": pytest.approx(0.5),
        "Istanbul": pytest.approx(0.5),
    }


def test_lead_specific_city_env_overrides_use_equal_weights(monkeypatch):
    monkeypatch.setenv("V2_D1_NO_LIVE_CITIES", "Istanbul,Houston")
    monkeypatch.setenv("V2_D2_NO_LIVE_CITIES", "Wuhan,Madrid")

    cfg = _reload_v2_config()

    assert cfg.V2_D1_NO_LIVE_ALLOCATIONS == {
        "Istanbul": pytest.approx(0.5),
        "Houston": pytest.approx(0.5),
    }
    assert cfg.V2_D2_NO_LIVE_ALLOCATIONS == {
        "Wuhan": pytest.approx(0.5),
        "Madrid": pytest.approx(0.5),
    }
    assert cfg.V2_LIVE_CITIES == (
        {"Istanbul", "Houston", "Wuhan", "Madrid"} | cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    )


def test_live_city_env_override_rejects_empty_or_unknown_city(monkeypatch):
    monkeypatch.setenv("V2_LIVE_CITIES", " , ")

    with pytest.raises(ValueError, match="empty city set"):
        _reload_v2_config()

    monkeypatch.setenv("V2_LIVE_CITIES", "Taipei,Atlantis")
    with pytest.raises(ValueError, match="unknown cities"):
        _reload_v2_config()

    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)
    _reload_v2_config()


def test_xgb_live_pilot_config_defaults_and_overrides(monkeypatch):
    monkeypatch.delenv("V2_XGB_LIVE_PILOT_ENABLED", raising=False)
    monkeypatch.setenv("V2_XGB_LIVE_SIZE_MULTIPLIER", "0.4")
    monkeypatch.setenv("V2_XGB_LIVE_MAX_SIZE_USD", "6.5")

    cfg = _reload_v2_config()

    assert cfg.V2_XGB_LIVE_PILOT_ENABLED is True
    assert cfg.V2_XGB_LIVE_SIZE_MULTIPLIER == pytest.approx(0.4)
    assert cfg.V2_XGB_LIVE_MAX_SIZE_USD == pytest.approx(6.5)

    monkeypatch.setenv("V2_XGB_LIVE_PILOT_ENABLED", "false")
    cfg = _reload_v2_config()
    assert cfg.V2_XGB_LIVE_PILOT_ENABLED is False


def test_xgb_live_pilot_invalid_sizing_config_fails_import(monkeypatch):
    monkeypatch.setenv("V2_XGB_LIVE_MAX_SIZE_USD", "-1")

    with pytest.raises(ValueError, match="V2_XGB_LIVE_MAX_SIZE_USD"):
        _reload_v2_config()

    monkeypatch.delenv("V2_XGB_LIVE_MAX_SIZE_USD", raising=False)
    _reload_v2_config()


def test_no_empty_book_passive_config_overrides_validate(monkeypatch):
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_ENABLED", "false")
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE", "0.22")
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER", "0.33")
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD", "12.5")
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS", "4")
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD", "75")
    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_TTL_S", "300")

    cfg = _reload_v2_config()

    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_ENABLED is False
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MIN_EDGE == pytest.approx(0.22)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_SIZE_MULTIPLIER == pytest.approx(0.33)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_SIZE_USD == pytest.approx(12.5)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_ORDERS == 4
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_MAX_OPEN_NOTIONAL_USD == pytest.approx(75.0)
    assert cfg.V2_NO_EMPTY_BOOK_PASSIVE_TTL_S == 300

    monkeypatch.setenv("V2_NO_EMPTY_BOOK_PASSIVE_TTL_S", "10")
    with pytest.raises(ValueError, match="V2_NO_EMPTY_BOOK_PASSIVE_TTL_S"):
        _reload_v2_config()


def test_story14_guardrail_config_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("V2_INTL_OLS_NO_DIVERGENCE_BLOCK_C", "2.75")
    monkeypatch.setenv("V2_INTL_OLS_NO_DIVERGENCE_MIN_MODELS", "6")
    monkeypatch.setenv("V2_INTL_OLS_NO_XGB_CONFIRM_EDGE", "-0.05")
    monkeypatch.setenv("V2_INTL_OLS_NO_XGB_FAIL_OPEN", "false")

    cfg = _reload_v2_config()

    assert cfg.INTL_OLS_NO_DIVERGENCE_BLOCK_C == pytest.approx(2.75)
    assert cfg.INTL_OLS_NO_DIVERGENCE_MIN_MODELS == 6
    assert cfg.INTL_OLS_NO_XGB_CONFIRM_EDGE == pytest.approx(-0.05)
    assert cfg.INTL_OLS_NO_XGB_FAIL_OPEN is False


def test_story16_model_audit_config_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("V2_MODEL_AUDIT_ENABLED", "true")
    monkeypatch.setenv("V2_MODEL_AUDIT_MIN_WORST_WEIGHT", "-1.25")
    monkeypatch.setenv("V2_MODEL_AUDIT_MAX_NEGATIVE_WEIGHTS", "5")
    monkeypatch.setenv("V2_MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT", "35")
    monkeypatch.setenv("V2_MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS", "2.75")
    monkeypatch.setenv("V2_MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS", "24")
    monkeypatch.setenv("V2_MODEL_AUDIT_MAX_EVAL_ROWS", "120")
    monkeypatch.setenv("V2_MODEL_AUDIT_MIN_PANEL_MODELS", "4")
    monkeypatch.setenv("V2_MODEL_AUDIT_PANEL_P95_MAX_C", "2.8")
    monkeypatch.setenv("V2_MODEL_AUDIT_PANEL_P95_MAX_F", "5.2")
    monkeypatch.setenv("V2_MODEL_AUDIT_PANEL_OVER_BLOCK_MAX_PCT", "30")

    cfg = _reload_v2_config()

    assert cfg.MODEL_AUDIT_ENABLED is True
    assert cfg.MODEL_AUDIT_MIN_WORST_WEIGHT == pytest.approx(-1.25)
    assert cfg.MODEL_AUDIT_MAX_NEGATIVE_WEIGHTS == 5
    assert cfg.MODEL_AUDIT_MAX_NEGATIVE_RATIO_PCT == pytest.approx(35.0)
    assert cfg.MODEL_AUDIT_MAX_NEGATIVE_SUM_ABS == pytest.approx(2.75)
    assert cfg.MODEL_AUDIT_BLOCK_MAX_LEAD_HOURS == 24
    assert cfg.MODEL_AUDIT_MAX_EVAL_ROWS == 120
    assert cfg.MODEL_AUDIT_MIN_PANEL_MODELS == 4
    assert cfg.MODEL_AUDIT_PANEL_P95_MAX_C == pytest.approx(2.8)
    assert cfg.MODEL_AUDIT_PANEL_P95_MAX_F == pytest.approx(5.2)
    assert cfg.MODEL_AUDIT_PANEL_OVER_BLOCK_MAX_PCT == pytest.approx(30)


def test_story21_ridge_selector_config_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("V2_RIDGE_SELECTOR_GLOBAL_MIN_FOLDS", "6")
    monkeypatch.setenv("V2_RIDGE_SELECTOR_PER_LEAD_MIN_FOLDS", "4")
    monkeypatch.setenv("V2_RIDGE_SELECTOR_GLOBAL_MIN_REL_MSE", "0.015")
    monkeypatch.setenv("V2_RIDGE_SELECTOR_GLOBAL_MAX_REL_MSE", "0.04")
    monkeypatch.setenv("V2_RIDGE_SELECTOR_PER_LEAD_MIN_REL_MSE", "0.03")
    monkeypatch.setenv("V2_RIDGE_SELECTOR_PER_LEAD_MAX_REL_MSE", "0.06")
    monkeypatch.setenv("V2_RIDGE_SELECTOR_STDERR_MULTIPLIER", "1.5")

    cfg = _reload_v2_config()

    assert cfg.RIDGE_SELECTOR_GLOBAL_MIN_FOLDS == 6
    assert cfg.RIDGE_SELECTOR_PER_LEAD_MIN_FOLDS == 4
    assert cfg.RIDGE_SELECTOR_GLOBAL_MIN_REL_MSE == pytest.approx(0.015)
    assert cfg.RIDGE_SELECTOR_GLOBAL_MAX_REL_MSE == pytest.approx(0.04)
    assert cfg.RIDGE_SELECTOR_PER_LEAD_MIN_REL_MSE == pytest.approx(0.03)
    assert cfg.RIDGE_SELECTOR_PER_LEAD_MAX_REL_MSE == pytest.approx(0.06)
    assert cfg.RIDGE_SELECTOR_STDERR_MULTIPLIER == pytest.approx(1.5)


def test_h19_shadow_tp_config_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("V2_TP_SHADOW_EXECUTE_ENABLED", "false")
    monkeypatch.setenv("V2_TP_SHADOW_EXECUTE_SEGMENTS", "yes_lotto,yes_edge_5_plus")

    cfg = _reload_v2_config()

    assert cfg.TP_SHADOW_EXECUTE_ENABLED is False
    assert cfg.TP_SHADOW_EXECUTE_SEGMENTS == {"yes_lotto", "yes_edge_5_plus"}


def test_story17_morning_reeval_config_defaults_and_overrides(monkeypatch):
    monkeypatch.setenv("V2_MORNING_REEVAL_ENABLED", "false")
    monkeypatch.setenv("V2_MORNING_REEVAL_BLOCK_HOUR_LOCAL", "11")
    monkeypatch.setenv("V2_MORNING_REEVAL_DEBOUNCE_S", "420")
    monkeypatch.setenv("V2_MORNING_REEVAL_MAX_FORECAST_AGE_S", "7200")

    cfg = _reload_v2_config()

    assert cfg.MORNING_REEVAL_ENABLED is False
    assert cfg.MORNING_REEVAL_BLOCK_HOUR_LOCAL == 11
    assert cfg.MORNING_REEVAL_DEBOUNCE_S == 420
    assert cfg.MORNING_REEVAL_MAX_FORECAST_AGE_S == 7200


def test_live_bankroll_epoch_ts_configured():
    from v2 import config as v2cfg

    assert isinstance(v2cfg.V2_LIVE_BANKROLL_EPOCH_TS, str)
    assert v2cfg.V2_LIVE_BANKROLL_EPOCH_TS


def test_source_freshness_runtime_defaults(monkeypatch):
    monkeypatch.delenv("V2_METAR_FAST_ENABLED", raising=False)
    monkeypatch.delenv("V2_METAR_FAST_INTERVAL_S", raising=False)
    monkeypatch.delenv("V2_METAR_FAST_MIN_REQUEST_GAP_S", raising=False)
    monkeypatch.delenv("V2_METAR_FAST_BACKOFF_BASE_S", raising=False)
    monkeypatch.delenv("V2_METAR_FAST_BACKOFF_MAX_S", raising=False)
    monkeypatch.delenv("V2_IEM_BATCH_ENABLED", raising=False)
    monkeypatch.delenv("V2_IEM_429_COOLDOWN_S", raising=False)
    monkeypatch.delenv("V2_D0_SOURCE_STALE_ALERT_PCT", raising=False)
    monkeypatch.delenv("V2_D0_SOURCE_STALE_ALERT_CYCLES", raising=False)

    v2cfg = _reload_v2_config()

    assert v2cfg.V2_METAR_FAST_ENABLED is True
    assert v2cfg.V2_METAR_FAST_INTERVAL_S == 180
    assert v2cfg.V2_METAR_FAST_MIN_REQUEST_GAP_S == 60
    assert v2cfg.V2_METAR_FAST_BACKOFF_BASE_S == 60
    assert v2cfg.V2_METAR_FAST_BACKOFF_MAX_S == 900
    assert v2cfg.V2_IEM_BATCH_ENABLED is True
    assert v2cfg.V2_IEM_429_COOLDOWN_S == 1800
    assert v2cfg.V2_D0_SOURCE_STALE_ALERT_PCT == 0.40
    assert v2cfg.V2_D0_SOURCE_STALE_ALERT_CYCLES == 2
