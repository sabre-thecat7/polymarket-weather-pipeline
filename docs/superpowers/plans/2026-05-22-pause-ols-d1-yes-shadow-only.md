# Pause OLS D1 YES Shadow-Only Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop new live OLS D1 YES lotto BUY placement while preserving D1 YES signal logging, dry/shadow analytics, existing live position lifecycle, OLS D1/D2 NO live routing, and XGB D0 live routing.

**Architecture:** Add a live-order route flag that defaults D1 YES lotto to shadow-only without changing the candidate classifier. The signal engine should still emit D1 YES signals and dispatch them to dry OMS; live OMS should reject live BUYs before CLOB placement with an explicit shadow-only reason, and the D1 YES revalidator should cancel any remaining working live D1 YES lotto orders without reposting them.

**Tech Stack:** Python, SQLite, Redis-backed V2 runtime, pytest, launchd-operated V2 scheduler, recurring analytics scripts.

---

## Scope And Safety

This plan only pauses new live D1 YES lotto BUYs. It must not disable:

- XGB D0 running-max live BUY routing.
- OLS D1/D2 NO live BUY routing.
- Existing filled D1 YES position settlement, lifecycle, dashboard visibility, or TP exit handling.
- Dry/shadow D1 YES signal collection.

Do not use CodeRabbit for review. Execute in a fresh worktree or clean branch because the current checkout may contain unrelated D0 timestamp/source-audit edits.

## File Structure

- Modify `v2/config.py`: add a separate D1 YES live-order route flag, reject reason, and terminal cancel reason. Keep candidate policy helpers available for shadow classification.
- Modify `v2/oms.py`: reject new live D1 YES lotto BUYs with the shadow-only reason, and cancel/refrain from reposting any existing working D1 YES lotto orders during revalidation.
- Modify `tests/test_v2_config.py`: verify the new default is shadow-only and can be explicitly re-enabled.
- Modify `tests/test_d1_yes_lotto_oms.py`: verify new live BUYs reject by default, explicit enable allows the old path, and revalidation cancels working D1 YES orders when shadow-only is active.
- Modify `scripts/recurring_analytics.py`: add a dry/shadow D1 YES lotto recurring job.
- Modify `tests/test_recurring_analytics.py`: verify the new recurring job is registered.
- Modify `docs/OPS_COMMANDS.md`: document D1 YES as shadow-only and add the dry/shadow analytics command.
- Modify `docs/RECURRING_ANALYTICS.md`: list D1 YES shadow review frequency and report destination.
- Modify `.codex/skills/polymarket-ops/SKILL.md`: update ops checklist so `/edge-analysis` runs the D1 YES shadow job instead of implying live D1 YES is active.

---

### Task 1: Add D1 YES Shadow-Only Configuration

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_v2_config.py`

- [ ] **Step 1: Write failing config tests**

Append these tests after `test_d1_yes_lotto_balanced_fill_defaults` in `tests/test_v2_config.py`:

```python
def test_d1_yes_lotto_live_orders_default_shadow_only(monkeypatch):
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED is False
    assert cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON == "d1_yes_lotto_shadow_only"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY == "cancel_shadow_only"


def test_d1_yes_lotto_live_orders_can_be_explicitly_enabled(monkeypatch):
    monkeypatch.setenv("V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", "true")

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED is True
```

- [ ] **Step 2: Run the new config tests and verify they fail**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_d1_yes_lotto_live_orders_default_shadow_only tests/test_v2_config.py::test_d1_yes_lotto_live_orders_can_be_explicitly_enabled -q
```

Expected: both tests fail because `V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED`, `V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON`, and `V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY` do not exist yet.

- [ ] **Step 3: Add config values**

In `v2/config.py`, immediately after `V2_D1_YES_LOTTO_LIVE_ENABLED = _env_bool("V2_D1_YES_LOTTO_LIVE_ENABLED", True)`, add:

```python
# Candidate generation remains enabled so D1 YES can be measured in shadow.
# Live order placement is paused by default after live OLS D1 YES underperformed.
V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED = _env_bool(
    "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED",
    False,
)
```

In `v2/config.py`, immediately after `V2_D1_YES_LOTTO_TERMINAL_CLOB_ERROR = "cancel_clob_error"`, add:

```python
V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY = "cancel_shadow_only"
```

In `v2/config.py`, immediately after `V2_D1_YES_LOTTO_DISABLED_REJECT_REASON = "d1_yes_lotto_disabled"`, add:

```python
V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON = "d1_yes_lotto_shadow_only"
```

- [ ] **Step 4: Run config tests and verify they pass**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_d1_yes_lotto_live_orders_default_shadow_only tests/test_v2_config.py::test_d1_yes_lotto_live_orders_can_be_explicitly_enabled -q
```

Expected: `2 passed`.

- [ ] **Step 5: Commit Task 1**

Run:

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "config: default d1 yes lotto live orders to shadow only"
```

Expected: commit succeeds.

---

### Task 2: Block New Live D1 YES BUYs In OMS Without Blocking Shadow Signals

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_d1_yes_lotto_oms.py`

- [ ] **Step 1: Update the existing allow test to represent explicit re-enable**

In `tests/test_d1_yes_lotto_oms.py`, in `test_live_buy_allows_d1_yes_lotto_policy`, add this monkeypatch immediately after the existing `V2_D1_YES_LOTTO_LIVE_ENABLED` monkeypatch:

```python
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", True)
```

- [ ] **Step 2: Add a failing default-shadow-only OMS policy test**

Append this test after `test_live_buy_allows_d1_yes_lotto_policy`:

```python
def test_live_buy_rejects_d1_yes_lotto_when_shadow_only_by_default(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    oms = OMS(exchange=MagicMock(), mode="live")
    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "edge": 0.10,
        "lead_hours": 24,
        "signal_source": "ols",
    }

    assert (
        oms._live_buy_policy_reject_reason(signal)
        == v2cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON
    )
```

- [ ] **Step 3: Run the OMS policy tests and verify the new test fails**

Run:

```bash
uv run pytest tests/test_d1_yes_lotto_oms.py::test_live_buy_allows_d1_yes_lotto_policy tests/test_d1_yes_lotto_oms.py::test_live_buy_rejects_d1_yes_lotto_when_shadow_only_by_default -q
```

Expected: `test_live_buy_rejects_d1_yes_lotto_when_shadow_only_by_default` fails because OMS still allows a policy-clean D1 YES lotto signal.

- [ ] **Step 4: Add the live-order route gate in OMS**

In `v2/oms.py`, inside `_live_buy_policy_reject_reason`, replace the current YES branch:

```python
        if side == "YES":
            return v2cfg.live_yes_lotto_reject_reason(
                city=str(signal.get("city") or ""),
                lead_hours=signal.get("lead_hours"),
                side=side,
                price=signal.get("price"),
                edge=signal.get("edge"),
                signal_source=str(signal.get("signal_source", "ols") or "ols"),
                xgb_confirmed=signal.get("xgb_confirmed"),
                xgb_disagree=signal.get("xgb_disagree"),
            )
```

with:

```python
        if side == "YES":
            yes_lotto_reject = v2cfg.live_yes_lotto_reject_reason(
                city=str(signal.get("city") or ""),
                lead_hours=signal.get("lead_hours"),
                side=side,
                price=signal.get("price"),
                edge=signal.get("edge"),
                signal_source=str(signal.get("signal_source", "ols") or "ols"),
                xgb_confirmed=signal.get("xgb_confirmed"),
                xgb_disagree=signal.get("xgb_disagree"),
            )
            if yes_lotto_reject is not None:
                return yes_lotto_reject
            if not v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED:
                return v2cfg.V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON
            return None
```

This placement is deliberate: `live_yes_lotto_reject_reason()` still validates D1 YES candidate quality for shadow telemetry, while the new route flag blocks only live CLOB placement.

- [ ] **Step 5: Run the OMS policy tests and verify they pass**

Run:

```bash
uv run pytest tests/test_d1_yes_lotto_oms.py::test_live_buy_allows_d1_yes_lotto_policy tests/test_d1_yes_lotto_oms.py::test_live_buy_rejects_d1_yes_lotto_when_shadow_only_by_default -q
```

Expected: `2 passed`.

- [ ] **Step 6: Commit Task 2**

Run:

```bash
git add v2/oms.py tests/test_d1_yes_lotto_oms.py
git commit -m "oms: route d1 yes lotto live buys to shadow only"
```

Expected: commit succeeds.

---

### Task 3: Cancel Existing Working D1 YES Lotto Orders During Revalidation

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_d1_yes_lotto_oms.py`

- [ ] **Step 1: Add a failing revalidation cancellation test**

Append this test after `test_d1_yes_lotto_revalidation_ttl_uses_sleeve_ttl` in `tests/test_d1_yes_lotto_oms.py`:

```python
def test_d1_yes_lotto_revalidation_cancels_when_shadow_only(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED", False)
    oms = OMS(exchange=MagicMock(), mode="live")
    order = {
        "id": 9911,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-shadow-only",
        "status": "acked",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond-1",
        "clob_token_id": "token-1",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_d1_yes_lotto_orders", return_value=[order]),
            patch.object(
                oms, "_cancel_order", new_callable=AsyncMock, return_value=True
            ) as mock_cancel,
        ):
            stats = await oms.revalidate_d1_yes_lotto_orders()
        return stats, mock_cancel

    stats, mock_cancel = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["cancelled"] == 1
    mock_cancel.assert_awaited_once_with(order, v2cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY)
```

- [ ] **Step 2: Run the new revalidation test and verify it fails**

Run:

```bash
uv run pytest tests/test_d1_yes_lotto_oms.py::test_d1_yes_lotto_revalidation_cancels_when_shadow_only -q
```

Expected: FAIL because `revalidate_d1_yes_lotto_orders()` still continues into normal repost logic while live D1 YES is paused.

- [ ] **Step 3: Add shadow-only cancellation branch to revalidation**

In `v2/oms.py`, inside `revalidate_d1_yes_lotto_orders()`, immediately after loading `orders` and before `now = datetime.now(timezone.utc)`, insert:

```python
        if not v2cfg.V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED:
            for order in orders:
                stats["checked"] += 1
                if await self._cancel_order(order, v2cfg.V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY):
                    stats["cancelled"] += 1
                else:
                    stats["errors"] += 1
            return stats
```

- [ ] **Step 4: Run the revalidation test and verify it passes**

Run:

```bash
uv run pytest tests/test_d1_yes_lotto_oms.py::test_d1_yes_lotto_revalidation_cancels_when_shadow_only -q
```

Expected: `1 passed`.

- [ ] **Step 5: Run focused OMS regression tests**

Run:

```bash
uv run pytest tests/test_d1_yes_lotto_oms.py -q
```

Expected: all tests in `tests/test_d1_yes_lotto_oms.py` pass.

- [ ] **Step 6: Commit Task 3**

Run:

```bash
git add v2/oms.py tests/test_d1_yes_lotto_oms.py
git commit -m "oms: cancel working d1 yes lotto orders while shadow only"
```

Expected: commit succeeds.

---

### Task 4: Add D1 YES Shadow Recurring Analytics

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `tests/test_recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Modify: `.codex/skills/polymarket-ops/SKILL.md`

- [ ] **Step 1: Add failing recurring job test**

In `tests/test_recurring_analytics.py`, in the test that asserts recurring job names, add:

```python
    assert "d1_yes_lotto_shadow_24h" in names
```

Keep the existing assertion for `d1_yes_lotto_live_24h` so historical live-report capability remains available.

- [ ] **Step 2: Run the recurring analytics test and verify it fails**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q --no-cov
```

Expected: FAIL because `d1_yes_lotto_shadow_24h` is not registered yet.

- [ ] **Step 3: Add the recurring shadow job**

In `scripts/recurring_analytics.py`, immediately after the existing `d1_yes_lotto_live_24h` job definition, add:

```python
    RecurringJob(
        frequency="daily",
        name="d1_yes_lotto_shadow_24h",
        module="scripts.report_d1_yes_lotto_metrics",
        args=("--mode", "dry", "--hours", "24"),
        output_subdir=("daily", "d1_yes_lotto_shadow_24h"),
        output_ext="md",
    ),
```

Use the exact constructor shape used by the neighboring `d1_yes_lotto_live_24h` job. If this repo version uses positional fields instead of keyword fields, copy the neighboring style and change only `name`, `--mode dry`, and output subdirectory.

- [ ] **Step 4: Run recurring analytics tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q --no-cov
```

Expected: all tests in `tests/test_recurring_analytics.py` pass.

- [ ] **Step 5: Update recurring analytics documentation**

In `docs/RECURRING_ANALYTICS.md`, replace the D1 YES live-review row:

```markdown
| Daily | D1 YES lotto live review | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h` | `reports/recurring/daily/d1_yes_lotto_live_24h/` | Fill quality, stale cancels, PF/PnL, OLS/XGB split, and city concentration reviewed |
```

with these two rows:

```markdown
| Daily | D1 YES lotto shadow review | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h` | `reports/recurring/daily/d1_yes_lotto_shadow_24h/` | Dry/shadow PF/PnL, OLS/XGB split, city concentration, and whether the paused sleeve earns its way back to live review |
| On demand | D1 YES lotto paused live audit | `uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h` | `reports/recurring/event/d1_yes_lotto_live_24h/` | Confirms new live D1 YES entries remain blocked and no working D1 YES live orders are left after revalidation |
```

- [ ] **Step 6: Update ops command docs**

In `docs/OPS_COMMANDS.md`, replace:

```markdown
| D1 YES lotto | Live with balanced fill behavior | Review with D1 YES lotto recurring analytics |
```

with:

```markdown
| D1 YES lotto | Shadow-only; new live BUYs reject as `d1_yes_lotto_shadow_only` | Review dry/shadow performance before any future live re-enable |
```

Also replace the command:

```bash
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
```

with:

```bash
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
```

- [ ] **Step 7: Update polymarket ops skill**

In `.codex/skills/polymarket-ops/SKILL.md`, replace:

```markdown
- D1 YES lotto is live.
```

with:

```markdown
- D1 YES lotto is shadow-only; new live BUYs should reject with `d1_yes_lotto_shadow_only`.
```

In the `/edge-analysis` command list, add the shadow report before the live audit:

```bash
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
```

- [ ] **Step 8: Run recurring shadow job locally**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h
```

Expected: command prints an `OK` line and writes a report under `reports/recurring/daily/d1_yes_lotto_shadow_24h/`.

- [ ] **Step 9: Commit Task 4**

Run:

```bash
git add scripts/recurring_analytics.py tests/test_recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md .codex/skills/polymarket-ops/SKILL.md
git commit -m "analytics: track d1 yes lotto as shadow only"
```

Expected: commit succeeds.

---

### Task 5: Full Verification, Deploy, And Ops Checks

**Files:**
- Verify only; no planned code edits.

- [ ] **Step 1: Run focused tests**

Run:

```bash
uv run pytest tests/test_v2_config.py tests/test_d1_yes_lotto_oms.py tests/test_recurring_analytics.py -q --no-cov
```

Expected: all tests pass.

- [ ] **Step 2: Run D0 XGB regression tests**

Run:

```bash
uv run pytest tests/test_signal_engine_d0_xgb_dispatch.py tests/test_d0_xgb_running_max_live.py tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: all tests pass. This proves the D1 YES pause did not disable XGB D0 routing or D0 recurring metrics.

- [ ] **Step 3: Run D1/D2 NO regression tests**

Run:

```bash
uv run pytest tests/test_v2_config.py tests/test_v2.py::test_live_d1_no_budget_does_not_borrow_yes_lotto_sleeve tests/test_risk_gate.py -q
```

Expected: all tests pass. This proves D1/D2 NO budget behavior is not coupled to the paused D1 YES sleeve.

- [ ] **Step 4: Run e2e and smoke tests**

Run:

```bash
uv run pytest tests/test_e2e_d1_yes_lotto_balanced_fill.py tests/test_e2e_yes_lotto_passive.py -q
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
```

Expected: e2e tests pass and both recurring commands print `OK`.

- [ ] **Step 5: Check for live D1 YES working orders before restart**

Run:

```bash
uv run python - <<'PY'
from db_router import get_conn
conn = get_conn("trading")
rows = conn.execute("""
    SELECT id, city, market_date, bucket, price, size_usd, status, clob_order_id
    FROM v2_orders
    WHERE mode = 'live'
      AND side = 'YES'
      AND lead_hours BETWEEN 12 AND 24
      AND execution_algo IN ('passive_limit_yes_lotto', 'd1_yes_lotto_limit_escalation')
      AND status IN ('new', 'sent', 'acked', 'partial')
    ORDER BY created_at DESC
""").fetchall()
print(f"working_d1_yes_lotto_orders={len(rows)}")
for row in rows:
    print(dict(row))
PY
```

Expected after revalidation has run: `working_d1_yes_lotto_orders=0`. If rows appear before restart, continue; Task 3 will cancel them on the first post-restart D1 YES revalidation cycle.

- [ ] **Step 6: Merge and push**

Run:

```bash
git status --short
git checkout main
git merge --ff-only HEAD@{1}
git push origin main
```

Expected: merge and push succeed. If execution used a named feature branch, replace `HEAD@{1}` with that branch name.

- [ ] **Step 7: Restart V2 scheduler stack**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
launchctl kickstart -k gui/$(id -u)/com.polymarket.dashboard
launchctl kickstart -k gui/$(id -u)/com.polymarket.weather
```

Expected: launchd restarts V2, dashboard, and scheduler services.

- [ ] **Step 8: Confirm only one V2 process is running**

Run:

```bash
ps -axo pid,ppid,etime,command | rg -i 'v2\\.main|dashboard_v2_api|scheduler\\.py' | rg -v rg
```

Expected: exactly one `python -m v2.main`, one dashboard uvicorn process, and one `scheduler.py`.

- [ ] **Step 9: Run ops checks**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Expected:

- Health summary is `Overall: GO`.
- Validation verdict is `PASS`.
- Reconcile discrepancies are `0`.
- No new live D1 YES CLOB order is posted after restart.

- [ ] **Step 10: Verify live behavior after one signal cycle**

Run this query after V2 has had at least one full cycle:

```bash
uv run python - <<'PY'
from datetime import datetime, timezone, timedelta
from db_router import get_conn

conn = get_conn("trading")
cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()

print("recent_d1_yes_live_rejects")
for row in conn.execute("""
    SELECT reject_reason, COUNT(*) AS n, ROUND(SUM(size_usd), 2) AS size_usd
    FROM v2_orders
    WHERE mode = 'live'
      AND created_at >= ?
      AND side = 'YES'
      AND lead_hours BETWEEN 12 AND 24
    GROUP BY reject_reason
    ORDER BY n DESC
""", [cutoff]):
    print(dict(row))

print("recent_d0_xgb_live_orders")
for row in conn.execute("""
    SELECT status, side, COUNT(*) AS n, ROUND(SUM(size_usd), 2) AS size_usd
    FROM v2_orders
    WHERE mode = 'live'
      AND created_at >= ?
      AND signal_source = 'xgb'
      AND lead_hours = 0
    GROUP BY status, side
    ORDER BY status, side
""", [cutoff]):
    print(dict(row))

print("recent_ols_no_live_orders")
for row in conn.execute("""
    SELECT status, side, COUNT(*) AS n, ROUND(SUM(size_usd), 2) AS size_usd
    FROM v2_orders
    WHERE mode = 'live'
      AND created_at >= ?
      AND signal_source = 'ols'
      AND side = 'NO'
      AND lead_hours BETWEEN 12 AND 48
    GROUP BY status, side
    ORDER BY status, side
""", [cutoff]):
    print(dict(row))
PY
```

Expected:

- D1 YES rows, if any, are rejected with `d1_yes_lotto_shadow_only`.
- D0 XGB rows still appear when there are qualifying signals.
- OLS D1/D2 NO rows still appear when there are qualifying signals.

- [ ] **Step 11: Final commit check**

Run:

```bash
git status --short
git log --oneline -5
```

Expected: clean worktree on `main`, with the pause commits visible in the recent log.

---

## Self-Review

**Spec coverage:**

- Pause new live OLS D1 YES lotto BUYs: Task 2 adds the OMS route reject.
- Keep D1 YES shadow: Task 2 leaves signal-engine classification intact; Task 4 adds dry/shadow recurring analytics.
- Cancel stale working D1 YES orders: Task 3 cancels existing working live D1 YES orders during revalidation.
- Keep XGB D0 live: Task 5 runs D0 XGB regression and post-restart order checks.
- Keep OLS D1/D2 NO live: Task 5 runs NO budget regression and post-restart order checks.
- Update operations docs and recurring analytics: Task 4 updates recurring docs, ops docs, and the repo Codex ops skill.

**Placeholder scan:** This plan contains no placeholder implementation steps. Every code edit is represented by concrete snippets and every verification step has exact commands and expected outcomes.

**Type consistency:** New config names are used consistently:

- `V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED`
- `V2_D1_YES_LOTTO_SHADOW_ONLY_REJECT_REASON`
- `V2_D1_YES_LOTTO_TERMINAL_SHADOW_ONLY`

`d1_yes_lotto_shadow_only` is the live OMS reject reason. `cancel_shadow_only` is the terminal reason for working-order cancellation.
