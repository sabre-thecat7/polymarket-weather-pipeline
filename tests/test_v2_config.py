import importlib

import pytest


def _reload_v2_config():
    import v2.config as cfg

    return importlib.reload(cfg)


def test_default_live_allocations_match_reviewed_city_set(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    expected = {
        "Taipei": 0.15,
        "Istanbul": 0.15,
        "Shenzhen": 0.15,
        "Singapore": 0.125,
        "Wuhan": 0.125,
        "Sao Paulo": 0.10,
        "Ankara": 0.10,
        "Seoul": 0.10,
    }
    assert cfg.V2_LIVE_CITIES == set(expected)
    assert cfg.V2_LIVE_ALLOCATIONS == expected
    assert sum(cfg.V2_LIVE_ALLOCATIONS.values()) == pytest.approx(1.0)


def test_live_city_env_override_uses_equal_weights(monkeypatch):
    monkeypatch.setenv("V2_LIVE_CITIES", "Taipei,,Istanbul")

    cfg = _reload_v2_config()

    assert cfg.V2_LIVE_CITIES == {"Taipei", "Istanbul"}
    assert cfg.V2_LIVE_ALLOCATIONS == {
        "Taipei": pytest.approx(0.5),
        "Istanbul": pytest.approx(0.5),
    }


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
