# Disable V2 Daily Loss Cap Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Disable the V2 strategy-engine daily loss cap as a live order blocker while preserving PnL telemetry and other risk gates.

**Architecture:** Keep the existing `check_daily_loss()` interface but make it an explicit disabled gate that always allows with reason `daily_loss_cap_disabled`. Update ops-monitor metrics so dashboard loss-cap utilization is `0.0` and remove the daily-loss alert. Do not touch separate market-making quote-loop loss caps.

**Tech Stack:** Python, pytest, SQLite test fixtures, existing V2 risk gate and ops monitor.

---

## Current Context

| What | Why | How |
|---|---|---|
| Existing cap | Blocks V2 orders based on daily realized plus same-day open MTM | `v2/risk_gate.py::check_daily_loss()` |
| Dashboard cap | Shows `loss_cap_pct` and can raise `daily_loss_cap` alert | `v2/ops_monitor.py` |
| Keep telemetry | We still need live performance analytics | Do not remove `daily_pnl_live`, PF reports, or recurring analytics |
| Leave MM alone | `v2/mm_loop.py` is separate quote-loop risk, not the V2 strategy gate | No change to `v2/mm_loop.py` or `v2/mm_config.py` |

## File Map

| File | Change |
|---|---|
| `v2/risk_gate.py` | Add `DAILY_LOSS_CAP_ENABLED = False`; make `check_daily_loss()` allow while disabled |
| `v2/ops_monitor.py` | Set `loss_cap_pct = 0.0` while disabled; remove `daily_loss_cap` threshold alert |
| `dashboard_v2_api.py` | Return `daily_loss_cap = 0.0`, `pnl_pct_of_cap = 0.0`, skip loss-cap proximity health checks, and remove cap wording while disabled |
| `static/dashboard.html` | Render disabled loss-cap utilization as a zero-width bar instead of dividing by zero |
| `tests/test_risk_gate.py` | Update/add tests proving the disabled gate always allows |
| `tests/test_ops_monitor.py` | Update/add tests proving dashboard loss cap stays zero and no alert fires |
| `tests/test_dashboard_dry_budget_origin.py` | Add dashboard API and UI regression coverage for disabled loss-cap display |
| `docs/OPS_COMMANDS.md` | Document disabled cap and operator interpretation |
| `docs/RECURRING_ANALYTICS.md` | Document that recurring performance analytics replace daily-loss-cap decisions during data collection |
| `docs/TODO.md` | Add follow-up to design a better drawdown or exposure control after enough clean data |

## Task 1: Update Risk Gate Tests

**Files:**
- Modify: `tests/test_risk_gate.py`

- [ ] Add or update a test that forces the old cap breach fixture and now expects allow:

```python
def test_daily_loss_cap_disabled_allows_even_when_old_cap_would_trigger(mock_bankroll, tmp_path):
    mock_bankroll.return_value = 1000.0
    db_path = _make_daily_loss_db(tmp_path, yes_price=0.01)

    ok, reason = check_daily_loss(db_path=db_path, mode="dry")

    assert ok is True
    assert reason == "daily_loss_cap_disabled"
```

- [ ] Add or update a `RiskGate` pipeline test so daily loss cannot reject orders while disabled:

```python
def test_risk_gate_does_not_count_daily_loss_reject_when_disabled(monkeypatch):
    gate = RiskGate(mode="live")
    monkeypatch.setattr("v2.risk_gate.check_daily_loss", lambda mode="live": (True, "daily_loss_cap_disabled"))
    monkeypatch.setattr("v2.risk_gate.check_max_positions", lambda mode="live": (True, ""))
    monkeypatch.setattr("v2.risk_gate.check_stale_data", lambda data_ts: (True, ""))
    monkeypatch.setattr("v2.risk_gate.check_bid_ask_spread", lambda bid, ask, entry_price: (True, "", 1.0))

    ok, reason, multiplier = gate.check_order(
        bid=0.10,
        ask=0.11,
        entry_price=0.10,
        data_ts="2026-05-22T12:00:00+00:00",
    )

    assert ok is True
    assert reason == ""
    assert multiplier == 1.0
    assert gate._cycle_stats["daily_loss_cap"] == 0
```

- [ ] Run:

```bash
uv run pytest tests/test_risk_gate.py -q --no-cov
```

Expected: fails until implementation changes are made.

## Task 2: Disable `check_daily_loss()`

**Files:**
- Modify: `v2/risk_gate.py`

- [ ] Add an explicit constant near `DAILY_LOSS_CAP_PCT`:

```python
DAILY_LOSS_CAP_ENABLED = False
DAILY_LOSS_CAP_PCT = 0.20
```

- [ ] Add the disabled short-circuit at the top of `check_daily_loss()`:

```python
    if not DAILY_LOSS_CAP_ENABLED:
        return True, "daily_loss_cap_disabled"
```

- [ ] Keep the existing old cap logic below the short-circuit so future redesign can reuse it.

- [ ] Do not reset fail-open state from the disabled daily-loss no-op, because it does not prove a dependency is healthy.

- [ ] Reset the fail-open counter on successful max-position DB reads so sporadic DB errors do not accumulate as consecutive failures.

- [ ] Run:

```bash
uv run pytest tests/test_risk_gate.py -q --no-cov
```

Expected: pass.

## Task 3: Update Dashboard/Ops Monitor Behavior

**Files:**
- Modify: `v2/ops_monitor.py`
- Modify: `tests/test_ops_monitor.py`
- Modify: `dashboard_v2_api.py`
- Modify: `static/dashboard.html`
- Modify: `tests/test_dashboard_dry_budget_origin.py`

- [ ] Add a test that high loss-cap utilization no longer creates a daily-loss alert:

```python
def test_daily_loss_cap_alert_disabled():
    alerts = evaluate_alerts({"loss_cap_pct": 95.0})

    assert all(alert["key"] != "daily_loss_cap" for alert in alerts)
```

- [ ] Add or update a metrics test so live metrics expose zero cap utilization while disabled:

```python
def test_loss_cap_pct_zero_when_daily_loss_cap_disabled(monkeypatch, tmp_path):
    # Use the existing ops-monitor fixture style in this file.
    # Patch effective_bankroll and DB helpers as existing tests do.
    metrics = collect_metrics()

    assert metrics["loss_cap_pct"] == 0.0
```

- [ ] Change `v2/ops_monitor.py` to import `DAILY_LOSS_CAP_ENABLED` and set:

```python
if DAILY_LOSS_CAP_ENABLED:
    daily_cap = effective_bankroll(mode="live") * DAILY_LOSS_CAP_PCT
    daily_loss = abs(min(m.get("daily_pnl_live", 0), 0))
    m["loss_cap_pct"] = (daily_loss / daily_cap * 100) if daily_cap > 0 else 0.0
else:
    m["loss_cap_pct"] = 0.0
```

- [ ] Remove or guard the `_THRESHOLDS["daily_loss_cap"]` entry so it cannot emit while disabled.

- [ ] Update `/api/risk` so the dashboard returns `daily_loss_cap = 0.0`, `daily_loss_cap_enabled = False`, and `pnl_pct_of_cap = 0.0` while disabled.

- [ ] Skip the `loss_cap_proximity` live-health check while the cap is disabled.

- [ ] Remove daily-loss cap wording from live-health `daily_pnl` details while the cap is disabled.

- [ ] Update the Daily P&L progress bar so disabled loss cap renders as zero utilization, shows a disabled label, and never divides by `daily_loss_cap = 0.0`.

- [ ] Add dashboard API/UI regression tests for a negative daily PnL case and disabled cap rendering.

- [ ] Run:

```bash
uv run pytest tests/test_ops_monitor.py tests/test_dashboard_dry_budget_origin.py -q --no-cov
```

Expected: pass.

## Task 4: Update Ops Docs

**Files:**
- Modify: `docs/OPS_COMMANDS.md`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/TODO.md`

- [ ] Update `docs/OPS_COMMANDS.md` current posture with:

```text
V2 daily loss cap is disabled for live data collection. Dashboard loss-cap utilization should be 0.0 by design. Review actual losses through PnL, PF, source, side, city, and concentration analytics.
```

- [ ] Update `/health` expected output to say daily loss cap is disabled and should not alert.

- [ ] Update `docs/RECURRING_ANALYTICS.md` rules with:

```text
During the live data collection window, V2 daily loss-cap blocking is disabled. Use recurring PnL/PF/concentration/source reports for review instead of a daily-loss hard stop.
```

- [ ] Add a `docs/TODO.md` follow-up:

```text
Design replacement drawdown/exposure control after enough clean D0/D1/D2 live data exists; do not re-enable the old daily-loss cap unchanged.
```

## Task 5: Verification, Review, Merge, Restart

**Files:**
- No direct code file changes unless review finds issues.

- [ ] Run focused tests:

```bash
uv run pytest tests/test_risk_gate.py tests/test_ops_monitor.py -q --no-cov
```

- [ ] Run smoke ops checks:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

- [ ] Run final review with two subagents:
  - Reviewer 1: spec compliance and live-risk scope.
  - Reviewer 2: code quality and regression risk.

- [ ] Apply valid review fixes using the receiving-code-review skill.

- [ ] Re-run focused tests after every fix.

- [ ] Commit:

```bash
git add v2/risk_gate.py v2/ops_monitor.py tests/test_risk_gate.py tests/test_ops_monitor.py docs/OPS_COMMANDS.md docs/RECURRING_ANALYTICS.md docs/TODO.md docs/superpowers/specs/2026-05-22-disable-v2-daily-loss-cap-design.md docs/superpowers/plans/2026-05-22-disable-v2-daily-loss-cap.md
git commit -m "Disable V2 daily loss cap"
```

- [ ] Merge to `main` after tests and reviews pass.

- [ ] Restart scheduler/v2.

- [ ] Confirm only one v2 process is running:

```bash
pgrep -fl 'v2\.main|scheduler\.py'
```

- [ ] Confirm dashboard/risk metrics show loss cap at zero:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.report_live_bankroll_state --hours 24 --json
```

## Self-Review Checklist

- [ ] V2 daily loss-cap blocker is disabled.
- [ ] Dashboard `loss_cap_pct` is `0.0`.
- [ ] No daily-loss-cap alert can fire while disabled.
- [ ] Daily PnL and recurring analytics remain intact.
- [ ] Other risk gates remain intact.
- [ ] `v2/mm_loop.py` and `v2/mm_config.py` are untouched.
- [ ] Tests cover the disabled behavior.
