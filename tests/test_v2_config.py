import importlib

import pytest

import config as root_config


def _reload_v2_config():
    import v2.config as cfg

    return importlib.reload(cfg)


def test_default_live_allocations_match_reviewed_city_set(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    # Apr 29 NR-1: NO-only D-1 roster from the same-key OLS/XGB review.
    expected = {
        "Istanbul": 0.12,
        "Chongqing": 0.11,
        "Singapore": 0.10,
        "Taipei": 0.08,
        "Beijing": 0.08,
        "Shenzhen": 0.07,
        "Moscow": 0.07,
        "Toronto": 0.06,
        "Shanghai": 0.06,
        "Tokyo": 0.06,
        "Chengdu": 0.05,
        "Chicago": 0.04,
        "Dallas": 0.04,
        "Lagos": 0.02,
        "Guangzhou": 0.02,
        "Kuala Lumpur": 0.02,
    }
    removed = {"Ankara", "Buenos Aires", "Jakarta", "Sao Paulo"}

    assert cfg.V2_LIVE_CITIES == set(expected)
    assert cfg.V2_LIVE_ALLOCATIONS == expected
    assert sum(cfg.V2_LIVE_ALLOCATIONS.values()) == pytest.approx(1.0)
    assert not (removed & set(cfg.V2_LIVE_ALLOCATIONS))
    assert set(cfg.V2_LIVE_ALLOCATIONS) <= set(root_config.CITIES)


def test_probation_live_cities_are_capped(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_LIVE_PROBATION_READY_CITIES", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_LIVE_PROBATION_CITIES == {"Lagos", "Guangzhou", "Kuala Lumpur"}
    assert cfg.V2_LIVE_PROBATION_CITIES <= cfg.V2_LIVE_CITIES
    assert cfg.V2_LIVE_PROBATION_READY_CITIES == set()
    for city in cfg.V2_LIVE_PROBATION_CITIES:
        assert cfg.V2_LIVE_ALLOCATIONS[city] <= cfg.V2_LIVE_PROBATION_MAX_ALLOCATION + 1e-12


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
