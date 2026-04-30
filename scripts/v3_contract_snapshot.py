"""Read-only V2 contract snapshot for V3 Phase 0 contract freeze."""

from __future__ import annotations

import argparse
import enum
import inspect
import json
import sqlite3
import subprocess
import sys
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
REDACTED = "REDACTED"

SENSITIVE_KEY_PARTS = (
    "api_key",
    "apikey",
    "auth",
    "credential",
    "password",
    "private",
    "secret",
    "signature",
)
SENSITIVE_TOKEN_KEYS = {
    "access_token",
    "api_token",
    "auth_token",
    "bearer_token",
    "id_token",
    "refresh_token",
    "session_token",
    "token",
}


class SnapshotError(RuntimeError):
    """Raised when strict snapshot collection cannot satisfy the contract."""


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return (
        lowered in SENSITIVE_TOKEN_KEYS
        or lowered.endswith("_token")
        or any(part in lowered for part in SENSITIVE_KEY_PARTS)
    )


def _looks_like_secret(value: str) -> bool:
    text = value.strip()
    if text.startswith("0x") and len(text) >= 66:
        return True
    secret_prefixes = ("sk-", "sk_", "ghp_", "github_pat_", "xox", "eyJ")
    if len(text) >= 24 and text.startswith(secret_prefixes):
        return True
    return False


def redact_secret_url(raw: str) -> str:
    """Redact URL passwords and sensitive query parameter values."""

    parsed = urlsplit(raw)
    netloc = parsed.netloc
    if parsed.password is not None:
        userinfo = parsed.username or ""
        if parsed.username is not None and parsed.password is not None:
            userinfo = f"{parsed.username}:{REDACTED}"
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port is not None else ""
        at = "@" if userinfo else ""
        netloc = f"{userinfo}{at}{host}{port}"

    query = urlencode(
        [
            (key, REDACTED if _is_sensitive_key(key) else value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        ],
        doseq=True,
    )
    return urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))


def redact_mapping(value: Any) -> Any:
    """Recursively redact sensitive-key and secret-shaped values."""

    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            redacted[key_text] = REDACTED if _is_sensitive_key(key_text) else redact_mapping(item)
        return redacted
    if isinstance(value, list):
        return [redact_mapping(item) for item in value]
    if isinstance(value, tuple):
        return [redact_mapping(item) for item in value]
    if isinstance(value, set):
        return sorted(redact_mapping(item) for item in value)
    if isinstance(value, str):
        if "://" in value:
            return redact_secret_url(value)
        return REDACTED if _looks_like_secret(value) else value
    return value


def _git_value(args: list[str]) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def collect_git_contract() -> dict[str, Any]:
    return {
        "branch": _git_value(["branch", "--show-current"]),
        "commit": _git_value(["rev-parse", "HEAD"]),
        "dirty": bool(_git_value(["status", "--porcelain"])),
    }


def collect_live_product_contract() -> dict[str, Any]:
    import v2.config as v2cfg
    from v2.model_lineage import MARKET_KEY_HIGHEST_TEMPERATURE

    return {
        "market_key": MARKET_KEY_HIGHEST_TEMPERATURE,
        "resolver_role": "wu_daily labels resolved maximum temperature outcomes",
        "dry_epoch_date": v2cfg.DRY_EPOCH_DATE,
        "v2_trade_mode": v2cfg.V2_TRADE_MODE,
        "v2_live_cities": sorted(v2cfg.V2_LIVE_CITIES),
        "v2_live_allocations": dict(sorted(v2cfg.V2_LIVE_ALLOCATIONS.items())),
        "v2_live_max_lead_hours": int(v2cfg.V2_LIVE_MAX_LEAD_HOURS),
        "v2_live_order_placement_enabled": bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED),
        "v2_xgb_live_pilot_enabled": bool(v2cfg.V2_XGB_LIVE_PILOT_ENABLED),
        "v2_live_probation_cities": sorted(v2cfg.V2_LIVE_PROBATION_CITIES),
        "v2_live_probation_ready_cities": sorted(v2cfg.V2_LIVE_PROBATION_READY_CITIES),
    }


def collect_hot_cache_contract() -> dict[str, Any]:
    import v2.config as v2cfg

    key_patterns = {
        name: getattr(v2cfg, name)
        for name in dir(v2cfg)
        if name.startswith("KEY_") and isinstance(getattr(v2cfg, name), str)
    }
    stream_patterns = {
        name: getattr(v2cfg, name)
        for name in dir(v2cfg)
        if name.startswith("STREAM_") and isinstance(getattr(v2cfg, name), str)
    }
    ttl_seconds = {
        name: getattr(v2cfg, name)
        for name in dir(v2cfg)
        if name.startswith("TTL_") and isinstance(getattr(v2cfg, name), int)
    }
    return {
        "redis_url": redact_secret_url(v2cfg.REDIS_URL),
        "key_patterns": dict(sorted(key_patterns.items())),
        "stream_patterns": dict(sorted(stream_patterns.items())),
        "ttl_seconds": dict(sorted(ttl_seconds.items())),
        "stream_maxlen": int(v2cfg.STREAM_MAXLEN),
    }


def _enum_values(enum_type: type[enum.Enum]) -> list[str]:
    return [item.value for item in enum_type]


def collect_execution_contract() -> dict[str, Any]:
    import v2.config as v2cfg
    import v2.exchange as exchange
    import v2.oms as oms

    transitions = {
        state.value: sorted(target.value for target in targets)
        for state, targets in oms._TRANSITIONS.items()
    }
    oms_public = [
        name
        for name, _member in inspect.getmembers(oms.OMS, predicate=inspect.isfunction)
        if not name.startswith("_")
        and name in {"on_signal", "submit_position_exit", "revalidate_open_orders"}
    ]
    exchange_public = [
        name
        for name, _member in inspect.getmembers(exchange, predicate=inspect.isfunction)
        if name in {"round_to_tick", "_live_order_placement_enabled"}
    ]
    return {
        "order_states": _enum_values(oms.OrderState),
        "transition_map": transitions,
        "oms_boundaries": sorted(oms_public),
        "exchange_boundaries": sorted(exchange_public),
        "live_gate_envs": {
            "V2_LIVE_ORDER_PLACEMENT_ENABLED": bool(v2cfg.V2_LIVE_ORDER_PLACEMENT_ENABLED),
            "V2_TINY_LIVE_MAX_ORDERS": int(v2cfg.V2_TINY_LIVE_MAX_ORDERS),
            "V2_TINY_LIVE_MAX_NOTIONAL_USD": float(v2cfg.V2_TINY_LIVE_MAX_NOTIONAL_USD),
            "V2_XGB_LIVE_PILOT_ENABLED": bool(v2cfg.V2_XGB_LIVE_PILOT_ENABLED),
        },
    }


def collect_model_registry_contract() -> dict[str, Any]:
    from v2.model_registry import ModelRegistry

    registry = ModelRegistry()
    entries = []
    for item in registry.entries:
        entries.append(
            {
                "name": item.name,
                "variant": item.variant,
                "region": item.region,
                "leads": list(item.leads),
                "role": item.role,
                "predict_fn": item.predict_fn,
                "exchange": item.exchange,
            }
        )
    entries.sort(
        key=lambda row: (
            row["exchange"],
            row["region"],
            row["role"],
            row["name"],
            row["variant"],
        )
    )
    return {"entries": entries}


def collect_lineage_contract() -> dict[str, Any]:
    from v2.model_lineage import MARKET_KEY_HIGHEST_TEMPERATURE, MODEL_LINEAGE_TABLES

    return {
        "market_key": MARKET_KEY_HIGHEST_TEMPERATURE,
        "model_lineage_tables": list(MODEL_LINEAGE_TABLES),
    }


def collect_evidence_contract() -> dict[str, Any]:
    docs = [
        "docs/ARCHITECTURE_V2.md",
        "docs/ARCHITECTURE_V3.md",
        "docs/REFACTOR_GUIDE.md",
        "docs/V3_PHASE0_IMPLEMENTATION_PLAN.md",
        "docs/V3_HOT_CACHE_CONTRACT.md",
        "docs/V3_POSTGRES_APPROVAL.md",
        "docs/V3_RESILIENCE_RUNBOOK.md",
        "docs/V3_MODEL_GOVERNANCE.md",
        "docs/V3_TRAINING_BACKTEST_PLAN.md",
        "docs/STORIES.md",
        "docs/TODO.md",
    ]
    report_dirs = ["reports"]
    return {
        "docs": [path for path in docs if (ROOT / path).exists()],
        "report_dirs": [path for path in report_dirs if (ROOT / path).exists()],
    }


def quote_identifier(value: str) -> str:
    if not value or "\x00" in value:
        raise SnapshotError("invalid SQLite identifier")
    return '"' + value.replace('"', '""') + '"'


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = ?",
        [table],
    ).fetchone()
    return bool(row and row[0])


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = conn.execute(f"PRAGMA table_info({quote_identifier(table)})").fetchall()
    return [str(row[1]) for row in rows]


def _readonly_sqlite_uri(path: Path) -> str:
    return f"file:{quote(str(path), safe='/')}?mode=ro"


def inspect_sqlite_tier(
    tier: str,
    path: str,
    *,
    required_tables: list[str],
    optional_tables: list[str],
    strict: bool,
) -> dict[str, Any]:
    db_path = Path(path)
    warnings: list[str] = []
    result: dict[str, Any] = {
        "path": str(db_path),
        "exists": db_path.exists(),
        "size_bytes": db_path.stat().st_size if db_path.exists() else 0,
        "required_tables": {},
        "optional_tables": {},
        "warnings": warnings,
    }
    if not db_path.exists():
        message = f"DB tier {tier} missing at {db_path}"
        if strict:
            raise SnapshotError(message)
        warnings.append(message)
        return result

    try:
        conn = sqlite3.connect(_readonly_sqlite_uri(db_path), uri=True)
    except sqlite3.Error as exc:
        message = f"DB tier {tier} read-only open failed: {exc}"
        if strict:
            raise SnapshotError(message) from exc
        warnings.append(message)
        return result

    try:
        for table in required_tables:
            exists = _table_exists(conn, table)
            result["required_tables"][table] = {
                "exists": exists,
                "columns": _table_columns(conn, table) if exists else [],
            }
            if strict and not exists:
                raise SnapshotError(f"DB tier {tier} missing required table {table}")
        for table in optional_tables:
            exists = _table_exists(conn, table)
            result["optional_tables"][table] = {
                "exists": exists,
                "columns": _table_columns(conn, table) if exists else [],
            }
    finally:
        conn.close()
    return result


def collect_sqlite_contract(strict: bool) -> dict[str, Any]:
    import db_router

    tiers: dict[str, Any] = {}
    warnings: list[str] = []
    valid_tiers = set(db_router.DB_PATHS)
    expected_tiers = set(db_router.TIER_TABLES) | set(db_router.OPTIONAL_TIER_TABLES)
    unknown_tiers = sorted(expected_tiers - valid_tiers)
    if unknown_tiers:
        raise SnapshotError("unknown DB tiers in table contract: " + ", ".join(unknown_tiers))

    for tier, path in sorted(db_router.DB_PATHS.items()):
        tier_result = inspect_sqlite_tier(
            tier,
            path,
            required_tables=list(db_router.TIER_TABLES.get(tier, [])),
            optional_tables=list(db_router.OPTIONAL_TIER_TABLES.get(tier, [])),
            strict=strict,
        )
        warnings.extend(tier_result.get("warnings", []))
        tiers[tier] = tier_result
    return {"paths": dict(sorted(db_router.DB_PATHS.items())), "tiers": tiers, "warnings": warnings}


def build_snapshot(strict: bool = False) -> OrderedDict[str, Any]:
    sqlite_contract = collect_sqlite_contract(strict=strict)
    warnings = list(sqlite_contract.get("warnings", []))
    payload: OrderedDict[str, Any] = OrderedDict()
    payload["generated_at_utc"] = _utc_now()
    payload["git"] = collect_git_contract()
    payload["live_product"] = collect_live_product_contract()
    payload["durable_sqlite"] = sqlite_contract
    payload["hot_cache_redis"] = collect_hot_cache_contract()
    payload["execution"] = collect_execution_contract()
    payload["models"] = collect_model_registry_contract()
    payload["lineage"] = collect_lineage_contract()
    payload["evidence"] = collect_evidence_contract()
    payload["warnings"] = warnings
    return redact_mapping(payload)


def render_markdown(payload: dict[str, Any]) -> str:
    live = payload["live_product"]
    lines = [
        "# V3 Phase 0 Contract Snapshot",
        "",
        f"Generated: `{payload['generated_at_utc']}`",
        (
            f"Git: `{payload['git'].get('branch')}` `{payload['git'].get('commit')}` "
            f"dirty=`{payload['git'].get('dirty')}`"
        ),
        "",
        "## Live Product",
        "",
        f"- Market key: `{live.get('market_key')}`",
        f"- Live order placement enabled: `{live.get('v2_live_order_placement_enabled')}`",
        f"- Live cities: {', '.join(live.get('v2_live_cities', []))}",
        "",
        "## SQLite Tiers",
        "",
    ]
    for tier, row in payload["durable_sqlite"]["tiers"].items():
        lines.append(f"- `{tier}`: exists=`{row.get('exists')}` path=`{row.get('path')}`")
    lines.extend(["", "## Hot Cache", ""])
    for name, pattern in payload["hot_cache_redis"]["key_patterns"].items():
        lines.append(f"- `{name}`: `{pattern}`")
    lines.extend(["", "## Execution", ""])
    lines.append(
        "- Order states: "
        + ", ".join(f"`{state}`" for state in payload["execution"]["order_states"])
    )
    lines.append(
        "- OMS boundaries: "
        + ", ".join(f"`{name}`" for name in payload["execution"]["oms_boundaries"])
    )
    exchange_boundaries = payload["execution"].get("exchange_boundaries", [])
    lines.append("- Exchange boundaries: " + ", ".join(f"`{name}`" for name in exchange_boundaries))
    lines.extend(["", "## Models", ""])
    for row in payload["models"]["entries"]:
        lines.append(
            f"- `{row.get('exchange', '')}` `{row.get('region', '')}` `{row['role']}` "
            f"`{row['name']}` `{row.get('variant', '')}` leads={row.get('leads', [])}"
        )
    lineage = payload.get("lineage", {})
    lines.extend(["", "## Lineage", ""])
    lines.append(f"- Market key: `{lineage.get('market_key')}`")
    tables = lineage.get("model_lineage_tables", [])
    lines.append("- Tables: " + ", ".join(f"`{table}`" for table in tables))
    evidence = payload.get("evidence", {})
    lines.extend(["", "## Evidence", ""])
    docs = evidence.get("docs", [])
    report_dirs = evidence.get("report_dirs", [])
    lines.append("- Docs: " + ", ".join(f"`{doc}`" for doc in docs))
    lines.append("- Report dirs: " + ", ".join(f"`{path}`" for path in report_dirs))
    lines.extend(["", "## Warnings", ""])
    if payload["warnings"]:
        lines.extend(f"- {warning}" for warning in payload["warnings"])
    else:
        lines.append("No warnings.")
    return "\n".join(lines) + "\n"


def _write_output(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=["json", "md"], default="json")
    parser.add_argument("--write", type=Path)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)

    try:
        payload = build_snapshot(strict=args.strict)
    except SnapshotError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        output = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    else:
        output = render_markdown(payload)

    if args.write:
        _write_output(args.write, output)
    else:
        print(output, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
