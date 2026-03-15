"""
Snapshot and regression tests for multi-city refactor.

- Snapshot tests: verify NYC signal output is identical pre/post refactor.
- Infrastructure tests: verify config, feature detection, state round-trip.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from models.signals import generate_signals

# Snapshot: 2026-03-05, lead=0
# Model mean=43.45, std=1.75 (11 NWP models + GraphCast, post-NWP backfill + debiasing)
# Actual high was ~44°F
SNAPSHOT_2026_03_05 = {
    "model_mean": 43.45,
    "model_std": 1.75,
    "weights": {
        "gfs_seamless": 0.3361,
        "ecmwf_ifs025": 0.1637,
        "ncep_hrrr_conus": 0.3127,
        "gfs_graphcast025": 0.1082,
    },
    "ensemble_spread": 3.0,
    "sigma_scaling": 1.206,
    "bias_correction": 0.0,
    "bucket_probs": {
        "42-43": 0.4199,
        "44-45": 0.3049,
        "40-41": 0.1785,
        "46-47": 0.068,
        "38-39": 0.0231,
        "48-49": 0.0046,
    },
}

# Snapshot: 2026-03-08, lead=0
# Model mean=68.71, std=2.43 (11 NWP models + GraphCast, post-NWP backfill + debiasing)
# Actual high was 69°F — model now much closer
SNAPSHOT_2026_03_08 = {
    "model_mean": 68.71,
    "model_std": 2.43,
    "weights": {
        "gfs_seamless": 0.3361,
        "ecmwf_ifs025": 0.1637,
        "ncep_hrrr_conus": 0.3127,
        "gfs_graphcast025": 0.1082,
    },
    "ensemble_spread": 10.296875,
    "sigma_scaling": 1.707,
    "bias_correction": 0.0,
    "bucket_probs": {
        "≥60": 0.9998,
        "58-59": 0.0002,
    },
}


def _check_snapshot(date: str, expected: dict):
    result = generate_signals(date, lead_hours=0)
    info = result["model_info"]

    # Model parameters
    assert info["posterior_mean"] == pytest.approx(expected["model_mean"], abs=0.01), (
        f"posterior_mean: {info['posterior_mean']} != {expected['model_mean']}"
    )
    assert info["posterior_std"] == pytest.approx(expected["model_std"], abs=0.01), (
        f"posterior_std: {info['posterior_std']} != {expected['model_std']}"
    )

    # Regression weights
    for model, weight in expected["weights"].items():
        assert info["effective_weights"][model] == pytest.approx(weight, abs=0.0001), (
            f"weight {model}: {info['effective_weights'][model]} != {weight}"
        )

    # Ensemble spread & sigma scaling
    assert info["ensemble_spread"] == pytest.approx(expected["ensemble_spread"], abs=0.01)
    assert info["sigma_scaling"] == pytest.approx(expected["sigma_scaling"], abs=0.001)
    assert info["bias_correction"] == pytest.approx(expected["bias_correction"], abs=0.01)

    # Bucket probabilities
    actual_probs = {s["bucket"]: s["our_prob"] for s in result["signals"]}
    for bucket, prob in expected["bucket_probs"].items():
        assert actual_probs[bucket] == pytest.approx(prob, abs=0.001), (
            f"bucket {bucket}: {actual_probs[bucket]} != {prob}"
        )


def test_snapshot_nyc_2026_03_05():
    _check_snapshot("2026-03-05", SNAPSHOT_2026_03_05)


def test_snapshot_nyc_2026_03_08():
    _check_snapshot("2026-03-08", SNAPSHOT_2026_03_08)


# ------------------------------------------------------------------
# Config tests
# ------------------------------------------------------------------


def test_all_cities_have_trade_enabled():
    for name, cfg in config.CITIES.items():
        assert "trade_enabled" in cfg, f"{name} missing trade_enabled"
        assert isinstance(cfg["trade_enabled"], bool), f"{name} trade_enabled not bool"


def test_all_cities_have_bias_direction():
    for name, cfg in config.CITIES.items():
        assert "bias_direction" in cfg, f"{name} missing bias_direction"
        assert cfg["bias_direction"] in ("warm", "cold", "unknown"), (
            f"{name} bad bias_direction: {cfg['bias_direction']}"
        )


def test_all_cities_trade_enabled():
    enabled = {n for n, c in config.CITIES.items() if c["trade_enabled"]}
    assert len(enabled) == 21, f"Expected 21 trade-enabled cities, got {len(enabled)}"
    us = {"NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"}
    assert us.issubset(enabled), f"Missing US cities: {us - enabled}"


def test_min_calibration_samples_constant():
    assert config.MIN_CALIBRATION_SAMPLES == 30


# ------------------------------------------------------------------
# Feature detection tests
# ------------------------------------------------------------------


def test_detect_features_nyc():
    from models.bayesian_temp import BayesianTempModel

    m = BayesianTempModel(city="NYC")
    f = m.detect_features()
    assert f["nwp"] is True
    assert f["ensemble_spread"] is True
    assert f["bias_correction"] is True
    assert f["era5_climatology"] is True
    assert f["can_fit"] is True
    assert f["tier"] >= 2


def test_detect_features_international_city():
    from models.bayesian_temp import BayesianTempModel

    m = BayesianTempModel(city="London")
    f = m.detect_features()
    assert f["nwp"] is True  # collectors are running
    # London may or may not have enough actuals depending on data state
    assert isinstance(f["can_fit"], bool)


# ------------------------------------------------------------------
# State round-trip test
# ------------------------------------------------------------------


def test_save_load_state_roundtrip():
    from models.bayesian_temp import BayesianTempModel

    m1 = BayesianTempModel(city="NYC")
    m1.fit()
    m1.save_state()

    m2 = BayesianTempModel(city="NYC")
    assert m2.load_state() is True

    # Verify loaded state produces identical predictions
    r1 = m1.predict_from_db("2026-03-05", lead_hours=0)
    r2 = m2.predict_from_db("2026-03-05", lead_hours=0)

    assert r1["posterior_mean"] == pytest.approx(r2["posterior_mean"], abs=0.01)
    assert r1["posterior_std"] == pytest.approx(r2["posterior_std"], abs=0.01)
    for bucket in r1["bucket_probs"]:
        assert r1["bucket_probs"][bucket] == pytest.approx(r2["bucket_probs"][bucket], abs=0.001), (
            f"bucket {bucket} mismatch"
        )
