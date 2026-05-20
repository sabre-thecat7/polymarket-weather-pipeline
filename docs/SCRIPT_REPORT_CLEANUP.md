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
