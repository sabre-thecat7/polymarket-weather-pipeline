# D1 YES Lotto Balanced Fill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert live D1 YES lotto from mostly passive posting into a balanced fill strategy: passive first, fast reprice, and final bounded ask-cross only when the all-in edge still pays.

**Architecture:** Keep signal eligibility and sleeve budgeting intact, but add a D1 YES lotto-specific execution lifecycle. Add small config/schema extensions, isolate pricing decisions in a focused helper module, add a 30-second D1 YES lotto revalidation loop in OMS, and extend metrics/dashboard reporting so fills, crosses, cancels, and terminal reasons are visible.

**Tech Stack:** Python, SQLite, asyncio, py-clob-client-v2 through existing `Exchange`, pytest, FastAPI dashboard backend.

---

## Source Spec

Approved design:

- `docs/superpowers/specs/2026-05-12-d1-yes-lotto-balanced-fill-design.md`

Core approved defaults:

```python
D1_YES_LOTTO_REVAL_INTERVAL_S = 30
D1_YES_LOTTO_MAX_ATTEMPT_AGE_S = 300
D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE = 0.015
D1_YES_LOTTO_MIN_TICKET_USD = 5.0
D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS = 4
```

## Scope Boundary

In scope:

- D1 YES lotto live execution only.
- Faster reprice/cancel lifecycle for live D1 YES lotto orders.
- Final ask-cross as a marketable limit only when `ask < 0.10` and all-in edge after fees is `>= 0.015`.
- Production order metadata for attempt start time, repost count, execution stage, and terminal reason.
- Metrics/dashboard visibility for passive vs crossed fills and terminal outcomes.
- Regression, smoke, and E2E tests.

Out of scope:

- D1/D2 NO behavior.
- Model training or probability generation.
- Broad YES live re-enable outside D1 YES lotto.
- Crossing at or above `0.10`.
- Any blind market order.

## File Structure

- Create: `v2/d1_yes_lotto_execution.py`
  - Pure helper functions for all-in edge, next passive price, final-cross eligibility, terminal reason constants, and execution stage constants.
  - No DB, Redis, CLOB, or OMS dependencies.

- Modify: `v2/config.py`
  - Add balanced-fill constants and terminal reason strings.
  - Keep existing D1 YES lotto eligibility helpers intact.

- Modify: `v2/oms.py`
  - Add schema columns in `_ensure_tables()`.
  - Propagate order metadata in `_build_rejected_order()`, `_insert_order()`, and live order dictionaries.
  - Add D1 YES lotto-specific open-order selector.
  - Add `revalidate_d1_yes_lotto_orders()` and `d1_yes_lotto_revalidation_loop()`.
  - Add bounded final-cross replacement path.

- Modify: `v2/main.py`
  - Start D1 YES lotto revalidation loop for live OMS only.

- Modify: `scripts/report_d1_yes_lotto_metrics.py`
  - Report ACK count, partial/cross/passive fills, cancelled-unfilled count, average cancel age, average entry price, terminal reasons, and execution stages.

- Modify: `dashboard_v2_api.py`
  - Extend D1 YES lotto summary payload with the new execution metrics.

- Modify: `tests/test_v2_config.py`
  - Add config default tests.

- Modify: `tests/test_d1_yes_lotto_sleeve.py`
  - Add metrics and dashboard summary coverage for new columns.

- Create: `tests/test_d1_yes_lotto_balanced_execution.py`
  - Pure helper tests.

- Modify: `tests/test_oms.py`
  - Add OMS lifecycle tests using fakes/mocks.

- Modify: `tests/test_execution_yes_lotto.py`
  - Confirm the named D1 YES lotto algo still tags orders and no broad YES lotto behavior regresses.

- Create: `tests/test_e2e_d1_yes_lotto_balanced_fill.py`
  - End-to-end mocked flow from signal to passive placement, reprice, final cross, fill, metrics visibility.

---

## Task 1: Add Balanced Fill Config Constants

**Files:**
- Modify: `v2/config.py`
- Modify: `tests/test_v2_config.py`

- [ ] **Step 1: Write failing config test**

Add this to `tests/test_v2_config.py` near the existing D1 YES lotto tests:

```python
def test_d1_yes_lotto_balanced_fill_defaults(monkeypatch):
    monkeypatch.delenv("V2_D1_YES_LOTTO_REVAL_INTERVAL_S", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_MIN_TICKET_USD", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS", raising=False)

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_REVAL_INTERVAL_S == 30
    assert cfg.V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S == 300
    assert cfg.V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE == pytest.approx(0.015)
    assert cfg.V2_D1_YES_LOTTO_MIN_TICKET_USD == pytest.approx(5.0)
    assert cfg.V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS == 4
    assert cfg.V2_D1_YES_LOTTO_STAGE_PASSIVE == "passive"
    assert cfg.V2_D1_YES_LOTTO_STAGE_CROSS == "cross"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_STALE == "cancel_stale"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE == "cancel_edge_gone"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_PRICE_NOT_LOTTO == "cancel_price_not_lotto"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_BUDGET == "cancel_budget"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_CLOB_ERROR == "cancel_clob_error"
    assert cfg.V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL == "partial_then_cancel"
```

- [ ] **Step 2: Run the failing config test**

Run:

```bash
pytest tests/test_v2_config.py::test_d1_yes_lotto_balanced_fill_defaults -q
```

Expected: fail because the constants do not exist.

- [ ] **Step 3: Add config constants**

In `v2/config.py`, immediately after the existing D1 YES lotto escalation constants, add:

```python
V2_D1_YES_LOTTO_REVAL_INTERVAL_S = _env_int_strict(
    "V2_D1_YES_LOTTO_REVAL_INTERVAL_S",
    30,
    min_value=10,
)
V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S = _env_int_strict(
    "V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S",
    300,
    min_value=60,
)
V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE",
    0.015,
)
V2_D1_YES_LOTTO_MIN_TICKET_USD = _env_float_strict(
    "V2_D1_YES_LOTTO_MIN_TICKET_USD",
    5.0,
    min_value=0.0,
)
V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS = _env_int_strict(
    "V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS",
    4,
    min_value=0,
)

V2_D1_YES_LOTTO_STAGE_PASSIVE = "passive"
V2_D1_YES_LOTTO_STAGE_IMPROVE = "improve"
V2_D1_YES_LOTTO_STAGE_CROSS = "cross"

V2_D1_YES_LOTTO_TERMINAL_FILLED = "filled"
V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL = "partial_then_cancel"
V2_D1_YES_LOTTO_TERMINAL_STALE = "cancel_stale"
V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE = "cancel_edge_gone"
V2_D1_YES_LOTTO_TERMINAL_PRICE_NOT_LOTTO = "cancel_price_not_lotto"
V2_D1_YES_LOTTO_TERMINAL_BUDGET = "cancel_budget"
V2_D1_YES_LOTTO_TERMINAL_CLOB_ERROR = "cancel_clob_error"
```

- [ ] **Step 4: Run config tests**

Run:

```bash
pytest tests/test_v2_config.py::test_d1_yes_lotto_balanced_fill_defaults tests/test_v2_config.py::test_d1_yes_lotto_default_city_set_and_allocations -q
```

Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "feat: add d1 yes lotto balanced fill config"
```

---

## Task 2: Add Pure Balanced Fill Decision Helpers

**Files:**
- Create: `v2/d1_yes_lotto_execution.py`
- Create: `tests/test_d1_yes_lotto_balanced_execution.py`

- [ ] **Step 1: Write pure helper tests**

Create `tests/test_d1_yes_lotto_balanced_execution.py`:

```python
import pytest

from v2.d1_yes_lotto_execution import (
    D1YesLottoDecision,
    all_in_edge,
    final_cross_decision,
    max_executable_price,
    next_passive_price,
    taker_fee,
)


def test_taker_fee_uses_conservative_weather_fee():
    assert taker_fee(0.08) == pytest.approx(0.00368)


def test_all_in_edge_subtracts_price_and_fee():
    assert all_in_edge(model_prob=0.12, price=0.08) == pytest.approx(0.03632)


def test_max_executable_price_never_reaches_ten_cents():
    assert max_executable_price(model_prob=0.20, min_edge=0.015) == pytest.approx(0.09)


def test_max_executable_price_requires_edge_floor():
    assert max_executable_price(model_prob=0.095, min_edge=0.015) is None


def test_next_passive_price_improves_one_tick_below_ask():
    decision = next_passive_price(
        current_price=0.04,
        bid=0.05,
        ask=0.08,
        model_prob=0.12,
        min_edge=0.015,
        tick=0.01,
    )

    assert decision == D1YesLottoDecision(
        action="repost",
        price=0.06,
        terminal_reason=None,
        stage="improve_1",
    )


def test_next_passive_price_does_not_cross_ask():
    decision = next_passive_price(
        current_price=0.08,
        bid=0.08,
        ask=0.09,
        model_prob=0.20,
        min_edge=0.015,
        tick=0.01,
    )

    assert decision.action == "hold"
    assert decision.price is None


def test_final_cross_allowed_only_when_ask_is_lotto_and_edge_pays():
    decision = final_cross_decision(
        ask=0.09,
        model_prob=0.13,
        min_edge=0.015,
    )

    assert decision == D1YesLottoDecision(
        action="cross",
        price=0.09,
        terminal_reason=None,
        stage="cross",
    )


def test_final_cross_blocks_ten_cent_ask():
    decision = final_cross_decision(
        ask=0.10,
        model_prob=0.20,
        min_edge=0.015,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_price_not_lotto"


def test_final_cross_blocks_weak_edge():
    decision = final_cross_decision(
        ask=0.09,
        model_prob=0.10,
        min_edge=0.015,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_edge_gone"
```

- [ ] **Step 2: Run helper tests and confirm failure**

Run:

```bash
pytest tests/test_d1_yes_lotto_balanced_execution.py -q
```

Expected: fail because `v2.d1_yes_lotto_execution` does not exist.

- [ ] **Step 3: Implement helper module**

Create `v2/d1_yes_lotto_execution.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite


LOTTO_PRICE_CEILING = 0.10


@dataclass(frozen=True)
class D1YesLottoDecision:
    action: str
    price: float | None
    terminal_reason: str | None
    stage: str | None


def taker_fee(price: float) -> float:
    price = float(price)
    return 0.05 * price * (1.0 - price)


def all_in_edge(*, model_prob: float, price: float) -> float:
    return float(model_prob) - float(price) - taker_fee(float(price))


def max_executable_price(*, model_prob: float, min_edge: float, tick: float = 0.01) -> float | None:
    if not isfinite(float(model_prob)):
        return None
    best_price = None
    max_cent = int(round((LOTTO_PRICE_CEILING - tick) * 100))
    for cent in range(1, max_cent + 1):
        candidate = round(cent / 100.0, 2)
        if all_in_edge(model_prob=model_prob, price=candidate) >= float(min_edge):
            best_price = candidate
    return best_price


def next_passive_price(
    *,
    current_price: float,
    bid: float,
    ask: float,
    model_prob: float,
    min_edge: float,
    tick: float = 0.01,
    repost_count: int = 0,
) -> D1YesLottoDecision:
    max_price = max_executable_price(model_prob=model_prob, min_edge=min_edge, tick=tick)
    if max_price is None:
        return D1YesLottoDecision("cancel", None, "cancel_edge_gone", None)

    current_price = float(current_price or 0.0)
    bid = float(bid or 0.0)
    ask = float(ask or 0.0)
    passive_ceiling = max_price
    if ask > 0:
        passive_ceiling = min(passive_ceiling, round(ask - tick, 2))
    if passive_ceiling <= 0:
        return D1YesLottoDecision("hold", None, None, None)

    next_price = round(min(passive_ceiling, max(current_price, bid) + tick), 2)
    if next_price <= current_price:
        return D1YesLottoDecision("hold", None, None, None)

    stage = f"improve_{int(repost_count) + 1}"
    return D1YesLottoDecision("repost", next_price, None, stage)


def final_cross_decision(
    *,
    ask: float,
    model_prob: float,
    min_edge: float,
) -> D1YesLottoDecision:
    ask = float(ask or 0.0)
    if ask <= 0:
        return D1YesLottoDecision("cancel", None, "cancel_price_not_lotto", None)
    if ask >= LOTTO_PRICE_CEILING:
        return D1YesLottoDecision("cancel", None, "cancel_price_not_lotto", None)
    if all_in_edge(model_prob=float(model_prob), price=ask) < float(min_edge):
        return D1YesLottoDecision("cancel", None, "cancel_edge_gone", None)
    return D1YesLottoDecision("cross", round(ask, 2), None, "cross")
```

- [ ] **Step 4: Run helper tests**

Run:

```bash
pytest tests/test_d1_yes_lotto_balanced_execution.py -q
```

Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add v2/d1_yes_lotto_execution.py tests/test_d1_yes_lotto_balanced_execution.py
git commit -m "feat: add d1 yes lotto fill decision helpers"
```

---

## Task 3: Add Order Metadata Columns And Plumbing

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write failing schema/plumbing test**

Add to `tests/test_oms.py`:

```python
def test_oms_schema_adds_d1_yes_lotto_execution_metadata(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:")

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())

    OMS(redis=_Redis(), mode="live")

    columns = {row[1] for row in raw.execute("PRAGMA table_info(v2_orders)").fetchall()}
    raw.close()

    assert "attempt_started_at" in columns
    assert "repost_count" in columns
    assert "execution_stage" in columns
    assert "terminal_reason" in columns
```

- [ ] **Step 2: Run the failing schema test**

Run:

```bash
pytest tests/test_oms.py::test_oms_schema_adds_d1_yes_lotto_execution_metadata -q
```

Expected: fail because columns are absent.

- [ ] **Step 3: Add schema migrations**

In `v2/oms.py`, inside `_ensure_tables()` after existing `execution_algo` migration, add:

```python
            for column_name, column_sql in (
                ("attempt_started_at", "TEXT"),
                ("repost_count", "INTEGER DEFAULT 0"),
                ("execution_stage", "TEXT"),
                ("terminal_reason", "TEXT"),
            ):
                try:
                    conn.execute(f"ALTER TABLE v2_orders ADD COLUMN {column_name} {column_sql}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        log.error("Failed to add %s column: %s", column_name, e)
                        raise
```

- [ ] **Step 4: Extend order insert column list**

In `_insert_order()`, add the four new fields to the `INSERT` column list and values list:

```python
                    order.get("attempt_started_at"),
                    order.get("repost_count", 0),
                    order.get("execution_stage"),
                    order.get("terminal_reason"),
```

The new columns should be appended after `latency_ms` and before timestamps, so older column order remains readable.

- [ ] **Step 5: Populate metadata in new order dicts**

In `on_signal()`, when building `order`, add:

```python
            "attempt_started_at": signal.get("_attempt_started_at") or now,
            "repost_count": int(signal.get("_repost_count") or 0),
            "execution_stage": signal.get("_execution_stage") or (
                v2cfg.V2_D1_YES_LOTTO_STAGE_PASSIVE
                if self.mode == "live" and self._is_d1_yes_lotto_signal(signal)
                else None
            ),
            "terminal_reason": signal.get("_terminal_reason"),
```

In `_build_rejected_order()`, add:

```python
            "attempt_started_at": signal.get("_attempt_started_at") or now,
            "repost_count": int(signal.get("_repost_count") or 0),
            "execution_stage": signal.get("_execution_stage"),
            "terminal_reason": signal.get("_terminal_reason") or reject_reason,
```

- [ ] **Step 6: Run schema/plumbing test**

Run:

```bash
pytest tests/test_oms.py::test_oms_schema_adds_d1_yes_lotto_execution_metadata -q
```

Expected: pass.

- [ ] **Step 7: Run existing D1 YES lotto metrics tests**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py -q
```

Expected: pass. Update the fixture schemas in `tests/test_d1_yes_lotto_sleeve.py` to include the four new nullable columns exactly as shown in Task 7 before rerunning if needed.

- [ ] **Step 8: Commit**

```bash
git add v2/oms.py tests/test_oms.py tests/test_d1_yes_lotto_sleeve.py
git commit -m "feat: track d1 yes lotto execution metadata"
```

---

## Task 4: Add D1 YES Lotto Fast Revalidation Selector

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write selector test**

Add to `tests/test_oms.py`:

```python
def test_get_open_d1_yes_lotto_orders_filters_to_live_lotto_rows(monkeypatch):
    from v2.oms import OMS

    raw = sqlite3.connect(":memory:")

    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return raw.execute(*args, **kwargs)

        def commit(self):
            return raw.commit()

        def close(self):
            pass

    class _Redis:
        async def hgetall(self, key):
            return {}

    monkeypatch.setattr("v2.oms.get_conn", lambda name="trading": _ConnProxy())
    oms = OMS(redis=_Redis(), mode="live")
    now = "2026-05-12T12:00:00+00:00"
    rows = [
        ("Toronto", "2026-05-13", "18°C", "YES", 0.05, 5.0, 0.08, "acked", "live", "d1_yes_lotto_limit_escalation", 18),
        ("Toronto", "2026-05-13", "19°C", "NO", 0.05, 5.0, 0.08, "acked", "live", "passive_limit", 18),
        ("Toronto", "2026-05-13", "20°C", "YES", 0.12, 5.0, 0.08, "acked", "live", "passive_limit", 18),
        ("Toronto", "2026-05-13", "21°C", "YES", 0.05, 5.0, 0.08, "filled", "live", "d1_yes_lotto_limit_escalation", 18),
        ("Toronto", "2026-05-13", "22°C", "YES", 0.05, 5.0, 0.08, "acked", "dry", "d1_yes_lotto_limit_escalation", 18),
        ("Toronto", "2026-05-14", "23°C", "YES", 0.05, 5.0, 0.08, "acked", "live", "d1_yes_lotto_limit_escalation", 42),
    ]
    raw.executemany(
        """INSERT INTO v2_orders (
            ts, city, market_date, bucket, side, price, size_usd, shares, edge,
            status, mode, execution_algo, lead_hours, created_at, updated_at,
            attempt_started_at, repost_count, execution_stage
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 100, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'passive')""",
        [(now, *row, now, now, now) for row in rows],
    )
    raw.commit()

    orders = oms._get_open_d1_yes_lotto_orders()

    assert len(orders) == 1
    assert orders[0]["bucket"] == "18°C"
    assert orders[0]["execution_stage"] == "passive"

    raw.close()
```

- [ ] **Step 2: Run selector test and confirm failure**

Run:

```bash
pytest tests/test_oms.py::test_get_open_d1_yes_lotto_orders_filters_to_live_lotto_rows -q
```

Expected: fail because `_get_open_d1_yes_lotto_orders()` does not exist.

- [ ] **Step 3: Implement selector**

In `v2/oms.py`, near `_get_open_unfilled_orders()`, add:

```python
    def _get_open_d1_yes_lotto_orders(self) -> list[dict]:
        """Return open live D1 YES lotto orders for fast revalidation."""
        if self.mode != "live":
            return []
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            rows = conn.execute(
                """SELECT id, city, market_date, bucket, side, price, edge,
                          clob_order_id, status, created_at, updated_at, lead_hours,
                          size_usd, shares, execution_algo, signal_source, condition_id,
                          clob_token_id, attempt_started_at, repost_count, execution_stage
                FROM v2_orders
                WHERE mode = 'live'
                  AND side = 'YES'
                  AND price > 0
                  AND price < ?
                  AND status IN ('sent', 'acked', 'partial')
                  AND execution_algo IN ('passive_limit_yes_lotto', 'd1_yes_lotto_limit_escalation')
                ORDER BY created_at""",
                [v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE],
            ).fetchall()
            orders = []
            for r in rows:
                order = {
                    "id": r[0],
                    "city": r[1],
                    "market_date": r[2],
                    "bucket": r[3],
                    "side": r[4],
                    "price": r[5],
                    "edge": r[6],
                    "clob_order_id": r[7],
                    "status": r[8],
                    "created_at": r[9],
                    "updated_at": r[10],
                    "lead_hours": r[11],
                    "size_usd": r[12],
                    "shares": r[13],
                    "execution_algo": r[14],
                    "signal_source": r[15],
                    "condition_id": r[16],
                    "clob_token_id": r[17],
                    "attempt_started_at": r[18] or r[9],
                    "repost_count": int(r[19] or 0),
                    "execution_stage": r[20],
                }
                if v2cfg.is_d1_yes_lotto_live_lead_hours(order["lead_hours"]):
                    orders.append(order)
            return orders
        finally:
            conn.close()
```

- [ ] **Step 4: Run selector test**

Run:

```bash
pytest tests/test_oms.py::test_get_open_d1_yes_lotto_orders_filters_to_live_lotto_rows -q
```

Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: select open d1 yes lotto orders for fast revalidation"
```

---

## Task 5: Implement Bounded Repost And Final Cross Logic

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write OMS helper tests for replacement signal metadata**

Add to `tests/test_oms.py`:

```python
def test_d1_yes_lotto_replacement_signal_preserves_attempt_metadata():
    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    order = {
        "id": 123,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "signal_source": "ols",
        "lead_hours": 18,
        "condition_id": "cond",
        "clob_token_id": "token",
        "clob_order_id": "0xold",
        "attempt_started_at": "2026-05-12T12:00:00+00:00",
        "repost_count": 2,
    }

    replacement = oms._build_d1_yes_lotto_replacement_signal(
        order=order,
        current_edge=0.07,
        next_price=0.06,
        remaining_usd=8.0,
        execution_stage="improve_3",
    )

    assert replacement["price"] == 0.06
    assert replacement["size_usd"] == 8.0
    assert replacement["_attempt_started_at"] == "2026-05-12T12:00:00+00:00"
    assert replacement["_repost_count"] == 3
    assert replacement["_execution_stage"] == "improve_3"
    assert replacement["_reprice_cancel_clob_id"] == "0xold"
    assert replacement["_reprice_cancel_db_id"] == 123
```

- [ ] **Step 2: Run the replacement signal test**

Run:

```bash
pytest tests/test_oms.py::test_d1_yes_lotto_replacement_signal_preserves_attempt_metadata -q
```

Expected: fail because the method does not accept `execution_stage` and does not preserve metadata.

- [ ] **Step 3: Update replacement signal builder**

Change `_build_d1_yes_lotto_replacement_signal()` signature:

```python
    def _build_d1_yes_lotto_replacement_signal(
        self,
        *,
        order: dict,
        current_edge: float,
        next_price: float,
        remaining_usd: float,
        execution_stage: str,
    ) -> dict:
```

Return payload should include:

```python
            "_attempt_started_at": order.get("attempt_started_at") or order.get("created_at"),
            "_repost_count": int(order.get("repost_count") or 0) + 1,
            "_execution_stage": execution_stage,
```

- [ ] **Step 4: Run replacement signal test**

Run:

```bash
pytest tests/test_oms.py::test_d1_yes_lotto_replacement_signal_preserves_attempt_metadata -q
```

Expected: pass.

- [ ] **Step 5: Write revalidation decision tests**

Add tests that mock the expensive dependencies:

```python
@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_reposts_before_final_cross(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=130)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.04,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 250.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 0,
        "execution_stage": "passive",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.04}

    async def depth(token_id):
        return {"bid": 0.05, "ask": 0.08, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["reposted"] == 1
    assert posted[0]["price"] == 0.06
    assert posted[0]["_execution_stage"] == "improve_1"
```

Add final-cross test:

```python
@pytest.mark.asyncio
async def test_d1_yes_lotto_revalidation_crosses_after_attempt_window(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from v2.oms import OMS

    class _Redis:
        async def hgetall(self, key):
            return {}

    oms = OMS(redis=_Redis(), mode="live")
    old = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    order = {
        "id": 1,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.08,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": old,
        "attempt_started_at": old,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 125.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
    }
    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.08}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    posted = []

    async def on_signal(signal):
        posted.append(signal)
        return {"id": 2}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["crossed"] == 1
    assert posted[0]["price"] == 0.09
    assert posted[0]["_execution_stage"] == "cross"
```

- [ ] **Step 6: Run revalidation tests and confirm failure**

Run:

```bash
pytest tests/test_oms.py::test_d1_yes_lotto_revalidation_reposts_before_final_cross tests/test_oms.py::test_d1_yes_lotto_revalidation_crosses_after_attempt_window -q
```

Expected: fail because `revalidate_d1_yes_lotto_orders()` does not exist.

- [ ] **Step 7: Implement revalidation method**

In `v2/oms.py`, import helper functions at method scope to avoid startup cycles:

```python
from v2.d1_yes_lotto_execution import final_cross_decision, next_passive_price
```

Add method near `revalidate_open_orders()`:

```python
    async def revalidate_d1_yes_lotto_orders(self) -> dict:
        """Fast live D1 YES lotto revalidation: reprice, final-cross, or cancel."""
        stats = {
            "checked": 0,
            "reposted": 0,
            "crossed": 0,
            "cancelled": 0,
            "kept": 0,
            "errors": 0,
        }
        if self.mode != "live":
            return stats

        from datetime import datetime, timezone

        from v2.d1_yes_lotto_execution import final_cross_decision, next_passive_price

        now = datetime.now(timezone.utc)
        orders = await asyncio.to_thread(self._get_open_d1_yes_lotto_orders)
        for order in orders:
            stats["checked"] += 1
            try:
                attempt_started = datetime.fromisoformat(
                    str(order.get("attempt_started_at") or order.get("created_at")).replace("Z", "+00:00")
                )
                if attempt_started.tzinfo is None:
                    attempt_started = attempt_started.replace(tzinfo=timezone.utc)
                attempt_age_s = (now - attempt_started).total_seconds()

                edge_context = await self._get_current_edge_context(
                    order["city"], order["market_date"], order["bucket"], order["side"]
                )
                model_prob = None
                current_edge = None
                if edge_context is not None:
                    model_prob = edge_context.get("model_prob")
                    current_edge = edge_context.get("edge")
                if model_prob is None:
                    try:
                        model_prob = float(order.get("price")) + float(current_edge)
                    except (TypeError, ValueError):
                        model_prob = None
                if model_prob is None:
                    if await self._cancel_order(
                        order, v2cfg.V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE
                    ):
                        stats["cancelled"] += 1
                    else:
                        stats["errors"] += 1
                    continue

                depth = await self._read_book_depth(order.get("clob_token_id"))
                bid = float(depth.get("bid") or 0.0)
                ask = float(depth.get("ask") or 0.0)
                current_price = float(order.get("price") or 0.0)
                filled_shares = await asyncio.to_thread(
                    self._get_recorded_cumulative_fill, int(order["id"])
                )
                remaining_usd = max(
                    0.0,
                    float(order.get("size_usd") or 0.0) - filled_shares * current_price,
                )
                if remaining_usd < v2cfg.V2_D1_YES_LOTTO_MIN_TICKET_USD:
                    terminal = (
                        v2cfg.V2_D1_YES_LOTTO_TERMINAL_PARTIAL_THEN_CANCEL
                        if filled_shares > 0
                        else v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE
                    )
                    if await self._cancel_order(order, terminal):
                        stats["cancelled"] += 1
                    else:
                        stats["errors"] += 1
                    continue

                repost_count = int(order.get("repost_count") or 0)
                if (
                    attempt_age_s >= v2cfg.V2_D1_YES_LOTTO_MAX_ATTEMPT_AGE_S
                    or repost_count >= v2cfg.V2_D1_YES_LOTTO_PASSIVE_IMPROVEMENTS_BEFORE_CROSS
                ):
                    decision = final_cross_decision(
                        ask=ask,
                        model_prob=float(model_prob),
                        min_edge=v2cfg.V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE,
                    )
                    if decision.action == "cross" and decision.price is not None:
                        replacement = self._build_d1_yes_lotto_replacement_signal(
                            order=order,
                            current_edge=float(current_edge or 0.0),
                            next_price=decision.price,
                            remaining_usd=remaining_usd,
                            execution_stage=v2cfg.V2_D1_YES_LOTTO_STAGE_CROSS,
                        )
                        if await self.on_signal(replacement):
                            stats["crossed"] += 1
                        else:
                            stats["errors"] += 1
                        continue
                    terminal = decision.terminal_reason or v2cfg.V2_D1_YES_LOTTO_TERMINAL_STALE
                    if await self._cancel_order(order, terminal):
                        stats["cancelled"] += 1
                    else:
                        stats["errors"] += 1
                    continue

                decision = next_passive_price(
                    current_price=current_price,
                    bid=bid,
                    ask=ask,
                    model_prob=float(model_prob),
                    min_edge=v2cfg.V2_D1_YES_LOTTO_FINAL_CROSS_MIN_EDGE,
                    tick=v2cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP,
                    repost_count=repost_count,
                )
                if decision.action == "repost" and decision.price is not None:
                    replacement = self._build_d1_yes_lotto_replacement_signal(
                        order=order,
                        current_edge=float(current_edge or 0.0),
                        next_price=decision.price,
                        remaining_usd=remaining_usd,
                        execution_stage=decision.stage or v2cfg.V2_D1_YES_LOTTO_STAGE_IMPROVE,
                    )
                    if await self.on_signal(replacement):
                        stats["reposted"] += 1
                    else:
                        stats["errors"] += 1
                    continue
                if decision.action == "cancel":
                    if await self._cancel_order(
                        order,
                        decision.terminal_reason or v2cfg.V2_D1_YES_LOTTO_TERMINAL_EDGE_GONE,
                    ):
                        stats["cancelled"] += 1
                    else:
                        stats["errors"] += 1
                    continue
                stats["kept"] += 1
            except Exception:
                log.exception("D1 YES lotto revalidation error for order %s", order.get("id"))
                stats["errors"] += 1
        if stats["checked"]:
            log.info(
                "D1 YES LOTTO REVAL: checked=%d reposted=%d crossed=%d cancelled=%d kept=%d errors=%d",
                stats["checked"],
                stats["reposted"],
                stats["crossed"],
                stats["cancelled"],
                stats["kept"],
                stats["errors"],
            )
        return stats
```

- [ ] **Step 8: Update `_cancel_order()` to persist terminal reason**

Change SQL inside `_cancel_order()`:

```python
                """UPDATE v2_orders
                   SET status = 'cancelled',
                       terminal_reason = COALESCE(?, terminal_reason),
                       updated_at = ?
                   WHERE id = ?""",
                [reason, now, order_id],
```

This preserves old behavior and adds observability. Tests that create hand-rolled `v2_orders` schemas must include `terminal_reason` after this task.

- [ ] **Step 9: Run revalidation tests**

Run:

```bash
pytest tests/test_oms.py::test_d1_yes_lotto_replacement_signal_preserves_attempt_metadata tests/test_oms.py::test_d1_yes_lotto_revalidation_reposts_before_final_cross tests/test_oms.py::test_d1_yes_lotto_revalidation_crosses_after_attempt_window -q
```

Expected: pass.

- [ ] **Step 10: Commit**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: add d1 yes lotto balanced revalidation"
```

---

## Task 6: Start The Fast Revalidation Loop

**Files:**
- Modify: `v2/oms.py`
- Modify: `v2/main.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Add loop method test**

Add to `tests/test_oms.py`:

```python
def test_d1_yes_lotto_revalidation_interval_uses_config():
    from v2 import config as v2cfg

    assert v2cfg.V2_D1_YES_LOTTO_REVAL_INTERVAL_S == 30
```

This test is intentionally simple; the async infinite loop itself is verified through `main.py` task wiring and the `revalidate_d1_yes_lotto_orders()` tests.

- [ ] **Step 2: Implement loop method**

In `v2/oms.py`, add near `order_revalidation_loop()`:

```python
    async def d1_yes_lotto_revalidation_loop(self, interval_s: int | None = None):
        """Fast lifecycle loop for live D1 YES lotto orders."""
        if self.mode != "live":
            log.info("D1 YES lotto revalidation skipped (mode=%s)", self.mode)
            return
        if interval_s is None:
            interval_s = v2cfg.V2_D1_YES_LOTTO_REVAL_INTERVAL_S
        log.info("D1 YES lotto revalidation starting (interval=%ds)", interval_s)
        while True:
            try:
                await asyncio.sleep(interval_s)
                await self.revalidate_d1_yes_lotto_orders()
            except asyncio.CancelledError:
                log.info("D1 YES lotto revalidation cancelled")
                break
            except Exception:
                log.exception("D1 YES lotto revalidation loop error — will retry")
```

- [ ] **Step 3: Wire loop in `v2/main.py`**

Find where `order_revalidation_loop()` is appended. Add this immediately after the live OMS revalidation task:

```python
    if trade_mode == "live":
        tasks.append(
            asyncio.create_task(
                oms.d1_yes_lotto_revalidation_loop(),
                name="order_reval_d1_yes_lotto",
            )
        )
```

Do not add this loop for `dry_oms`; dry run is a signal benchmark and should not simulate live passive-cross mechanics unless a separate dry execution simulator is later specified.

- [ ] **Step 4: Add main task wiring regression**

If there is an existing `tests/test_main.py` or task list test, add an assertion that the task name `order_reval_d1_yes_lotto` is present for live mode and absent for dry-only mode. If no such test harness exists, add this command to manual smoke verification in Task 10 instead of building a large main-loop fixture.

- [ ] **Step 5: Run targeted tests**

Run:

```bash
pytest tests/test_oms.py::test_d1_yes_lotto_revalidation_interval_uses_config -q
```

Expected: pass.

- [ ] **Step 6: Commit**

```bash
git add v2/oms.py v2/main.py tests/test_oms.py
git commit -m "feat: run d1 yes lotto fast revalidation loop"
```

---

## Task 7: Extend Metrics Report For Fill Quality

**Files:**
- Modify: `scripts/report_d1_yes_lotto_metrics.py`
- Modify: `tests/test_d1_yes_lotto_sleeve.py`

- [ ] **Step 1: Extend test schema fixture**

In `tests/test_d1_yes_lotto_sleeve.py`, update `_create_full_schema()` `v2_orders` table to include:

```sql
attempt_started_at TEXT,
updated_at TEXT,
execution_stage TEXT,
terminal_reason TEXT
```

Update `_insert_order()` default row with:

```python
        "attempt_started_at": now,
        "updated_at": now,
        "execution_stage": "passive",
        "terminal_reason": None,
```

- [ ] **Step 2: Write metrics expectation test**

Add:

```python
def test_d1_yes_lotto_metrics_exposes_execution_quality(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    conn = _connect(db_path)
    _create_full_schema(conn)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    old = now - timedelta(seconds=180)
    _insert_order(
        conn,
        id=1,
        mode="live",
        status="cancelled",
        execution_stage="improve_2",
        terminal_reason="cancel_stale",
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
        repost_count=2,
    )
    _insert_order(
        conn,
        id=2,
        mode="live",
        status="filled",
        execution_stage="cross",
        terminal_reason="filled",
        attempt_started_at=old.isoformat(),
        updated_at=now.isoformat(),
        price=0.09,
        size_usd=9.0,
    )
    conn.execute(
        """INSERT INTO v2_positions
           (order_id, city, market_date, bucket, side, cost_basis, status, mode, pnl)
           VALUES (2, 'Austin', '2026-05-12', '80-81', 'YES', 9.0, 'open', 'live', 0.0)"""
    )
    conn.execute(
        "INSERT INTO v2_fills (order_id, fill_ts, shares_filled, fill_price) VALUES (2, ?, 100, 0.09)",
        [now.isoformat()],
    )
    conn.commit()
    conn.close()

    payload = report_d1_yes_lotto_metrics.build_report(db_path, mode="live", hours=48)

    summary = payload["summary"]
    assert summary["cross_fill_count"] == 1
    assert summary["passive_fill_count"] == 0
    assert summary["cancelled_unfilled_count"] == 1
    assert summary["avg_cancel_age_s"] == 180.0
    assert payload["terminal_reasons"] == [
        {"reason": "cancel_stale", "count": 1, "size_usd": 100.0},
        {"reason": "filled", "count": 1, "size_usd": 9.0},
    ]
    assert payload["execution_stages"] == [
        {"stage": "cross", "count": 1, "size_usd": 9.0},
        {"stage": "improve_2", "count": 1, "size_usd": 100.0},
    ]
```

- [ ] **Step 3: Run metrics test and confirm failure**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py::test_d1_yes_lotto_metrics_exposes_execution_quality -q
```

Expected: fail because summary keys are missing.

- [ ] **Step 4: Extend report column selection**

In `scripts/report_d1_yes_lotto_metrics.py`, add optional columns in `_fetch_orders()`:

```python
        _select_column(columns, "updated_at"),
        _select_column(columns, "attempt_started_at"),
        _select_column(columns, "execution_stage"),
        _select_column(columns, "terminal_reason"),
```

- [ ] **Step 5: Add helper functions**

Add:

```python
def _age_seconds(start: Any, end: Any) -> float | None:
    parsed_start = _parse_ts(start)
    parsed_end = _parse_ts(end)
    if parsed_start is None or parsed_end is None:
        return None
    return round((parsed_end - parsed_start).total_seconds(), 1)


def _group_label_counts(
    orders: list[dict[str, Any]],
    *,
    label_key: str,
    output_key: str,
    has_size: bool,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for order in orders:
        label = _safe_label(order.get(label_key), "unknown")
        row = grouped.setdefault(label, {output_key: label, "count": 0, "size_usd": 0.0})
        row["count"] += 1
        if has_size:
            row["size_usd"] += _safe_float(order.get("size_usd"), 0.0) or 0.0
    return sorted(
        (
            {
                output_key: row[output_key],
                "count": row["count"],
                "size_usd": round(row["size_usd"], 2),
            }
            for row in grouped.values()
        ),
        key=lambda row: (-row["count"], row[output_key]),
    )
```

- [ ] **Step 6: Extend summary calculation**

In `build_report_from_conn()`, after cancel count:

```python
    crossed_order_ids = {
        order["order_key"]
        for order in orders
        if _safe_label(order.get("execution_stage"), "").lower() == "cross"
    }
    passive_order_ids = {
        order["order_key"]
        for order in orders
        if _safe_label(order.get("execution_stage"), "").lower() in {"passive", "improve", "improve_1", "improve_2", "improve_3", "improve_4"}
    }
    filled_order_ids = {
        order["order_key"]
        for order in orders
        if _status(order.get("status")) == "filled"
    }
    cancel_ages = [
        _age_seconds(order.get("attempt_started_at") or order.get("created_at"), order.get("updated_at"))
        for order in orders
        if _status(order.get("status")) in {"cancelled", "canceled"}
    ]
    cancel_ages = [age for age in cancel_ages if age is not None]
    cancelled_unfilled_count = sum(
        1
        for order in orders
        if _status(order.get("status")) in {"cancelled", "canceled"}
        and order["order_key"] not in filled_order_ids
    )
```

Add summary keys:

```python
        "cross_fill_count": len(filled_order_ids & crossed_order_ids),
        "passive_fill_count": len(filled_order_ids & passive_order_ids),
        "cancelled_unfilled_count": cancelled_unfilled_count,
        "avg_cancel_age_s": round(sum(cancel_ages) / len(cancel_ages), 1) if cancel_ages else None,
```

Add payload keys:

```python
        "terminal_reasons": _group_label_counts(
            orders,
            label_key="terminal_reason",
            output_key="reason",
            has_size=has_size,
        ),
        "execution_stages": _group_label_counts(
            orders,
            label_key="execution_stage",
            output_key="stage",
            has_size=has_size,
        ),
```

- [ ] **Step 7: Update markdown output**

In `render_markdown()`, add summary rows:

```python
["Cross fills", summary["cross_fill_count"]],
["Passive fills", summary["passive_fill_count"]],
["Cancelled unfilled", summary["cancelled_unfilled_count"]],
["Avg cancel age seconds", summary["avg_cancel_age_s"]],
```

Add sections for terminal reasons and execution stages using the same table rendering pattern as reject reasons.

- [ ] **Step 8: Run metrics tests**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py -q
```

Expected: pass.

- [ ] **Step 9: Commit**

```bash
git add scripts/report_d1_yes_lotto_metrics.py tests/test_d1_yes_lotto_sleeve.py
git commit -m "feat: report d1 yes lotto fill quality"
```

---

## Task 8: Extend Dashboard Summary Fields

**Files:**
- Modify: `dashboard_v2_api.py`
- Modify: `tests/test_d1_yes_lotto_sleeve.py`

- [ ] **Step 1: Write dashboard API expectation**

Extend `test_dashboard_api_exposes_d1_yes_lotto_summary()` in `tests/test_d1_yes_lotto_sleeve.py` with assertions:

```python
    assert payload["summary"]["cross_fill_count"] == 1
    assert payload["summary"]["passive_fill_count"] == 0
    assert payload["summary"]["cancelled_unfilled_count"] == 1
    assert payload["summary"]["avg_cancel_age_s"] == 180.0
    assert payload["terminal_reasons"][0]["reason"] == "cancel_stale"
    assert payload["execution_stages"][0]["stage"] == "cross"
```

Seed the fixture with one cancelled stale order and one filled cross order as in Task 7.

- [ ] **Step 2: Run dashboard test and confirm failure**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py::test_dashboard_api_exposes_d1_yes_lotto_summary -q
```

Expected: fail because dashboard summary does not expose those keys.

- [ ] **Step 3: Reuse report builder in dashboard**

In `dashboard_v2_api.py`, locate the D1 YES lotto summary endpoint/helper. Replace duplicated SQL with:

```python
from scripts.report_d1_yes_lotto_metrics import build_report
```

Then return:

```python
return build_report(DB_PATHS["trading"], mode="live", hours=24)
```

If the endpoint already wraps errors, keep the wrapper and only swap the payload construction. If direct import creates a circular import, move shared report construction into a small import-safe function inside `scripts/report_d1_yes_lotto_metrics.py`; do not duplicate metric SQL.

- [ ] **Step 4: Run dashboard test**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py::test_dashboard_api_exposes_d1_yes_lotto_summary -q
```

Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add dashboard_v2_api.py tests/test_d1_yes_lotto_sleeve.py
git commit -m "feat: expose d1 yes lotto fill quality on dashboard api"
```

---

## Task 9: Add End-To-End Mock Flow

**Files:**
- Create: `tests/test_e2e_d1_yes_lotto_balanced_fill.py`

- [ ] **Step 1: Write E2E test**

Create `tests/test_e2e_d1_yes_lotto_balanced_fill.py`:

```python
import asyncio
from datetime import datetime, timedelta, timezone

import pytest


@pytest.mark.asyncio
async def test_d1_yes_lotto_passive_reprice_cross_fill_flow(monkeypatch, tmp_path):
    from v2.oms import OMS

    class Redis:
        async def hgetall(self, key):
            return {}

    class Exchange:
        def __init__(self):
            self.cancelled = []

        async def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return True

    oms = OMS(redis=Redis(), mode="live")
    oms.exchange = Exchange()

    attempt_start = (datetime.now(timezone.utc) - timedelta(seconds=330)).isoformat()
    order = {
        "id": 101,
        "city": "Toronto",
        "market_date": "2026-05-13",
        "bucket": "18°C",
        "side": "YES",
        "price": 0.08,
        "edge": 0.08,
        "clob_order_id": "0xold",
        "status": "acked",
        "created_at": attempt_start,
        "attempt_started_at": attempt_start,
        "lead_hours": 18,
        "size_usd": 10.0,
        "shares": 125.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond",
        "clob_token_id": "token",
        "repost_count": 4,
        "execution_stage": "improve_4",
    }

    monkeypatch.setattr(oms, "_get_open_d1_yes_lotto_orders", lambda: [order])
    monkeypatch.setattr(oms, "_get_recorded_cumulative_fill", lambda order_id: 0.0)

    async def edge_context(*args, **kwargs):
        return {"edge": 0.08, "model_prob": 0.13, "market_price": 0.08}

    async def depth(token_id):
        return {"bid": 0.08, "ask": 0.09, "ask_depth": 100, "bid_depth": 100}

    created = []

    async def on_signal(signal):
        created.append(signal)
        return {"id": 202, "status": "new"}

    monkeypatch.setattr(oms, "_get_current_edge_context", edge_context)
    monkeypatch.setattr(oms, "_read_book_depth", depth)
    monkeypatch.setattr(oms, "on_signal", on_signal)

    stats = await oms.revalidate_d1_yes_lotto_orders()

    assert stats["crossed"] == 1
    assert created == [
        {
            "city": "Toronto",
            "market_date": "2026-05-13",
            "bucket": "18°C",
            "side": "YES",
            "price": 0.09,
            "size_usd": 10.0,
            "edge": 0.08,
            "signal_source": "ols",
            "lead_hours": 18,
            "order_action": "BUY",
            "condition_id": "cond",
            "clob_token_id": "token",
            "_execution_algo_hint": "d1_yes_lotto_limit_escalation",
            "_reprice_cancel_clob_id": "0xold",
            "_reprice_cancel_db_id": 101,
            "_attempt_started_at": attempt_start,
            "_repost_count": 5,
            "_execution_stage": "cross",
        }
    ]
```

- [ ] **Step 2: Run E2E test**

Run:

```bash
pytest tests/test_e2e_d1_yes_lotto_balanced_fill.py -q
```

Expected: pass after Tasks 5-6.

- [ ] **Step 3: Commit**

```bash
git add tests/test_e2e_d1_yes_lotto_balanced_fill.py
git commit -m "test: cover d1 yes lotto balanced fill e2e"
```

---

## Task 10: Regression, Smoke, And Operational Verification

**Files:**
- No code files unless failures require fixes.

- [ ] **Step 1: Run targeted regression suite**

Run:

```bash
pytest \
  tests/test_v2_config.py \
  tests/test_execution_yes_lotto.py \
  tests/test_d1_yes_lotto_balanced_execution.py \
  tests/test_d1_yes_lotto_sleeve.py \
  tests/test_oms.py \
  tests/test_e2e_d1_yes_lotto_balanced_fill.py \
  -q
```

Expected: pass.

- [ ] **Step 2: Run smoke metrics command**

Run:

```bash
.venv/bin/python -m scripts.report_d1_yes_lotto_metrics --mode live --hours 24 --json
```

Expected:

- Exit code `0`.
- JSON includes `summary.cross_fill_count`, `summary.cancelled_unfilled_count`, `terminal_reasons`, and `execution_stages`.

- [ ] **Step 3: Run post-restart gate**

Run:

```bash
V2_TRADE_MODE=live \
V2_LIVE_ORDER_PLACEMENT_ENABLED=true \
V2_D1_YES_LOTTO_LIVE_ENABLED=true \
.venv/bin/python -m scripts.post_restart_gate
```

Expected:

- No hard failure.
- Existing Story 23 analytics warnings may remain.
- No unreconciled CLOB/DB active-order mismatch introduced by this change.

- [ ] **Step 4: Run live open-order reconcile check**

Run:

```bash
.venv/bin/python - <<'PY'
import sqlite3
from v2.clob_client import create_clob_client, get_open_orders

client = create_clob_client()
open_orders = get_open_orders(client)
conn = sqlite3.connect("data/trading.db")
conn.row_factory = sqlite3.Row
db_active = conn.execute(
    "select id, city, bucket, side, clob_order_id from v2_orders where mode='live' and status in ('sent','acked','partial')"
).fetchall()
print({"clob_open_orders": len(open_orders), "db_active_orders": len(db_active)})
for row in db_active:
    print(dict(row))
conn.close()
PY
```

Expected:

- Command exits `0`.
- Counts are explainable. If CLOB has orders that DB lacks, stop and reconcile before deploy.

- [ ] **Step 5: Commit any verification fixes**

If verification requires code fixes:

```bash
git status --short
# Return to the task that owns the failing file, apply the smallest fix, then use that task-specific git add/commit command.
```

If no fixes are required, no commit is needed.

---

## Task 11: Deployment Runbook Update

**Files:**
- Modify: `docs/TODO.md`
- Modify: `docs/POST_RESTART_RUNBOOK.md`

- [ ] **Step 1: Add recurring analytics row**

In `docs/TODO.md`, add a daily row:

```markdown
| Daily | D1 YES lotto balanced fill review: attempts, ACKs, fills, cross fills, passive fills, cancelled-unfilled, avg cancel age, terminal reasons, OLS/XGB split, city split, PF/PnL | `python -m scripts.report_d1_yes_lotto_metrics --mode live --hours 24`; dashboard D1 YES lotto panel |
```

- [ ] **Step 2: Add post-restart monitor note**

In `docs/POST_RESTART_RUNBOOK.md`, add to the live order verification section:

```markdown
- D1 YES lotto balanced fill: after restart, confirm `order_reval_d1_yes_lotto` is running, `python -m scripts.report_d1_yes_lotto_metrics --mode live --hours 24 --json` returns the fill-quality fields, and CLOB open orders match active DB rows.
```

- [ ] **Step 3: Run docs grep sanity**

Run:

```bash
rg -n "D1 YES lotto balanced fill|order_reval_d1_yes_lotto|report_d1_yes_lotto_metrics" docs/TODO.md docs/POST_RESTART_RUNBOOK.md
```

Expected: both docs contain the new runbook references.

- [ ] **Step 4: Commit docs**

```bash
git add docs/TODO.md docs/POST_RESTART_RUNBOOK.md
git commit -m "docs: add d1 yes lotto fill monitoring runbook"
```

---

## Self-Review Checklist

Spec coverage:

- Passive first attempt: Tasks 2 and 5.
- Fast 30s revalidation: Tasks 1, 5, and 6.
- Five-minute hard attempt window: Tasks 1 and 5.
- Final cross only under `ask < 0.10` and all-in edge `>= 0.015`: Tasks 2 and 5.
- Minimum live ticket: Tasks 1 and 5.
- Metadata for passive/cross/cancel outcomes: Tasks 3, 7, and 8.
- Regression, smoke, and E2E: Tasks 9 and 10.
- Recurring analytics and runbook: Task 11.

Type consistency:

- `attempt_started_at`: `TEXT`, ISO timestamp.
- `repost_count`: `INTEGER`, default `0`.
- `execution_stage`: `TEXT`, values like `passive`, `improve_1`, `cross`.
- `terminal_reason`: `TEXT`, values like `cancel_stale`, `cancel_edge_gone`, `partial_then_cancel`.
- `D1YesLottoDecision.action`: one of `repost`, `cross`, `cancel`, `hold`.

No implementation placeholders:

- Every task has exact files, test names, commands, and expected outcomes.
- Implementation defaults are explicit: `30s`, `300s`, `$5`, `0.015`, `4` passive improvements.
