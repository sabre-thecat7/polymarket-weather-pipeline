from __future__ import annotations

import argparse
import json
from pathlib import Path

CANONICAL_RECURRING = {
    "report_d0_xgb_running_max_metrics.py",
    "report_d0_shadow_metrics.py",
    "report_d1_yes_lotto_metrics.py",
    "build_no_gate_analytics.py",
    "build_wallet_intelligence_report.py",
    "analyze_xgb_ols_definitive.py",
    "validate_v2_execution.py",
    "validate_v2_collectors.py",
    "edge_analysis.py",
    "recurring_analytics.py",
    "run_recurring_analytics.py",
}

LIVE_OPS = {
    "health_check.py",
    "post_restart_gate.py",
    "post_restart_recover.py",
    "reconcile_live.py",
    "reconcile_d0_xgb_ghost_orders.py",
    "reconcile_wallet_drift.py",
    "monitor_d1_d2_no_live.py",
    "check_d1_d2_success_criteria.py",
    "v2_watchdog.py",
    "db_maintenance.py",
}

MAINTENANCE_PREFIXES = (
    "backfill_",
    "migrate_",
    "normalize_",
    "clean_",
)

ARCHIVE_SCRIPT_PREFIXES = (
    "story15_",
    "story16_",
    "story17_",
)

CANONICAL_REPORT_PREFIXES = (
    "xgb_ols_post_epoch_",
    "wallet_intelligence_daily_",
    "wallet_intelligence_watchlist_",
    "no_gate_analytics_",
    "d1_yes_lotto_metrics_",
    "d0_shadow_metrics_",
)

ARCHIVE_REPORT_PREFIXES = (
    "story21_candidate_vs_published_",
    "story23_tp_audit_",
)


def classify_script(name: str) -> str:
    if name in CANONICAL_RECURRING:
        return "canonical_recurring"
    if name in LIVE_OPS:
        return "live_ops"
    if name.startswith(MAINTENANCE_PREFIXES):
        return "maintenance"
    if name.startswith(ARCHIVE_SCRIPT_PREFIXES):
        return "archive_candidate"
    if name.startswith(("analyze_", "backtest_", "sim_", "model_", "compare_")):
        return "research"
    return "uncategorized"


def classify_report(name: str) -> str:
    if name.startswith(CANONICAL_REPORT_PREFIXES):
        return "canonical_artifact"
    if name.startswith(ARCHIVE_REPORT_PREFIXES):
        return "archive_candidate"
    return "uncategorized"


def build_inventory(repo_root: Path) -> dict[str, list[dict[str, str]]]:
    scripts_dir = repo_root / "scripts"
    reports_dir = repo_root / "reports"
    scripts = [
        {"path": str(path.relative_to(repo_root)), "category": classify_script(path.name)}
        for path in sorted(scripts_dir.glob("*.py"))
    ]
    reports = [
        {"path": str(path.relative_to(repo_root)), "category": classify_report(path.name)}
        for path in sorted(reports_dir.glob("*"))
        if path.is_file()
    ]
    return {"scripts": scripts, "reports": reports}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit script and report artifact inventory.")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    inventory = build_inventory(Path(args.repo_root).resolve())
    if args.json:
        print(json.dumps(inventory, indent=2, sort_keys=True))
    else:
        for section in ("scripts", "reports"):
            print(section)
            for row in inventory[section]:
                print(f"{row['category']}\t{row['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
