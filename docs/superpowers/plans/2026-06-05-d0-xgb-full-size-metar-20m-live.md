# D0 XGB Full Size METAR 20m Live Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Increase D0 XGB live PnL by removing the global drawdown sizing throttle for clean D0 XGB and allowing only METAR observations from 15-20 minutes old to route live.

**Architecture:** Keep the D0 XGB strategy router, city/side budgets, min-share gate, duplicate gate, CLOB checks, NWS/Open-Meteo blocks, and IEM `<=15m` gate unchanged. Add a source-specific age limit helper in `v2/config.py`, pass a D0-only drawdown bypass flag into `_sizing_multiplier`, and extend recurring analytics so live reports prove the new posture.

**Tech Stack:** Python 3.12, SQLite, pytest, existing V2 trading engine modules, existing recurring analytics scripts.

---

## Current Evidence

- Clean `<=15m` D0 XGB resolved PF:
  - 7d PF `1.304`, PnL `+$1,728.60`, 1,209 settled.
  - 14d PF `1.126`, PnL `+$1,353.48`, 2,066 settled.
- METAR `15-20m` shadow resolved PF:
  - 7d PF `1.917`, PnL `+$2,337.67`, 424 settled.
  - 14d PF `1.792`, PnL `+$2,506.41`, 507 settled.
- IEM `15-20m` shadow resolved PF is weak:
  - 7d PF `0.603`.
  - 14d PF `0.894`.

## Files

- Modify: `v2/config.py`
  - Add `V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN`.
  - Add `d0_xgb_live_source_age_limit_min(source)`.
  - Update `live_d0_xgb_observed_source_reject_reason()` to use the source-specific age limit.
  - Add `V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE`.
- Modify: `v2/signal_engine.py`
  - Add an optional `_sizing_multiplier(..., ignore_drawdown_throttle=False)` flag.
  - Pass that flag only for live exact D0 XGB cycles.
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
  - Make shadow 30m candidate logic respect source-specific live limits.
  - Add source-age policy counters for `<=15m`, `metar_15_20m_live`, and remaining shadow bands.
- Modify: `docs/RECURRING_ANALYTICS.md`
  - Document the new full-size D0 XGB posture and METAR 15-20m pilot.
- Modify: `docs/OPS_COMMANDS.md`
  - Document how to check the live pilot after restart.
- Modify: `tests/test_v2_config.py`
  - Test METAR 15-20m allowed, METAR >20m rejected, IEM >15m rejected.
  - Test `V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE` default and env override.
- Modify: `tests/test_running_max_model.py`
  - Test D0 XGB can bypass drawdown throttle while OLS still obeys it.
- Modify: `tests/test_d0_xgb_running_max_metrics.py`
  - Test METAR 15-20m is counted as live-policy-eligible, not shadow.
  - Test IEM 15-20m remains shadow.

---

### Task 1: Source-Specific D0 XGB Live Age Policy

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_v2_config.py`

- [ ] **Step 1: Write failing config tests**

Add these tests near the existing D0 XGB config tests in `tests/test_v2_config.py`:

```python
def test_d0_xgb_metar_15_20m_live_source_age_policy(monkeypatch):
    monkeypatch.delenv("V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", raising=False)
    monkeypatch.delenv("V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN == pytest.approx(15.0)
    assert cfg.V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN == pytest.approx(20.0)
    assert cfg.d0_xgb_live_source_age_limit_min("metar") == pytest.approx(20.0)
    assert cfg.d0_xgb_live_source_age_limit_min("METAR") == pytest.approx(20.0)
    assert cfg.d0_xgb_live_source_age_limit_min("iem_asos") == pytest.approx(15.0)
    assert cfg.d0_xgb_live_source_age_limit_min("wu_intraday") == pytest.approx(15.0)

    assert cfg.live_d0_xgb_observed_source_reject_reason("metar", 19.9) is None
    assert cfg.live_d0_xgb_observed_source_reject_reason("metar", 20.0) is None
    assert (
        cfg.live_d0_xgb_observed_source_reject_reason("metar", 20.1)
        == cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        cfg.live_d0_xgb_observed_source_reject_reason("iem_asos", 15.1)
        == cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )


def test_d0_xgb_metar_live_source_age_policy_env_override(monkeypatch):
    monkeypatch.setenv("V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN", "12")
    monkeypatch.setenv("V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN", "18")

    cfg = _reload_v2_config()

    assert cfg.d0_xgb_live_source_age_limit_min("metar") == pytest.approx(18.0)
    assert cfg.d0_xgb_live_source_age_limit_min("iem_asos") == pytest.approx(12.0)
    assert cfg.live_d0_xgb_observed_source_reject_reason("metar", 18.0) is None
    assert (
        cfg.live_d0_xgb_observed_source_reject_reason("metar", 18.1)
        == cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
```

- [ ] **Step 2: Run failing config tests**

Run:

```bash
uv run python -m pytest tests/test_v2_config.py::test_d0_xgb_metar_15_20m_live_source_age_policy tests/test_v2_config.py::test_d0_xgb_metar_live_source_age_policy_env_override -q --no-cov
```

Expected: FAIL because `V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN` and `d0_xgb_live_source_age_limit_min` do not exist.

- [ ] **Step 3: Implement source-specific age limit**

In `v2/config.py`, after `V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN`, add:

```python
V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN = _env_float_strict(
    "V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN",
    20.0,
)
```

After `V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES`, add:

```python
def d0_xgb_live_source_age_limit_min(observed_max_source: str | None) -> float:
    source = normalize_observation_source(observed_max_source)
    if source == "metar":
        return V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN
    return V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN
```

In `live_d0_xgb_observed_source_reject_reason()`, replace:

```python
if age > V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
    return V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
```

with:

```python
if age > d0_xgb_live_source_age_limit_min(source):
    return V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
```

- [ ] **Step 4: Run config tests**

Run:

```bash
uv run python -m pytest tests/test_v2_config.py::test_d0_xgb_metar_15_20m_live_source_age_policy tests/test_v2_config.py::test_d0_xgb_metar_live_source_age_policy_env_override -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit Task 1**

Run:

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "feat: allow metar d0 xgb twenty minute source age"
```

---

### Task 2: D0 XGB Drawdown Throttle Bypass

**Files:**
- Modify: `v2/config.py`
- Modify: `v2/signal_engine.py`
- Test: `tests/test_v2_config.py`
- Test: `tests/test_running_max_model.py`

- [ ] **Step 1: Write failing config test**

Add this test near the D0 XGB config defaults in `tests/test_v2_config.py`:

```python
def test_d0_xgb_ignore_drawdown_throttle_default_and_override(monkeypatch):
    monkeypatch.delenv("V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE", raising=False)
    cfg = _reload_v2_config()
    assert cfg.V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE is True

    monkeypatch.setenv("V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE", "false")
    cfg = _reload_v2_config()
    assert cfg.V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE is False
```

- [ ] **Step 2: Write failing sizing tests**

Add these tests inside `TestSizingMultiplier` in `tests/test_running_max_model.py`:

```python
    def test_ols_still_obeys_drawdown_throttle(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        with patch("v2.bankroll.drawdown_multiplier", return_value=0.25):
            mult = _sizing_multiplier("Dallas", 24, "ols", "NO", None, None)

        assert mult == 0.25

    def test_d0_xgb_can_ignore_drawdown_throttle(self):
        from unittest.mock import patch

        from v2.signal_engine import _sizing_multiplier

        with patch("v2.bankroll.drawdown_multiplier", return_value=0.25):
            mult = _sizing_multiplier(
                "Dallas",
                0,
                "xgb",
                "NO",
                None,
                None,
                ignore_drawdown_throttle=True,
            )

        assert mult == 1.0
```

- [ ] **Step 3: Run failing tests**

Run:

```bash
uv run python -m pytest tests/test_v2_config.py::test_d0_xgb_ignore_drawdown_throttle_default_and_override tests/test_running_max_model.py::TestSizingMultiplier::test_ols_still_obeys_drawdown_throttle tests/test_running_max_model.py::TestSizingMultiplier::test_d0_xgb_can_ignore_drawdown_throttle -q --no-cov
```

Expected: FAIL because the config and keyword argument do not exist.

- [ ] **Step 4: Add D0 XGB drawdown bypass config**

In `v2/config.py`, after `V2_D0_XGB_LIVE_ENABLED`, add:

```python
V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE = _env_bool(
    "V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE",
    True,
)
```

- [ ] **Step 5: Add sizing multiplier flag**

In `v2/signal_engine.py`, change `_sizing_multiplier` signature from:

```python
def _sizing_multiplier(
    city: str,
    lead_hours: int,
    signal_source: str,
    side: str,
    xgb_bucket_prob: float | None,
    model_server=None,
) -> float:
```

to:

```python
def _sizing_multiplier(
    city: str,
    lead_hours: int,
    signal_source: str,
    side: str,
    xgb_bucket_prob: float | None,
    model_server=None,
    *,
    ignore_drawdown_throttle: bool = False,
) -> float:
```

Replace the drawdown block:

```python
try:
    from v2.bankroll import drawdown_multiplier

    mult *= drawdown_multiplier()
except Exception:
    pass
```

with:

```python
if not ignore_drawdown_throttle:
    try:
        from v2.bankroll import drawdown_multiplier

        mult *= drawdown_multiplier()
    except Exception:
        pass
```

- [ ] **Step 6: Pass the bypass flag only for live D0 XGB**

In `v2/signal_engine.py`, at the `_sizing_multiplier(...)` call near D0 sizing, replace:

```python
sizing_mult = _sizing_multiplier(
    city, lead_hours, signal_source, side, _xgb_bp, self.model_server
)
```

with:

```python
sizing_mult = _sizing_multiplier(
    city,
    lead_hours,
    signal_source,
    side,
    _xgb_bp,
    self.model_server,
    ignore_drawdown_throttle=(
        is_live
        and is_d0_xgb_live_cycle
        and v2cfg.V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE
    ),
)
```

- [ ] **Step 7: Run sizing tests**

Run:

```bash
uv run python -m pytest tests/test_v2_config.py::test_d0_xgb_ignore_drawdown_throttle_default_and_override tests/test_running_max_model.py::TestSizingMultiplier -q --no-cov
```

Expected: PASS.

- [ ] **Step 8: Commit Task 2**

Run:

```bash
git add v2/config.py v2/signal_engine.py tests/test_v2_config.py tests/test_running_max_model.py
git commit -m "feat: bypass drawdown throttle for d0 xgb live sizing"
```

---

### Task 3: D0 XGB Metrics for METAR 15-20m Pilot

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Test: `tests/test_d0_xgb_running_max_metrics.py`

- [ ] **Step 1: Write failing metrics test**

Update `test_report_counts_shadow_30m_source_age_candidates()` in `tests/test_d0_xgb_running_max_metrics.py` so the expected behavior is:

```python
assert report["summary"]["metar_15_20_live_policy_count"] == 2
assert report["summary"]["shadow_30m_candidate_count"] == 1
assert report["summary"]["shadow_30m_candidate_by_source"] == {"iem_asos": 1}
assert report["summary"]["source_age_policy_bucket_counts"]["metar_live_15_20m"] == 2
assert report["summary"]["source_age_policy_bucket_counts"]["shadow_20_30m"] == 1
```

Keep the existing fixture rows:
- rejected METAR age `20.0`
- rejected IEM age `25.0`
- acked METAR age `20.0`
- rejected METAR age `V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN`

The METAR rows at `20.0` should no longer count as 30m shadow. The IEM row at `25.0` should still count as 30m shadow.

- [ ] **Step 2: Run failing metrics test**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py::test_report_counts_shadow_30m_source_age_candidates -q --no-cov
```

Expected: FAIL because the metrics do not know the METAR-specific live age policy.

- [ ] **Step 3: Add source-age policy bucket helper**

In `scripts/report_d0_xgb_running_max_metrics.py`, after `_source_age_bucket`, add:

```python
def _source_age_policy_bucket(row: dict[str, Any]) -> str:
    source = normalize_observation_source(row.get("observed_max_source"))
    try:
        age = float(row.get("observed_max_age_min"))
    except (TypeError, ValueError):
        return "unknown"
    if not age >= 0:
        return "invalid"
    if source == "metar" and 15.0 < age <= v2cfg.V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN:
        return "metar_live_15_20m"
    if age <= v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return "fresh_le_15m"
    if age <= 30.0:
        return "shadow_20_30m"
    return "stale_gt_30m"
```

- [ ] **Step 4: Update shadow candidate logic**

In `_shadow_30m_candidate`, replace:

```python
return v2cfg.V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN < age <= 30.0
```

with:

```python
live_age_limit = v2cfg.d0_xgb_live_source_age_limit_min(source)
return live_age_limit < age <= 30.0
```

- [ ] **Step 5: Add report counters**

In `build_report_from_conn`, after `source_age_bucket_counts`, add:

```python
source_age_policy_bucket_counts = Counter(
    _source_age_policy_bucket(row) for row in rows
)
accepted_source_age_policy_bucket_counts = Counter(
    _source_age_policy_bucket(row)
    for row in rows
    if _accepted_by_policy(row)
)
metar_15_20_live_policy_count = sum(
    1
    for row in rows
    if normalize_observation_source(row.get("observed_max_source")) == "metar"
    and _source_age_policy_bucket(row) == "metar_live_15_20m"
)
accepted_metar_15_20_live_policy_count = sum(
    1
    for row in rows
    if _accepted_by_policy(row)
    and normalize_observation_source(row.get("observed_max_source")) == "metar"
    and _source_age_policy_bucket(row) == "metar_live_15_20m"
)
```

In the `summary` dict, add:

```python
"source_age_policy_bucket_counts": dict(source_age_policy_bucket_counts),
"accepted_source_age_policy_bucket_counts": dict(accepted_source_age_policy_bucket_counts),
"metar_15_20_live_policy_count": metar_15_20_live_policy_count,
"accepted_metar_15_20_live_policy_count": accepted_metar_15_20_live_policy_count,
```

- [ ] **Step 6: Run metrics test**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py::test_report_counts_shadow_30m_source_age_candidates -q --no-cov
```

Expected: PASS.

- [ ] **Step 7: Run full metrics tests**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 8: Commit Task 3**

Run:

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "feat: report d0 xgb metar twenty minute pilot"
```

---

### Task 4: Docs and Ops Commands

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Test: `tests/test_ops_skills_docs.py`

- [ ] **Step 1: Update recurring analytics docs**

In `docs/RECURRING_ANALYTICS.md`, update the `D0 XGB live PF-max review` row to say:

```markdown
PF >= 1.5, zero accepted NWS/Open-Meteo/unknown-source live D0 XGB, zero accepted non-METAR source age `>15m`, zero accepted METAR source age `>20m`, zero accepted `5-10%` edge D0 XGB, `below_min_shares_count == 0`, `accepted_below_min_share_count == 0`, source freshness healthy. Review `source_age_policy_bucket_counts`, `accepted_metar_15_20_live_policy_count`, and `shadow_30m_candidate_count`; live policy permits METAR `15-20m` only, while IEM/WU remain `<=15m`.
```

- [ ] **Step 2: Update ops commands docs**

In `docs/OPS_COMMANDS.md`, update the D0 source freshness / D0 XGB notes to include:

```markdown
| D0 XGB full-size METAR 20m pilot | Confirms current live posture after June 5 update | Use `d0_xgb_live_24h`; D0 XGB ignores only the global drawdown throttle, keeps router haircuts and budgets, permits METAR source age `<=20m`, keeps IEM/WU `<=15m`, and keeps NWS/Open-Meteo blocked |
```

- [ ] **Step 3: Run docs tests**

Run:

```bash
uv run python -m pytest tests/test_ops_skills_docs.py -q --no-cov
```

Expected: PASS. If a docs test expects exact text, update the assertion to check for `METAR` and `<=20m` in the relevant docs.

- [ ] **Step 4: Commit Task 4**

Run:

```bash
git add docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_ops_skills_docs.py
git commit -m "docs: document d0 xgb full size metar pilot"
```

---

### Task 5: Regression, E2E, and Live Verification

**Files:**
- No code files unless tests expose failures.

- [ ] **Step 1: Run targeted regression**

Run:

```bash
uv run python -m pytest \
  tests/test_v2_config.py \
  tests/test_running_max_model.py::TestSizingMultiplier \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_recurring_analytics.py \
  tests/test_ops_skills_docs.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 2: Run D0 XGB E2E tests**

Run:

```bash
uv run python -m pytest \
  tests/test_e2e_d0_xgb_running_max.py \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 3: Run recurring analytics smoke**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h --stamp smoke_full_size_metar_20m
uv run python -m scripts.run_recurring_analytics --name d0_source_freshness_2h --stamp smoke_full_size_metar_20m
```

Expected:
- `reports/recurring/daily/d0_xgb_live_24h/smoke_full_size_metar_20m.json` exists.
- D0 XGB report includes `source_age_policy_bucket_counts`.
- `accepted_metar_15_20_live_policy_count` exists.
- `shadow_30m_candidate_by_source` no longer counts METAR `15-20m` rows as shadow.

- [ ] **Step 4: Run `/health` and `/validate` equivalents**

Run:

```bash
uv run python -m scripts.health_check
uv run python -m scripts.validate_v2_execution
```

Expected:
- Health is GO or only known non-blocking warnings.
- Validate is PASS.
- No accepted NWS/Open-Meteo/unknown-source D0 XGB live orders.
- No accepted IEM/WU source age `>15m`.
- No accepted METAR source age `>20m`.

- [ ] **Step 5: Commit verification artifacts if docs or tests changed**

If tests or docs were updated during verification, run:

```bash
git add docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_ops_skills_docs.py
git commit -m "test: verify d0 xgb full size metar pilot"
```

If no files changed, skip the commit.

---

### Task 6: Merge, Push, Restart, and Post-Restart Checks

**Files:**
- No code files.

- [ ] **Step 1: Check git state**

Run:

```bash
git status --short
git log --oneline -5
```

Expected:
- Only intentional changes are committed.
- The unrelated untracked file `docs/superpowers/plans/2026-05-28-open-meteo-deprecation-value-audit.md` remains untouched unless the user separately asks to handle it.

- [ ] **Step 2: Merge and push**

If working on a feature branch or worktree, merge into main using the repo’s current workflow:

```bash
git checkout main
git pull --ff-only
git merge --ff-only fix-tp-price-bbo-fallback
git push origin main
```

If already on the deployment branch used by this repo, push that branch:

```bash
git push
```

Expected: push succeeds.

- [ ] **Step 3: Restart V2 scheduler/process**

Use the existing ops command documented in `docs/OPS_COMMANDS.md` for restarting V2. After restart, run:

```bash
pgrep -af "v2.main|scheduler|run_v2" || true
```

Expected:
- Exactly one V2 trading process.
- Exactly one scheduler process if scheduler is separate in this repo’s process model.

- [ ] **Step 4: Post-restart health**

Run:

```bash
uv run python -m scripts.health_check
uv run python -m scripts.validate_v2_execution
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h --stamp post_restart_full_size_metar_20m
```

Expected:
- `/health` GO.
- `/validate` PASS.
- `d0_xgb_live_24h` shows no accepted NWS/Open-Meteo/unknown.
- `accepted_source_age_policy_bucket_counts` can include `metar_live_15_20m`.
- `shadow_30m_candidate_count` remains analytics-only for rows beyond source-specific live limits.

---

## Self-Review

**Spec coverage:** This plan implements the approved design: full-size D0 XGB by bypassing only global drawdown throttle, METAR-only 15-20m live pilot, IEM still strict at 15m, NWS/Open-Meteo blocked, and recurring analytics proof.

**Red-flag scan:** No red-flag markers remain. Every task has concrete files, code snippets, commands, and expected outcomes.

**Type consistency:** New config names are consistent across tests, implementation, metrics, and docs:
- `V2_D0_XGB_IGNORE_DRAWDOWN_THROTTLE`
- `V2_D0_XGB_METAR_LIVE_MAX_SOURCE_AGE_MIN`
- `d0_xgb_live_source_age_limit_min()`
- `source_age_policy_bucket_counts`
- `accepted_metar_15_20_live_policy_count`
