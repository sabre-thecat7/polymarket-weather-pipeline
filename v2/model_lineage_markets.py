"""Market adapter metadata for the model lineage registry."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from v2.model_lineage import (
    MARKET_KEY_HIGHEST_TEMPERATURE,
    canonical_json,
    upsert_entity_profile,
    upsert_market_spec,
)

HIGHEST_TEMPERATURE_MARKET_SPEC_VERSION = "highest_temperature.market_spec.v1"
HIGHEST_TEMPERATURE_ENTITY_PROFILE_VERSION = "highest_temperature.entity_profile.v1"
_REQUIRED_ENTITY_FIELDS = ("lat", "lon", "tz", "temperature_unit", "primary_station")


def highest_temperature_market_spec() -> dict[str, Any]:
    """Return the current Polymarket Weather Highest Temperature market spec."""
    return {
        "schema_version": 1,
        "spec_key": HIGHEST_TEMPERATURE_MARKET_SPEC_VERSION,
        "market_key": MARKET_KEY_HIGHEST_TEMPERATURE,
        "platform": "polymarket",
        "domain": "weather",
        "market_type": "highest_temperature",
        "resolver": {
            "name": "Weather Underground",
            "source_table": "weather.wu_daily",
            "station_key_column": "station",
            "date_column": "date",
            "target_column": "max_temp",
            "unit_column": "units",
        },
        "target": {
            "variable": "daily_max_temperature",
            "unit_policy": "native_city_unit",
            "local_date_policy": "city_timezone_calendar_date",
            "final_actual_source": "Weather Underground daily observed max temperature",
        },
        "entity_profile": {
            "entity_key": "city",
            "required_config_fields": [
                "lat",
                "lon",
                "tz",
                "temperature_unit",
                "primary_station",
            ],
            "optional_config_fields": [
                "iem_network",
                "stations",
                "nwp_models",
                "bias_direction",
                "trade_enabled",
            ],
        },
        "contract": {
            "schema": "temperature_buckets",
            "outcomes": ["YES", "NO"],
            "bucket_label_field": "bucket",
            "market_date_field": "market_date",
            "token_fields": ["clob_token_yes", "clob_token_no"],
        },
        "same_key_policy": {
            "key_fields": [
                "market_key",
                "city",
                "market_date",
                "bucket",
                "side",
                "lead_hours",
            ],
            "resolution_source": "Weather Underground",
            "require_same_entity_profile_hash": True,
            "require_same_feature_cutoff_hash": True,
        },
        "feature_cutoff_policy": {
            "forecast_timestamp_rule": "only forecasts available before signal timestamp",
            "actuals_rule": "no same-day actuals or future resolver data in model features",
            "lead_hours": [0, 24, 48, 72],
        },
    }


def highest_temperature_market_spec_json() -> str:
    """Return deterministic JSON for the current market spec."""
    return canonical_json(highest_temperature_market_spec())


def register_highest_temperature_market_spec(conn: sqlite3.Connection) -> int:
    """Insert or reuse the current Highest Temperature market spec."""
    market_spec = highest_temperature_market_spec()
    return upsert_market_spec(
        conn,
        market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
        platform="polymarket",
        domain="weather",
        market_type="highest_temperature",
        resolver="Weather Underground",
        target_variable="daily_max_temperature",
        contract_schema="temperature_buckets",
        spec_json=canonical_json(market_spec),
    )


def highest_temperature_entity_profile(city: str, city_config: Mapping[str, Any]) -> dict[str, Any]:
    """Return a versioned entity profile for one configured temperature city."""
    missing = [field for field in _REQUIRED_ENTITY_FIELDS if field not in city_config]
    if missing:
        raise ValueError(f"{city} missing required entity profile fields: {', '.join(missing)}")

    unit = str(city_config["temperature_unit"])
    if unit not in {"celsius", "fahrenheit"}:
        raise ValueError(f"{city} has unsupported temperature_unit: {unit}")

    stations = city_config.get("stations", {}) or {}
    return {
        "schema_version": 1,
        "profile_key": HIGHEST_TEMPERATURE_ENTITY_PROFILE_VERSION,
        "market_key": MARKET_KEY_HIGHEST_TEMPERATURE,
        "entity_key": city,
        "entity_type": "city",
        "station_id": city_config["primary_station"],
        "timezone": city_config["tz"],
        "unit": unit,
        "bucket_schema": "temperature_buckets",
        "location": {
            "lat": city_config["lat"],
            "lon": city_config["lon"],
        },
        "resolver": {
            "name": "Weather Underground",
            "station_id": city_config["primary_station"],
            "units": "m" if unit == "celsius" else "e",
        },
        "forecast": {
            "nwp_models": list(city_config.get("nwp_models", [])),
        },
        "stations": {station: stations[station] for station in sorted(stations)},
        "iem_network": city_config.get("iem_network"),
        "bias_direction": city_config.get("bias_direction"),
        "trade_enabled": bool(city_config.get("trade_enabled", False)),
    }


def register_highest_temperature_entity_profile(
    conn: sqlite3.Connection,
    *,
    city: str,
    city_config: Mapping[str, Any],
    active_from: str | None = None,
    active_to: str | None = None,
) -> int:
    """Insert or reuse a Highest Temperature entity profile for one city."""
    profile = highest_temperature_entity_profile(city, city_config)
    return upsert_entity_profile(
        conn,
        market_key=MARKET_KEY_HIGHEST_TEMPERATURE,
        entity_key=city,
        station_id=profile["station_id"],
        timezone=profile["timezone"],
        unit=profile["unit"],
        bucket_schema=profile["bucket_schema"],
        active_from=active_from,
        active_to=active_to,
        profile_json=canonical_json(profile),
    )


def register_highest_temperature_entity_profiles(
    conn: sqlite3.Connection,
    *,
    city_configs: Mapping[str, Mapping[str, Any]],
    active_from: str | None = None,
    active_to: str | None = None,
) -> dict[str, int]:
    """Insert or reuse Highest Temperature entity profiles for configured cities."""
    return {
        city: register_highest_temperature_entity_profile(
            conn,
            city=city,
            city_config=city_configs[city],
            active_from=active_from,
            active_to=active_to,
        )
        for city in sorted(city_configs)
    }
