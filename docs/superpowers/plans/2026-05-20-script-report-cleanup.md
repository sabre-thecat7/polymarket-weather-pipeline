# Script and Report Cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reduce script/report sprawl without breaking live operations, backfills, recovery, or recurring analytics.

**Architecture:** Add an inventory-driven cleanup workflow first, then archive clear historical one-offs and old flat report artifacts. Do not delete code in the first pass. Keep canonical recurring scripts in place and make every move reversible through git.

**Tech Stack:** Python 3 standard library, pathlib, subprocess/rg via tests where needed, pytest, git mv for archival moves.

---

## Cleanup Rules

| Rule | Reason |
|---|---|
| No direct deletion in this plan | Live/recovery scripts can look unused by simple reference search. |
| Archive before delete | `git mv` keeps history and makes rollback simple. |
| Do not move canonical recurring scripts | The runner and docs depend on stable module paths. |
| Do not move live ops scripts | Launchd/runbooks may call them directly. |
| Do not move backfill/migration scripts yet | They are low-frequency but high-value recovery tools. |
| Report cleanup is separate from code cleanup | Reports are artifacts; old reports can move without changing runtime imports. |

## Files

- Create: `docs/SCRIPT_REPORT_CLEANUP.md`
  - Permanent cleanup policy and inventory summary.
- Create: `scripts/archive/README.md`
  - Explains archived scripts are historical and not recurring/live ops.
- Create: `reports/archive/README.md`
  - Explains archived report artifacts.
- Create: `scripts/audit_artifact_inventory.py`
  - Reusable inventory tool; not a one-off report.
- Create: `tests/test_artifact_inventory.py`
  - Tests categorization helpers.
- Move with `git mv`: selected historical script files into `scripts/archive/historical_research/`.
- Move with `git mv`: old story report artifacts into `reports/archive/story21_candidate_vs_published/`.

---

### Task 1: Add Reusable Artifact Inventory Helpers

**Files:**
- Create: `scripts/audit_artifact_inventory.py`
- Test: `tests/test_artifact_inventory.py`

- [ ] **Step 1: Write failing inventory tests**

Create `tests/test_artifact_inventory.py`:

```python
from scripts.audit_artifact_inventory import classify_script, classify_report


def test_classify_canonical_recurring_scripts():
    assert classify_script("report_d0_xgb_running_max_metrics.py") == "canonical_recurring"
    assert classify_script("report_d1_yes_lotto_metrics.py") == "canonical_recurring"
    assert classify_script("build_wallet_intelligence_report.py") == "canonical_recurring"
    assert classify_script("validate_v2_execution.py") == "canonical_recurring"


def test_classify_live_ops_scripts():
    assert classify_script("health_check.py") == "live_ops"
    assert classify_script("post_restart_gate.py") == "live_ops"
    assert classify_script("reconcile_live.py") == "live_ops"


def test_classify_historical_story_scripts():
    assert classify_script("story15_alpha_comparison.py") == "archive_candidate"
    assert classify_script("story16_trainer_dry_run.py") == "archive_candidate"
    assert classify_script("story17_morning_replay.py") == "archive_candidate"


def test_classify_report_artifacts():
    assert classify_report("story21_candidate_vs_published_20260520_065354.md") == "archive_candidate"
    assert classify_report("xgb_ols_post_epoch_20260506_140601.md") == "canonical_artifact"
    assert classify_report("wallet_intelligence_daily_20260513.md") == "canonical_artifact"
```

- [ ] **Step 2: Run tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_artifact_inventory.py -q
```

Expected: FAIL because `scripts.audit_artifact_inventory` does not exist.

- [ ] **Step 3: Implement inventory script**

Create `scripts/audit_artifact_inventory.py`:

```python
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
```

- [ ] **Step 4: Run tests**

Run:

```bash
uv run python -m pytest tests/test_artifact_inventory.py -q
```

Expected: PASS.

- [ ] **Step 5: Run inventory smoke**

Run:

```bash
uv run python -m scripts.audit_artifact_inventory --json > /tmp/polymarket_artifact_inventory.json
python -m json.tool /tmp/polymarket_artifact_inventory.json >/dev/null
```

Expected: both commands exit 0.

- [ ] **Step 6: Commit**

```bash
git add scripts/audit_artifact_inventory.py tests/test_artifact_inventory.py
git commit -m "ops: add script and report inventory audit"
```

---

### Task 2: Document Cleanup Policy

**Files:**
- Create: `docs/SCRIPT_REPORT_CLEANUP.md`
- Create: `scripts/archive/README.md`
- Create: `reports/archive/README.md`
- Modify: `docs/TODO.md`

- [ ] **Step 1: Create cleanup policy doc**

Create `docs/SCRIPT_REPORT_CLEANUP.md`:

```markdown
# Script and Report Cleanup

Purpose: keep the repo navigable without deleting useful recovery, backfill, or research artifacts.

## Categories

| Category | Meaning | Action |
|---|---|---|
| `canonical_recurring` | Active recurring analytics or validation script | Keep top-level under `scripts/` |
| `live_ops` | Health, restart, reconcile, monitor, or live safety script | Keep top-level under `scripts/` |
| `maintenance` | Backfill, migration, normalization, DB maintenance | Keep top-level until a later maintenance package refactor |
| `research` | Backtests, simulations, model analysis | Keep unless superseded by a canonical report |
| `archive_candidate` | Historical story or one-off investigation | Move to `scripts/archive/` or `reports/archive/` |
| `uncategorized` | Needs human review | Do not move or delete until classified |

## Rules

- Archive before delete.
- Never move scripts referenced by `docs/POST_RESTART_RUNBOOK.md`, `docs/RECURRING_ANALYTICS.md`, launchd, dashboard imports, or active tests.
- New recurring analytics should extend canonical scripts or `scripts/run_recurring_analytics.py`.
- Old flat report files can move to `reports/archive/` when they are historical artifacts and not stable latest outputs.

## First Pass Archive Scope

Scripts:

- `scripts/story15_alpha_comparison.py`
- `scripts/story16_trainer_dry_run.py`
- `scripts/story17_morning_replay.py`

Reports:

- `reports/story21_candidate_vs_published_*`

These are historical story artifacts, not live ops or recurring analytics.
```

- [ ] **Step 2: Add archive READMEs**

Create `scripts/archive/README.md`:

```markdown
# Archived Scripts

Scripts here are historical research or one-off implementation artifacts. They are not live ops entrypoints and are not part of recurring analytics.

Before reusing one, verify imports, database paths, and assumptions against current `docs/RECURRING_ANALYTICS.md` and `docs/POST_RESTART_RUNBOOK.md`.
```

Create `reports/archive/README.md`:

```markdown
# Archived Reports

Reports here are historical artifacts moved out of the flat `reports/` directory.

Current recurring reports live under `reports/recurring/`; current report definitions live in `docs/RECURRING_ANALYTICS.md`.
```

- [ ] **Step 3: Link cleanup policy from TODO source-of-truth table**

Add this row to the Source Of Truth table in `docs/TODO.md`:

```markdown
| Script/report cleanup policy | `docs/SCRIPT_REPORT_CLEANUP.md` |
```

- [ ] **Step 4: Commit docs**

```bash
git add docs/SCRIPT_REPORT_CLEANUP.md scripts/archive/README.md reports/archive/README.md docs/TODO.md
git commit -m "docs: add script and report cleanup policy"
```

---

### Task 3: Archive Historical Story Scripts

**Files:**
- Move: `scripts/story15_alpha_comparison.py`
- Move: `scripts/story16_trainer_dry_run.py`
- Move: `scripts/story17_morning_replay.py`
- Create: `scripts/archive/historical_research/README.md`

- [ ] **Step 1: Verify these scripts are not active imports**

Run:

```bash
rg -n "story15_alpha_comparison|story16_trainer_dry_run|story17_morning_replay" \
  docs tests v2 dashboard_v2_api.py scripts
```

Expected: references are only historical docs or this cleanup plan. If an active test, runbook, dashboard import, or runtime code imports one of these scripts, stop and do not move that script.

- [ ] **Step 2: Create destination README**

Create `scripts/archive/historical_research/README.md`:

```markdown
# Historical Research Scripts

These scripts came from completed story-era investigations. They are kept for auditability, not as live ops or recurring analytics entrypoints.
```

- [ ] **Step 3: Move scripts with git**

Run:

```bash
mkdir -p scripts/archive/historical_research
git mv scripts/story15_alpha_comparison.py scripts/archive/historical_research/story15_alpha_comparison.py
git mv scripts/story16_trainer_dry_run.py scripts/archive/historical_research/story16_trainer_dry_run.py
git mv scripts/story17_morning_replay.py scripts/archive/historical_research/story17_morning_replay.py
```

- [ ] **Step 4: Run inventory and import smoke**

Run:

```bash
uv run python -m scripts.audit_artifact_inventory --json > /tmp/polymarket_artifact_inventory_after_script_archive.json
uv run python -m pytest tests/test_artifact_inventory.py -q
```

Expected: inventory exits 0; test passes.

- [ ] **Step 5: Commit script archive move**

```bash
git add scripts/archive/historical_research/README.md scripts/archive/historical_research/story15_alpha_comparison.py scripts/archive/historical_research/story16_trainer_dry_run.py scripts/archive/historical_research/story17_morning_replay.py
git add -u scripts/story15_alpha_comparison.py scripts/story16_trainer_dry_run.py scripts/story17_morning_replay.py
git commit -m "chore: archive historical story scripts"
```

---

### Task 4: Archive Old Story21 Flat Report Artifacts

**Files:**
- Move: `reports/story21_candidate_vs_published_*`
- Create: `reports/archive/story21_candidate_vs_published/README.md`

- [ ] **Step 1: Count Story21 report artifacts**

Run:

```bash
find reports -maxdepth 1 -type f -name 'story21_candidate_vs_published_*' | wc -l
```

Expected: nonzero count.

- [ ] **Step 2: Create destination README**

Create `reports/archive/story21_candidate_vs_published/README.md`:

```markdown
# Story21 Candidate vs Published Reports

Historical candidate-vs-published artifacts moved from the flat `reports/` directory.

Current recurring analytics outputs should go under `reports/recurring/`.
```

- [ ] **Step 3: Move Story21 artifacts with git**

Run:

```bash
mkdir -p reports/archive/story21_candidate_vs_published
for f in reports/story21_candidate_vs_published_*; do
  git mv "$f" reports/archive/story21_candidate_vs_published/
done
```

- [ ] **Step 4: Verify flat report root is cleaner**

Run:

```bash
find reports -maxdepth 1 -type f -name 'story21_candidate_vs_published_*' | wc -l
find reports/archive/story21_candidate_vs_published -maxdepth 1 -type f | wc -l
```

Expected: first command prints `0`; second command prints the moved count from Step 1 or larger if README is included separately.

- [ ] **Step 5: Commit report archive move**

```bash
git add reports/archive/story21_candidate_vs_published/README.md
git add -u reports/story21_candidate_vs_published_*
git add reports/archive/story21_candidate_vs_published/
git commit -m "chore: archive story21 report artifacts"
```

---

### Task 5: Final Cleanup Verification

**Files:**
- No code changes.

- [ ] **Step 1: Run focused cleanup tests**

```bash
uv run python -m pytest tests/test_artifact_inventory.py -q
```

Expected: PASS.

- [ ] **Step 2: Run import smoke for canonical recurring scripts**

```bash
uv run python - <<'PY'
import importlib

modules = [
    "scripts.report_d0_xgb_running_max_metrics",
    "scripts.report_d1_yes_lotto_metrics",
    "scripts.build_no_gate_analytics",
    "scripts.build_wallet_intelligence_report",
    "scripts.analyze_xgb_ols_definitive",
    "scripts.validate_v2_execution",
    "scripts.health_check",
    "scripts.post_restart_gate",
]

for module in modules:
    importlib.import_module(module)
    print(f"ok {module}")
PY
```

Expected: every module imports and prints `ok ...`.

- [ ] **Step 3: Run recurring analytics list**

```bash
uv run python -m scripts.run_recurring_analytics --list
```

Expected: exits 0.

- [ ] **Step 4: Review git status**

```bash
git status --short
```

Expected: only intended docs, tests, inventory script, archive moves, and report moves are present.

## Implementation Closeout

Implemented in `feat/d0-xgb-recurring-cleanup-20260520`.

- Added reusable script/report inventory classification.
- Archived historical Story 15, Story 16, and Story 17 scripts under `scripts/archive/historical_research/` and preserved direct script runnability.
- Archived tracked Story 21 candidate-vs-published report artifacts under `reports/archive/story21_candidate_vs_published/`.
- Updated active docs so canonical recurring/live scripts stay in stable paths.
