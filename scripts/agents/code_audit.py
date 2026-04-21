"""
Code Audit Agent — Static analysis for correctness and safety.

Scans trading code for unit mismatches, dead code, formula errors,
missing safety checks, and post-migration consistency.

Schedule: Before deploys, after major changes, or on-demand.
Exit codes: 0 = clean, 1 = warnings, 2 = bugs found.

Usage:
    python -m scripts.agents.code_audit
    python -m scripts.agents.code_audit --json
    python -m scripts.agents.code_audit --verbose
"""

import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import config
from db_router import get_conn

ROOT = Path(__file__).resolve().parents[2]
FINDINGS = []


def get_audit_conn() -> sqlite3.Connection:
    return get_conn("trading")


def _add(severity, file, line, title, detail=""):
    FINDINGS.append(
        {"severity": severity, "file": str(file), "line": line, "title": title, "detail": detail}
    )


def _read(relpath):
    path = ROOT / relpath
    return path.read_text() if path.exists() else ""


def audit_unit_consistency():
    src = _read("models/live_tracker.py")
    if "temp_f" in src and "COALESCE" not in src and "temp_col" not in src:
        _add(
            "BUG",
            "models/live_tracker.py",
            0,
            "live_tracker reads temp_f without COALESCE",
            "International cities need native °C via COALESCE(temp_c, ...)",
        )
    src = _read("models/bayesian_temp.py")
    for i, line in enumerate(src.split("\n"), 1):
        if re.search(r"max\(.*,\s*1\.0\)", line) and "std" in line.lower():
            if "std_floor" not in line and "0.56" not in line:
                _add(
                    "MINOR",
                    "models/bayesian_temp.py",
                    i,
                    "Hardcoded std floor 1.0 — should be unit-aware",
                )
    for i, line in enumerate(src.split("\n"), 1):
        if "abs(rolling) > 0.5" in line and "bias_threshold" not in line:
            _add(
                "MINOR",
                "models/bayesian_temp.py",
                i,
                "Hardcoded bias threshold 0.5 — should be unit-aware",
            )
    key_functions = [
        "_load_training_data",
        "predict_from_db",
        "_load_ensemble_spread",
        "_calibrate_ensemble_delta",
        "_load_era5",
    ]
    for func in key_functions:
        if func in src:
            idx = src.index(func)
            body = src[idx : idx + 2000]
            if "high_f" in body and "COALESCE" not in body and "high_c" not in body:
                _add(
                    "BUG",
                    "models/bayesian_temp.py",
                    0,
                    f"{func} reads high_f without COALESCE fallback",
                )


def audit_kelly_formula():
    src = _read("models/signals.py")
    lines = src.split("\n")
    in_kelly = False
    has_yes = has_no = False
    for i, line in enumerate(lines, 1):
        if "def kelly_fraction" in line:
            in_kelly = True
        if in_kelly:
            if "(1 - market_prob)" in line or "(1.0 - market_prob)" in line:
                has_yes = True
            if "/ market_prob" in line and "1" not in line.split("/")[-1].split(")")[0]:
                has_no = True
            if line.strip().startswith("def ") and "kelly" not in line:
                break
    if not has_yes:
        _add("BUG", "models/signals.py", 0, "Kelly YES formula missing or incorrect")
    if not has_no:
        _add("BUG", "models/signals.py", 0, "Kelly NO formula missing or incorrect")


def audit_fills_method3():
    src = _read("trading/fills.py")
    for i, line in enumerate(src.split("\n"), 1):
        s = line.strip()
        if s.startswith("#") or s.startswith('"""') or s.startswith("# "):
            continue  # Skip comments and docstrings
        if "0.85" in s or "0.15" in s:
            if "snap" in s.lower() or "resolve" in s.lower():
                _add("BUG", "trading/fills.py", i, "Method 3 (0.85/0.15 snap) still active")


def audit_edge_cap():
    src = _read("models/signals.py")
    if "MAX_EDGE" not in src and "max_edge" not in src:
        _add("WARN", "models/signals.py", 0, "No edge cap found")


def audit_opposing_positions():
    if "opposing" not in _read("trading/positions.py"):
        _add("WARN", "trading/positions.py", 0, "No opposing position check")
    if "opposing" not in _read("trading/executor.py"):
        _add("WARN", "trading/executor.py", 0, "Executor doesn't check opposing positions")


def audit_busy_timeout():
    files = [
        "models/bayesian_temp.py",
        "models/signals.py",
        "models/live_tracker.py",
        "trading/dry_pnl.py",
        "trading/risk.py",
        "trading/executor.py",
        "trading/positions.py",
        "trading/fills.py",
    ]
    for relpath in files:
        lines = _read(relpath).split("\n")
        for i, line in enumerate(lines, 1):
            if "sqlite3.connect(" in line and "busy_timeout" not in line:
                following = "\n".join(lines[i : i + 3])
                if "busy_timeout" not in following:
                    _add("WARN", relpath, i, "sqlite3.connect() without busy_timeout")


def audit_config_units():
    missing = [c for c, cfg in config.CITIES.items() if "temperature_unit" not in cfg]
    if missing:
        _add("BUG", "config.py", 0, f"{len(missing)} cities missing temperature_unit: {missing}")


def audit_collector_dual_write():
    for relpath in ["collectors/forecast_collector.py", "collectors/ensemble_collector.py"]:
        src = _read(relpath)
        has_c_cols = bool(re.search(r"\w+_c\b", src)) and "celsius" in src.lower()
        if not has_c_cols and "celsius" in src.lower():
            _add("WARN", relpath, 0, "Collector doesn't dual-write °C columns")
    if "temp_c" not in _read("collectors/station_collector.py"):
        _add("WARN", "collectors/station_collector.py", 0, "No temp_c for international obs")


def audit_position_size_alignment():
    m = re.search(r"MAX_POSITION_PCT\s*=\s*([\d.]+)", _read("trading/executor.py"))
    if m and float(m.group(1)) < 0.08:
        _add(
            "INFO", "trading/executor.py", 0, f"MAX_POSITION_PCT={m.group(1)} < tier_cap max (0.08)"
        )


def audit_db_schema():
    conn = get_audit_conn()
    expected = {
        "nwp_forecasts": ["high_c", "low_c"],
        "ensemble_forecasts": ["high_mean_c", "high_spread_c", "high_std_c"],
        "station_obs_hourly": ["temp_c"],
        "station_daily": ["max_temp_c", "min_temp_c"],
    }
    for table, cols in expected.items():
        actual = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col in cols:
            if col not in actual:
                _add("BUG", "DB schema", 0, f"Missing column {table}.{col}")
    conn.close()


def audit_data_api_integration():
    """Verify live trading path uses Data API, not old DB position tracking."""
    # Check executor uses CLOB pricing for live
    executor_src = _read("trading/executor.py")
    if "_get_clob_live_price" not in executor_src:
        _add("WARN", "trading/executor.py", 0, "Missing CLOB live pricing function")

    # Check autoexec delegates to Data API-aware modules for live path
    autoexec_src = _read("trading/autoexec.py")
    has_live_delegation = (
        "equity" in autoexec_src and "risk" in autoexec_src and "redeem" in autoexec_src
    )
    if not has_live_delegation and "data_api" not in autoexec_src:
        _add(
            "WARN", "trading/autoexec.py", 0, "Autoexec missing Data API integration for live path"
        )

    # Check risk.py uses Data API for live monitoring
    risk_src = _read("trading/risk.py")
    if "data_api" not in risk_src and "DataAPIClient" not in risk_src:
        _add("WARN", "trading/risk.py", 0, "Risk monitor missing Data API for live positions")

    # Check equity.py uses Data API
    equity_src = _read("trading/equity.py")
    if "data_api" not in equity_src and "DataAPIClient" not in equity_src:
        _add("WARN", "trading/equity.py", 0, "Equity module missing Data API integration")

    # Check redeem.py uses Data API
    redeem_src = _read("trading/redeem.py")
    if "data_api" not in redeem_src and "DataAPIClient" not in redeem_src:
        _add("WARN", "trading/redeem.py", 0, "Redemption missing Data API for position discovery")

    # Verify data_api.py exists
    api_src = _read("trading/data_api.py")
    if not api_src:
        _add("BUG", "trading/data_api.py", 0, "Data API module missing")
    elif "DataAPIClient" not in api_src:
        _add("BUG", "trading/data_api.py", 0, "DataAPIClient class not found")


def audit_live_db_patterns():
    """Flag any live-path code that writes to positions table (should use Data API)."""
    autoexec_src = _read("trading/autoexec.py")
    lines = autoexec_src.split("\n")
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("#"):
            continue
        if "create_position(" in s and "dry" not in s.lower():
            _add(
                "WARN",
                "trading/autoexec.py",
                i,
                "create_position() call — verify this is dry-run only",
            )


def run(as_json=False, verbose=False):
    FINDINGS.clear()
    audit_unit_consistency()
    audit_kelly_formula()
    audit_fills_method3()
    audit_edge_cap()
    audit_opposing_positions()
    audit_busy_timeout()
    audit_config_units()
    audit_collector_dual_write()
    audit_position_size_alignment()
    audit_db_schema()
    audit_data_api_integration()
    audit_live_db_patterns()
    report = {
        "agent": "code_audit",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "findings": FINDINGS,
        "summary": {
            "bugs": sum(1 for f in FINDINGS if f["severity"] == "BUG"),
            "warnings": sum(1 for f in FINDINGS if f["severity"] in ("WARN", "MINOR")),
            "info": sum(1 for f in FINDINGS if f["severity"] == "INFO"),
        },
    }
    bugs = report["summary"]["bugs"]
    report["overall"] = (
        "BUGS_FOUND" if bugs else ("WARNINGS" if report["summary"]["warnings"] else "CLEAN")
    )
    exit_code = 2 if bugs else (1 if report["summary"]["warnings"] else 0)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        _print_report(report, verbose)
    return report, exit_code


def _print_report(r, verbose=False):
    s = r["summary"]
    print("=" * 60)
    print(f"  CODE AUDIT — {r['timestamp']}")
    print(f"  Status: {r['overall']}")
    print(f"  Bugs: {s['bugs']}  Warnings: {s['warnings']}  Info: {s['info']}")
    print("=" * 60)
    for f in r["findings"]:
        icon = {"BUG": "!!", "WARN": "! ", "MINOR": "~ ", "INFO": "  "}
        loc = f"{f['file']}:{f['line']}" if f["line"] else f["file"]
        print(f"\n  [{icon.get(f['severity'], '  ')}] {f['severity']}: {f['title']}")
        print(f"       {loc}")
        if verbose and f.get("detail"):
            print(f"       {f['detail']}")
    if not r["findings"]:
        print("\n  No issues found.")


if __name__ == "__main__":
    _, code = run(as_json="--json" in sys.argv, verbose="--verbose" in sys.argv or "-v" in sys.argv)
    sys.exit(code)
