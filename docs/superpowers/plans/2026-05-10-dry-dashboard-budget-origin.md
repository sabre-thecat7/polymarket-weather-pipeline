# Dry Dashboard Budget And Origin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Correct dry-run dashboard visibility so open positions show how they were opened, budget metrics count only open BUY exposure, and rejection reasons are visible by lead/source.

**Architecture:** Keep OMS position exit semantics unchanged: `v2_positions.exit_strategy` remains trailing/exit behavior, while the dashboard derives a separate `entry_strategy` from order metadata. Fix dashboard API budget queries to count only active BUY orders and split D0/D1/D2 explicitly, then render those fields in the static dashboard.

**Tech Stack:** Python 3, FastAPI endpoint functions in `dashboard_v2_api.py`, SQLite, pytest, static HTML/JavaScript in `static/dashboard.html`.

---

## File Structure

- Modify `dashboard_v2_api.py`
  - Add small helpers for lead labels, entry strategy labels, BUY-order filters, and rejection summaries.
  - Update `/api/positions` to expose `entry_strategy` and correct D2 lead labels.
  - Update `/api/risk` and `_region_budget_data()` so deployed/budget metrics exclude `SELL` orders and split D0/D1/D2.
- Modify `static/dashboard.html`
  - Rename the open-position source column to `Entry`.
  - Render `RUNNING MAX` distinctly when a future dry position has `signal_source='running_max'`.
  - Add D0/D1/D2 deployed and rejection-reason rows in the risk panel.
- Create `tests/test_dashboard_dry_budget_origin.py`
  - Regression tests for budget metrics excluding `SELL/tp_exit`.
  - Regression tests for D2 lead labeling and entry strategy.
  - Static smoke tests for dashboard labels.
- Modify `tests/test_story18_diagnostics.py`
  - Extend the existing positions endpoint fixture to include the `execution_algo` column if the endpoint query reads it.

---

### Task 1: Backend Budget Regression Tests

**Files:**
- Create: `tests/test_dashboard_dry_budget_origin.py`
- Modify: none
- Test: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Write failing tests for dry budget exposure**

Create `tests/test_dashboard_dry_budget_origin.py` with this content:

```python
import asyncio
import sqlite3
from datetime import datetime, timezone
from unittest.mock import patch


def _run(coro):
    return asyncio.run(coro)


def _create_dashboard_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            status TEXT,
            size_usd REAL,
            lead_hours INTEGER,
            mode TEXT,
            signal_source TEXT,
            reject_reason TEXT,
            order_action TEXT,
            ts TEXT,
            created_at TEXT,
            execution_algo TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            shares REAL,
            cost_basis REAL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            pnl REAL,
            status TEXT,
            mode TEXT,
            exit_ts TEXT,
            market_date_extra TEXT
        )"""
    )
    conn.commit()


def _connect(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _insert_open_buy(
    conn: sqlite3.Connection,
    *,
    order_id: int,
    position_id: int,
    city: str,
    lead_hours: int,
    cost: float,
    source: str = "ols",
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, status, size_usd, lead_hours, mode,
            signal_source, order_action, ts, created_at
        ) VALUES (?, ?, '2026-05-12', '80-81', 'YES', 'filled', ?, ?, 'dry', ?, 'BUY', ?, ?)""",
        [order_id, city, cost, lead_hours, source, now, now],
    )
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            tp_activated, trail_peak, pnl, status, mode, exit_ts
        ) VALUES (?, ?, ?, '2026-05-12', '80-81', 'YES', 0.2, ?, ?, 'yes_lotto',
                  3.0, 0.15, 0.75, 0, 0.2, 0, 'open', 'dry', NULL)""",
        [position_id, order_id, city, cost / 0.2, cost],
    )


def test_risk_budget_excludes_sell_exits_and_splits_d0_d1_d2(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)

    _insert_open_buy(conn, order_id=1, position_id=101, city="Austin", lead_hours=5, cost=20.0)
    _insert_open_buy(conn, order_id=2, position_id=102, city="Seattle", lead_hours=18, cost=30.0)
    _insert_open_buy(conn, order_id=3, position_id=103, city="Warsaw", lead_hours=36, cost=40.0)

    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, status, size_usd, lead_hours, mode,
            signal_source, order_action, ts, created_at
        ) VALUES (4, 'Seattle', '2026-05-12', '80-81', 'YES', 'filled', 999.0,
                  NULL, 'dry', 'tp_exit', 'SELL', ?, ?)""",
        [now, now],
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, status, size_usd, lead_hours, mode,
            signal_source, reject_reason, order_action, ts, created_at
        ) VALUES
          (5, 'Austin', '2026-05-12', '80-81', 'YES', 'rejected', 10.0, 5,
           'dry', 'ols', 'duplicate_order_exists', 'BUY', ?, ?),
          (6, 'Warsaw', '2026-05-12', '80-81', 'NO', 'rejected', 11.0, 36,
           'dry', 'ols', 'below_min_shares', 'BUY', ?, ?)""",
        [now, now, now, now],
    )
    conn.commit()
    conn.close()

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("v2.bankroll.effective_bankroll", return_value=1000.0),
    ):
        payload = _run(dashboard_v2_api.risk(mode="dry"))

    assert payload["deployed"] == 90.0
    assert payload["deployed_d0"] == 20.0
    assert payload["deployed_d1"] == 30.0
    assert payload["deployed_d2"] == 40.0
    assert payload["positions_d0"] == 1
    assert payload["positions_d1"] == 1
    assert payload["positions_d2"] == 1
    assert payload["rejections_today"] == 2
    assert payload["reject_reasons_today"] == [
        {"reason": "below_min_shares", "count": 1, "size_usd": 11.0},
        {"reason": "duplicate_order_exists", "count": 1, "size_usd": 10.0},
    ]
    assert payload["rejects_by_lead_today"] == [
        {"lead": "D-0", "reason": "duplicate_order_exists", "count": 1, "size_usd": 10.0},
        {"lead": "D-2", "reason": "below_min_shares", "count": 1, "size_usd": 11.0},
    ]
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py::test_risk_budget_excludes_sell_exits_and_splits_d0_d1_d2 -q
```

Expected: FAIL because `/api/risk` does not return `deployed_d2`, `positions_d2`, `reject_reasons_today`, or `rejects_by_lead_today`, and current deployed logic can include exit SELL orders.

---

### Task 2: Backend Budget Implementation

**Files:**
- Modify: `dashboard_v2_api.py`
- Test: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Add lead and BUY-order helpers**

In `dashboard_v2_api.py`, after `_epoch()`, add:

```python
def _buy_order_filter(alias: str = "o") -> str:
    return f"COALESCE({alias}.order_action, 'BUY') = 'BUY'"


def _lead_bucket_sql(alias: str = "o") -> str:
    return (
        f"CASE "
        f"WHEN {alias}.lead_hours IS NULL THEN 'unknown' "
        f"WHEN {alias}.lead_hours < 12 THEN 'D-0' "
        f"WHEN {alias}.lead_hours BETWEEN 12 AND 24 THEN 'D-1' "
        f"WHEN {alias}.lead_hours > 24 AND {alias}.lead_hours <= 48 THEN 'D-2' "
        f"ELSE 'other' END"
    )


def _lead_label(lead_hours) -> str:
    try:
        lead = int(lead_hours)
    except (TypeError, ValueError):
        return "unknown"
    if lead < 12:
        return "D-0"
    if 12 <= lead <= 24:
        return "D-1"
    if 24 < lead <= 48:
        return "D-2"
    return f"{lead}h"
```

- [ ] **Step 2: Update `_region_budget_data()` to filter BUY orders and split D2**

Replace the body of `_region_budget_data()` with logic that:

```python
buy_filter = _buy_order_filter("o")
```

and applies this condition to all deployed queries:

```sql
AND COALESCE(o.order_action, 'BUY') = 'BUY'
```

Replace `_dep_region_lead(is_us: bool, d0: bool)` with:

```python
def _dep_region_lead(is_us: bool, lead_where: str) -> tuple[int, float]:
    op = "IN" if is_us else "NOT IN"
    row = conn.execute(
        f"""SELECT COUNT(*), COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
        LEFT JOIN v2_positions p ON p.order_id = o.id
        WHERE o.status = 'filled' AND o.mode = ?
        AND {buy_filter}
        AND {lead_where}
        AND o.city {op} ({",".join("?" for _ in _US_CITIES)})
        AND (p.status IS NULL OR p.status = 'open')""",
        [mode, *_US_CITIES],
    ).fetchone()
    return row[0], round(row[1], 2)
```

Call it with:

```python
us_d0_pos, us_d0_dep = _dep_region_lead(True, "o.lead_hours < 12")
us_d1_pos, us_d1_dep = _dep_region_lead(True, "o.lead_hours >= 12 AND o.lead_hours <= 24")
us_d2_pos, us_d2_dep = _dep_region_lead(True, "o.lead_hours > 24 AND o.lead_hours <= 48")
intl_d0_pos, intl_d0_dep = _dep_region_lead(False, "o.lead_hours < 12")
intl_d1_pos, intl_d1_dep = _dep_region_lead(False, "o.lead_hours >= 12 AND o.lead_hours <= 24")
intl_d2_pos, intl_d2_dep = _dep_region_lead(False, "o.lead_hours > 24 AND o.lead_hours <= 48")
```

Return new keys:

```python
"us_d2_budget": 0.0,
"us_d2_deployed": us_d2_dep,
"us_d2_pos": us_d2_pos,
"us_d2_pct": 0,
"intl_d2_budget": 0.0,
"intl_d2_deployed": intl_d2_dep,
"intl_d2_pos": intl_d2_pos,
"intl_d2_pct": 0,
```

- [ ] **Step 3: Update `/api/risk` aggregate deployed fields**

In the `risk()` return payload:

1. Change `deployed_d1` query to:

```sql
WHERE o.status = 'filled' AND o.mode = ? AND o.lead_hours >= 12 AND o.lead_hours <= 24
AND COALESCE(o.order_action, 'BUY') = 'BUY'
AND (p.status IS NULL OR p.status = 'open')
```

2. Add `deployed_d2`:

```python
"deployed_d2": round(
    conn.execute(
        """SELECT COALESCE(SUM(o.size_usd), 0) FROM v2_orders o
        LEFT JOIN v2_positions p ON p.order_id = o.id
        WHERE o.status = 'filled' AND o.mode = ? AND o.lead_hours > 24
        AND o.lead_hours <= 48
        AND COALESCE(o.order_action, 'BUY') = 'BUY'
        AND (p.status IS NULL OR p.status = 'open')""",
        [mode],
    ).fetchone()[0],
    2,
),
```

3. Add `budget_d2`:

```python
"budget_d2": 0.0,
```

4. Change `positions_d1` query to `lead_hours >= 12 AND lead_hours <= 24`.

5. Add `positions_d2`:

```python
"positions_d2": conn.execute(
    """SELECT COUNT(*) FROM v2_orders o
    LEFT JOIN v2_positions p ON p.order_id = o.id
    WHERE o.status IN ('filled','new','sent','acked','partial') AND o.mode = ?
    AND o.lead_hours > 24 AND o.lead_hours <= 48
    AND COALESCE(o.order_action, 'BUY') = 'BUY'
    AND (p.status IS NULL OR p.status = 'open')""",
    [mode],
).fetchone()[0],
"max_positions_d2": 170,
```

- [ ] **Step 4: Add rejection summaries to `/api/risk`**

Before the return dict in `risk()`, add:

```python
reject_reasons_today = [
    {
        "reason": row["reason"] or "unknown",
        "count": int(row["count"]),
        "size_usd": round(float(row["size_usd"] or 0.0), 2),
    }
    for row in conn.execute(
        """SELECT reject_reason AS reason, COUNT(*) AS count, COALESCE(SUM(size_usd), 0) AS size_usd
        FROM v2_orders
        WHERE status = 'rejected' AND mode = ? AND DATE(ts) = ?
        GROUP BY reject_reason
        ORDER BY count DESC, reason ASC
        LIMIT 5""",
        [mode, today],
    ).fetchall()
]

lead_expr = _lead_bucket_sql("o")
rejects_by_lead_today = [
    {
        "lead": row["lead"] or "unknown",
        "reason": row["reason"] or "unknown",
        "count": int(row["count"]),
        "size_usd": round(float(row["size_usd"] or 0.0), 2),
    }
    for row in conn.execute(
        f"""SELECT {lead_expr} AS lead, reject_reason AS reason,
                  COUNT(*) AS count, COALESCE(SUM(size_usd), 0) AS size_usd
        FROM v2_orders o
        WHERE o.status = 'rejected' AND o.mode = ? AND DATE(o.ts) = ?
        GROUP BY lead, reject_reason
        ORDER BY lead ASC, count DESC, reason ASC
        LIMIT 8""",
        [mode, today],
    ).fetchall()
]
```

Add both lists to the return dict:

```python
"reject_reasons_today": reject_reasons_today,
"rejects_by_lead_today": rejects_by_lead_today,
```

- [ ] **Step 5: Run backend budget test**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py::test_risk_budget_excludes_sell_exits_and_splits_d0_d1_d2 -q
```

Expected: PASS.

---

### Task 3: Position Entry Strategy API Tests And Implementation

**Files:**
- Modify: `tests/test_dashboard_dry_budget_origin.py`
- Modify: `dashboard_v2_api.py`
- Modify: `tests/test_story18_diagnostics.py`
- Test: `tests/test_dashboard_dry_budget_origin.py`, `tests/test_story18_diagnostics.py::test_positions_exposes_tp_note_fields_for_open_positions`

- [ ] **Step 1: Add failing position entry tests**

Append this test to `tests/test_dashboard_dry_budget_origin.py`:

```python
def test_positions_expose_entry_strategy_without_overwriting_exit_strategy(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _insert_open_buy(
        conn,
        order_id=10,
        position_id=110,
        city="Austin",
        lead_hours=5,
        cost=25.0,
        source="running_max",
    )
    _insert_open_buy(
        conn,
        order_id=11,
        position_id=111,
        city="Warsaw",
        lead_hours=36,
        cost=40.0,
        source="ols",
    )
    conn.commit()
    conn.close()

    class RedisStub:
        def hgetall(self, _key):
            return {}

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=RedisStub()),
    ):
        payload = _run(dashboard_v2_api.positions(mode="dry"))

    rows = {row["id"]: row for row in payload["positions"]}
    assert rows[110]["entry_strategy"] == "running_max"
    assert rows[110]["signal_source"] == "running_max"
    assert rows[110]["exit_strategy"] == "yes_lotto"
    assert rows[110]["lead"] == "D-0"
    assert rows[111]["entry_strategy"] == "ols"
    assert rows[111]["lead"] == "D-2"
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py::test_positions_expose_entry_strategy_without_overwriting_exit_strategy -q
```

Expected: FAIL because `/api/positions` does not return `entry_strategy` and labels every non-D0 lead as D1.

- [ ] **Step 3: Add entry strategy helper**

In `dashboard_v2_api.py`, near `_lead_label()`, add:

```python
def _entry_strategy(signal_source: str | None, execution_algo: str | None) -> str:
    source = (signal_source or "ols").strip().lower()
    algo = (execution_algo or "").strip().lower()
    if source in {"running_max", "d0_running_max", "d0_shadow", "d0_shadow_running_max"}:
        return "running_max"
    if algo == getattr(v2cfg, "V2_NO_EMPTY_BOOK_PASSIVE_ALGO_NAME", ""):
        return "passive_no_empty_book"
    return source or "ols"
```

- [ ] **Step 4: Update `/api/positions` query and payload**

Change the SELECT list from:

```sql
o.lead_hours, o.signal_source
```

to:

```sql
o.lead_hours, o.signal_source, o.execution_algo
```

Change:

```python
lead = "D-0" if (pos["lead_hours"] or 0) < 12 else "D-1"
```

to:

```python
lead = _lead_label(pos["lead_hours"])
entry_strategy = _entry_strategy(pos["signal_source"], pos["execution_algo"])
```

Add this payload field:

```python
"entry_strategy": entry_strategy,
```

Keep this existing field:

```python
"signal_source": pos["signal_source"] or "ols",
```

- [ ] **Step 5: Update existing TP fixture**

In `tests/test_story18_diagnostics.py::test_positions_exposes_tp_note_fields_for_open_positions`, change the test `v2_orders` table DDL from:

```sql
CREATE TABLE v2_orders (
    id INTEGER PRIMARY KEY,
    lead_hours INTEGER,
    signal_source TEXT
)
```

to:

```sql
CREATE TABLE v2_orders (
    id INTEGER PRIMARY KEY,
    lead_hours INTEGER,
    signal_source TEXT,
    execution_algo TEXT
)
```

The existing insert does not need to include `execution_algo`; SQLite will store NULL.

- [ ] **Step 6: Run position tests**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py::test_positions_expose_entry_strategy_without_overwriting_exit_strategy tests/test_story18_diagnostics.py::test_positions_exposes_tp_note_fields_for_open_positions -q
```

Expected: PASS.

---

### Task 4: Static Dashboard Rendering

**Files:**
- Modify: `static/dashboard.html`
- Modify: `tests/test_dashboard_dry_budget_origin.py`
- Test: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Add static smoke test**

Append this test to `tests/test_dashboard_dry_budget_origin.py`:

```python
def test_dashboard_static_labels_entry_budget_and_rejection_sections():
    html = open("static/dashboard.html", encoding="utf-8").read()

    assert "Entry" in html
    assert "entry_strategy" in html
    assert "RUNNING MAX" in html
    assert "D-2" in html
    assert "reject_reasons_today" in html
    assert "rejects_by_lead_today" in html
```

- [ ] **Step 2: Run smoke test to verify it fails**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py::test_dashboard_static_labels_entry_budget_and_rejection_sections -q
```

Expected: FAIL because the dashboard still renders `Source` and has no D2/rejection summaries.

- [ ] **Step 3: Add running-max pill style**

In `static/dashboard.html`, inside the `<style>` block after `.pill-xgb`, add:

```css
.pill-running-max { background: #12352f; color: #5eead4; }
.pill-passive { background: #3b2f1a; color: #fbbf24; }
```

- [ ] **Step 4: Rename open positions source column to Entry**

Change:

```html
<th class="text-center p-2">Source</th>
```

to:

```html
<th class="text-center p-2 cursor-pointer hover:text-white" onclick="sortPositions('entry_strategy')">Entry ⇅</th>
```

- [ ] **Step 5: Render entry strategy pills**

In `updatePositions()`, replace:

```javascript
const srcPill = p.signal_source === 'xgb' ? '<span class="pill pill-xgb">XGB</span>' : '<span class="pill pill-ols">OLS</span>';
```

with:

```javascript
const entryStrategy = (p.entry_strategy || p.signal_source || 'ols').toLowerCase();
let srcPill = '<span class="pill pill-ols">OLS</span>';
if (entryStrategy === 'xgb') {
    srcPill = '<span class="pill pill-xgb">XGB</span>';
} else if (entryStrategy === 'running_max') {
    srcPill = '<span class="pill pill-running-max">RUNNING MAX</span>';
} else if (entryStrategy === 'passive_no_empty_book') {
    srcPill = '<span class="pill pill-passive">PASSIVE</span>';
}
```

- [ ] **Step 6: Add D2 and rejection summaries to risk panel**

In `updateRisk(data)`, after the deployed D0/D1 budget rows, render D2 using:

```javascript
<div class="flex justify-between text-xs">
    <span>D-2 deployed</span><span>${fmtUsd(data.deployed_d2 || 0)} / ${fmtUsd(data.budget_d2 || 0)}</span>
</div>
```

Below the `Rejections` row, add:

```javascript
${(data.reject_reasons_today || []).length ? `
    <div class="mt-2 text-xs">
        <div class="text-slate-500 mb-1">Reject reasons</div>
        ${(data.reject_reasons_today || []).map(r => `
            <div class="flex justify-between">
                <span>${r.reason}</span><span class="text-yellow-400">${r.count}</span>
            </div>
        `).join('')}
    </div>
` : ''}
${(data.rejects_by_lead_today || []).length ? `
    <div class="mt-2 text-xs">
        <div class="text-slate-500 mb-1">Rejects by lead</div>
        ${(data.rejects_by_lead_today || []).map(r => `
            <div class="flex justify-between">
                <span>${r.lead} ${r.reason}</span><span class="text-yellow-400">${r.count}</span>
            </div>
        `).join('')}
    </div>
` : ''}
```

- [ ] **Step 7: Run static smoke test**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py::test_dashboard_static_labels_entry_budget_and_rejection_sections -q
```

Expected: PASS.

---

### Task 5: Verification And Live Dashboard Smoke

**Files:**
- Modify: none unless a verification failure reveals a defect
- Test: dashboard API, static dashboard, focused regression tests

- [ ] **Step 1: Run focused regression tests**

Run:

```bash
pytest tests/test_dashboard_dry_budget_origin.py tests/test_story18_diagnostics.py::test_positions_exposes_tp_note_fields_for_open_positions -q
```

Expected: all selected tests PASS.

- [ ] **Step 2: Run existing D0/dashboard regression tests**

Run:

```bash
pytest tests/test_story18_diagnostics.py::test_d0_shadow_monitor_endpoint_returns_summary tests/test_story18_diagnostics.py::test_d0_shadow_monitor_does_not_create_missing_shadow_tables tests/test_ops_monitor.py::test_collect_includes_d0_shadow_metrics -q
```

Expected: all selected tests PASS.

- [ ] **Step 3: Run linter**

Run:

```bash
ruff check dashboard_v2_api.py tests/test_dashboard_dry_budget_origin.py tests/test_story18_diagnostics.py
```

Expected: PASS.

- [ ] **Step 4: Restart dashboard**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.dashboard
```

Expected: command exits 0.

- [ ] **Step 5: API smoke test**

Run:

```bash
curl -s 'http://127.0.0.1:8070/api/risk?mode=dry' | python3 -m json.tool | rg 'deployed_d2|positions_d2|reject_reasons_today|rejects_by_lead_today'
curl -s 'http://127.0.0.1:8070/api/positions?mode=dry' | python3 -m json.tool | rg 'entry_strategy|D-2|running_max|ols|xgb'
```

Expected: first command shows all new risk fields; second command shows `entry_strategy` and existing position sources.

- [ ] **Step 6: Browser/static smoke**

Run:

```bash
curl -s 'http://127.0.0.1:8070/' | rg 'Entry|RUNNING MAX|reject_reasons_today|rejects_by_lead_today'
```

Expected: all labels/script references are present.

---

## Self-Review

**Spec coverage:** The plan covers dry-run dashboard open-position origin labels, budget allocation correctness, D0/D1/D2 visibility, and dry rejection reasons. It keeps D0 running-max shadow separate from OMS order creation and does not change live routing, OMS execution, risk gates, or position exit behavior.

**Placeholder scan:** No steps use TBD/TODO/fill-in instructions. Each code-editing task contains concrete snippets and exact commands.

**Type consistency:** The API field is consistently named `entry_strategy`; lead labels are `D-0`, `D-1`, `D-2`; rejection summary fields are `reject_reasons_today` and `rejects_by_lead_today`.

## Execution Status

| Date | Task | Status | Verification |
|---|---|---|---|
| 2026-05-10 | Backend budget and rejection API | Complete | `pytest tests/test_dashboard_dry_budget_origin.py -q` with coverage disabled |
| 2026-05-10 | Position entry strategy API | Complete | `pytest tests/test_dashboard_dry_budget_origin.py::test_positions_expose_entry_strategy_without_overwriting_exit_strategy tests/test_story18_diagnostics.py::test_positions_exposes_tp_note_fields_for_open_positions -q` with coverage disabled |
| 2026-05-10 | Static dashboard rendering | Complete | `pytest tests/test_dashboard_dry_budget_origin.py::test_dashboard_static_labels_entry_budget_and_rejection_sections -q` with coverage disabled |
| 2026-05-10 | Regression and smoke | Complete | Focused dashboard/D0 regressions, `ruff check`, `tests/test_d0_e2e.py`, dashboard restart, `/api/risk`, `/api/positions`, and root HTML smoke |
