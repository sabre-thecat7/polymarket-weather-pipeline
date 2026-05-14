# D0 XGB Running Max Live Rollout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Commit, merge, restart, and verify the D0 XGB running-max live update so current D0 XGB signals can route live orders.

**Architecture:** The D0 XGB running-max feature is already implemented on branch `feat/d0-xgb-running-max-live`, but the running `v2.main` process was started before the changes. Rollout is an operations-safe path: final verification, stage/commit, merge to `main`, restart `com.polymarket.v2` and `com.polymarket.dashboard`, then verify one current process, dashboard visibility, live CLOB connectivity, and D0 metrics.

**Tech Stack:** Python 3.14, `uv`, pytest, launchd, FastAPI/Uvicorn dashboard, SQLite routed DBs, Redis observation keys, Polymarket CLOB client.

---

## Current State

| Item | Current Value | Rollout Implication |
|---|---|---|
| Branch | `feat/d0-xgb-running-max-live` | Commit and merge this branch before restart |
| Running v2 PID before rollout | `67271` | Started `2026-05-13 04:58:19 EDT`, before D0 changes |
| Dashboard PID before rollout | `88771` | Dashboard also needs restart because API/static files changed |
| D0 XGB live metrics before rollout | `0` orders in last 24h | Baseline before restart |
| D0 XGB dry metrics before rollout | `0` orders in last 24h | Baseline before restart |
| CLOB risk observed in logs | Fresh `403 Trading restricted in your region` at `2026-05-14 01:58:54 EDT` | VPN/region must be fixed before expecting live order posts to ACK |

## File Structure

### Runtime Files

- `v2/config.py`  
  Owns D0 XGB live config, budget, source quality, reject reasons, and enabled city set.

- `v2/signal_engine.py`  
  Owns D0 XGB routing, XGB-only D0 selection, observation metadata checks, live signal dispatch, and recurring analytics gate.

- `v2/oms.py`  
  Owns live order policy, D0 XGB budget checks, live order tags, revalidation, cancel/repost/cross escalation, order hash safety, and source/date fail-closed behavior.

- `v2/execution.py`  
  Owns execution algorithm labels and live limit-escalation behavior.

- `v2/redis_client.py`  
  Owns Redis observation hydration from SQLite with source tiering, local D0 date, and freshness fields.

- `v2/collectors/station.py`  
  Owns async station observation writes to Redis, source tiering, max-so-far preservation, and latest-source freshness.

### Dashboard and Analytics Files

- `dashboard_v2_api.py`  
  Owns API endpoints that expose D0 XGB metrics, orders, and tradebook visibility.

- `static/dashboard.html`  
  Owns dashboard panels and UI rendering for D0 XGB running-max metrics.

- `scripts/report_d0_xgb_running_max_metrics.py`  
  Owns recurring live/dry performance reporting for D0 XGB running max.

- `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md`  
  Owns the strategy implementation plan and updated status.

### Test Files

- `tests/test_d0_xgb_running_max_policy.py`
- `tests/test_d0_xgb_running_max_dashboard.py`
- `tests/test_d0_xgb_running_max_metrics.py`
- `tests/test_async_station_collector.py`
- `tests/test_signal_engine_d0_xgb_dispatch.py`
- `tests/test_e2e_d0_xgb_running_max.py`
- `tests/test_oms.py`
- `tests/test_v2_config.py`

---

## Task 1: Confirm Rollout Preconditions

**Files:**
- Read only: git state, launchd state, logs

- [ ] **Step 1: Confirm branch and uncommitted files**

Run:

```bash
git branch --show-current
git status --short
```

Expected:

```text
feat/d0-xgb-running-max-live
```

Expected `git status --short` includes modified runtime/dashboard/test files and these untracked test files:

```text
?? tests/test_e2e_d0_xgb_running_max.py
?? tests/test_signal_engine_d0_xgb_dispatch.py
```

- [ ] **Step 2: Confirm current live process is old**

Run:

```bash
ps aux | rg 'python -m v2.main' | rg -v rg
ps -p "$(pgrep -f 'python -m v2.main' | head -1)" -o pid,lstart,etime,command
```

Expected:

```text
Exactly one python -m v2.main process is running.
The start time is before the D0 XGB file edits.
```

- [ ] **Step 3: Confirm launchd service labels**

Run:

```bash
launchctl list | rg 'com.polymarket.v2|com.polymarket.dashboard|com.polymarket.v2.watchdog'
```

Expected:

```text
com.polymarket.v2
com.polymarket.dashboard
com.polymarket.v2.watchdog
```

- [ ] **Step 4: Confirm VPN/CLOB risk before live restart**

Run:

```bash
tail -300 logs/v2_error.log | rg 'Trading restricted|post_signed_order failed|PolyApiException|geoblock' || true
```

Expected:

```text
If no fresh 403/geoblock appears after VPN is enabled, continue.
If fresh 403/geoblock appears, stop rollout and fix VPN before restart.
```

Reason: restarting code is not enough for live D0 orders if CLOB rejects posts by region.

---

## Task 2: Run Final Verification Before Commit

**Files:**
- Read/test only: all changed code and tests

- [ ] **Step 1: Run regression tests**

Run:

```bash
uv run pytest tests/test_async_station_collector.py tests/test_d0_xgb_running_max_execution.py tests/test_d0_xgb_running_max_policy.py tests/test_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_dashboard.py tests/test_signal_engine_d0_xgb_dispatch.py tests/test_d1_yes_lotto_balanced_execution.py tests/test_execution_yes_lotto.py tests/test_oms.py tests/test_dashboard_dry_budget_origin.py tests/test_v2_config.py tests/test_wallet_intelligence_report.py tests/test_validate_v1_v2.py -q --no-cov
```

Expected:

```text
All tests pass.
```

- [ ] **Step 2: Run E2E tests**

Run:

```bash
uv run pytest tests/test_e2e*.py -q --no-cov
```

Expected:

```text
All E2E tests pass.
```

- [ ] **Step 3: Run compile and whitespace checks**

Run:

```bash
uv run python -m compileall -q v2 scripts dashboard_v2_api.py
git diff --check
```

Expected:

```text
No output from git diff --check.
Exit code 0.
```

- [ ] **Step 4: Run live and dry D0 metrics smoke**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode dry --hours 24
```

Expected:

```text
Both commands exit 0.
JSON includes summary.order_count.
Pre-rollout order_count can be 0.
```

- [ ] **Step 5: Run D1 YES lotto smoke to avoid regression**

Run:

```bash
uv run python -m scripts.report_d1_yes_lotto_metrics --mode live --hours 24
```

Expected:

```text
Command exits 0.
Report renders summary, by-city, by-source, terminal reasons, and execution stages.
```

- [ ] **Step 6: Smoke dashboard API locally**

Run:

```bash
uv run uvicorn dashboard_v2_api:app --host 127.0.0.1 --port 8079
```

In a second shell, run:

```bash
curl -fsS -o /tmp/d0_metrics_live.json -w 'd0_metrics http=%{http_code} bytes=%{size_download}\n' 'http://127.0.0.1:8079/api/d0-xgb-running-max-metrics?mode=live&hours=24'
curl -fsS -o /tmp/orders_live.json -w 'orders http=%{http_code} bytes=%{size_download}\n' 'http://127.0.0.1:8079/api/orders?mode=live'
curl -fsS -o /tmp/trades_live.json -w 'trades http=%{http_code} bytes=%{size_download}\n' 'http://127.0.0.1:8079/api/trades?mode=live'
lsof -ti tcp:8079 | xargs -r kill
```

Expected:

```text
d0_metrics http=200
orders http=200
trades http=200
The temporary 8079 server is stopped.
```

---

## Task 3: Stage and Commit the Feature Branch

**Files:**
- Stage all changed files listed in File Structure

- [ ] **Step 1: Stage tracked and new files**

Run:

```bash
git add \
  dashboard_v2_api.py \
  docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md \
  docs/superpowers/plans/2026-05-14-d0-xgb-running-max-live-rollout.md \
  scripts/report_d0_xgb_running_max_metrics.py \
  static/dashboard.html \
  tests/test_async_station_collector.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_e2e_d0_xgb_running_max.py \
  tests/test_oms.py \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  tests/test_v2_config.py \
  v2/collectors/station.py \
  v2/config.py \
  v2/execution.py \
  v2/oms.py \
  v2/redis_client.py \
  v2/signal_engine.py
```

Expected:

```text
No command output.
```

- [ ] **Step 2: Inspect staged set**

Run:

```bash
git status --short
git diff --cached --stat
```

Expected:

```text
No ?? untracked files.
Only intended D0 XGB runtime, dashboard, analytics, docs, and tests are staged.
```

- [ ] **Step 3: Commit**

Run:

```bash
git commit -m "feat: enable d0 xgb running max live"
```

Expected:

```text
[feat/d0-xgb-running-max-live <sha>] feat: enable d0 xgb running max live
```

---

## Task 4: Merge to Main

**Files:**
- Git branch state only

- [ ] **Step 1: Switch to main**

Run:

```bash
git switch main
```

Expected:

```text
Switched to branch 'main'
```

- [ ] **Step 2: Update main without rewriting history**

Run:

```bash
git pull --ff-only
```

Expected:

```text
Already up to date.
```

If it is not up to date, expected acceptable output is a fast-forward only update. Do not continue on merge conflicts.

- [ ] **Step 3: Merge feature branch**

Run:

```bash
git merge --ff-only feat/d0-xgb-running-max-live
```

Expected:

```text
Updating <old_sha>..<new_sha>
Fast-forward
```

If fast-forward fails, stop and report. Do not force merge.

- [ ] **Step 4: Verify main is clean**

Run:

```bash
git status --short
git branch --show-current
```

Expected:

```text
main
```

Expected `git status --short` has no output.

---

## Task 5: Restart Runtime Services

**Files:**
- Runtime processes only

- [ ] **Step 1: Capture old process IDs**

Run:

```bash
old_v2_pid="$(pgrep -f 'python -m v2.main' | tr '\n' ' ')"
old_dashboard_pid="$(pgrep -f 'uvicorn dashboard_v2_api:app' | tr '\n' ' ')"
echo "old_v2_pid=$old_v2_pid"
echo "old_dashboard_pid=$old_dashboard_pid"
```

Expected:

```text
old_v2_pid=<one pid>
old_dashboard_pid=<one pid>
```

- [ ] **Step 2: Restart v2 through launchd**

Run:

```bash
launchctl kickstart -k "gui/$(id -u)/com.polymarket.v2"
sleep 8
```

Expected:

```text
No command output.
```

- [ ] **Step 3: Restart dashboard through launchd**

Run:

```bash
launchctl kickstart -k "gui/$(id -u)/com.polymarket.dashboard"
sleep 5
```

Expected:

```text
No command output.
```

- [ ] **Step 4: Verify exactly one v2 process and one dashboard process**

Run:

```bash
pgrep -fl 'python -m v2.main'
pgrep -fl 'uvicorn dashboard_v2_api:app'
launchctl list | rg 'com.polymarket.v2|com.polymarket.dashboard'
```

Expected:

```text
Exactly one python -m v2.main process.
Exactly one uvicorn dashboard_v2_api:app process.
Both launchd labels listed with current PIDs.
```

- [ ] **Step 5: Verify new v2 process started after merge**

Run:

```bash
v2_pid="$(pgrep -f 'python -m v2.main' | head -1)"
ps -p "$v2_pid" -o pid,lstart,etime,command
lsof -a -p "$v2_pid" -d cwd
```

Expected:

```text
Start time is after the commit/merge.
cwd is /Users/sabre/polymarket.
```

---

## Task 6: Post-Restart Health and Live Connectivity

**Files:**
- Logs, dashboard API, DB-backed reports

- [ ] **Step 1: Run post-restart health check if available**

Run:

```bash
uv run python -m scripts.health_check --post-restart
```

Expected:

```text
Overall GO
```

If the only warning is a known stale WAL-size or historical validation warning, record it in the rollout summary. Stop on live order, collector, Redis, or dashboard failures.

- [ ] **Step 2: Check for fresh geoblock or CLOB post failures**

Run:

```bash
tail -500 logs/v2_error.log | rg 'Trading restricted|post_signed_order failed|PolyApiException|geoblock' || true
```

Expected:

```text
No fresh post-restart CLOB geoblock lines.
```

If fresh `Trading restricted in your region` appears after restart, D0 is not practically live for order placement. Stop and fix VPN/region before judging strategy behavior.

- [ ] **Step 3: Verify dashboard API is serving restarted code**

Run:

```bash
curl -fsS -o /tmp/d0_metrics_live.json -w 'd0_metrics http=%{http_code} bytes=%{size_download}\n' 'http://127.0.0.1:8070/api/d0-xgb-running-max-metrics?mode=live&hours=24'
curl -fsS -o /tmp/orders_live.json -w 'orders http=%{http_code} bytes=%{size_download}\n' 'http://127.0.0.1:8070/api/orders?mode=live'
curl -fsS -o /tmp/trades_live.json -w 'trades http=%{http_code} bytes=%{size_download}\n' 'http://127.0.0.1:8070/api/trades?mode=live'
```

Expected:

```text
d0_metrics http=200
orders http=200
trades http=200
```

- [ ] **Step 4: Verify D0 XGB metrics after restart**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode dry --hours 24
```

Expected:

```text
Both commands exit 0.
If no signals have met policy yet, order_count can still be 0.
```

- [ ] **Step 5: Watch for the first post-restart D0 XGB cycle**

Run:

```bash
tail -f logs/v2_error.log | rg 'D0 XGB|d0_xgb|running max|OMS live BUY policy reject|post_signed_order|acked|Trading restricted'
```

Expected:

```text
If a D0 XGB signal fires, it is either placed, budget/source rejected with explicit reason, or blocked by geoblock.
No silent missing dashboard/order/tradebook path.
```

Stop tailing with `Ctrl-C` after the first relevant post-restart D0 signal/reject/order line or after a reasonable warm-up window.

---

## Task 7: Final Operator Report

**Files:**
- Optional: append a dated rollout note to `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md`

- [ ] **Step 1: Summarize deployment result**

Report this table to the operator:

```markdown
| What | Why | How |
|---|---|---|
| Commit | Confirms code is preserved | `<commit sha> feat: enable d0 xgb running max live` |
| Merge | Confirms main has the update | `main` fast-forwarded to `<commit sha>` |
| v2 restart | Confirms live process loaded new code | Old PID `<old>` -> new PID `<new>` |
| Dashboard restart | Confirms dashboard loaded new panel/API code | Old PID `<old>` -> new PID `<new>` |
| Health | Confirms no obvious runtime break | `health_check --post-restart`: `<GO or details>` |
| D0 metrics | Confirms visibility | Live D0 orders `<count>`, dry D0 orders `<count>` |
| CLOB/VPN | Confirms practical live order ability | No fresh geoblock, or blocked by fresh geoblock |
```

- [ ] **Step 2: If rollout failed, use rollback path**

Only run this if post-restart checks fail on live safety or dashboard/runtime health:

```bash
git revert --no-edit HEAD
launchctl kickstart -k "gui/$(id -u)/com.polymarket.v2"
launchctl kickstart -k "gui/$(id -u)/com.polymarket.dashboard"
uv run python -m scripts.health_check --post-restart
```

Expected:

```text
Revert commit created.
Services restarted.
Health check returns GO or the pre-rollout known baseline.
```

Do not rollback only because `D0 order_count` is `0`; zero orders can simply mean no live signal met edge/source/fill gates yet.

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covers commit, merge, runtime restart, dashboard restart, D0 live verification, CLOB/VPN check, and rollback |
| Placeholder scan | No TBD/TODO/fill-in placeholders |
| Type/command consistency | Uses actual branch, service labels, ports, files, and test commands observed in this repo |
| Safety boundary | Does not force merge, does not bypass tests, does not ignore fresh CLOB geoblock, and does not use CodeRabbit |

