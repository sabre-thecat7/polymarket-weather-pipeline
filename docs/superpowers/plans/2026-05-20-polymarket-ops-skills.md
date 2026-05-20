# Polymarket Ops Skills Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Create repo-owned Codex and Claude operator skills for `/health`, `/validate`, `/edge-analysis`, `/post-reset`, and `/new-market`, backed by one current ops command reference.

**Architecture:** Keep operational truth in repo files, not scattered agent memory. Add a repo-local Codex skill at `.codex/skills/polymarket-ops/SKILL.md`, refresh existing `.claude/skills/*`, and add a small installer that mirrors the Codex skill into `~/.codex/skills` so future Codex sessions can auto-load it. Existing scripts remain the execution engines; skills only tell agents which canonical commands to run and how to summarize them.

**Tech Stack:** Markdown skills, Python standard library, pytest, pathlib, shutil, existing `scripts.health_check`, `scripts.validate_v2_execution`, `scripts.post_restart_gate`, `scripts.report_d0_xgb_running_max_metrics`, and recurring analytics.

---

## Files

- Create: `.codex/skills/polymarket-ops/SKILL.md`
  - Repo source for the Codex skill.
- Create: `scripts/install_codex_ops_skill.py`
  - Copies or symlinks the repo Codex skill into `/Users/sabre/.codex/skills/polymarket-ops`.
- Create: `docs/OPS_COMMANDS.md`
  - Source-of-truth operator reference for `/health`, `/validate`, `/edge-analysis`, `/post-reset`, and `/new-market`.
- Create: `tests/test_ops_skills_docs.py`
  - Static regression tests that prevent stale skill drift.
- Modify: `.claude/skills/health/SKILL.md`
  - Point to `docs/OPS_COMMANDS.md` and current live posture.
- Modify: `.claude/skills/validate/SKILL.md`
  - Add current D0 XGB validation expectations and recurring analytics references.
- Modify: `.claude/skills/edge-analysis/SKILL.md`
  - Remove stale “no XGB in production” guidance and make D0 XGB recurring analytics primary for live edge review.
- Modify: `.claude/skills/post-reset/SKILL.md`
  - Add API-share reconcile and D0 XGB post-reset checks.
- Modify: `.claude/skills/new-market/SKILL.md`
  - Add D0 running-max readiness, WU country/station validation, METAR/IEM/Open-Meteo source labels, and recurring analytics handoff.
- Modify: `docs/RECURRING_ANALYTICS.md`
  - Link the ops commands and clarify that clean D0 XGB performance reviews should start from May 21 or May 22 when rollout residue is gone.
- Modify: `docs/TODO.md`
  - Add daily task to run canonical ops commands and recurring reports.

---

### Task 1: Add Static Tests for Ops Skills

**Files:**
- Create: `tests/test_ops_skills_docs.py`

- [x] **Step 1: Write the failing tests**

Create `tests/test_ops_skills_docs.py`:

```python
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_repo_codex_ops_skill_exists_and_maps_commands():
    text = _read(".codex/skills/polymarket-ops/SKILL.md")

    assert "name: polymarket-ops" in text
    for command in ["/health", "/validate", "/edge-analysis", "/post-reset", "/new-market"]:
        assert command in text
    assert "uv run python -m scripts.health_check --post-restart" in text
    assert "uv run python -m scripts.validate_v2_execution --hours 24" in text
    assert "uv run python -m scripts.report_d0_xgb_running_max_metrics" in text
    assert "docs/OPS_COMMANDS.md" in text


def test_claude_skills_reference_ops_commands_source_of_truth():
    skill_paths = [
        ".claude/skills/health/SKILL.md",
        ".claude/skills/validate/SKILL.md",
        ".claude/skills/edge-analysis/SKILL.md",
        ".claude/skills/post-reset/SKILL.md",
        ".claude/skills/new-market/SKILL.md",
    ]

    for path in skill_paths:
        text = _read(path)
        assert "docs/OPS_COMMANDS.md" in text, path


def test_edge_analysis_skill_matches_current_d0_xgb_posture():
    text = _read(".claude/skills/edge-analysis/SKILL.md")

    stale_phrases = [
        "no XGB in production yet",
        "XGB backtesting in progress",
        "US D-0 killed",
        "Strategy J has only 2 resolved dates",
    ]
    for phrase in stale_phrases:
        assert phrase not in text

    assert "D0 XGB running-max is live" in text
    assert "May 21 or May 22" in text
    assert "scripts.report_d0_xgb_running_max_metrics" in text


def test_ops_commands_doc_lists_canonical_commands_and_clean_windows():
    text = _read("docs/OPS_COMMANDS.md")

    assert "# Polymarket Ops Commands" in text
    for heading in ["## /health", "## /validate", "## /edge-analysis", "## /post-reset", "## /new-market"]:
        assert heading in text
    assert "May 21 or May 22" in text
    assert "What | Why | How" in text
    assert "uv run python -m scripts.reconcile_live --api-check" in text


def test_codex_skill_installer_has_safe_default_copy_mode():
    text = _read("scripts/install_codex_ops_skill.py")

    assert "SOURCE = REPO_ROOT / \".codex\" / \"skills\" / \"polymarket-ops\"" in text
    assert "DEST = Path.home() / \".codex\" / \"skills\" / \"polymarket-ops\"" in text
    assert "--dry-run" in text
    assert "copytree" in text
```

- [x] **Step 2: Run the tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py -q -o addopts=''
```

Expected: FAIL because `.codex/skills/polymarket-ops/SKILL.md`, `docs/OPS_COMMANDS.md`, and `scripts/install_codex_ops_skill.py` do not exist yet.

- [x] **Step 3: Commit the failing tests**

Run:

```bash
git add tests/test_ops_skills_docs.py
git commit -m "test: cover polymarket ops skill docs"
```

Expected: commit succeeds with only the failing static test file.

---

### Task 2: Add the Shared Ops Command Reference

**Files:**
- Create: `docs/OPS_COMMANDS.md`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/TODO.md`
- Test: `tests/test_ops_skills_docs.py`

- [x] **Step 1: Create `docs/OPS_COMMANDS.md`**

Create `docs/OPS_COMMANDS.md`:

```markdown
# Polymarket Ops Commands

This is the source of truth for operator commands used by Claude and Codex skills.
Skills should point here instead of duplicating long, stale command lists.

Use concise summaries in this format:

| What | Why | How |
|---|---|---|

## Current Live Posture

| What | Why | How |
|---|---|---|
| D0 XGB running-max | Live for exact `lead_hours = 0` signals | Reviewed through D0 XGB recurring analytics and `v2_orders` |
| D1 YES lotto | Live with balanced fill behavior | Reviewed through D1 YES lotto recurring analytics |
| Recurring analytics clean window | May 20 contains rollout and min-share fix residue | Prefer May 21 or May 22 for cleaner D0 XGB PF review |
| Minimum CLOB size | Live D0 XGB must submit at least 5 shares | Check `shares`, not only `size_usd / signal price`, because posted price can round |

## /health

Run:

```bash
uv run python -m scripts.health_check --post-restart
pgrep -fl 'v2\.main|scheduler\.py'
launchctl list | rg 'com\.polymarket\.weather|com\.polymarket\.v2'
```

Expected:

| What | Why | How |
|---|---|---|
| Health status | System is safe to observe or trade | `Overall: GO` |
| Process count | Avoid duplicate live placers | Exactly one `v2.main` and one `scheduler.py` |
| Collector freshness | D0 decisions need current weather and market state | Forecast, station, and market snapshots fresh |

## /validate

Run:

```bash
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
uv run python -m scripts.run_recurring_analytics --name execution_validate_24h
```

Expected:

| What | Why | How |
|---|---|---|
| Execution verdict | Order lifecycle must be coherent | `VERDICT: PASS` |
| Orphans | Filled orders must have positions | 0 filled entry orders without positions |
| CLOB reconcile | DB position shares must match exchange order fills | `Discrepancies: 0` |
| API reconcile | DB holdings must match wallet Data API | `Discrepancies: 0` |

## /edge-analysis

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
uv run python -m scripts.run_recurring_analytics --name xgb_ols_weekly
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
uv run python -m scripts.agents.edge_analysis --json
```

Interpretation rules:

| What | Why | How |
|---|---|---|
| D0 XGB live PF | This is the live strategy being evaluated | Use `scripts.report_d0_xgb_running_max_metrics`, not legacy `order_log` alone |
| Clean window | May 20 includes rollout residue | Prefer May 21 or May 22 before drawing PF conclusions |
| Segment conclusions | Avoid overreacting to small samples | Require resolved-date and closed-position counts before kill/enable decisions |
| Legacy edge script | Useful background, not current D0 XGB truth | Treat `scripts.agents.edge_analysis` as broad context unless it is updated to use current live tables |

## /post-reset

Run:

```bash
uv run python -m scripts.post_restart_recover
uv run python -m scripts.post_restart_gate --json
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.validate_v2_collectors --hours 48 --check
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Escalate when:

| What | Why | How |
|---|---|---|
| Duplicate v2 | Could place duplicate or stale live orders | More than one `v2.main` PID |
| Fill mismatch | DB risk is wrong | Any unresolved `reconcile_live` discrepancy |
| No signals | Model or collector loop may be stuck | No fresh `v2_signals` after first cycle |
| D0 XGB min-share rejects | Live sizing floor is broken | Fresh `below_min_shares` after restart |

## /new-market

Use this for new Polymarket temperature cities or resolver/station changes.

Required checks:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.check_probation_city_readiness --city "CityName"
```

Research and readiness gates:

| What | Why | How |
|---|---|---|
| Polymarket city mapping | Avoid adding the wrong settlement market | Confirm city, market slug, unit, local date behavior |
| WU station/country | Resolver alignment matters | Verify WU daily and intraday station ID/country code |
| METAR/IEM source | D0 running max needs observed state | Verify ICAO station and latest obs freshness |
| Open-Meteo fallback | Useful proxy, not settlement truth | Label as proxy and size down if it is the only source |
| Historical backfill | Model needs enough data | NWP, ERA5, atmospheric, WU daily |
| Probation analytics | New city should not immediately get full capital | Run readiness and edge reports before live allocation |
```

- [x] **Step 2: Update recurring analytics docs**

Add this section near the top of `docs/RECURRING_ANALYTICS.md`:

```markdown
## Operator Command Linkage

Canonical operator workflows live in `docs/OPS_COMMANDS.md`.

Use recurring analytics outputs as the durable artifacts behind `/edge-analysis`.
For D0 XGB live PF, prefer reports generated on May 21 or May 22 onward because
May 20 includes rollout residue from the hard 5-share floor and float-tolerance fixes.
```

- [x] **Step 3: Update `docs/TODO.md`**

Add or update the recurring analytics row:

```markdown
| Daily | Run canonical ops commands and review recurring outputs | `docs/OPS_COMMANDS.md`; `/health`; `/validate`; `/edge-analysis`; latest files under `reports/recurring/latest/` |
```

- [x] **Step 4: Run tests**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py -q -o addopts=''
```

Expected: still FAIL because the Codex skill and installer do not exist yet.

- [x] **Step 5: Commit docs**

Run:

```bash
git add docs/OPS_COMMANDS.md docs/RECURRING_ANALYTICS.md docs/TODO.md
git commit -m "docs: add canonical ops command reference"
```

---

### Task 3: Add Repo Codex Skill and Installer

**Files:**
- Create: `.codex/skills/polymarket-ops/SKILL.md`
- Create: `scripts/install_codex_ops_skill.py`
- Test: `tests/test_ops_skills_docs.py`

- [x] **Step 1: Add `.codex/skills/polymarket-ops/SKILL.md`**

Create `.codex/skills/polymarket-ops/SKILL.md`:

```markdown
---
name: polymarket-ops
description: Use when the user asks /health, /validate, /edge-analysis, /post-reset, /new-market, live trading status, D0 XGB status, recurring analytics, Polymarket ops review, or weather-market onboarding.
---

# Polymarket Ops

Use this skill for operator workflows in `/Users/sabre/polymarket`.

Primary reference: `docs/OPS_COMMANDS.md`.

## Command Map

| User intent | Run first | Purpose |
|---|---|---|
| `/health` | `uv run python -m scripts.health_check --post-restart` | Process, collector, Redis, DB, and API health |
| `/validate` | `uv run python -m scripts.validate_v2_execution --hours 24` | Execution lifecycle, dry/live gap, XGB coverage, rejects |
| `/edge-analysis` | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h` | Current live D0 XGB performance and order health |
| `/post-reset` | `uv run python -m scripts.post_restart_recover` | Recovery after restart, reboot, DB maintenance, or process reset |
| `/new-market` | `uv run python -m scripts.check_probation_city_readiness --city "<CityName>"` | City onboarding readiness and data coverage |

## Required Summary Format

For analytical and ops summaries, use:

| What | Why | How |
|---|---|---|

## Current Posture

- D0 XGB running-max is live for exact `lead_hours = 0`.
- D1 YES lotto is live.
- D0 XGB live performance should be reviewed from May 21 or May 22 onward for cleaner analytics because May 20 includes rollout/fix residue.
- For D0 XGB minimum-size checks, use the `shares` and `posted_shares` columns. `size_usd / signal price` can look under 5 after posted-price rounding.
- Treat Open-Meteo observed running max as a proxy source unless WU or METAR/IEM confirms it.

## /health

Run:

```bash
uv run python -m scripts.health_check --post-restart
pgrep -fl 'v2\.main|scheduler\.py'
launchctl list | rg 'com\.polymarket\.weather|com\.polymarket\.v2'
```

## /validate

Run:

```bash
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

## /edge-analysis

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
uv run python -m scripts.run_recurring_analytics --name xgb_ols_weekly
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
```

Use `uv run python -m scripts.agents.edge_analysis --json` only as broad legacy context unless it is later updated to use the current D0 XGB live tables directly.

## /post-reset

Run:

```bash
uv run python -m scripts.post_restart_recover
uv run python -m scripts.post_restart_gate --json
```

If there are fill warnings, inspect before fixing:

```bash
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Run `--fix-fills` or `--fix-api` only after reviewing the exact discrepancy.

## /new-market

Use `.claude/skills/new-market/SKILL.md` and `docs/OPS_COMMANDS.md` as the detailed checklist.

Minimum gates:

- Confirm Polymarket market slug, city, unit, local date, and resolver source.
- Verify WU daily and WU intraday station/country mapping.
- Verify METAR/IEM station coverage for D0 running max.
- Label Open-Meteo as proxy if it is the only observation source.
- Backfill NWP, ERA5, atmospheric features, and WU daily labels.
- Run readiness and edge analysis before live allocation.
```

- [x] **Step 2: Add installer script**

Create `scripts/install_codex_ops_skill.py`:

```python
from __future__ import annotations

import argparse
import shutil
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE = REPO_ROOT / ".codex" / "skills" / "polymarket-ops"
DEST = Path.home() / ".codex" / "skills" / "polymarket-ops"


def install(*, dry_run: bool = False) -> tuple[Path, Path]:
    if not SOURCE.exists():
        raise FileNotFoundError(f"Missing source skill: {SOURCE}")
    if not (SOURCE / "SKILL.md").exists():
        raise FileNotFoundError(f"Missing source SKILL.md: {SOURCE / 'SKILL.md'}")

    if dry_run:
        return SOURCE, DEST

    if DEST.exists() or DEST.is_symlink():
        if DEST.is_symlink() or DEST.is_file():
            DEST.unlink()
        else:
            shutil.rmtree(DEST)
    DEST.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SOURCE, DEST)
    return SOURCE, DEST


def main() -> int:
    parser = argparse.ArgumentParser(description="Install the repo Polymarket Codex ops skill.")
    parser.add_argument("--dry-run", action="store_true", help="Show source and destination without writing.")
    args = parser.parse_args()

    source, dest = install(dry_run=args.dry_run)
    action = "Would install" if args.dry_run else "Installed"
    print(f"{action} {source} -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [x] **Step 3: Run static tests**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py -q -o addopts=''
```

Expected: FAIL only on Claude skills not yet referencing `docs/OPS_COMMANDS.md` and stale `edge-analysis` text.

- [x] **Step 4: Dry-run installer**

Run:

```bash
uv run python -m scripts.install_codex_ops_skill --dry-run
```

Expected output includes:

```text
Would install /Users/sabre/polymarket/.codex/skills/polymarket-ops -> /Users/sabre/.codex/skills/polymarket-ops
```

- [x] **Step 5: Commit Codex skill source**

Run:

```bash
git add .codex/skills/polymarket-ops/SKILL.md scripts/install_codex_ops_skill.py
git commit -m "feat: add polymarket codex ops skill"
```

---

### Task 4: Refresh Claude Skills Against Current Live Posture

**Files:**
- Modify: `.claude/skills/health/SKILL.md`
- Modify: `.claude/skills/validate/SKILL.md`
- Modify: `.claude/skills/edge-analysis/SKILL.md`
- Modify: `.claude/skills/post-reset/SKILL.md`
- Modify: `.claude/skills/new-market/SKILL.md`
- Test: `tests/test_ops_skills_docs.py`

- [x] **Step 1: Add source-of-truth reference to each Claude skill**

Near the top of each listed skill, after the opening description, add:

```markdown
Canonical operator reference: `docs/OPS_COMMANDS.md`.
Prefer the commands there when this skill conflicts with older inline notes.
```

- [x] **Step 2: Replace stale edge-analysis posture**

In `.claude/skills/edge-analysis/SKILL.md`, replace the stale “Strategy J / current V2 posture” block with:

```markdown
**Current V2 posture as of 2026-05-20**:
- D0 XGB running-max is live for exact `lead_hours = 0`.
- D1 YES lotto is live with balanced fill behavior.
- OLS remains active for other live/dry slices.
- D0 XGB live PF should be evaluated from May 21 or May 22 onward for cleaner analytics because May 20 includes rollout and 5-share-floor fix residue.
- D0 XGB minimum-size health must use `shares` and `posted_shares`, not only `size_usd / signal price`.
- Open-Meteo running max is a proxy observation source; downgrade confidence when WU/METAR/IEM is unavailable or stale.
```

- [x] **Step 3: Replace edge-analysis command section**

In `.claude/skills/edge-analysis/SKILL.md`, add this under “Core Analysis”:

```markdown
## Current Live D0 XGB Review

Run these before making D0 XGB conclusions:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
uv run python -m scripts.validate_v2_execution --hours 24
```

Use `scripts.agents.edge_analysis --json` as broad historical context only unless it has been updated to use current D0 XGB live tables.
```

- [x] **Step 4: Add D0 XGB checks to validate skill**

In `.claude/skills/validate/SKILL.md`, add under “V2 Execution Layer Validation”:

```markdown
### D0 XGB Live Validation

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
```

Check:
- `non_exact_d0_count` is 0 for live D0 XGB.
- `accepted_policy_violation_count` is 0.
- Fresh `below_min_shares` is 0 after the 5-share-floor fix.
- Cancelled D0 XGB rows have `terminal_reason` or `reject_reason`.
- Source confidence is downgraded when `observed_max_source` is `open_meteo_proxy` or stale.
```

- [x] **Step 5: Add API reconcile to post-reset skill**

In `.claude/skills/post-reset/SKILL.md`, add:

```markdown
## Live Position Reconcile

Run both reconcile views after restart:

```bash
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Use `--fix-fills` or `--fix-api` only after inspecting the exact order, position, city, bucket, and share mismatch.
```

- [x] **Step 6: Add D0 running-max readiness to new-market skill**

In `.claude/skills/new-market/SKILL.md`, add under “Research available data sources”:

```markdown
### D0 Running-Max Readiness

Before enabling live D0 for a new city:
- Verify WU daily station and country code.
- Probe WU same-day intraday observations using the city-local market date.
- Verify METAR/IEM availability for the configured `primary_station`.
- Label Open-Meteo observations as `open_meteo_proxy` if they are the only running-max source.
- Record expected observation staleness and source confidence.
- Do not treat NWP or HRRR as the observed running max; models estimate remaining-day risk only.
```

- [x] **Step 7: Run static tests**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py -q -o addopts=''
```

Expected: PASS.

- [x] **Step 8: Commit Claude skill refresh**

Run:

```bash
git add .claude/skills/health/SKILL.md .claude/skills/validate/SKILL.md .claude/skills/edge-analysis/SKILL.md .claude/skills/post-reset/SKILL.md .claude/skills/new-market/SKILL.md
git commit -m "docs: refresh polymarket claude ops skills"
```

---

### Task 5: Install the Codex Skill Locally and Verify Commands

**Files:**
- Read: `.codex/skills/polymarket-ops/SKILL.md`
- Run: `scripts/install_codex_ops_skill.py`
- Test: operational commands

- [x] **Step 1: Install into the active Codex skill root**

Run:

```bash
uv run python -m scripts.install_codex_ops_skill
```

Expected output:

```text
Installed /Users/sabre/polymarket/.codex/skills/polymarket-ops -> /Users/sabre/.codex/skills/polymarket-ops
```

- [x] **Step 2: Verify installed file**

Run:

```bash
diff -u .codex/skills/polymarket-ops/SKILL.md /Users/sabre/.codex/skills/polymarket-ops/SKILL.md
```

Expected: no diff.

- [x] **Step 3: Run `/health` backing command**

Run:

```bash
uv run python -m scripts.health_check --post-restart
```

Expected: `Overall: GO`.

- [x] **Step 4: Run `/validate` backing commands**

Run:

```bash
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Expected:
- `validate_v2_execution` returns `VERDICT: PASS`.
- `reconcile_live --fills` prints `Discrepancies: 0`.
- `reconcile_live --api-check` prints `Discrepancies: 0`.

- [x] **Step 5: Run `/edge-analysis` backing command**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
```

Expected: writes an artifact under `reports/recurring/daily/d0_xgb_live_24h/` and updates `reports/recurring/latest/d0_xgb_live_24h.json` if successful.

- [x] **Step 6: Commit install verification docs if changed**

If installation changes only `/Users/sabre/.codex/skills`, do not commit that global copy. Commit only repo changes:

```bash
git status --short
```

Expected: no new repo changes from the install command.

---

### Task 6: Full Regression, E2E, and Final Review

**Files:**
- Test: `tests/test_ops_skills_docs.py`
- Test: existing D0 XGB and recurring analytics tests
- Test: ops commands

- [x] **Step 1: Run focused static tests**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py tests/test_recurring_analytics.py -q -o addopts=''
```

Expected: PASS.

- [x] **Step 2: Run D0 XGB regression tests**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_policy.py tests/test_d0_xgb_running_max_metrics.py tests/test_e2e_d0_xgb_running_max.py -q -o addopts=''
```

Expected: PASS.

- [x] **Step 3: Run health and validate smoke**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Expected:
- Health returns `Overall: GO`.
- Validate returns `VERDICT: PASS`.

- [x] **Step 4: Run recurring analytics smoke**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h
```

Expected: `OK d0_xgb_live_2h ...`.

- [x] **Step 5: Run full regression**

Run:

```bash
uv run python -m pytest -q
```

Expected: exit code 0.

- [x] **Step 6: Self-review stale skill text**

Run:

```bash
rg -n "no XGB in production yet|XGB backtesting in progress|Strategy J has only 2 resolved dates|US D-0 killed|37 cities|44 cities" .claude/skills .codex/skills docs/OPS_COMMANDS.md
```

Expected: no matches unless the text is explicitly labeled as historical archive context outside active skill instructions.

- [x] **Step 7: Commit any final docs fixes**

Run:

```bash
git status --short
git add .codex/skills/polymarket-ops/SKILL.md scripts/install_codex_ops_skill.py docs/OPS_COMMANDS.md docs/RECURRING_ANALYTICS.md docs/TODO.md tests/test_ops_skills_docs.py .claude/skills/health/SKILL.md .claude/skills/validate/SKILL.md .claude/skills/edge-analysis/SKILL.md .claude/skills/post-reset/SKILL.md .claude/skills/new-market/SKILL.md
git commit -m "docs: align ops skills and commands"
```

Expected: commit succeeds if there are uncommitted changes. If earlier task commits already covered everything, skip this commit and report clean status.

- [x] **Step 8: Final report**

Summarize with:

| What | Why | How |
|---|---|---|
| Codex skill | Future Codex sessions need repo-specific ops workflows | `.codex/skills/polymarket-ops` plus installed copy under `~/.codex/skills` |
| Claude skills | Existing skills were stale | Refreshed `.claude/skills/*` |
| Ops commands | Avoid ad hoc command drift | `docs/OPS_COMMANDS.md` |
| Tests | Prevent stale posture from coming back | `tests/test_ops_skills_docs.py` |
| Verification | Ensure trading system remains healthy | health, validate, reconcile, recurring analytics, regression |

---

## Self-Review Checklist

- [x] Every requested workflow is covered: `/health`, `/validate`, `/edge-analysis`, `/post-reset`, `/new-market`.
- [x] Codex behavior is explicit: repo source plus installer into `~/.codex/skills`.
- [x] Claude skills remain repo-local and are refreshed instead of replaced blindly.
- [x] Current D0 XGB live posture is represented and stale “no XGB production” text is removed.
- [x] Recurring analytics clean-window caveat is documented for May 21 or May 22.
- [x] Tests exist to keep skills and docs from drifting again.
- [x] No CodeRabbit review is required or referenced.
