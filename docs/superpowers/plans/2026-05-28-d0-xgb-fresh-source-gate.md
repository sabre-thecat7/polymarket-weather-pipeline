# D0 XGB Fresh Source Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep D0 XGB live while allowing live orders only from fresh WU intraday, IEM/ASOS, or METAR running-max evidence.

**Architecture:** Add a live-only D0 XGB observed-source gate in `v2/config.py` without changing the broader collector/source-selection threshold. OMS policy and revalidation already call the central live reject function, so the gate belongs there and should produce explicit reject reasons. Analytics then reports accepted fresh-source orders and source/age rejection categories clearly.

**Tech Stack:** Python, SQLite-backed V2 order store, existing `v2.config` policy helpers, existing OMS routing tests, pytest, recurring analytics scripts.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/config.py` | Define live D0 XGB allowed sources, live source-age threshold, explicit source/age reject constants, and the reject helper used by `live_d0_xgb_reject_reason()` |
| `tests/test_d0_xgb_running_max_policy.py` | Regression coverage for accepted fresh sources, disallowed sources, invalid/stale age, OMS rejection persistence, and revalidation cancellation |
| `scripts/report_d0_xgb_running_max_metrics.py` | Add source-age bucket summaries and specific reject counters for accepted/rejected live D0 XGB rows |
| `tests/test_d0_xgb_running_max_metrics.py` | Regression coverage for new report fields and reject counts |
| `docs/RECURRING_ANALYTICS.md` | Document that live D0 XGB source freshness is `<=15m` and only WU/IEM/METAR route |
| `docs/OPS_COMMANDS.md` | Update source posture summary so operators do not confuse NWS latest with WU intraday |

## Guardrails

- Do not disable `V2_D0_XGB_LIVE_ENABLED`.
- Do not change D0 XGB budgets, city list, TP behavior, wallet-pattern mode, or edge gates.
- Do not force-close existing positions.
- Do not change `V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN`; it is used by source selection/collector paths and should remain broader than the live routing gate.
- Do not remove NWS or Open-Meteo from collection, shadow, or analytics.

---

### Task 1: Add Failing Policy Tests For Fresh Source Gate

**Files:**
- Modify: `tests/test_d0_xgb_running_max_policy.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Update the D0 signal fixture to use a fresh default age**

In `tests/test_d0_xgb_running_max_policy.py`, change both helper defaults that currently use `observed_max_age_min=20` to `10`.

```python
params = {
    "city": "NYC",
    "lead_hours": 0,
    "side": "YES",
    "price": 0.20,
    "edge": 0.10,
    "signal_source": "xgb",
    "variant": "xgb_base",
    "observed_max_source": "metar",
    "observed_max_age_min": 10,
}
```

For `d0_signal()`, use:

```python
"observed_max_source": "metar",
"observed_max_age_min": 10,
```

- [ ] **Step 2: Replace broad stale-source tests with explicit reason tests**

Replace `test_d0_xgb_requires_fresh_observation_source` with:

```python
def test_d0_xgb_requires_known_allowed_fresh_observation_source():
    assert (
        reject_reason(observed_max_source=None)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="")
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="bad_source")
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_UNKNOWN_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="nws_latest", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="nws", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="open_meteo", observed_max_age_min=5)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
```

Add this test after it:

```python
def test_d0_xgb_requires_observation_age_at_or_below_live_limit():
    assert reject_reason(observed_max_source="wu_intraday", observed_max_age_min=15.0) is None
    assert reject_reason(observed_max_source="iem_asos", observed_max_age_min=15.0) is None
    assert reject_reason(observed_max_source="metar", observed_max_age_min=15.0) is None
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=15.1)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=None)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=math.nan)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="metar", observed_max_age_min=-0.1)
        == v2cfg.V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    )
```

- [ ] **Step 3: Update Open-Meteo block test expectation**

Change `test_d0_xgb_blocks_open_meteo_live_source_by_default` to assert the new explicit Open-Meteo reason:

```python
assert (
    reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=10)
    == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
)
assert (
    reject_reason(observed_max_source="open_meteo", observed_max_age_min=10)
    == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
)
assert (
    reject_reason(observed_max_source="current", observed_max_age_min=10)
    == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
)
```

- [ ] **Step 4: Update the old “block disabled” test to preserve source-quality but not live routing**

Replace `test_d0_xgb_can_keep_open_meteo_shadow_quality_when_live_block_disabled` with:

```python
def test_d0_xgb_keeps_reduced_source_quality_for_shadow_but_not_live_routing(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", False)

    assert v2cfg.d0_xgb_source_quality("open_meteo_proxy", 10) == "reduced"
    assert v2cfg.d0_xgb_source_quality("nws_latest", 10) == "reduced"
    assert (
        reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="nws_latest", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    )
```

- [ ] **Step 5: Update OMS policy rejection tests**

In `test_oms_live_policy_keeps_d0_xgb_specific_reject_reasons`, change the stale assertion to:

```python
assert (
    oms._live_buy_policy_reject_reason(d0_signal(observed_max_age_min=999))
    == v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON
)
```

In `test_oms_persists_d0_xgb_policy_rejection_with_strategy_tag`, change the reject assertion to:

```python
assert (
    inserted["reject_reason"]
    == v2cfg.V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON
)
```

In the revalidation source-stale test, change:

```python
assert cancelled == [v2cfg.V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON]
```

- [ ] **Step 6: Run policy tests and verify they fail before implementation**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q --no-cov
```

Expected: FAIL with missing constants such as `V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON`.

---

### Task 2: Implement Live Source Gate And Explicit Reject Reasons

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Add live source gate constants**

In `v2/config.py`, directly after `V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN`, add:

```python
V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN = _env_float_strict(
    "V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN",
    15.0,
)
V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES = frozenset(
    {"wu_intraday", "iem_asos", "metar"}
)
```

- [ ] **Step 2: Add explicit reject reason constants**

In `v2/config.py`, directly after `V2_D0_XGB_SOURCE_STALE_REJECT_REASON`, add:

```python
V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON = "d0_xgb_observed_source_missing"
V2_D0_XGB_OBSERVED_SOURCE_UNKNOWN_REJECT_REASON = "d0_xgb_observed_source_unknown"
V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON = (
    "d0_xgb_observed_source_disallowed_nws"
)
V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON = (
    "d0_xgb_observed_source_disallowed_open_meteo"
)
V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_REJECT_REASON = (
    "d0_xgb_observed_source_disallowed"
)
V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON = "d0_xgb_observed_age_invalid"
V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON = "d0_xgb_observed_age_stale_gt_15m"
```

Keep `V2_D0_XGB_SOURCE_STALE_REJECT_REASON` for backward-compatible reports that still contain historical rows.

- [ ] **Step 3: Add a live observed-source reject helper**

In `v2/config.py`, after `d0_xgb_source_quality()`, add:

```python
def live_d0_xgb_observed_source_reject_reason(
    observed_max_source: str | None,
    observed_max_age_min: float | None,
) -> str | None:
    raw_source = str(observed_max_source or "").strip()
    if not raw_source:
        return V2_D0_XGB_OBSERVED_SOURCE_MISSING_REJECT_REASON

    source = normalize_observation_source(raw_source)
    if source is None:
        return V2_D0_XGB_OBSERVED_SOURCE_UNKNOWN_REJECT_REASON
    if source == "nws_latest":
        return V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_NWS_REJECT_REASON
    if source == "open_meteo_proxy":
        return V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_OPEN_METEO_REJECT_REASON
    if source not in V2_D0_XGB_LIVE_ALLOWED_OBSERVED_SOURCES:
        return V2_D0_XGB_OBSERVED_SOURCE_DISALLOWED_REJECT_REASON

    try:
        age = float(observed_max_age_min)
    except (TypeError, ValueError):
        return V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    if not math.isfinite(age) or age < 0:
        return V2_D0_XGB_OBSERVED_AGE_INVALID_REJECT_REASON
    if age > V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN:
        return V2_D0_XGB_OBSERVED_AGE_STALE_REJECT_REASON

    return None
```

- [ ] **Step 4: Use the helper in live D0 XGB policy**

In `live_d0_xgb_reject_reason()`, replace:

```python
source_name = normalize_observation_source(observed_max_source)
if V2_D0_XGB_BLOCK_OPEN_METEO_LIVE and source_name == "open_meteo_proxy":
    return V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON
if d0_xgb_source_quality(observed_max_source, observed_max_age_min) == "blocked":
    return V2_D0_XGB_SOURCE_STALE_REJECT_REASON
```

with:

```python
source_reject = live_d0_xgb_observed_source_reject_reason(
    observed_max_source,
    observed_max_age_min,
)
if source_reject is not None:
    return source_reject
```

This applies the same source/freshness policy to initial orders and OMS revalidation because both paths already call `live_d0_xgb_reject_reason()`.

- [ ] **Step 5: Run policy tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit Task 2**

Run:

```bash
git add v2/config.py tests/test_d0_xgb_running_max_policy.py
git commit -m "Harden D0 XGB live source freshness gate"
```

---

### Task 3: Add Source-Age Buckets To D0 XGB Metrics

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Modify: `tests/test_d0_xgb_running_max_metrics.py`
- Test: `tests/test_d0_xgb_running_max_metrics.py`

- [ ] **Step 1: Add failing report test**

In `tests/test_d0_xgb_running_max_metrics.py`, add a test near the existing summary tests:

```python
def test_report_summarizes_source_age_buckets_and_new_source_rejects(tmp_path):
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            mode TEXT,
            status TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            edge REAL,
            size_usd REAL,
            shares REAL,
            realized_pnl REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            variant TEXT,
            execution_algo TEXT,
            terminal_reason TEXT,
            reject_reason TEXT,
            observed_max_source TEXT,
            observed_max_age_min REAL
        )
        """
    )
    rows = [
        (
            1,
            "2026-05-28T12:00:00+00:00",
            "live",
            "acked",
            "NYC",
            "2026-05-28",
            "70-71",
            "NO",
            0.25,
            -0.12,
            25.0,
            100.0,
            0.0,
            0,
            "xgb",
            "xgb_base",
            "d0_xgb_running_max_limit_escalation",
            None,
            None,
            "metar",
            14.9,
        ),
        (
            2,
            "2026-05-28T12:01:00+00:00",
            "live",
            "rejected",
            "NYC",
            "2026-05-28",
            "72-73",
            "NO",
            0.25,
            -0.12,
            25.0,
            100.0,
            0.0,
            0,
            "xgb",
            "xgb_base",
            "d0_xgb_running_max_limit_escalation",
            None,
            "d0_xgb_observed_source_disallowed_nws",
            "nws_latest",
            5.0,
        ),
        (
            3,
            "2026-05-28T12:02:00+00:00",
            "live",
            "rejected",
            "NYC",
            "2026-05-28",
            "74-75",
            "NO",
            0.25,
            -0.12,
            25.0,
            100.0,
            0.0,
            0,
            "xgb",
            "xgb_base",
            "d0_xgb_running_max_limit_escalation",
            None,
            "d0_xgb_observed_age_stale_gt_15m",
            "metar",
            15.1,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO v2_orders (
            id, created_at, mode, status, city, market_date, bucket, side, price,
            edge, size_usd, shares, realized_pnl, lead_hours, signal_source, variant,
            execution_algo, terminal_reason, reject_reason, observed_max_source,
            observed_max_age_min
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()

    report = build_report(db_path=db_path, mode="live", hours=24, now="2026-05-28T13:00:00+00:00")

    assert report["summary"]["source_age_bucket_counts"]["fresh_le_15m"] == 2
    assert report["summary"]["source_age_bucket_counts"]["stale_gt_15m"] == 1
    assert report["summary"]["accepted_source_age_bucket_counts"] == {"fresh_le_15m": 1}
    assert report["summary"]["fresh_allowed_source_accepted_count"] == 1
    assert report["summary"]["disallowed_source_reject_count"] == 1
    assert report["summary"]["stale_source_reject_count"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py::test_report_summarizes_source_age_buckets_and_new_source_rejects -q --no-cov
```

Expected: FAIL because `source_age_bucket_counts` does not exist.

- [ ] **Step 3: Add age-bucket helper and reject sets**

In `scripts/report_d0_xgb_running_max_metrics.py`, after `OPEN_METEO_SOURCES`, add:

```python
FRESH_ALLOWED_SOURCES = frozenset({"wu_intraday", "iem_asos", "metar"})
DISALLOWED_SOURCE_REJECT_REASONS = frozenset(
    {
        "d0_xgb_observed_source_disallowed_nws",
        "d0_xgb_observed_source_disallowed_open_meteo",
        "d0_xgb_observed_source_disallowed",
        "d0_xgb_observed_source_unknown",
        "d0_xgb_observed_source_missing",
        "d0_xgb_open_meteo_live_block",
    }
)
STALE_SOURCE_REJECT_REASONS = frozenset(
    {
        "d0_xgb_observed_age_stale_gt_15m",
        "d0_xgb_observed_age_invalid",
        "d0_xgb_running_max_source_stale",
    }
)
```

After `_edge_bucket()`, add:

```python
def _source_age_bucket(value: Any) -> str:
    try:
        age = float(value)
    except (TypeError, ValueError):
        return "unknown"
    if not age >= 0:
        return "invalid"
    if age <= 15.0:
        return "fresh_le_15m"
    return "stale_gt_15m"
```

- [ ] **Step 4: Add summary counters**

In `build_report()`, after existing `source_counts` and `reject_reason_counts` are built, add:

```python
    source_age_bucket_counts = Counter(
        _source_age_bucket(row.get("observed_max_age_min")) for row in rows
    )
    accepted_source_age_bucket_counts = Counter(
        _source_age_bucket(row.get("observed_max_age_min"))
        for row in rows
        if _accepted_by_policy(row)
    )
    fresh_allowed_source_accepted_count = sum(
        1
        for row in rows
        if _accepted_by_policy(row)
        and str(row.get("observed_max_source") or "").strip().lower()
        in FRESH_ALLOWED_SOURCES
        and _source_age_bucket(row.get("observed_max_age_min")) == "fresh_le_15m"
    )
    disallowed_source_reject_count = sum(
        reject_reason_counts.get(reason, 0) for reason in DISALLOWED_SOURCE_REJECT_REASONS
    )
    stale_source_reject_count = sum(
        reject_reason_counts.get(reason, 0) for reason in STALE_SOURCE_REJECT_REASONS
    )
```

In the returned summary dict, add:

```python
        "source_age_bucket_counts": dict(source_age_bucket_counts),
        "accepted_source_age_bucket_counts": dict(accepted_source_age_bucket_counts),
        "fresh_allowed_source_accepted_count": fresh_allowed_source_accepted_count,
        "disallowed_source_reject_count": disallowed_source_reject_count,
        "stale_source_reject_count": stale_source_reject_count,
```

- [ ] **Step 5: Run D0 XGB metrics tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit Task 3**

Run:

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "Report D0 XGB source freshness buckets"
```

---

### Task 4: Update Recurring Analytics And Ops Docs

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Test: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Update recurring analytics source rule text**

In `docs/RECURRING_ANALYTICS.md`, update the `D0 XGB live PF-max review` green/action text to include:

```markdown
zero accepted NWS/Open-Meteo/unknown-source live D0 XGB, zero accepted source age `>15m`
```

Replace the D0 source posture rule with:

```markdown
- D0 running-max live routing posture: D0 XGB remains live, but live BUYs require `observed_max_source` in `wu_intraday`, `iem_asos`, or `metar`, and `observed_max_age_min <= 15.0`. NWS latest and Open-Meteo proxy remain shadow/analytics only.
```

- [ ] **Step 2: Update ops source recommendation**

In `docs/OPS_COMMANDS.md`, replace the source recommendation row text with:

```markdown
| Source recommendation | Live D0 XGB should use only fresh observed running-max evidence | WU intraday if fresh and wired, otherwise IEM/ASOS, then METAR. Live D0 XGB should reject NWS latest, Open-Meteo proxy, unknown source, missing source, and source age `>15m`; keep blocked sources in analytics/shadow. |
```

- [ ] **Step 3: Run recurring analytics tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 4: Commit Task 4**

Run:

```bash
git add docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md
git commit -m "Document D0 XGB fresh source routing gate"
```

---

### Task 5: Verification And Live Readiness Checks

**Files:**
- No code file changes expected.
- Verify: policy, metrics, recurring analytics, health, validate.

- [ ] **Step 1: Run focused regression tests**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_recurring_analytics.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 2: Run broader V2 regression tests that touch D0 order health**

Run:

```bash
uv run pytest \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  tests/test_live_bankroll_state_report.py \
  tests/test_d0_shadow_store.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 3: Run D0 XGB report smoke test**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
```

Expected: JSON output includes:

```json
"source_age_bucket_counts"
"accepted_source_age_bucket_counts"
"fresh_allowed_source_accepted_count"
"disallowed_source_reject_count"
"stale_source_reject_count"
```

- [ ] **Step 4: Run recurring analytics smoke test**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
```

Expected: report is written under `reports/recurring/daily/d0_xgb_live_24h/` and latest pointer updates under `reports/recurring/latest/`.

- [ ] **Step 5: Run ops checks**

Run:

```bash
uv run python -m scripts.health_check
uv run python -m scripts.validate
```

Expected: no new D0 XGB source-gate errors; any existing unrelated warnings are recorded in the final summary.

- [ ] **Step 6: Final git status**

Run:

```bash
git status --short --branch
```

Expected: clean branch after commits.

---

## Implementation Notes

- Keep the old `d0_xgb_running_max_source_stale` reason in reports because historical rows already use it.
- The live gate should run before edge-bucket/tier-specific D0 XGB blocks. This makes source/age failures obvious instead of hiding behind later gates.
- The `V2_D0_XGB_BLOCK_OPEN_METEO_LIVE` env var can remain for backward compatibility, but the new live allowlist should reject Open-Meteo even if that env var is set false.
- `d0_xgb_source_quality()` should continue to return `reduced` for NWS/Open-Meteo so research and sizing tests can still represent non-live source quality. Live routing uses the stricter helper.

## Self-Review Checklist

| Requirement | Covered By |
|---|---|
| Keep D0 XGB live | Task 2 does not touch `V2_D0_XGB_LIVE_ENABLED`; guardrails state this explicitly |
| Allow only WU/IEM/METAR live | Task 2 live allowed-source constant and helper |
| Require source age `<=15m` | Task 2 `V2_D0_XGB_LIVE_MAX_SOURCE_AGE_MIN` and helper |
| Explicit reject reasons | Task 1 tests and Task 2 constants/helper |
| Dashboard/analytics source-age visibility | Task 3 metrics summary counters |
| Recurring analytics docs | Task 4 |
| Revalidation does not bypass gate | Task 1 updates revalidation test; Task 2 central helper stays in `live_d0_xgb_reject_reason()` |
| Regression/e2e smoke | Task 5 |
