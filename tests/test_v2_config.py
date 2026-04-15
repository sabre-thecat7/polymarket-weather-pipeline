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
