import json
import sqlite3
import subprocess
import sys

import pytest

import db_router
from scripts import v3_contract_snapshot as snap


def test_redact_secret_url_hides_password_and_token_params():
    raw = "redis://user:secret-pass@localhost:6379/0?api_key=abc&token=def&safe=yes"

    redacted = snap.redact_secret_url(raw)

    assert "secret-pass" not in redacted
    assert "abc" not in redacted
    assert "def" not in redacted
    assert "safe=yes" in redacted
    assert "api_key=REDACTED" in redacted
    assert "token=REDACTED" in redacted


def test_redact_mapping_hides_sensitive_keys():
    payload = {
        "normal": "visible",
        "POLY_PRIVATE_KEY": "0x" + "1" * 64,
        "nested": {"builder_secret": "very-secret"},
        "items": [{"api_token": "tok_123"}],
    }

    redacted = snap.redact_mapping(payload)

    assert redacted["normal"] == "visible"
    assert redacted["POLY_PRIVATE_KEY"] == "REDACTED"
    assert redacted["nested"]["builder_secret"] == "REDACTED"
    assert redacted["items"][0]["api_token"] == "REDACTED"


def test_inspect_sqlite_tier_uses_readonly_uri(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE v2_orders (id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute("CREATE TABLE v2_positions (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    real_connect = sqlite3.connect
    connect_calls = []

    def record_connect(*args, **kwargs):
        connect_calls.append((args, kwargs))
        return real_connect(*args, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(snap.sqlite3, "connect", record_connect)
    try:
        tier = snap.inspect_sqlite_tier(
            "trading",
            str(db_path),
            required_tables=["v2_orders", "v2_positions"],
            optional_tables=["xgb_backtest_results"],
            strict=False,
        )
    finally:
        monkeypatch.undo()

    assert connect_calls
    connect_args, connect_kwargs = connect_calls[0]
    assert connect_args[0].startswith("file:")
    assert "mode=ro" in connect_args[0]
    assert connect_kwargs["uri"] is True

    assert tier["exists"] is True
    assert tier["required_tables"]["v2_orders"]["exists"] is True
    assert tier["required_tables"]["v2_orders"]["columns"] == ["id", "status"]
    assert tier["required_tables"]["v2_positions"]["exists"] is True
    assert tier["optional_tables"]["xgb_backtest_results"]["exists"] is False

    with sqlite3.connect(db_path) as verify:
        rows = verify.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    assert rows == [("v2_orders",), ("v2_positions",)]


def test_inspect_sqlite_tier_missing_db_warns_without_strict(tmp_path):
    missing = tmp_path / "missing.db"

    tier = snap.inspect_sqlite_tier(
        "weather",
        str(missing),
        required_tables=["nwp_forecasts"],
        optional_tables=[],
        strict=False,
    )

    assert tier["exists"] is False
    assert tier["warnings"] == [f"DB tier weather missing at {missing}"]


def test_inspect_sqlite_tier_missing_db_raises_in_strict(tmp_path):
    missing = tmp_path / "missing.db"

    with pytest.raises(snap.SnapshotError, match="DB tier weather missing"):
        snap.inspect_sqlite_tier(
            "weather",
            str(missing),
            required_tables=["nwp_forecasts"],
            optional_tables=[],
            strict=True,
        )


def test_collect_hot_cache_contract_extracts_config_constants():
    contract = snap.collect_hot_cache_contract()

    assert contract["redis_url"].startswith("redis://")
    assert "KEY_PRICES" in contract["key_patterns"]
    assert contract["key_patterns"]["KEY_TOKENS"] == "pm:tokens:{city}:{date}"
    assert contract["key_patterns"]["KEY_TOKENS_ACTIVE"] == "pm:tokens:active"
    assert "STREAM_FORECAST" in contract["stream_patterns"]
    assert "TTL_PRICES" in contract["ttl_seconds"]
    assert isinstance(contract["stream_maxlen"], int)


def test_collect_model_registry_contract_has_primary_and_shadow_entries():
    contract = snap.collect_model_registry_contract()

    entries = contract["entries"]
    assert entries
    assert any(row["role"] == "primary" and row["name"] == "ols" for row in entries)
    assert any(row["role"] == "shadow" and row["name"] == "xgb" for row in entries)


def test_build_snapshot_contains_required_sections(monkeypatch, tmp_path):
    trading = tmp_path / "trading.db"
    weather = tmp_path / "weather.db"
    market = tmp_path / "market.db"
    for path, table in [
        (trading, "v2_orders"),
        (weather, "nwp_forecasts"),
        (market, "market_snapshots"),
    ]:
        conn = sqlite3.connect(path)
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()

    monkeypatch.setattr(
        db_router,
        "DB_PATHS",
        {"trading": str(trading), "weather": str(weather), "market": str(market)},
    )
    monkeypatch.setattr(
        db_router,
        "TIER_TABLES",
        {
            "trading": ["v2_orders"],
            "weather": ["nwp_forecasts"],
            "market": ["market_snapshots"],
        },
    )
    monkeypatch.setattr(
        db_router,
        "OPTIONAL_TIER_TABLES",
        {"trading": [], "weather": [], "market": []},
    )

    payload = snap.build_snapshot(strict=False)

    assert list(payload) == [
        "generated_at_utc",
        "git",
        "live_product",
        "durable_sqlite",
        "hot_cache_redis",
        "execution",
        "models",
        "lineage",
        "evidence",
        "warnings",
    ]
    assert payload["durable_sqlite"]["tiers"]["trading"]["exists"] is True
    assert payload["hot_cache_redis"]["key_patterns"]["KEY_TOKENS"] == "pm:tokens:{city}:{date}"
    assert payload["hot_cache_redis"]["key_patterns"]["KEY_TOKENS_ACTIVE"] == "pm:tokens:active"
    assert payload["warnings"] == []


def test_render_markdown_mentions_core_sections(monkeypatch, tmp_path):
    payload = {
        "generated_at_utc": "2026-04-30T00:00:00Z",
        "git": {"branch": "main", "commit": "abc123", "dirty": False},
        "live_product": {
            "market_key": "polymarket.weather.highest_temperature",
            "v2_live_cities": ["Istanbul"],
            "v2_live_allocations": {"Istanbul": 1.0},
            "v2_live_order_placement_enabled": False,
        },
        "durable_sqlite": {"tiers": {"trading": {"exists": True}}},
        "hot_cache_redis": {"key_patterns": {"KEY_PRICES": "pm:prices:{token_id}"}},
        "execution": {
            "order_states": ["new", "filled"],
            "oms_boundaries": ["on_signal"],
            "exchange_boundaries": ["round_to_tick"],
        },
        "models": {"entries": [{"name": "ols", "role": "primary"}]},
        "lineage": {
            "market_key": "polymarket.weather.highest_temperature",
            "model_lineage_tables": ["model_versions"],
        },
        "evidence": {
            "docs": ["docs/ARCHITECTURE_V3.md"],
            "report_dirs": ["reports"],
        },
        "warnings": [],
    }

    markdown = snap.render_markdown(payload)

    assert "# V3 Phase 0 Contract Snapshot" in markdown
    assert "Istanbul" in markdown
    assert "KEY_PRICES" in markdown
    assert "round_to_tick" in markdown
    assert "model_versions" in markdown
    assert "docs/ARCHITECTURE_V3.md" in markdown
    assert "reports" in markdown
    assert "No warnings." in markdown


def test_cli_json_outputs_valid_snapshot():
    result = subprocess.run(
        [sys.executable, "scripts/v3_contract_snapshot.py", "--format", "json"],
        check=True,
        capture_output=True,
        text=True,
    )

    payload = json.loads(result.stdout)
    assert "live_product" in payload
    assert "durable_sqlite" in payload
    assert "hot_cache_redis" in payload
    assert "warnings" in payload


def test_cli_write_json_creates_report(tmp_path):
    output = tmp_path / "snapshot.json"

    subprocess.run(
        [sys.executable, "scripts/v3_contract_snapshot.py", "--write", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )

    payload = json.loads(output.read_text())
    assert "generated_at_utc" in payload
    assert output.suffix == ".json"
