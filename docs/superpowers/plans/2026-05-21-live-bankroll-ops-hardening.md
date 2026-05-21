# Live Bankroll And Ops Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore live sizing to a clean `$2,500` compounding base, keep drawdown protection from the reset point forward, and verify live order operations are coherent before leaving the system unattended.

**Architecture:** Add a live-only bankroll epoch timestamp to `v2.bankroll` so old closed live PnL does not pollute the current `$2,500` deployment. Add a reusable bankroll/order-state report to recurring analytics and ops docs so `/health`, `/validate`, and `/edge-analysis` expose the sizing basis and order blockers without one-off SQL.

**Tech Stack:** Python 3.14, SQLite via `db_router`, existing `uv run python -m ...` scripts, pytest, launchctl-managed V2 process, existing recurring analytics runner.

---

## Scope

Open-Meteo Ensemble API restoration is out of scope for this plan. The API key/plan was updated externally and should be checked by the normal health path later. This plan covers the remaining operational issues:

- live bankroll basis currently includes old closed live PnL and throttles sizing to `0.25x`;
- D0 XGB order health must remain visible: hash-only rows, sent-without-CLOB rows, min-share rejects, and CLOB/API reconcile;
- recurring analytics should include bankroll and order-state checks;
- final validation must include regression tests, D0 XGB E2E tests, live ops commands, and two independent non-CodeRabbit reviews.

## File Structure

| File | Responsibility |
|---|---|
| `v2/config.py` | Add live bankroll epoch timestamp config. |
| `v2/bankroll.py` | Apply live epoch when summing realized PnL and computing peak equity. |
| `scripts/report_live_bankroll_state.py` | Reusable JSON/text report for current live bankroll, realized PnL, peak, drawdown multiplier, and live order-state counts. |
| `scripts/recurring_analytics.py` | Register `live_bankroll_order_state` daily/event report. |
| `docs/OPS_COMMANDS.md` | Add bankroll/order-state checks to `/health`, `/validate`, and `/edge-analysis`. |
| `docs/RECURRING_ANALYTICS.md` | Document report frequency, output path, and green conditions. |
| `tests/test_bankroll.py` | Add unit coverage for live epoch filtering and drawdown reset behavior. |
| `tests/test_live_bankroll_state_report.py` | Add script-level coverage for report output and order-state aggregation. |

---

### Task 1: Add Live Bankroll Epoch Config

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_v2_config.py`

- [ ] **Step 1: Add config test**

Append this test to `tests/test_v2_config.py`:

```python
def test_live_bankroll_epoch_ts_configured():
    from v2 import config as v2cfg

    assert isinstance(v2cfg.V2_LIVE_BANKROLL_EPOCH_TS, str)
    assert v2cfg.V2_LIVE_BANKROLL_EPOCH_TS
```

- [ ] **Step 2: Run test and verify it fails**

Run:

```bash
uv run python -m pytest tests/test_v2_config.py::test_live_bankroll_epoch_ts_configured -q -o addopts=''
```

Expected: FAIL with `AttributeError: module 'v2.config' has no attribute 'V2_LIVE_BANKROLL_EPOCH_TS'`.

- [ ] **Step 3: Add live epoch config**

In `v2/config.py`, directly below `V2_COMPOUNDING`, add:

```python
# Live bankroll clean-slate timestamp. Closed live PnL before this timestamp is
# excluded from V2 live compounding so old order-state residue does not throttle
# the current deployment bankroll.
V2_LIVE_BANKROLL_EPOCH_TS = os.environ.get(
    "V2_LIVE_BANKROLL_EPOCH_TS",
    "2000-01-01T00:00:00Z",
)
```

- [ ] **Step 4: Run test and verify it passes**

Run:

```bash
uv run python -m pytest tests/test_v2_config.py::test_live_bankroll_epoch_ts_configured -q -o addopts=''
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "config: add live bankroll epoch timestamp"
```

---

### Task 2: Apply Live Epoch To Effective Bankroll And Drawdown

**Files:**
- Modify: `v2/bankroll.py`
- Modify: `tests/test_bankroll.py`

- [ ] **Step 1: Add failing tests for live epoch behavior**

Append these tests to `tests/test_bankroll.py`:

```python
import sqlite3


class TestLiveBankrollEpoch:
    def _conn(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            """CREATE TABLE v2_positions (
                id INTEGER PRIMARY KEY,
                status TEXT,
                mode TEXT,
                market_date TEXT,
                exit_ts TEXT,
                updated_at TEXT,
                created_at TEXT,
                pnl REAL
            )"""
        )
        return conn

    def test_live_realized_pnl_uses_exit_ts_epoch(self, monkeypatch):
        from v2 import bankroll

        conn = self._conn()
        conn.executemany(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            [
                ("closed", "live", "2026-05-20", "2026-05-20T12:00:00Z", "2026-05-20T12:00:00Z", "2026-05-20T11:00:00Z", -600.0),
                ("closed", "live", "2026-05-21", "2026-05-21T05:00:00Z", "2026-05-21T05:00:00Z", "2026-05-21T04:30:00Z", 25.0),
                ("closed", "dry", "2026-05-21", "2026-05-21T05:00:00Z", "2026-05-21T05:00:00Z", "2026-05-21T04:30:00Z", 999.0),
                ("open", "live", "2026-05-21", None, "2026-05-21T05:00:00Z", "2026-05-21T04:30:00Z", 100.0),
            ],
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(bankroll.v2cfg, "V2_LIVE_BANKROLL_EPOCH_TS", "2026-05-21T04:00:00Z")

        assert bankroll._get_realized_pnl(mode="live") == 25.0

    def test_live_effective_bankroll_resets_to_base_when_no_post_epoch_closed_pnl(self, monkeypatch):
        from v2 import bankroll

        conn = self._conn()
        conn.execute(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            ("closed", "live", "2026-05-20", "2026-05-20T12:00:00Z", "2026-05-20T12:00:00Z", "2026-05-20T11:00:00Z", -600.0),
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(bankroll.config, "LIVE_BANKROLL_START", 2500.0)
        monkeypatch.setattr(bankroll.v2cfg, "V2_LIVE_BANKROLL_EPOCH_TS", "2026-05-21T04:00:00Z")

        assert bankroll.effective_bankroll(compounding=True, mode="live") == 2500.0

    def test_live_drawdown_multiplier_uses_post_epoch_peak(self, monkeypatch):
        from v2 import bankroll

        conn = self._conn()
        conn.executemany(
            """INSERT INTO v2_positions(status, mode, market_date, exit_ts, updated_at, created_at, pnl)
               VALUES (?,?,?,?,?,?,?)""",
            [
                ("closed", "live", "2026-05-20", "2026-05-20T12:00:00Z", "2026-05-20T12:00:00Z", "2026-05-20T11:00:00Z", -600.0),
                ("closed", "live", "2026-05-21", "2026-05-21T05:00:00Z", "2026-05-21T05:00:00Z", "2026-05-21T04:30:00Z", 10.0),
            ],
        )
        monkeypatch.setattr(bankroll, "get_conn", lambda tier: conn)
        monkeypatch.setattr(bankroll.config, "LIVE_BANKROLL_START", 2500.0)
        monkeypatch.setattr(bankroll.v2cfg, "V2_COMPOUNDING", True)
        monkeypatch.setattr(bankroll.v2cfg, "V2_LIVE_BANKROLL_EPOCH_TS", "2026-05-21T04:00:00Z")

        assert bankroll.drawdown_multiplier(mode="live") == 1.0
```

- [ ] **Step 2: Run tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_bankroll.py::TestLiveBankrollEpoch -q -o addopts=''
```

Expected: FAIL because `_get_realized_pnl()` still includes all live history.

- [ ] **Step 3: Implement live epoch helpers**

In `v2/bankroll.py`, add this helper after imports:

```python
def _epoch_for_mode(mode: str) -> tuple[str, str]:
    """Return `(date_epoch, ts_epoch)` for bankroll PnL filters."""
    if mode == "live":
        ts_epoch = getattr(v2cfg, "V2_LIVE_BANKROLL_EPOCH_TS", "2000-01-01T00:00:00Z")
        return ts_epoch[:10], ts_epoch
    return v2cfg.DRY_EPOCH_DATE, f"{v2cfg.DRY_EPOCH_DATE}T00:00:00Z"
```

Then replace the live/dry epoch logic in `_get_realized_pnl()` with:

```python
        date_epoch, ts_epoch = _epoch_for_mode(mode)
        row = conn.execute(
            """SELECT COALESCE(SUM(pnl), 0)
               FROM v2_positions
               WHERE status = 'closed'
                 AND mode = ?
                 AND market_date >= ?
                 AND COALESCE(exit_ts, updated_at, created_at, market_date || 'T00:00:00Z') >= ?""",
            [mode, date_epoch, ts_epoch],
        ).fetchone()
```

Replace the epoch logic in `_get_peak_equity()` with:

```python
        date_epoch, ts_epoch = _epoch_for_mode(mode)
        rows = conn.execute(
            """SELECT market_date, SUM(pnl) as day_pnl
               FROM v2_positions
               WHERE status='closed'
                 AND mode=?
                 AND market_date >= ?
                 AND COALESCE(exit_ts, updated_at, created_at, market_date || 'T00:00:00Z') >= ?
               GROUP BY market_date ORDER BY market_date""",
            [mode, date_epoch, ts_epoch],
        ).fetchall()
```

- [ ] **Step 4: Run bankroll tests**

Run:

```bash
uv run python -m pytest tests/test_bankroll.py -q -o addopts=''
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/bankroll.py tests/test_bankroll.py
git commit -m "fix: reset live bankroll compounding epoch"
```

---

### Task 3: Add Reusable Live Bankroll And Order-State Report

**Files:**
- Create: `scripts/report_live_bankroll_state.py`
- Create: `tests/test_live_bankroll_state_report.py`

- [ ] **Step 1: Write failing report tests**

Create `tests/test_live_bankroll_state_report.py`:

```python
import json
import sqlite3


def _make_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            status TEXT,
            mode TEXT,
            algo TEXT,
            clob_order_id TEXT,
            order_hash TEXT,
            reject_reason TEXT,
            created_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            status TEXT,
            mode TEXT,
            market_date TEXT,
            exit_ts TEXT,
            pnl REAL
        )"""
    )
    return conn


def test_build_report_counts_live_order_blockers(monkeypatch):
    import scripts.report_live_bankroll_state as report

    conn = _make_conn()
    conn.executemany(
        """INSERT INTO v2_orders(status, mode, algo, clob_order_id, order_hash, reject_reason, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        [
            ("sent", "live", "d0_xgb_running_max_limit_escalation", None, "0xhash", None, "2026-05-21T04:00:00Z"),
            ("working", "live", "d0_xgb_running_max_limit_escalation", "0xclob", None, None, "2026-05-21T04:00:00Z"),
            ("rejected", "live", "d0_xgb_running_max_limit_escalation", None, None, "below_min_shares", "2026-05-21T04:00:00Z"),
            ("working", "dry", "d0_xgb_running_max_limit_escalation", None, "0xdry", None, "2026-05-21T04:00:00Z"),
        ],
    )
    monkeypatch.setattr(report, "get_conn", lambda tier: conn)
    monkeypatch.setattr(report, "effective_bankroll", lambda mode: 2500.0)
    monkeypatch.setattr(report, "drawdown_multiplier", lambda mode: 1.0)

    payload = report.build_report(hours=24)

    assert payload["bankroll_live"] == 2500.0
    assert payload["drawdown_multiplier_live"] == 1.0
    assert payload["d0_xgb_hash_only_live_count"] == 1
    assert payload["d0_xgb_sent_without_clob_count"] == 1
    assert payload["below_min_shares_reject_count"] == 1
    assert payload["working_live_with_clob_count"] == 1


def test_main_json_output(monkeypatch, capsys):
    import scripts.report_live_bankroll_state as report

    monkeypatch.setattr(
        report,
        "build_report",
        lambda hours: {"bankroll_live": 2500.0, "hours": hours},
    )

    assert report.main(["--hours", "2", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"bankroll_live": 2500.0, "hours": 2}
```

- [ ] **Step 2: Run tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_live_bankroll_state_report.py -q -o addopts=''
```

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Create report script**

Create `scripts/report_live_bankroll_state.py`:

```python
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone

from db_router import get_conn
from v2 import config as v2cfg
from v2.bankroll import drawdown_multiplier, effective_bankroll


def _cutoff(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scalar(conn, sql: str, params: list[object]) -> int:
    row = conn.execute(sql, params).fetchone()
    return int(row[0] or 0) if row else 0


def build_report(hours: int = 24) -> dict:
    cutoff = _cutoff(hours)
    conn = get_conn("trading")
    try:
        d0_algo = "%d0_xgb_running_max%"
        payload = {
            "hours": hours,
            "live_bankroll_epoch_ts": v2cfg.V2_LIVE_BANKROLL_EPOCH_TS,
            "bankroll_live": round(float(effective_bankroll(mode="live")), 2),
            "drawdown_multiplier_live": float(drawdown_multiplier(mode="live")),
            "live_order_count": _scalar(
                conn,
                "SELECT COUNT(*) FROM v2_orders WHERE mode='live' AND created_at >= ?",
                [cutoff],
            ),
            "working_live_with_clob_count": _scalar(
                conn,
                """SELECT COUNT(*) FROM v2_orders
                   WHERE mode='live' AND status IN ('working','sent','acked')
                     AND clob_order_id IS NOT NULL AND created_at >= ?""",
                [cutoff],
            ),
            "d0_xgb_hash_only_live_count": _scalar(
                conn,
                """SELECT COUNT(*) FROM v2_orders
                   WHERE mode='live' AND algo LIKE ? AND status IN ('working','sent','acked')
                     AND clob_order_id IS NULL AND order_hash IS NOT NULL AND created_at >= ?""",
                [d0_algo, cutoff],
            ),
            "d0_xgb_sent_without_clob_count": _scalar(
                conn,
                """SELECT COUNT(*) FROM v2_orders
                   WHERE mode='live' AND algo LIKE ? AND status='sent'
                     AND clob_order_id IS NULL AND created_at >= ?""",
                [d0_algo, cutoff],
            ),
            "below_min_shares_reject_count": _scalar(
                conn,
                """SELECT COUNT(*) FROM v2_orders
                   WHERE mode='live' AND status='rejected'
                     AND reject_reason='below_min_shares' AND created_at >= ?""",
                [cutoff],
            ),
        }
        payload["green"] = (
            payload["bankroll_live"] >= 2500.0
            and payload["drawdown_multiplier_live"] == 1.0
            and payload["d0_xgb_hash_only_live_count"] == 0
            and payload["d0_xgb_sent_without_clob_count"] == 0
            and payload["below_min_shares_reject_count"] == 0
        )
        return payload
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report live bankroll and order-state health.")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    payload = build_report(hours=args.hours)
    if args.json:
        print(json.dumps(payload, sort_keys=True))
        return 0

    print("| What | Value |")
    print("|---|---:|")
    for key, value in payload.items():
        print(f"| `{key}` | `{value}` |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run report tests**

Run:

```bash
uv run python -m pytest tests/test_live_bankroll_state_report.py -q -o addopts=''
```

Expected: PASS.

- [ ] **Step 5: Run script against live DB read-only**

Run:

```bash
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
```

Expected: JSON includes `bankroll_live`, `drawdown_multiplier_live`, `live_bankroll_epoch_ts`, and D0 XGB order-state counts.

- [ ] **Step 6: Commit**

```bash
git add scripts/report_live_bankroll_state.py tests/test_live_bankroll_state_report.py
git commit -m "ops: add live bankroll order state report"
```

---

### Task 4: Register Recurring Analytics And Ops Docs

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Test: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Add recurring analytics test**

Append to `tests/test_recurring_analytics.py`:

```python
def test_live_bankroll_order_state_report_registered():
    from scripts.recurring_analytics import REPORTS

    reports = {report.name: report for report in REPORTS}
    assert "live_bankroll_order_state" in reports
    report = reports["live_bankroll_order_state"]
    assert report.cadence == "daily"
    assert "scripts.report_live_bankroll_state" in " ".join(report.command)
```

- [ ] **Step 2: Run test and verify failure**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py::test_live_bankroll_order_state_report_registered -q -o addopts=''
```

Expected: FAIL because report is not registered.

- [ ] **Step 3: Register report**

In `scripts/recurring_analytics.py`, add this `RecurringReport` before `execution_validate_24h`:

```python
    RecurringReport(
        name="live_bankroll_order_state",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_live_bankroll_state",
            "--hours",
            "24",
            "--json",
        ],
        output_format="json",
        purpose="Live bankroll basis, drawdown multiplier, and D0 XGB order-state blockers.",
    ),
```

- [ ] **Step 4: Update docs**

In `docs/RECURRING_ANALYTICS.md`, add this row under the canonical commands table:

```markdown
| Daily and after bankroll/order incidents | Live bankroll and order-state health | `uv run python -m scripts.run_recurring_analytics --name live_bankroll_order_state` | `reports/recurring/daily/live_bankroll_order_state/` | `bankroll_live >= 2500`, `drawdown_multiplier_live == 1.0`, no D0 XGB hash-only blockers, no sent-without-CLOB rows, and no `below_min_shares` rejects |
```

In `docs/OPS_COMMANDS.md`, add this command to `/health` and `/validate` command blocks:

```bash
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
```

Add this expected row to `/health`:

```markdown
| Live bankroll basis | Order sizing should use the clean `$2,500` deployment base | `bankroll_live >= 2500` and `drawdown_multiplier_live == 1.0` after reset |
```

- [ ] **Step 5: Run docs/analytics tests**

Run:

```bash
uv run python -m pytest tests/test_recurring_analytics.py tests/test_ops_skills_docs.py -q -o addopts=''
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_recurring_analytics.py
git commit -m "ops: add bankroll state recurring analytics"
```

---

### Task 5: Runtime Reset And Post-Change Ops Verification

**Files:**
- No source files.
- Runtime config: `launchctl` environment for the V2 process.

- [ ] **Step 1: Capture pre-reset state**

Run:

```bash
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20
```

Expected: Commands complete. Record any warnings in the final report. Do not run `--fix-api`, `--fix-fills`, or `--apply` in this task.

- [ ] **Step 2: Set clean live bankroll epoch**

Use the current UTC deployment timestamp. Example for this plan:

```bash
launchctl setenv V2_LIVE_BANKROLL_EPOCH_TS 2026-05-21T04:32:22Z
```

Expected: Future V2 process imports `v2.config.V2_LIVE_BANKROLL_EPOCH_TS` as `2026-05-21T04:32:22Z`.

- [ ] **Step 3: Restart V2 once**

Use the existing project runbook command if present. Then verify only one V2 process:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 10
pgrep -fl 'v2\.main'
```

Expected: exactly one `v2.main` process.

- [ ] **Step 4: Verify bankroll reset**

Run:

```bash
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
```

Expected:

```json
{
  "bankroll_live": 2500.0,
  "drawdown_multiplier_live": 1.0
}
```

Small positive/negative post-reset closed PnL is acceptable only if it occurred after the epoch timestamp and is listed in the final report.

- [ ] **Step 5: Verify operations and orders**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 2
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2 --json
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Expected:

- health `Overall: GO` or only acknowledged Open-Meteo ensemble warning;
- validate `VERDICT: PASS`;
- D0 XGB metrics show no new `below_min_shares` cluster;
- no new unexplained sent-without-CLOB or hash-only blocker;
- reconcile discrepancies are either zero or explicitly documented without mutation.

- [ ] **Step 6: Commit runtime evidence report**

Create `reports/live_bankroll_ops_reset_20260521.md` with:

```markdown
# Live Bankroll Ops Reset 2026-05-21

| What | Why | How |
|---|---|---|
| Epoch | Clean live compounding reset point | `V2_LIVE_BANKROLL_EPOCH_TS=2026-05-21T04:32:22Z` |
| Bankroll | Expected live sizing base | `$2,500` before post-reset closed PnL |
| Drawdown multiplier | Expected order-size throttle | `1.0` after reset |
| Health | Post-restart status | Paste `Overall` line and warnings |
| Validate | Execution lifecycle status | Paste verdict and warnings |
| D0 XGB order health | Check for blockers | Paste hash-only/sent-without-CLOB/below-min-share counts |
| Reconcile | Ensure order state is coherent | Paste fill/API discrepancy counts |
```

Then commit:

```bash
git add reports/live_bankroll_ops_reset_20260521.md
git commit -m "ops: record live bankroll reset verification"
```

---

### Task 6: Regression, E2E, And Two-Agent Review Gate

**Files:**
- No required source changes unless reviewers find issues.

- [ ] **Step 1: Run focused regression tests**

Run:

```bash
uv run python -m pytest \
  tests/test_bankroll.py \
  tests/test_live_bankroll_state_report.py \
  tests/test_recurring_analytics.py \
  tests/test_ops_skills_docs.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  -q -o addopts=''
```

Expected: PASS.

- [ ] **Step 2: Run D0 XGB E2E tests**

Run:

```bash
uv run python -m pytest tests/test_e2e_d0_xgb_running_max.py -q -o addopts=''
```

Expected: PASS.

- [ ] **Step 3: Run full regression**

Run:

```bash
uv run python -m pytest -q
```

Expected: PASS, with only known skipped tests/warnings.

- [ ] **Step 4: Spawn two non-CodeRabbit reviewers**

Spawn two review agents with this prompt:

```text
Review the live bankroll epoch, recurring analytics, ops docs, runtime reset procedure, and D0 XGB order-state verification changes. Be strict. Do not use CodeRabbit. Look for live trading risk, stale order-state risk, bad defaults, hidden compounding bugs, missing tests, and unclear operator docs. Return Critical/Important/Nice-to-have findings with file paths and exact reasoning.
```

Expected: both reviewers return no Critical or Important findings before merge.

- [ ] **Step 5: Fix review findings and repeat tests**

For every Critical or Important finding:

```bash
uv run python -m pytest tests/test_bankroll.py tests/test_live_bankroll_state_report.py -q -o addopts=''
uv run python -m pytest tests/test_e2e_d0_xgb_running_max.py -q -o addopts=''
uv run python -m pytest -q
```

Expected: PASS after fixes.

- [ ] **Step 6: Merge and push**

Run:

```bash
git status --short
git log --oneline --decorate -5
BRANCH=$(git branch --show-current)
git checkout main
git merge --no-ff "$BRANCH" -m "merge: live bankroll ops hardening"
git push origin main
```

Expected: main pushed with all tests and review gates complete.

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covers the non-Open-Meteo issues: bankroll reset, drawdown basis, order-state visibility, recurring analytics, ops verification, final reviews. |
| Placeholder scan | No placeholder markers or unspecified test commands remain. |
| Type consistency | Uses existing `v2.config`, `v2.bankroll`, `db_router.get_conn`, `scripts.recurring_analytics`, and current order status fields. |
| Safety boundary | No mutating reconcile commands are included without explicit review. Runtime mutation is limited to `launchctl setenv` and one V2 restart. |
| Review boundary | CodeRabbit is explicitly excluded; two local/subagent reviews are required before merge. |
