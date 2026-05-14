# D0 XGB Caveat Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Fix the three D0 XGB caveats: strict exact-D0 lead gating, traceable replacement-order lineage, and repeatable ghost-order reconciliation.

**Status:** Implemented, merged to `main`, and restarted. Post-restart evidence recorded on 2026-05-14.

**Architecture:** Keep D0 XGB live routing narrow: exact `lead_hours == 0` plus city-local market date. Persist lineage directly on `v2_orders` so passive, improve, and cross attempts can be audited without log reconstruction. Add a focused reconciliation script that can prove whether hash-only live rows exist on CLOB before marking them terminal.

**Tech Stack:** Python 3, SQLite, pytest, existing `v2.OMS`, `v2.config`, Polymarket CLOB adapter, dashboard metrics via `scripts.report_d0_xgb_running_max_metrics`.

---

## Current Evidence

| What | Why | How |
|---|---|---|
| Exact D0 is the real strategy | Re-running analytics with `lead_hours == 0` showed strong PF; the legacy `<12h` bucket diluted it. | Tighten live gate to exact `0`, keep local date check. |
| Replacement lineage is incomplete | Repost rows can lose `signal_id` / `variant`, which weakens audits. | Add `parent_order_id`, `root_signal_id`, and `model_variant` columns and propagate them. |
| Ghost row happened | Order `16975` had `order_hash` but no `clob_order_id`; CLOB open orders and `get_order(hash)` showed no live order. | Add a repeatable reconciler so this does not require manual SQL. |

## File Structure

| File | Responsibility |
|---|---|
| `v2/config.py` | Strict D0 XGB lead gate and reject behavior. |
| `v2/oms.py` | Persist D0 XGB lineage columns, propagate lineage into replacements, query lineage for open orders. |
| `scripts/reconcile_d0_xgb_ghost_orders.py` | Read-only by default; verifies hash-only D0 XGB rows against CLOB and optionally marks safe terminal rows. |
| `scripts/report_d0_xgb_running_max_metrics.py` | Expose lineage quality and exact-lead diagnostics in D0 XGB metrics. |
| `tests/test_d0_xgb_running_max_policy.py` | Unit and async OMS regression coverage for strict lead and replacement lineage. |
| `tests/test_signal_engine_d0_xgb_dispatch.py` | Signal-engine regression coverage for exact `lead_hours == 0` D0 XGB dispatch. |
| `tests/test_d0_xgb_ghost_reconcile.py` | Focused no-network tests for hash-only reconciliation decisions. |
| `tests/test_d0_xgb_running_max_metrics.py` | Metrics regression coverage for lineage and non-exact-D0 counters. |
| `docs/TODO.md` | Daily ops command for D0 XGB ghost and lineage audit. |

---

### Task 1: Tighten D0 XGB Live Lead Gate to Exact `lead_hours == 0`

**Files:**
- Modify: `v2/config.py`
- Modify: `tests/test_d0_xgb_running_max_policy.py`
- Modify: `tests/test_signal_engine_d0_xgb_dispatch.py`

- [x] **Step 1: Write failing strict-lead tests**

In `tests/test_d0_xgb_running_max_policy.py`, change the default helper to use exact D0:

```python
def reject_reason(**overrides):
    params = {
        "city": "NYC",
        "lead_hours": 0,
        "side": "YES",
        "price": 0.20,
        "edge": 0.08,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    params.update(overrides)
    return v2cfg.live_d0_xgb_reject_reason(**params)
```

Replace `test_d0_xgb_blocks_non_xgb_or_non_d0` with:

```python
def test_d0_xgb_accepts_only_exact_lead_zero():
    assert reject_reason(lead_hours=0) is None
    assert reject_reason(lead_hours=1) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON
    assert reject_reason(lead_hours=11) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON
    assert reject_reason(lead_hours=12) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON


def test_d0_xgb_blocks_non_xgb_or_non_base_variant():
    assert reject_reason(signal_source="ols") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
    assert reject_reason(variant="xgb_cqr") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
```

In `tests/test_signal_engine_d0_xgb_dispatch.py`, update `test_d0_xgb_live_cycle_uses_all_city_roster` so exact lead `0` is accepted and same-local-date lead `1` is rejected:

```python
def test_d0_xgb_live_cycle_uses_all_city_roster(monkeypatch):
    import v2.config as v2cfg

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"Tokyo"})
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            0,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is True
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            1,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            0,
            "xgb",
            "xgb_base",
            target_date="2026-05-14",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "NYC",
            0,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            12,
            "xgb",
            "xgb_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
    assert (
        SignalEngine._is_d0_xgb_live_cycle(
            "Tokyo",
            0,
            "ols",
            "ols_base",
            target_date="2026-05-13",
            local_date="2026-05-13",
        )
        is False
    )
```

Update `test_d0_xgb_live_cycle_bypasses_d1_yes_lotto_prefilter` to pass `lead_hours=0` for the D0 XGB case:

```python
assert (
    SignalEngine._should_apply_d1_yes_lotto_live_prefilter(
        city="NYC",
        lead_hours=0,
        signal_source="xgb",
        variant="xgb_base",
        target_date="2026-05-13",
        local_date="2026-05-13",
    )
    is False
)
```

- [x] **Step 2: Run tests to verify failure**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_policy.py::test_d0_xgb_accepts_only_exact_lead_zero \
  tests/test_signal_engine_d0_xgb_dispatch.py::test_d0_xgb_live_cycle_uses_all_city_roster \
  -q
```

Expected: FAIL because `lead_hours=1` is still accepted by `is_d0_xgb_live_lead_hours()`.

- [x] **Step 3: Implement strict lead gate**

In `v2/config.py`, replace `is_d0_xgb_live_lead_hours` with:

```python
def is_d0_xgb_live_lead_hours(lead_hours: int | None) -> bool:
    try:
        lead = int(lead_hours)
    except (TypeError, ValueError):
        return False
    return lead == 0
```

- [x] **Step 4: Update D0 XGB tests that used lead `3` as D0**

In `tests/test_d0_xgb_running_max_policy.py`, replace D0 XGB fixture rows using:

```python
"lead_hours": 3,
```

with:

```python
"lead_hours": 0,
```

Only replace D0 XGB order/signal fixtures in this file. Do not replace unrelated D1/D2 tests.

In `tests/test_signal_engine_d0_xgb_dispatch.py`, replace the D0 XGB bypass prefilter call with `lead_hours=0` as shown in Step 1.

- [x] **Step 5: Run focused strict-lead regression**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_signal_engine_d0_xgb_dispatch.py::test_d0_xgb_live_cycle_uses_all_city_roster \
  tests/test_signal_engine_d0_xgb_dispatch.py::test_d0_xgb_live_cycle_bypasses_d1_yes_lotto_prefilter \
  -q
```

Expected: PASS.

- [x] **Step 6: Commit strict lead gate**

```bash
git add v2/config.py tests/test_d0_xgb_running_max_policy.py tests/test_signal_engine_d0_xgb_dispatch.py
git commit -m "fix: require exact d0 lead for xgb running max"
```

---

### Task 2: Persist Replacement Lineage on D0 XGB Orders

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_d0_xgb_running_max_policy.py`

- [x] **Step 1: Write failing lineage test for replacement signals**

In `tests/test_d0_xgb_running_max_policy.py`, replace `test_build_d0_xgb_replacement_signal_preserves_side_and_attempt` with this stronger version:

```python
def test_build_d0_xgb_replacement_signal_preserves_side_attempt_and_lineage():
    from v2.oms import OMS

    oms = OMS(mode="live")
    order = {
        "id": 10,
        "signal_id": 1749133,
        "parent_order_id": None,
        "root_signal_id": 1749133,
        "model_variant": "xgb_base",
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.08,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "condition_id": "cond",
        "clob_token_id": "token",
        "attempt_started_at": "2026-05-13T12:00:00+00:00",
        "created_at": "2026-05-13T12:00:00+00:00",
        "repost_count": 1,
        "clob_order_id": "clob-1",
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }

    replacement = oms._build_d0_xgb_replacement_signal(
        order=order,
        current_edge=-0.08,
        model_prob=0.25,
        next_price=0.27,
        remaining_usd=25.0,
        execution_stage="improve_2",
    )

    assert replacement["side"] == "NO"
    assert replacement["price"] == 0.27
    assert replacement["size_usd"] == 25.0
    assert replacement["signal_source"] == "xgb"
    assert replacement["variant"] == "xgb_base"
    assert replacement["signal_id"] == 1749133
    assert replacement["_root_signal_id"] == 1749133
    assert replacement["_parent_order_id"] == 10
    assert replacement["_model_variant"] == "xgb_base"
    assert replacement["model_prob"] == 0.25
    assert replacement["_repost_count"] == 2
    assert replacement["_execution_stage"] == "improve_2"
    assert replacement["_reprice_cancel_clob_id"] == "clob-1"
    assert replacement["_reprice_cancel_db_id"] == 10
```

- [x] **Step 2: Write failing insert-order lineage test**

Append this test to `tests/test_d0_xgb_running_max_policy.py`:

```python
def test_oms_insert_order_persists_d0_xgb_lineage(tmp_path, monkeypatch):
    import sqlite3

    import v2.oms as oms_mod
    from v2.oms import OMS

    db_path = tmp_path / "lineage.db"

    def connect(_name):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(oms_mod, "get_conn", connect)
    oms = OMS(mode="live")
    now = "2026-05-13T12:00:00+00:00"

    order_id = oms._insert_order(
        {
            "signal_id": 1749133,
            "parent_order_id": 10,
            "root_signal_id": 1749133,
            "model_variant": "xgb_base",
            "city": "NYC",
            "market_date": "2026-05-13",
            "bucket": "70-71",
            "side": "NO",
            "price": 0.27,
            "size_usd": 25.0,
            "shares": 92.59,
            "edge": -0.08,
            "signal_source": "xgb",
            "status": "new",
            "condition_id": "cond",
            "clob_token_id": "token",
            "lead_hours": 0,
            "local_hour": 8,
            "hours_to_peak": 3.0,
            "mode": "live",
            "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
            "latency_ms": 1.0,
            "attempt_started_at": now,
            "repost_count": 2,
            "execution_stage": "improve_2",
            "terminal_reason": None,
            "model_prob": 0.25,
            "observed_max_source": "metar",
            "observed_max_age_min": 20.0,
            "created_at": now,
            "updated_at": now,
        }
    )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT signal_id, parent_order_id, root_signal_id, model_variant FROM v2_orders WHERE id = ?",
        [order_id],
    ).fetchone()
    conn.close()

    assert dict(row) == {
        "signal_id": 1749133,
        "parent_order_id": 10,
        "root_signal_id": 1749133,
        "model_variant": "xgb_base",
    }
```

- [x] **Step 3: Run tests to verify failure**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_policy.py::test_build_d0_xgb_replacement_signal_preserves_side_attempt_and_lineage \
  tests/test_d0_xgb_running_max_policy.py::test_oms_insert_order_persists_d0_xgb_lineage \
  -q
```

Expected: FAIL because `v2_orders` does not have lineage columns and replacements do not populate lineage fields.

- [x] **Step 4: Add lineage columns to schema and migrations**

In `v2/oms.py`, add these columns to `_CREATE_V2_ORDERS` after `signal_id INTEGER,`:

```sql
    parent_order_id INTEGER,
    root_signal_id INTEGER,
    model_variant TEXT,
```

In `_ensure_tables`, after existing `v2_orders` column migrations, add:

```python
            for column_name, column_type in (
                ("parent_order_id", "INTEGER"),
                ("root_signal_id", "INTEGER"),
                ("model_variant", "TEXT"),
            ):
                try:
                    conn.execute(f"ALTER TABLE v2_orders ADD COLUMN {column_name} {column_type}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.error("Failed to add %s column: %s", column_name, e)
                        raise
```

- [x] **Step 5: Persist lineage in rejected and accepted order rows**

In `_build_rejected_order`, add these fields to the returned dict:

```python
            "parent_order_id": signal.get("_parent_order_id"),
            "root_signal_id": signal.get("_root_signal_id") or signal.get("signal_id"),
            "model_variant": signal.get("_model_variant")
            or signal.get("variant")
            or signal.get("model_variant"),
```

In `on_signal`, add these fields to the `order = { ... }` dict:

```python
            "parent_order_id": signal.get("_parent_order_id"),
            "root_signal_id": signal.get("_root_signal_id") or signal.get("signal_id"),
            "model_variant": signal.get("_model_variant")
            or signal.get("variant")
            or signal.get("model_variant"),
```

In `_insert_order`, add the columns:

```python
                (ts, signal_id, parent_order_id, root_signal_id, model_variant,
                 city, market_date, bucket, side, price, size_usd,
```

Add the matching values directly after `order["signal_id"]`:

```python
                    order.get("parent_order_id"),
                    order.get("root_signal_id") or order.get("signal_id"),
                    order.get("model_variant"),
```

Update the SQL placeholder count so the number of `?` placeholders matches the new column count.

- [x] **Step 6: Load lineage in open D0 XGB order query**

In `_get_open_d0_xgb_orders`, add `signal_id`, `parent_order_id`, `root_signal_id`, and `model_variant` to the `SELECT` list:

```sql
                          id, signal_id, parent_order_id, root_signal_id, model_variant,
                          city, market_date, bucket, side, price, edge,
```

Update the returned dict index mapping:

```python
                    "id": r[0],
                    "signal_id": r[1],
                    "parent_order_id": r[2],
                    "root_signal_id": r[3],
                    "model_variant": r[4],
                    "city": r[5],
                    "market_date": r[6],
                    "bucket": r[7],
                    "side": r[8],
                    "price": r[9],
                    "edge": r[10],
```

Continue incrementing the remaining indices in order.

- [x] **Step 7: Propagate lineage into D0 XGB replacements**

In `_build_d0_xgb_replacement_signal`, compute lineage before `replacement = { ... }`:

```python
        root_signal_id = order.get("root_signal_id") or order.get("signal_id")
        model_variant = order.get("model_variant") or order.get("variant") or "xgb_base"
```

Add these fields to the replacement dict:

```python
            "signal_id": root_signal_id,
            "variant": model_variant,
            "_parent_order_id": order.get("id"),
            "_root_signal_id": root_signal_id,
            "_model_variant": model_variant,
```

- [x] **Step 8: Run lineage tests**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_policy.py::test_build_d0_xgb_replacement_signal_preserves_side_attempt_and_lineage \
  tests/test_d0_xgb_running_max_policy.py::test_oms_insert_order_persists_d0_xgb_lineage \
  tests/test_d0_xgb_running_max_policy.py::test_d0_xgb_live_signal_then_revalidation_reposts_replacement \
  -q
```

Expected: PASS.

- [x] **Step 9: Commit lineage persistence**

```bash
git add v2/oms.py tests/test_d0_xgb_running_max_policy.py
git commit -m "feat: persist d0 xgb order lineage"
```

---

### Task 3: Add Repeatable D0 XGB Ghost-Order Reconciler

**Files:**
- Create: `scripts/reconcile_d0_xgb_ghost_orders.py`
- Create: `tests/test_d0_xgb_ghost_reconcile.py`
- Modify: `docs/TODO.md`

- [x] **Step 1: Write failing ghost reconciliation tests**

Create `tests/test_d0_xgb_ghost_reconcile.py`:

```python
from __future__ import annotations

import sqlite3

from scripts.reconcile_d0_xgb_ghost_orders import (
    find_hash_only_d0_xgb_orders,
    reconcile_hash_only_d0_xgb_orders,
)


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            status TEXT,
            mode TEXT,
            execution_algo TEXT,
            clob_order_id TEXT,
            clob_token_id TEXT,
            order_hash TEXT,
            created_at TEXT,
            updated_at TEXT,
            terminal_reason TEXT
        )
        """
    )
    return conn


def _insert_hash_only(conn, *, order_hash="0xhash", token_id="token-1", status="sent"):
    conn.execute(
        """
        INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, size_usd, shares, status, mode,
            execution_algo, clob_order_id, clob_token_id, order_hash, created_at, updated_at,
            terminal_reason
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            1,
            "Chengdu",
            "2026-05-14",
            "26°C",
            "YES",
            0.055,
            0.97,
            16.16,
            status,
            "live",
            "d0_xgb_running_max_limit_escalation",
            None,
            token_id,
            order_hash,
            "2026-05-14T07:49:38+00:00",
            "2026-05-14T07:49:38+00:00",
            None,
        ],
    )
    conn.commit()


def test_find_hash_only_d0_xgb_orders_ignores_rows_with_clob_id():
    conn = _conn()
    _insert_hash_only(conn)
    conn.execute("UPDATE v2_orders SET clob_order_id = ? WHERE id = 1", ["0xclob"])
    conn.commit()

    assert find_hash_only_d0_xgb_orders(conn) == []


def test_reconcile_marks_not_found_hash_only_order_cancelled_when_fix_enabled():
    conn = _conn()
    _insert_hash_only(conn, order_hash="0xmissing")

    result = reconcile_hash_only_d0_xgb_orders(
        conn,
        open_orders=[],
        get_order=lambda order_hash: {},
        fix=True,
    )

    assert result == {
        "checked": 1,
        "updated_acked": 0,
        "cancelled": 1,
        "kept": 0,
    }
    row = conn.execute("SELECT status, terminal_reason FROM v2_orders WHERE id = 1").fetchone()
    assert row["status"] == "cancelled"
    assert row["terminal_reason"] == "reconciled_no_clob_order_found"


def test_reconcile_updates_clob_id_when_hash_is_live_on_clob():
    conn = _conn()
    _insert_hash_only(conn, order_hash="0xlive")

    result = reconcile_hash_only_d0_xgb_orders(
        conn,
        open_orders=[],
        get_order=lambda order_hash: {"status": "LIVE", "size_matched": "0"},
        fix=True,
    )

    assert result == {
        "checked": 1,
        "updated_acked": 1,
        "cancelled": 0,
        "kept": 0,
    }
    row = conn.execute("SELECT status, clob_order_id, terminal_reason FROM v2_orders WHERE id = 1").fetchone()
    assert row["status"] == "acked"
    assert row["clob_order_id"] == "0xlive"
    assert row["terminal_reason"] is None


def test_reconcile_keeps_row_when_open_order_matches_token():
    conn = _conn()
    _insert_hash_only(conn, order_hash="0xunknown", token_id="token-1")

    result = reconcile_hash_only_d0_xgb_orders(
        conn,
        open_orders=[{"id": "0xother", "asset_id": "token-1", "status": "LIVE"}],
        get_order=lambda order_hash: {},
        fix=True,
    )

    assert result == {
        "checked": 1,
        "updated_acked": 0,
        "cancelled": 0,
        "kept": 1,
    }
    row = conn.execute("SELECT status, terminal_reason FROM v2_orders WHERE id = 1").fetchone()
    assert row["status"] == "sent"
    assert row["terminal_reason"] is None
```

- [x] **Step 2: Run test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_ghost_reconcile.py -q
```

Expected: FAIL with `ModuleNotFoundError` because `scripts.reconcile_d0_xgb_ghost_orders` does not exist.

- [x] **Step 3: Create ghost reconciliation script**

Create `scripts/reconcile_d0_xgb_ghost_orders.py`:

```python
from __future__ import annotations

import argparse
import asyncio
import sqlite3
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any

from db_router import get_conn
from v2 import config as v2cfg

OPEN_STATUSES = ("sent", "acked", "partial")
TERMINAL_REASON = "reconciled_no_clob_order_found"


def _safe_text(value: Any) -> str:
    return str(value or "").strip()


def find_hash_only_d0_xgb_orders(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    placeholders = ", ".join("?" for _ in OPEN_STATUSES)
    return list(
        conn.execute(
            f"""
            SELECT id, city, market_date, bucket, side, price, size_usd, shares,
                   status, clob_token_id, order_hash, created_at, updated_at
            FROM v2_orders
            WHERE mode = 'live'
              AND execution_algo = ?
              AND status IN ({placeholders})
              AND clob_order_id IS NULL
              AND order_hash IS NOT NULL
              AND order_hash != ''
            ORDER BY created_at
            """,
            [v2cfg.V2_D0_XGB_ALGO_NAME, *OPEN_STATUSES],
        )
    )


def _open_order_matches(row: sqlite3.Row, open_order: dict[str, Any]) -> bool:
    order_hash = _safe_text(row["order_hash"]).lower()
    token_id = _safe_text(row["clob_token_id"])
    open_id = _safe_text(open_order.get("id") or open_order.get("orderID")).lower()
    open_token = _safe_text(open_order.get("asset_id") or open_order.get("token_id"))
    if order_hash and open_id and order_hash == open_id:
        return True
    if token_id and open_token and token_id == open_token:
        return True
    return False


def _update_acked(conn: sqlite3.Connection, row_id: int, order_hash: str) -> None:
    conn.execute(
        """
        UPDATE v2_orders
           SET status = 'acked',
               clob_order_id = ?,
               updated_at = ?
         WHERE id = ?
        """,
        [order_hash, datetime.now(timezone.utc).isoformat(), row_id],
    )


def _mark_reconciled_cancelled(conn: sqlite3.Connection, row_id: int) -> None:
    conn.execute(
        """
        UPDATE v2_orders
           SET status = 'cancelled',
               terminal_reason = ?,
               updated_at = ?
         WHERE id = ?
        """,
        [TERMINAL_REASON, datetime.now(timezone.utc).isoformat(), row_id],
    )


def reconcile_hash_only_d0_xgb_orders(
    conn: sqlite3.Connection,
    *,
    open_orders: Iterable[dict[str, Any]],
    get_order: Callable[[str], dict[str, Any] | None],
    apply: bool = False,
) -> dict[str, int]:
    rows = find_hash_only_d0_xgb_orders(conn)
    open_order_list = list(open_orders)
    stats = {"checked": 0, "updated_acked": 0, "cancelled": 0, "kept": 0}

    for row in rows:
        stats["checked"] += 1
        order_hash = _safe_text(row["order_hash"])
        if any(_open_order_matches(row, open_order) for open_order in open_order_list):
            stats["kept"] += 1
            continue

        clob_status = get_order(order_hash) or {}
        if clob_status:
            if apply:
                _update_acked(conn, int(row["id"]), order_hash)
            stats["updated_acked"] += 1
            continue

        if apply:
            _mark_reconciled_cancelled(conn, int(row["id"]))
        stats["cancelled"] += 1

    if apply:
        conn.commit()
    return stats


async def _load_clob_state():
    from v2.exchange import Exchange

    exchange = Exchange()
    open_orders = await exchange.get_open_orders()

    async def get_order_async(order_hash: str):
        return await exchange.get_order(order_hash)

    return open_orders or [], get_order_async


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile hash-only D0 XGB live order rows.")
    parser.add_argument("--apply", action="store_true", help="Apply safe DB updates.")
    args = parser.parse_args(argv)

    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row

    async def run() -> dict[str, int]:
        open_orders, get_order_async = await _load_clob_state()

        def get_order(order_hash: str):
            return asyncio.run(get_order_async(order_hash))

        return reconcile_hash_only_d0_xgb_orders(
            conn,
            open_orders=open_orders,
            get_order=get_order,
            apply=args.apply,
        )

    try:
        stats = asyncio.run(run())
    finally:
        conn.close()

    action = "fixed" if args.apply else "dry-run"
    print(f"D0 XGB ghost reconcile ({action}): {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [x] **Step 4: Fix the async helper bug before running**

The `main()` code above nests `asyncio.run()` inside an event loop. Replace the `main()` run block with this synchronous CLOB wrapper:

```python
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile hash-only D0 XGB live order rows.")
    parser.add_argument("--apply", action="store_true", help="Apply safe DB updates.")
    args = parser.parse_args(argv)

    from v2.exchange import Exchange

    exchange = Exchange()

    async def load_open_orders():
        return await exchange.get_open_orders()

    open_orders = asyncio.run(load_open_orders()) or []

    def get_order(order_hash: str):
        async def load_order():
            return await exchange.get_order(order_hash)

        return asyncio.run(load_order())

    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    try:
        stats = reconcile_hash_only_d0_xgb_orders(
            conn,
            open_orders=open_orders,
            get_order=get_order,
            apply=args.apply,
        )
    finally:
        conn.close()

    action = "fixed" if args.apply else "dry-run"
    print(f"D0 XGB ghost reconcile ({action}): {stats}")
    return 0
```

Remove the unused `_load_clob_state()` function if present.

- [x] **Step 5: Run ghost reconciliation tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_ghost_reconcile.py -q
```

Expected: PASS.

- [x] **Step 6: Add recurring ops command**

In `docs/TODO.md`, update the D0 XGB recurring analytics line to include:

```markdown
`uv run python -m scripts.reconcile_d0_xgb_ghost_orders`; use `--apply` only after the dry-run output shows hash-only rows absent from CLOB open orders and `get_order(hash)` returns empty.
```

- [x] **Step 7: Run dry-run ghost reconciler**

Run:

```bash
uv run python -m scripts.reconcile_d0_xgb_ghost_orders
```

Expected: prints a stats dict and does not modify DB. If `scanned > 0`, inspect every row before running `--apply`.

- [x] **Step 8: Commit ghost reconciler**

```bash
git add scripts/reconcile_d0_xgb_ghost_orders.py tests/test_d0_xgb_ghost_reconcile.py docs/TODO.md
git commit -m "feat: add d0 xgb ghost order reconciler"
```

---

### Task 4: Add D0 XGB Lineage and Exact-D0 Diagnostics to Metrics

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Modify: `tests/test_d0_xgb_running_max_metrics.py`

- [x] **Step 1: Write failing metrics test**

In `tests/test_d0_xgb_running_max_metrics.py`, update `setup_conn()` table schema to include:

```sql
            parent_order_id INTEGER,
            root_signal_id INTEGER,
            model_variant TEXT,
```

Add a test:

```python
def test_report_counts_lineage_and_non_exact_d0_rows():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min,
            parent_order_id, root_signal_id, model_variant)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                1,
                "2026-05-13T12:00:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.25,
                25,
                100,
                -0.08,
                "xgb",
                "filled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "filled",
                None,
                "metar",
                12.0,
                None,
                1749133,
                "xgb_base",
            ),
            (
                2,
                "2026-05-13T12:01:00+00:00",
                "NYC",
                "2026-05-13",
                "70-71",
                "NO",
                0.27,
                20,
                74,
                -0.08,
                "xgb",
                "cancelled",
                "live",
                0,
                "d0_xgb_running_max_limit_escalation",
                "improve_1",
                "reprice",
                None,
                "metar",
                12.0,
                1,
                1749133,
                "xgb_base",
            ),
            (
                3,
                "2026-05-13T12:02:00+00:00",
                "NYC",
                "2026-05-13",
                "72-73",
                "YES",
                0.20,
                20,
                100,
                0.08,
                "xgb",
                "cancelled",
                "live",
                3,
                "d0_xgb_running_max_limit_escalation",
                "passive",
                "cancel_stale",
                None,
                "metar",
                12.0,
                None,
                None,
                None,
            ),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-13T13:00:00+00:00")

    assert report["summary"]["replacement_count"] == 1
    assert report["summary"]["lineage_missing_count"] == 1
    assert report["summary"]["non_exact_d0_count"] == 1
    assert report["summary"]["model_variant_counts"] == {"xgb_base": 2, "unknown": 1}
```

- [x] **Step 2: Run test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py::test_report_counts_lineage_and_non_exact_d0_rows -q
```

Expected: FAIL because metrics do not select or summarize lineage fields.

- [x] **Step 3: Select optional lineage columns**

In `scripts/report_d0_xgb_running_max_metrics.py`, add these fields to the order query:

```python
                          {parent_order_id}, {root_signal_id}, {model_variant}
```

and add these format args:

```python
                    parent_order_id=_select_column(order_columns, "parent_order_id"),
                    root_signal_id=_select_column(order_columns, "root_signal_id"),
                    model_variant=_select_column(order_columns, "model_variant"),
```

- [x] **Step 4: Add summary counters**

After existing counters in `build_report_from_conn`, add:

```python
    model_variant_counts = Counter(str(row.get("model_variant") or "unknown") for row in rows)
    replacement_count = sum(1 for row in rows if row.get("parent_order_id") is not None)
    lineage_missing_count = sum(
        1
        for row in rows
        if str(row.get("execution_algo") or "") == v2cfg.V2_D0_XGB_ALGO_NAME
        and (row.get("root_signal_id") is None or not str(row.get("model_variant") or "").strip())
    )
    non_exact_d0_count = sum(1 for row in rows if int(row.get("lead_hours") or -999) != 0)
```

Add these fields to `summary`:

```python
        "replacement_count": replacement_count,
        "lineage_missing_count": lineage_missing_count,
        "non_exact_d0_count": non_exact_d0_count,
        "model_variant_counts": dict(model_variant_counts),
```

- [x] **Step 5: Run metrics tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [x] **Step 6: Run live metrics smoke**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
```

Expected:
- JSON prints successfully.
- `summary.non_exact_d0_count` is `0` after Task 1 is deployed.
- `summary.lineage_missing_count` can be non-zero for pre-migration rows, but new rows after restart should trend to `0`.

- [x] **Step 7: Commit metrics diagnostics**

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "feat: expose d0 xgb lineage metrics"
```

---

### Task 5: Full Verification, E2E, and Restart

**Files:**
- No code changes expected.

- [x] **Step 1: Run focused regression suite**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_ghost_reconcile.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  -q
```

Expected: PASS.

- [x] **Step 2: Run E2E D0 XGB test**

Run:

```bash
uv run pytest tests/test_e2e_d0_xgb_running_max.py -q
```

Expected: PASS.

- [x] **Step 3: Run smoke checks**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
uv run python -m scripts.reconcile_d0_xgb_ghost_orders
```

Expected:
- Metrics JSON prints.
- Ghost reconcile dry-run does not mutate DB.
- Health check has no hard failures.

- [x] **Step 4: Final exact-D0 DB audit**

Run:

```bash
sqlite3 -header -column data/trading.db "
SELECT lead_hours, COUNT(*) AS n
FROM v2_orders
WHERE mode='live'
  AND execution_algo='d0_xgb_running_max_limit_escalation'
  AND created_at >= datetime('now','-24 hours')
GROUP BY lead_hours
ORDER BY lead_hours;
"
```

Expected: every newly created D0 XGB live order has `lead_hours = 0`. Older pre-change rows may appear until the 24h window rolls off; list them before restart if present.

- [x] **Step 5: Restart V2 and dashboard after merge**

Use the repo’s existing restart/runbook command. If using launchctl locally, run the same service restart used in the previous D0 rollout:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
launchctl kickstart -k gui/$(id -u)/com.polymarket.dashboard
```

Expected: one `v2.main` process and one dashboard process are running.

- [x] **Step 6: Post-restart verification**

Run:

```bash
ps aux | rg 'v2\\.main|dashboard_v2_api' | rg -v rg
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
uv run python -m scripts.reconcile_d0_xgb_ghost_orders
uv run python -m scripts.health_check --post-restart
```

Expected:
- Exactly one active v2 process.
- Exactly one dashboard process.
- Metrics endpoint/report works.
- Ghost reconcile dry-run has `mutated=0` and explainable rows.
- Health check has no hard failures.

Observed on 2026-05-14:

| Check | Result |
|---|---|
| V2 process count | One `v2.main` process running, PID `15520`. |
| Dashboard process count | One `dashboard_v2_api` process running, PID `15506`; unrelated `mm_dashboard_api` remains on port `8071`. |
| Post-restart health | `uv run python -m scripts.health_check --post-restart` returned `Overall: GO`; V2 heartbeat was 1s old. |
| Exact D0 audit | Last-24h D0 XGB live rows grouped only under `lead_hours = 0`; count `328`. |
| Post-restart lineage | Rows created after restart: `56`; exact D0 rows `56`; `xgb_base` rows `56`; rows with `root_signal_id` `56`. |
| D0 XGB metrics | `order_count=328`, `filled_count=29`, `working_count=16`, `non_exact_d0_count=0`, `model_variant_counts={"unknown":272,"xgb_base":56}`. |
| Ghost dry-run | Scanned `10`; `mutated=0`; `preflight_open_orders_ok=true`; rows were hash-only and not present in open orders. |

- [x] **Step 7: Commit final docs if changed**

```bash
git status --short
git add docs/TODO.md
git commit -m "docs: add d0 xgb caveat ops checks"
```

Only run this commit if `docs/TODO.md` was not already committed in Task 3.

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covered all three caveats: exact lead gate, lineage persistence, ghost reconciliation. |
| Placeholder scan | No `TBD`, no vague “add tests”, no unspecified commands. |
| Type consistency | Uses `parent_order_id INTEGER`, `root_signal_id INTEGER`, `model_variant TEXT` consistently across schema, insertion, replacement signal, and metrics. |
| Safety | Ghost reconciliation is dry-run by default and marks DB terminal only after CLOB open-order/hash checks show no live order. |
| Live risk | Strict lead gate is expected not to block the approved slice because observed live D0 XGB rows already had `lead_hours=0`. |

## Execution Options

Plan complete and saved to `docs/superpowers/plans/2026-05-14-d0-xgb-caveat-hardening.md`.

**1. Subagent-Driven (recommended)** - Dispatch a fresh subagent per task, review between tasks, fast iteration.

**2. Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints.

Which approach?
