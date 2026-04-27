import json
import sqlite3

from v2.model_lineage import MARKET_KEY_HIGHEST_TEMPERATURE, ensure_model_lineage_schema
from v2.model_lineage_markets import (
    HIGHEST_TEMPERATURE_ENTITY_PROFILE_VERSION,
    HIGHEST_TEMPERATURE_MARKET_SPEC_VERSION,
    highest_temperature_entity_profile,
    highest_temperature_market_spec,
    highest_temperature_market_spec_json,
    register_highest_temperature_entity_profile,
    register_highest_temperature_entity_profiles,
    register_highest_temperature_market_spec,
)


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def test_highest_temperature_market_spec_declares_current_market_contract():
    spec = highest_temperature_market_spec()

    assert spec["spec_key"] == HIGHEST_TEMPERATURE_MARKET_SPEC_VERSION
    assert spec["market_key"] == MARKET_KEY_HIGHEST_TEMPERATURE
    assert spec["platform"] == "polymarket"
    assert spec["domain"] == "weather"
    assert spec["market_type"] == "highest_temperature"
    assert spec["resolver"]["source_table"] == "weather.wu_daily"
    assert spec["resolver"]["target_column"] == "max_temp"
    assert spec["target"]["variable"] == "daily_max_temperature"
    assert spec["target"]["unit_policy"] == "native_city_unit"
    assert spec["contract"]["schema"] == "temperature_buckets"
    assert spec["contract"]["outcomes"] == ["YES", "NO"]
    assert spec["same_key_policy"]["key_fields"] == [
        "market_key",
        "city",
        "market_date",
        "bucket",
        "side",
        "lead_hours",
    ]


def test_highest_temperature_market_spec_json_is_stable_and_canonical():
    first_json = highest_temperature_market_spec_json()
    second_json = highest_temperature_market_spec_json()

    assert first_json == second_json
    assert json.loads(first_json)["market_key"] == MARKET_KEY_HIGHEST_TEMPERATURE
    assert '": ' not in first_json
    assert ", " not in first_json


def test_register_highest_temperature_market_spec_is_idempotent():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = register_highest_temperature_market_spec(conn)
        second_id = register_highest_temperature_market_spec(conn)
        rows = conn.execute(
            """
            SELECT market_key, platform, domain, market_type, resolver,
                   target_variable, contract_schema, spec_json
            FROM model_market_specs
            """
        ).fetchall()
    finally:
        conn.close()

    assert first_id == second_id
    assert len(rows) == 1
    assert rows[0]["market_key"] == MARKET_KEY_HIGHEST_TEMPERATURE
    assert rows[0]["platform"] == "polymarket"
    assert rows[0]["domain"] == "weather"
    assert rows[0]["market_type"] == "highest_temperature"
    assert rows[0]["resolver"] == "Weather Underground"
    assert rows[0]["target_variable"] == "daily_max_temperature"
    assert rows[0]["contract_schema"] == "temperature_buckets"

    stored_spec = json.loads(rows[0]["spec_json"])
    assert stored_spec["spec_key"] == HIGHEST_TEMPERATURE_MARKET_SPEC_VERSION
    assert stored_spec["same_key_policy"]["require_same_entity_profile_hash"] is True
    assert stored_spec["same_key_policy"]["require_same_feature_cutoff_hash"] is True


def _city_config() -> dict[str, object]:
    return {
        "lat": 1.36,
        "lon": 103.99,
        "tz": "Asia/Singapore",
        "temperature_unit": "celsius",
        "primary_station": "WSSS",
        "nwp_models": ["gfs_seamless", "ecmwf_ifs025"],
        "bias_direction": "unknown",
        "trade_enabled": True,
        "stations": {
            "WSSL": {"role": "crosscheck"},
            "WSSS": {"role": "primary"},
        },
    }


def test_highest_temperature_entity_profile_declares_city_identity():
    profile = highest_temperature_entity_profile("Singapore", _city_config())

    assert profile["profile_key"] == HIGHEST_TEMPERATURE_ENTITY_PROFILE_VERSION
    assert profile["market_key"] == MARKET_KEY_HIGHEST_TEMPERATURE
    assert profile["entity_key"] == "Singapore"
    assert profile["entity_type"] == "city"
    assert profile["station_id"] == "WSSS"
    assert profile["timezone"] == "Asia/Singapore"
    assert profile["unit"] == "celsius"
    assert profile["bucket_schema"] == "temperature_buckets"
    assert profile["resolver"] == {
        "name": "Weather Underground",
        "station_id": "WSSS",
        "units": "m",
    }
    assert profile["forecast"]["nwp_models"] == ["gfs_seamless", "ecmwf_ifs025"]
    assert list(profile["stations"]) == ["WSSL", "WSSS"]


def test_highest_temperature_entity_profile_requires_core_config_fields():
    city_config = _city_config()
    city_config.pop("primary_station")

    try:
        highest_temperature_entity_profile("Singapore", city_config)
    except ValueError as exc:
        assert "Singapore missing required entity profile fields: primary_station" in str(exc)
    else:
        raise AssertionError("expected missing primary_station to raise")


def test_highest_temperature_entity_profile_rejects_unsupported_temperature_unit():
    city_config = _city_config()
    city_config["temperature_unit"] = "kelvin"

    try:
        highest_temperature_entity_profile("Singapore", city_config)
    except ValueError as exc:
        assert "Singapore has unsupported temperature_unit: kelvin" in str(exc)
    else:
        raise AssertionError("expected unsupported temperature_unit to raise")


def test_register_highest_temperature_entity_profile_is_idempotent():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        first_id = register_highest_temperature_entity_profile(
            conn,
            city="Singapore",
            city_config=_city_config(),
            active_from="2026-04-07",
        )
        second_id = register_highest_temperature_entity_profile(
            conn,
            city="Singapore",
            city_config=_city_config(),
            active_from="2026-04-07",
        )
        row = conn.execute(
            """
            SELECT entity_key, station_id, timezone, unit, bucket_schema,
                   active_from, active_to, profile_json
            FROM model_entity_profiles
            """
        ).fetchone()
    finally:
        conn.close()

    assert first_id == second_id
    assert row["entity_key"] == "Singapore"
    assert row["station_id"] == "WSSS"
    assert row["timezone"] == "Asia/Singapore"
    assert row["unit"] == "celsius"
    assert row["bucket_schema"] == "temperature_buckets"
    assert row["active_from"] == "2026-04-07"
    assert row["active_to"] is None

    stored_profile = json.loads(row["profile_json"])
    assert stored_profile["profile_key"] == HIGHEST_TEMPERATURE_ENTITY_PROFILE_VERSION
    assert stored_profile["location"] == {"lat": 1.36, "lon": 103.99}


def test_register_highest_temperature_entity_profiles_returns_city_ids_in_order():
    conn = _make_conn()
    try:
        ensure_model_lineage_schema(conn)
        city_configs = {
            "Toronto": {
                **_city_config(),
                "lat": 43.68,
                "lon": -79.62,
                "tz": "America/Toronto",
                "primary_station": "CYYZ",
            },
            "Singapore": _city_config(),
        }
        ids = register_highest_temperature_entity_profiles(conn, city_configs=city_configs)
        rows = conn.execute("SELECT entity_key FROM model_entity_profiles ORDER BY id").fetchall()
    finally:
        conn.close()

    assert list(ids) == ["Singapore", "Toronto"]
    assert [row["entity_key"] for row in rows] == ["Singapore", "Toronto"]
