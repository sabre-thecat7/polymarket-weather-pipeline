# Recurring Analytics Consolidation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create one reusable recurring analytics system so daily/weekly performance reviews use canonical scripts instead of new ad hoc scripts.

**Architecture:** Add a small runner that executes existing analytics commands, writes timestamped output under `reports/recurring/`, maintains stable latest successful files, and records every run in `reports/recurring/index.jsonl`. Failed runs keep timestamped output for debugging but do not overwrite the operator-facing latest file. Add a source-of-truth doc that lists cadence, command, outputs, thresholds, and action owner.

**Tech Stack:** Python 3 standard library, subprocess, JSONL manifest, pathlib, pytest, existing scripts under `scripts/`.

---

## Files

- Create: `scripts/recurring_analytics.py`
  - Pure helpers and catalog definitions for recurring analytics.
- Create: `scripts/run_recurring_analytics.py`
  - CLI entrypoint for daily/weekly/event/monthly analytics bundles.
- Create: `tests/test_recurring_analytics.py`
  - Unit tests for catalog filtering, path creation, latest-file writes, failed-run latest preservation, and manifest writes.
- Create: `docs/RECURRING_ANALYTICS.md`
  - Operator-facing source of truth.
- Modify: `docs/TODO.md`
  - Replace overloaded recurring analytics detail with a link to `docs/RECURRING_ANALYTICS.md`.
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
  - Add `--output` and `--json` CLI compatibility so the runner can use it like other report scripts.

No existing analytics script should be duplicated. The runner must call existing scripts.

Follow-up recurring report added by the D0 XGB concentration benchmark plan:
`d0_xgb_concentration_24h` should run daily beside `d0_xgb_live_24h`
and remain analysis-only until a separate live risk-gate plan is approved.

---

### Task 1: Add the Recurring Analytics Catalog and Path Helpers

**Files:**
- Create: `scripts/recurring_analytics.py`
- Test: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Write failing catalog tests**

Create `tests/test_recurring_analytics.py` with:

```python
from pathlib import Path

from scripts.recurring_analytics import (
    REPORTS,
    RecurringReport,
    latest_path_for,
    reports_for_cadence,
    timestamped_output_path,
)


def test_reports_catalog_contains_core_live_reviews():
    names = {report.name for report in REPORTS}

    assert "d0_xgb_live_24h" in names
    assert "d1_yes_lotto_live_24h" in names
    assert "execution_validate_24h" in names
    assert "wallet_intelligence_daily" in names
    assert "xgb_ols_weekly" in names


def test_reports_for_cadence_filters_exact_cadence():
    reports = reports_for_cadence("daily")

    assert reports
    assert all(report.cadence == "daily" for report in reports)


def test_output_paths_are_structured_under_recurring_reports(tmp_path):
    report = RecurringReport(
        name="d0_xgb_live_24h",
        cadence="daily",
        command=["python", "-m", "scripts.report_d0_xgb_running_max_metrics", "--mode", "live", "--hours", "24"],
        output_format="json",
        purpose="D0 XGB review",
    )

    path = timestamped_output_path(tmp_path, report, stamp="20260520_120000")
    latest = latest_path_for(tmp_path, report)

    assert path == tmp_path / "daily" / "d0_xgb_live_24h" / "20260520_120000.json"
    assert latest == tmp_path / "latest" / "d0_xgb_live_24h.json"
```

- [ ] **Step 2: Run tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py -q
```

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.recurring_analytics'`.

- [ ] **Step 3: Implement catalog and path helpers**

Create `scripts/recurring_analytics.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RecurringReport:
    name: str
    cadence: str
    command: list[str]
    output_format: str
    purpose: str


REPORTS: tuple[RecurringReport, ...] = (
    RecurringReport(
        name="d0_xgb_live_2h",
        cadence="event",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_running_max_metrics",
            "--mode",
            "live",
            "--hours",
            "2",
            "--json",
        ],
        output_format="json",
        purpose="D0 XGB rollout order-health check.",
    ),
    RecurringReport(
        name="d0_xgb_live_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_running_max_metrics",
            "--mode",
            "live",
            "--hours",
            "24",
            "--json",
        ],
        output_format="json",
        purpose="D0 XGB live PF, rejects, source, side, edge, and order-health review.",
    ),
    RecurringReport(
        name="d0_xgb_concentration_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_concentration",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 XGB city/side concentration, open MTM, and analysis-only guard benchmark.",
    ),
    RecurringReport(
        name="d1_yes_lotto_live_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d1_yes_lotto_metrics",
            "--mode",
            "live",
            "--hours",
            "24",
        ],
        output_format="md",
        purpose="D1 YES lotto fills, cancels, PF, and fill-quality review.",
    ),
    RecurringReport(
        name="execution_validate_24h",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.validate_v2_execution",
            "--hours",
            "24",
        ],
        output_format="txt",
        purpose="Live execution, reject, dry/live gap, and XGB coverage validation.",
    ),
    RecurringReport(
        name="wallet_intelligence_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.build_wallet_intelligence_report",
            "--lookback-days",
            "7",
            "--no-write",
        ],
        output_format="md",
        purpose="Daily wallet intelligence research report without direct routing impact.",
    ),
    RecurringReport(
        name="no_gate_analytics",
        cadence="weekly",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.build_no_gate_analytics",
            "--window",
            "tightened_gates",
        ],
        output_format="md",
        purpose="NO gate policy, D1/D2 NO performance, and rejected-policy replay.",
    ),
    RecurringReport(
        name="xgb_ols_weekly",
        cadence="weekly",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.analyze_xgb_ols_definitive",
            "--min-market-date",
            "2026-04-07",
            "--leads",
            "D-0,D-1,D-2",
            "--shadow-hours",
            "168",
        ],
        output_format="md",
        purpose="All-lead OLS/XGB matched-key, additive, calibration, and PF review.",
    ),
)


def reports_for_cadence(cadence: str) -> list[RecurringReport]:
    return [report for report in REPORTS if report.cadence == cadence]


def timestamped_output_path(root: Path, report: RecurringReport, *, stamp: str) -> Path:
    return root / report.cadence / report.name / f"{stamp}.{report.output_format}"


def latest_path_for(root: Path, report: RecurringReport) -> Path:
    return root / "latest" / f"{report.name}.{report.output_format}"
```

- [ ] **Step 4: Run catalog tests**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/recurring_analytics.py tests/test_recurring_analytics.py
git commit -m "ops: add recurring analytics catalog"
```

---

### Task 2: Add Runner, Latest Files, and Manifest

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Create: `scripts/run_recurring_analytics.py`
- Test: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Add failing tests for report execution plumbing**

Append to `tests/test_recurring_analytics.py`:

```python
import json
import subprocess

from scripts.recurring_analytics import RunResult, write_manifest_entry, write_outputs


def test_write_outputs_creates_timestamped_and_latest_files(tmp_path):
    report = RecurringReport(
        name="example",
        cadence="daily",
        command=["python", "-c", "print('ok')"],
        output_format="txt",
        purpose="Example report",
    )

    output_path, latest_path = write_outputs(
        tmp_path,
        report,
        stamp="20260520_120000",
        content="hello\n",
    )

    assert output_path.read_text() == "hello\n"
    assert latest_path.read_text() == "hello\n"


def test_write_manifest_entry_appends_jsonl(tmp_path):
    result = RunResult(
        name="example",
        cadence="daily",
        command=["python", "-c", "print('ok')"],
        returncode=0,
        output_path="reports/recurring/daily/example/20260520_120000.txt",
        latest_path="reports/recurring/latest/example.txt",
        duration_s=0.12,
        status="ok",
        stderr="",
    )

    manifest = write_manifest_entry(tmp_path / "index.jsonl", result, stamp="20260520_120000", git_sha="abc123")

    row = json.loads(manifest.read_text().strip())
    assert row["name"] == "example"
    assert row["status"] == "ok"
    assert row["git_sha"] == "abc123"
```

- [ ] **Step 2: Run tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py -q
```

Expected: FAIL because `RunResult`, `write_outputs`, and `write_manifest_entry` are missing.

- [ ] **Step 3: Implement runner helpers**

Append to `scripts/recurring_analytics.py`:

```python
import json
import subprocess
import time
from dataclasses import asdict


@dataclass(frozen=True)
class RunResult:
    name: str
    cadence: str
    command: list[str]
    returncode: int
    output_path: str
    latest_path: str
    duration_s: float
    status: str
    stderr: str


def write_outputs(
    root: Path,
    report: RecurringReport,
    *,
    stamp: str,
    content: str,
) -> tuple[Path, Path]:
    output_path = timestamped_output_path(root, report, stamp=stamp)
    latest_path = latest_path_for(root, report)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    latest_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    latest_path.write_text(content, encoding="utf-8")
    return output_path, latest_path


def write_manifest_entry(
    manifest_path: Path,
    result: RunResult,
    *,
    stamp: str,
    git_sha: str,
) -> Path:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(result)
    payload["stamp"] = stamp
    payload["git_sha"] = git_sha
    with manifest_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")
    return manifest_path


def run_report(report: RecurringReport, *, root: Path, stamp: str) -> RunResult:
    started = time.monotonic()
    completed = subprocess.run(report.command, text=True, capture_output=True, check=False)
    duration_s = round(time.monotonic() - started, 3)
    content = completed.stdout
    if completed.returncode != 0 and completed.stderr:
        content = content + ("\n" if content else "") + completed.stderr
    output_path, latest_path = write_outputs(root, report, stamp=stamp, content=content)
    return RunResult(
        name=report.name,
        cadence=report.cadence,
        command=report.command,
        returncode=completed.returncode,
        output_path=str(output_path),
        latest_path=str(latest_path),
        duration_s=duration_s,
        status="ok" if completed.returncode == 0 else "failed",
        stderr=completed.stderr,
    )
```

- [ ] **Step 4: Create CLI entrypoint**

Create `scripts/run_recurring_analytics.py`:

```python
from __future__ import annotations

import argparse
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from scripts.recurring_analytics import (
    REPORTS,
    reports_for_cadence,
    run_report,
    write_manifest_entry,
)


def _git_sha() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else "unknown"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run canonical recurring analytics bundles.")
    parser.add_argument("--cadence", choices=["event", "daily", "weekly", "monthly"])
    parser.add_argument("--name", action="append", default=[])
    parser.add_argument("--output-root", default="reports/recurring")
    parser.add_argument("--stamp")
    parser.add_argument("--list", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list:
        for report in REPORTS:
            print(f"{report.cadence}\t{report.name}\t{' '.join(report.command)}")
        return 0

    selected = reports_for_cadence(args.cadence) if args.cadence else list(REPORTS)
    if args.name:
        wanted = set(args.name)
        selected = [report for report in selected if report.name in wanted]

    if not selected:
        print("No recurring analytics reports matched the requested filters.")
        return 1

    stamp = args.stamp or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    output_root = Path(args.output_root)
    manifest_path = output_root / "index.jsonl"
    git_sha = _git_sha()
    worst = 0
    for report in selected:
        result = run_report(report, root=output_root, stamp=stamp)
        write_manifest_entry(manifest_path, result, stamp=stamp, git_sha=git_sha)
        print(f"{result.status.upper()}\t{report.name}\t{result.output_path}")
        worst = max(worst, result.returncode)
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 5: Run tests**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py -q
```

Expected: PASS.

- [ ] **Step 6: Run CLI list smoke**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --list
```

Expected: prints catalog rows including `daily d0_xgb_live_24h` and exits 0.

- [ ] **Step 7: Commit**

```bash
git add scripts/recurring_analytics.py scripts/run_recurring_analytics.py tests/test_recurring_analytics.py
git commit -m "ops: add recurring analytics runner"
```

---

### Task 3: Make D0 XGB Metrics Script Runner-Compatible

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Test: `tests/test_d0_xgb_running_max_metrics.py`

- [ ] **Step 1: Add failing CLI output test**

Append to `tests/test_d0_xgb_running_max_metrics.py`:

```python
def test_d0_xgb_metrics_cli_accepts_output_and_json(tmp_path, monkeypatch):
    from scripts import report_d0_xgb_running_max_metrics as metrics

    conn = setup_conn()
    monkeypatch.setattr(metrics, "get_conn", lambda name: conn)
    output = tmp_path / "d0_xgb.json"

    metrics.main(["--mode", "live", "--hours", "24", "--json", "--output", str(output)])

    assert output.exists()
    assert '"summary"' in output.read_text()
```

- [ ] **Step 2: Run focused test and verify failure**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py \
  -k "cli_accepts_output_and_json" -q
```

Expected: FAIL because `main()` does not accept `argv`, `--json`, or `--output`.

- [ ] **Step 3: Replace the D0 XGB metrics CLI with an argv-compatible main**

At the bottom of `scripts/report_d0_xgb_running_max_metrics.py`, replace `main()` with:

```python
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report D0 XGB running-max metrics.")
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--output", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

Keep `--json` accepted even though JSON remains the only current output format. This keeps the CLI consistent with the runner catalog and leaves room for markdown later.

- [ ] **Step 4: Run focused and full metrics tests**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "report: standardize d0 xgb metrics cli"
```

---

### Task 4: Add Recurring Analytics Source-of-Truth Doc

**Files:**
- Create: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/TODO.md`

- [ ] **Step 1: Create master recurring analytics doc**

Create `docs/RECURRING_ANALYTICS.md`:

```markdown
# Recurring Analytics

Purpose: one source of truth for repeatable analytics, frequency, commands, output paths, and action thresholds. Do not create a new analytics script until this page proves no canonical script already covers the question.

## Report Store

New recurring outputs go under `reports/recurring/`.

| Path | Meaning |
|---|---|
| `reports/recurring/<cadence>/<report_name>/<YYYYMMDD_HHMMSS>.<ext>` | Timestamped immutable report output |
| `reports/recurring/latest/<report_name>.<ext>` | Stable latest successful report for operator/dashboard links |
| `reports/recurring/index.jsonl` | Manifest of every run with command, status, output path, latest path, duration, and git SHA |

Existing flat files under `reports/` are legacy/ad hoc artifacts unless a current doc points to them.

## Canonical Commands

| Frequency | Report | Command | Output | Green / Action |
|---|---|---|---|---|
| Event-driven after restart or D0 XGB issue | D0 XGB order health | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h` | `reports/recurring/event/d0_xgb_live_2h/` | No hash-only blockers, no sent-without-CLOB rows, no ghost-blocked duplicate/opposing rows |
| Daily | D0 XGB live PF-max review | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h` | `reports/recurring/daily/d0_xgb_live_24h/` | PF >= 1.5, zero accepted Open-Meteo live D0 XGB, zero accepted `5-10%` edge D0 XGB, source freshness healthy |
| Daily | D0 XGB city/side concentration benchmark | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_concentration_24h` | `reports/recurring/daily/d0_xgb_concentration_24h/` | Review city/side/date open cost, open MTM, near-zero count, MTM PF, and analysis-only guard benchmarks before any live concentration cap change |
| Daily | D1 YES lotto live review | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h` | `reports/recurring/daily/d1_yes_lotto_live_24h/` | Fill quality, stale cancels, PF/PnL, OLS/XGB split, and city concentration reviewed |
| Daily | Execution validation | `uv run python -m scripts.run_recurring_analytics --name execution_validate_24h` | `reports/recurring/daily/execution_validate_24h/` | No policy violations, no unexplained dry/live gaps, reject reasons understood |
| Daily | Wallet intelligence | `uv run python -m scripts.run_recurring_analytics --name wallet_intelligence_daily` | `reports/recurring/daily/wallet_intelligence_daily/` | Research-only wallet behavior reviewed; no direct routing changes |
| Weekly | NO gate analytics | `uv run python -m scripts.run_recurring_analytics --name no_gate_analytics` | `reports/recurring/weekly/no_gate_analytics/` | D1/D2 NO PF, rejected-policy replay, and XGB shadow coverage reviewed |
| Weekly | OLS vs XGB all-lead review | `uv run python -m scripts.run_recurring_analytics --name xgb_ols_weekly` | `reports/recurring/weekly/xgb_ols_weekly/` | Matched-key, additive-only, Brier, lead, side, tier, and edge bucket reviewed |
| Monthly | Report/catalog cleanup | `uv run python -m scripts.run_recurring_analytics --list` plus script/report inventory | `reports/recurring/monthly/` after cleanup runner exists | Retire stale ad hoc scripts only after refs/tests/runtime checks |

## Rules

- Prefer extending a canonical report over creating a new script.
- Every recurring report must have a stable command, output path, frequency, and decision use.
- Live-routing changes require D0/D1/D2 segment evidence and a separate implementation plan.
- Research-only reports must not route orders, change OMS/risk, mutate live DB rows, or restart services.
```

- [ ] **Step 2: Slim TODO recurring references**

In `docs/TODO.md`, add this row to the Source Of Truth table:

```markdown
| Recurring analytics catalog | `docs/RECURRING_ANALYTICS.md` |
```

At the top of `## Operating Watch List`, add:

```markdown
Primary recurring analytics commands and report locations now live in `docs/RECURRING_ANALYTICS.md`. Keep this watch list focused on active rollout exceptions and escalation notes.
```

- [ ] **Step 3: Commit docs**

```bash
git add docs/RECURRING_ANALYTICS.md docs/TODO.md
git commit -m "docs: add recurring analytics source of truth"
```

---

### Task 5: Run Daily Bundle Smoke and Regression Tests

**Files:**
- No code changes.

- [ ] **Step 1: Run unit tests**

```bash
uv run python -m pytest tests/test_recurring_analytics.py tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [ ] **Step 2: Run runner list smoke**

```bash
uv run python -m scripts.run_recurring_analytics --list
```

Expected: exits 0 and prints all configured reports.

- [ ] **Step 3: Run one safe report through the runner**

```bash
uv run python -m scripts.run_recurring_analytics \
  --name d0_xgb_live_24h \
  --stamp 20260520_smoke \
  --output-root reports/recurring
```

Expected:

- `reports/recurring/daily/d0_xgb_live_24h/20260520_smoke.json` exists.
- `reports/recurring/latest/d0_xgb_live_24h.json` exists.
- `reports/recurring/index.jsonl` has a `d0_xgb_live_24h` row.

- [ ] **Step 4: Commit smoke artifact decision**

Do not commit smoke report outputs unless the team wants recurring reports versioned. Commit only code/docs by default:

```bash
git status --short
git add scripts/recurring_analytics.py scripts/run_recurring_analytics.py scripts/report_d0_xgb_running_max_metrics.py tests/test_recurring_analytics.py tests/test_d0_xgb_running_max_metrics.py docs/RECURRING_ANALYTICS.md docs/TODO.md
git commit -m "ops: consolidate recurring analytics"
```

If the earlier task commits already exist, skip this commit.

## Implementation Closeout

Implemented in `feat/d0-xgb-recurring-cleanup-20260520`.

- Added a reusable recurring analytics catalog and runner.
- Added `docs/RECURRING_ANALYTICS.md` as the canonical schedule, command, output, and green/action source of truth.
- Timestamped reports are always preserved; `latest` is promoted only on successful runs.
- D0 XGB metrics CLI now supports reusable `--json` and `--output` behavior.
