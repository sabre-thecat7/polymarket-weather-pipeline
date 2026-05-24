# D0 XGB Fixed TP Execution Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make D0 XGB fixed take-profit triggers submit real tracked SELL orders in live mode, make missed TP execution visible, and provide a safe live verification path whose SELL appears in Polymarket order/trade history.

**Architecture:** Keep realtime WebSocket TP execution as the primary path. Upgrade snapshot fallback from "activation/peak tracking only" to "trigger hint plus executable-book confirmation" for fixed TP: fallback may submit a SELL only after a current executable bid confirms the trigger. Add dashboard fields and recurring analytics so `exit_strategy` is not confused with a completed SELL.

**Tech Stack:** Python, SQLite, FastAPI dashboard API, existing V2 OMS/PositionManager/ExitMonitor, pytest, Polymarket CLOB V2 SDK/REST boundary.

---

## Current Failure Evidence

Toronto `2026-05-24 15°C YES` live position `8480` proves the bug:

- `entry_price = 0.08`
- `exit_strategy = d0_xgb_yes_lotto_fixed_tp`
- `tp_activation = 3.0`
- trigger price = `0.24`
- `v2_tp_events` shows `snapshot_fallback` activation at `0.255`
- `trail_peak = 0.453`
- no `v2_orders.order_action='SELL'` for `source_position_id=8480`

The existing realtime path can sell; manual verification produced a matched Polymarket SELL. The broken path is snapshot fallback: it writes `activation` and `peak`, but never calls the live OMS exit submitter.

## File Map

| File | Responsibility |
|---|---|
| `v2/exit_monitor.py` | Snapshot fallback stale-token sweep, TP activation/peak state, and new fallback fixed-TP execution handoff |
| `v2/position_manager.py` | Existing TP state machine and existing `submit_position_exit` callback usage; keep realtime behavior intact |
| `v2/oms.py` | Add executable exit bid helper for fallback and verification; keep SELL posting via `submit_position_exit` |
| `v2/main.py` | Wire ExitMonitor fallback execution handlers after OMS is constructed |
| `dashboard_v2_api.py` | Expose order action, exit reason, TP status, trigger price, peak, sell-order counts, and missed-trigger state |
| `scripts/report_d0_xgb_tp_vs_hold.py` | Add missed fixed-TP trigger counts and details |
| `scripts/verify_fixed_tp_live_sell.py` | Safe explicit live verification tool for one small TP SELL |
| `scripts/recurring_analytics.py` | Ensure recurring TP report carries the new missed-trigger fields |
| `docs/RECURRING_ANALYTICS.md` | Document zero missed fixed-TP triggers as a daily green condition |
| `docs/OPS_COMMANDS.md` | Add operator command for TP audit and verification |
| `tests/test_exit_monitor_fallback.py` | Unit tests for fallback fixed-TP execution and block reasons |
| `tests/test_exit_monitor_fallback_e2e.py` | E2E fallback-trigger-to-SELL test using mocked handlers |
| `tests/test_d0_xgb_tp_vs_hold_report.py` | Report tests for missed-trigger accounting |
| `tests/test_d0_xgb_running_max_dashboard.py` and `tests/test_dashboard_dry_budget_origin.py` | Dashboard/API visibility tests |
| `tests/test_fixed_tp_live_sell_verifier.py` | Verification script safety and output tests |

---

## Task 0: Start From a Clean Branch

**Files:** none

- [ ] **Step 1: Check current branch and status**

Run:

```bash
git status --short
git branch --show-current
```

Expected:

- No uncommitted user work in files this plan touches.
- If currently on a feature branch, commit or stash only your own work before switching.

- [ ] **Step 2: Create the working branch**

Run:

```bash
git switch main
git pull --ff-only
git switch -c fix-d0-xgb-fixed-tp-execution
```

Expected:

- Branch is `fix-d0-xgb-fixed-tp-execution`.

---

## Task 1: Add Failing Tests for Snapshot Fallback Fixed-TP SELL Execution

**Files:**
- Modify: `tests/test_exit_monitor_fallback.py`
- Modify: `tests/test_exit_monitor_fallback_e2e.py`

- [ ] **Step 1: Replace the old "fallback never sells" safety test with explicit confirmed-sell behavior**

In `tests/test_exit_monitor_fallback.py`, replace `test_sweep_never_inserts_v2_orders_row` with these tests:

```python
@pytest.mark.asyncio
async def test_sweep_submits_fixed_tp_exit_when_book_confirms_trigger(fallback_db):
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    pos_id = _seed_position(
        fallback_db,
        tp_activation=3.0,
        tp_activated=0,
        trail_peak=0.08,
        entry=0.08,
        exit_strategy="d0_xgb_yes_lotto_fixed_tp",
    )
    submitted = []

    async def fake_get_snapshot(city, market_date, bucket):
        return 0.26

    async def fake_get_executable_exit_price(position):
        assert position["id"] == pos_id
        return {
            "price": 0.25,
            "source": "mock_book",
            "reason": None,
        }

    async def fake_submit_exit_order(position, *, exit_price, take_pct, exit_reason):
        submitted.append(
            {
                "position_id": position["id"],
                "exit_price": exit_price,
                "take_pct": take_pct,
                "exit_reason": exit_reason,
            }
        )
        return {"id": 9001, "status": "new"}

    last_rt_ts = {"TOK_TORONTO_19C": 0.0}
    with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
        result = await _snapshot_fallback_sweep_impl(
            last_rt_ts=last_rt_ts,
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
            get_executable_exit_price=fake_get_executable_exit_price,
            submit_exit_order=fake_submit_exit_order,
        )

    assert result["activated"] == 1
    assert result["exit_attempts"] == 1
    assert result["exit_orders"] == 1
    assert result["exit_blocked"] == 0
    assert submitted == [
        {
            "position_id": pos_id,
            "exit_price": 0.25,
            "take_pct": 0.75,
            "exit_reason": "tp_fixed_harvest",
        }
    ]

    events = fallback_db._conn.execute(
        "SELECT event_type, trigger_source, order_id, order_status, exit_reason "
        "FROM v2_tp_events WHERE position_id=? ORDER BY id",
        (pos_id,),
    ).fetchall()
    assert [row[0] for row in events] == ["activation", "exit_attempt", "exit_order"]
    assert events[-1][1] == "snapshot_fallback"
    assert events[-1][2] == 9001
    assert events[-1][3] == "new"
    assert events[-1][4] == "tp_fixed_harvest"


@pytest.mark.asyncio
async def test_sweep_blocks_fixed_tp_exit_when_executable_bid_below_trigger(fallback_db):
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    pos_id = _seed_position(
        fallback_db,
        tp_activation=3.0,
        tp_activated=0,
        trail_peak=0.08,
        entry=0.08,
        exit_strategy="d0_xgb_yes_lotto_fixed_tp",
    )
    submitted = []

    async def fake_get_snapshot(city, market_date, bucket):
        return 0.26

    async def fake_get_executable_exit_price(position):
        return {
            "price": 0.18,
            "source": "mock_book",
            "reason": None,
        }

    async def fake_submit_exit_order(position, *, exit_price, take_pct, exit_reason):
        submitted.append(position["id"])
        return {"id": 9001, "status": "new"}

    with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
        result = await _snapshot_fallback_sweep_impl(
            last_rt_ts={"TOK_TORONTO_19C": 0.0},
            now_monotonic=1000.0,
            get_snapshot_price=fake_get_snapshot,
            get_executable_exit_price=fake_get_executable_exit_price,
            submit_exit_order=fake_submit_exit_order,
        )

    assert result["activated"] == 1
    assert result["exit_attempts"] == 1
    assert result["exit_orders"] == 0
    assert result["exit_blocked"] == 1
    assert submitted == []

    blocked = fallback_db._conn.execute(
        "SELECT event_type, order_status, exit_reason, current_price "
        "FROM v2_tp_events WHERE position_id=? AND event_type='exit_blocked'",
        (pos_id,),
    ).fetchone()
    assert blocked[0] == "exit_blocked"
    assert blocked[1] == "blocked:executable_below_trigger"
    assert blocked[2] == "tp_fixed_harvest"
    assert abs(blocked[3] - 0.18) < 1e-9
```

- [ ] **Step 2: Add an E2E test for fallback trigger to tracked SELL order**

In `tests/test_exit_monitor_fallback_e2e.py`, add:

```python
@pytest.mark.asyncio
async def test_fallback_fixed_tp_submits_tracked_sell_order(trading_db):
    from v2.exit_monitor import _snapshot_fallback_sweep_impl

    trading_db._conn.execute(
        "UPDATE v2_positions SET exit_strategy='d0_xgb_yes_lotto_fixed_tp', "
        "tp_activation=3.0, tp_take_pct=0.75, trail_peak=0.08, entry_price=0.08, "
        "cost_basis=5.20, shares=65 WHERE id=1"
    )
    trading_db._conn.commit()
    submitted = []

    async def snapshot_at_trigger(*args):
        return 0.26

    async def executable_bid(position):
        return {"price": 0.25, "source": "mock_book", "reason": None}

    async def submit_exit(position, *, exit_price, take_pct, exit_reason):
        submitted.append((position["id"], exit_price, take_pct, exit_reason))
        return {"id": 777, "status": "new"}

    with patch("v2.exit_monitor.get_conn", return_value=trading_db):
        result = await _snapshot_fallback_sweep_impl(
            last_rt_ts={"TOK_T19": 0.0},
            now_monotonic=1000.0,
            get_snapshot_price=snapshot_at_trigger,
            get_executable_exit_price=executable_bid,
            submit_exit_order=submit_exit,
        )

    assert result["exit_orders"] == 1
    assert submitted == [(1, 0.25, 0.75, "tp_fixed_harvest")]

    rows = trading_db._conn.execute(
        "SELECT event_type, order_id, exit_reason FROM v2_tp_events ORDER BY id"
    ).fetchall()
    assert ("exit_order", 777, "tp_fixed_harvest") in rows
```

- [ ] **Step 3: Run tests and confirm they fail**

Run:

```bash
uv run pytest tests/test_exit_monitor_fallback.py::TestSweepActivation::test_sweep_submits_fixed_tp_exit_when_book_confirms_trigger tests/test_exit_monitor_fallback.py::TestSweepActivation::test_sweep_blocks_fixed_tp_exit_when_executable_bid_below_trigger tests/test_exit_monitor_fallback_e2e.py::test_fallback_fixed_tp_submits_tracked_sell_order -q --no-cov
```

Expected:

- FAIL because `_snapshot_fallback_sweep_impl` does not accept `get_executable_exit_price` or `submit_exit_order`.

---

## Task 2: Implement Fallback Fixed-TP Execution With Executable Bid Confirmation

**Files:**
- Modify: `v2/exit_monitor.py`

- [ ] **Step 1: Update fallback comments and counts**

In `v2/exit_monitor.py`, replace the stale comment that says fallback never places SELL orders with:

```python
# When a position's realtime WS update is stale > 10 min, run a parallel
# activation path using market_snapshots. For fixed-TP segments only, fallback
# may submit a SELL after a current executable book bid confirms the trigger.
# Snapshot price is a trigger hint, never the execution price.
```

In `_snapshot_fallback_sweep_impl`, initialize:

```python
counts = {
    "activated": 0,
    "peaks": 0,
    "stale_count": 0,
    "exit_attempts": 0,
    "exit_orders": 0,
    "exit_blocked": 0,
    "errors": 0,
}
```

- [ ] **Step 2: Add event writer for fallback exit attempts**

Below `_insert_fallback_tp_event_with_ts`, add:

```python
def _insert_fallback_exit_event_with_ts(
    conn,
    pos: dict,
    *,
    event_type: str,
    current_price: float,
    peak_price: float,
    order_id: int | None,
    order_status: str | None,
    exit_reason: str,
    ts: str,
) -> None:
    activation_price = pos["entry_price"] * pos["tp_activation"]
    conn.execute(
        """INSERT INTO v2_tp_events (
            ts, position_id, order_id, event_type, trigger_source,
            city, market_date, bucket, side, mode, exit_strategy,
            entry_price, current_price, current_yes_price,
            activation_multiple, activation_price,
            pullback_pct, take_pct, peak_price,
            order_status, exit_reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ts,
            pos["id"],
            order_id,
            event_type,
            SNAPSHOT_FALLBACK_TRIGGER_SOURCE,
            pos["city"],
            pos["market_date"],
            pos["bucket"],
            pos["side"],
            pos["mode"],
            pos["exit_strategy"],
            pos["entry_price"],
            current_price,
            current_price if str(pos["side"]).upper() == "YES" else 1.0 - current_price,
            pos["tp_activation"],
            activation_price,
            pos["tp_pullback"],
            pos["tp_take_pct"],
            peak_price,
            order_status,
            exit_reason,
        ),
    )
```

- [ ] **Step 3: Add fixed-TP execution helper**

Above `_snapshot_fallback_sweep_impl`, add:

```python
async def _maybe_submit_fallback_fixed_tp_exit(
    pos: dict,
    *,
    snapshot_price: float,
    peak_price: float,
    get_executable_exit_price,
    submit_exit_order,
) -> tuple[str, int | None]:
    """Submit fixed-TP SELL from fallback after executable bid confirms trigger.

    Returns:
      ("order", order_id), ("blocked", None), or ("skip", None).
    """
    from v2.tp_policy import TP_EXIT_STYLE_FIXED, tp_exit_style_for_segment

    def record_event(
        *,
        event_type: str,
        current_price: float,
        order_id: int | None,
        order_status: str | None,
        ts: str | None = None,
    ) -> None:
        conn = get_conn("trading")
        try:
            _insert_fallback_exit_event_with_ts(
                conn,
                pos,
                event_type=event_type,
                current_price=current_price,
                peak_price=peak_price,
                order_id=order_id,
                order_status=order_status,
                exit_reason="tp_fixed_harvest",
                ts=ts or _now_iso(),
            )
            conn.commit()
        finally:
            conn.close()

    if get_executable_exit_price is None or submit_exit_order is None:
        return "skip", None
    if tp_exit_style_for_segment(pos.get("exit_strategy")) != TP_EXIT_STYLE_FIXED:
        return "skip", None

    trigger_price = float(pos["entry_price"]) * float(pos["tp_activation"])
    if float(snapshot_price) < trigger_price:
        return "skip", None

    quote = await get_executable_exit_price(pos)
    executable_price = None
    reason = "no_executable_quote"
    if isinstance(quote, dict):
        executable_price = quote.get("price")
        reason = quote.get("reason") or reason
    elif quote is not None:
        executable_price = quote

    try:
        executable_price = float(executable_price)
    except (TypeError, ValueError):
        executable_price = None

    if executable_price is None or executable_price <= 0:
        record_event(
            event_type="exit_blocked",
            current_price=0.0,
            order_id=None,
            order_status=f"blocked:{reason}",
        )
        return "blocked", None

    record_event(
            event_type="exit_attempt",
            current_price=executable_price,
            order_id=None,
            order_status="attempting",
        )

    if executable_price + 1e-9 < trigger_price:
        record_event(
            event_type="exit_blocked",
            current_price=executable_price,
            order_id=None,
            order_status="blocked:executable_below_trigger",
        )
        return "blocked", None

    order = await submit_exit_order(
        pos,
        exit_price=executable_price,
        take_pct=float(pos["tp_take_pct"]),
        exit_reason="tp_fixed_harvest",
    )
    if not order:
        record_event(
            event_type="exit_blocked",
            current_price=executable_price,
            order_id=None,
            order_status="blocked:submit_returned_none",
        )
        return "blocked", None

    order_id = order.get("id")
    record_event(
        event_type="exit_order",
        current_price=executable_price,
        order_id=order_id,
        order_status=order.get("status"),
    )
    return "order", order_id
```

- [ ] **Step 4: Extend `_snapshot_fallback_sweep_impl` signature**

Change:

```python
async def _snapshot_fallback_sweep_impl(
    last_rt_ts: dict[str, float],
    now_monotonic: float,
    get_snapshot_price,
) -> dict:
```

to:

```python
async def _snapshot_fallback_sweep_impl(
    last_rt_ts: dict[str, float],
    now_monotonic: float,
    get_snapshot_price,
    get_executable_exit_price=None,
    submit_exit_order=None,
) -> dict:
```

- [ ] **Step 5: Call the fixed-TP submit helper after activation or peak update**

Inside `_snapshot_fallback_sweep_impl`, after `outcome` is processed and `counts["activated"]` or `counts["peaks"]` is updated, add:

```python
            if outcome in {"activated", "peak_updated"}:
                status, _order_id = await _maybe_submit_fallback_fixed_tp_exit(
                    pos,
                    snapshot_price=float(snapshot_price),
                    peak_price=float(new_peak),
                    get_executable_exit_price=get_executable_exit_price,
                    submit_exit_order=submit_exit_order,
                )
                if status != "skip":
                    counts["exit_attempts"] += 1
                if status == "order":
                    counts["exit_orders"] += 1
                elif status == "blocked":
                    counts["exit_blocked"] += 1
```

- [ ] **Step 6: Update `_snapshot_fallback_sweep` to pass handlers**

In `ExitMonitor.__init__`, add:

```python
        self._fallback_get_executable_exit_price = None
        self._fallback_submit_exit_order = None
```

Add this method on `ExitMonitor`:

```python
    def set_fallback_exit_handlers(self, *, get_executable_exit_price, submit_exit_order):
        """Wire live fixed-TP fallback execution handlers from OMS.

        Snapshot fallback uses these only after stale-token detection and
        executable-book confirmation. Tests can inject mocks directly into
        _snapshot_fallback_sweep_impl.
        """
        self._fallback_get_executable_exit_price = get_executable_exit_price
        self._fallback_submit_exit_order = submit_exit_order
```

In `_snapshot_fallback_sweep`, pass:

```python
            get_executable_exit_price=self._fallback_get_executable_exit_price,
            submit_exit_order=self._fallback_submit_exit_order,
```

- [ ] **Step 7: Update stats log to show fallback exits**

Change fallback stats log format from:

```python
" | fallback=%d/%d/%d (act/peak/stale)"
```

to:

```python
" | fallback=%d/%d/%d/%d/%d/%d (act/peak/stale/attempt/order/blocked)"
```

and add these values:

```python
sweep["exit_attempts"],
sweep["exit_orders"],
sweep["exit_blocked"],
```

- [ ] **Step 8: Run targeted tests**

Run:

```bash
uv run pytest tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py -q --no-cov
```

Expected:

- PASS.

---

## Task 3: Add Executable Exit Bid Helper and Wire It Into Main

**Files:**
- Modify: `v2/oms.py`
- Modify: `v2/main.py`
- Test: `tests/test_oms.py`

- [ ] **Step 1: Add OMS helper test**

In `tests/test_oms.py`, add:

```python
@pytest.mark.asyncio
async def test_get_executable_exit_price_uses_live_bid(monkeypatch):
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")

    async def fake_depth(token_id):
        assert token_id == "TOK_YES"
        return {"bid": 0.25, "ask": 0.27, "bid_depth": 100, "ask_depth": 120}

    monkeypatch.setattr(oms, "_read_book_depth", fake_depth)
    quote = await oms.get_executable_exit_price(
        {"id": 1, "clob_token_id": "TOK_YES", "side": "YES"}
    )

    assert quote == {
        "price": 0.25,
        "source": "redis_depth",
        "reason": None,
    }


@pytest.mark.asyncio
async def test_get_executable_exit_price_blocks_missing_bid(monkeypatch):
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")

    async def fake_depth(token_id):
        return {"bid": 0.0, "ask": 0.0, "bid_depth": 0, "ask_depth": 0}

    monkeypatch.setattr(oms, "_read_book_depth", fake_depth)
    quote = await oms.get_executable_exit_price(
        {"id": 1, "clob_token_id": "TOK_YES", "side": "YES"}
    )

    assert quote == {
        "price": None,
        "source": "redis_depth",
        "reason": "missing_bid",
    }
```

- [ ] **Step 2: Run OMS helper tests and confirm they fail**

Run:

```bash
uv run pytest tests/test_oms.py::test_get_executable_exit_price_uses_live_bid tests/test_oms.py::test_get_executable_exit_price_blocks_missing_bid -q --no-cov
```

Expected:

- FAIL because `OMS.get_executable_exit_price` does not exist.

- [ ] **Step 3: Implement `OMS.get_executable_exit_price`**

In `v2/oms.py`, near `_read_book_depth`, add:

```python
    async def get_executable_exit_price(self, position: dict) -> dict:
        """Return executable bid for selling a position's side token.

        The return shape is intentionally dict-based so callers can record
        block reasons in v2_tp_events without guessing.
        """
        token_id = position.get("clob_token_id")
        if not token_id:
            return {"price": None, "source": "redis_depth", "reason": "missing_token_id"}

        depth = await self._read_book_depth(str(token_id))
        bid_raw = depth.get("bid")
        try:
            bid = float(bid_raw)
        except (TypeError, ValueError):
            bid = 0.0

        if bid <= 0:
            return {"price": None, "source": "redis_depth", "reason": "missing_bid"}

        return {"price": bid, "source": "redis_depth", "reason": None}
```

This intentionally uses Redis depth first. A later enhancement can add REST `/book` fallback if Redis depth proves too sparse; do not add REST fallback in this task.

- [ ] **Step 4: Wire fallback handlers in `v2/main.py`**

In `v2/main.py`, after:

```python
    pos_mgr.set_exit_order_submitter(_make_exit_submitter(oms))
```

add:

```python
    exit_monitor.set_fallback_exit_handlers(
        get_executable_exit_price=oms.get_executable_exit_price,
        submit_exit_order=_make_exit_submitter(oms),
    )
```

- [ ] **Step 5: Run targeted tests**

Run:

```bash
uv run pytest tests/test_oms.py::test_get_executable_exit_price_uses_live_bid tests/test_oms.py::test_get_executable_exit_price_blocks_missing_bid tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py -q --no-cov
```

Expected:

- PASS.

---

## Task 4: Add Missed Fixed-TP Trigger Report Fields

**Files:**
- Modify: `scripts/report_d0_xgb_tp_vs_hold.py`
- Modify: `tests/test_d0_xgb_tp_vs_hold_report.py`

- [ ] **Step 1: Add report fixture for a missed live fixed-TP trigger**

In `tests/test_d0_xgb_tp_vs_hold_report.py`, extend `_create_fixture_db` table schemas:

```python
conn.execute(
    """CREATE TABLE v2_positions (
    id INTEGER PRIMARY KEY,
    order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT,
    entry_price REAL, shares REAL, cost_basis REAL, exit_strategy TEXT,
    status TEXT, exit_price REAL, pnl REAL, mode TEXT, created_at TEXT,
    tp_activation REAL, tp_activated INTEGER, trail_peak REAL
)"""
)
```

Adjust existing `INSERT INTO v2_positions` calls to include `tp_activation`, `tp_activated`, and `trail_peak`.

Add this second live BUY/position with activation but no SELL:

```python
conn.execute(
    "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    [
        3,
        "Toronto",
        "2099-01-01",
        "15°C",
        "YES",
        0.08,
        65,
        5.2,
        0.10,
        "xgb",
        "xgb_base",
        0,
        "metar",
        12,
        "filled",
        "live",
        "BUY",
        "2099-01-01T12:00:00+00:00",
        None,
        None,
    ],
)
conn.execute(
    "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    [
        11,
        3,
        "Toronto",
        "2099-01-01",
        "15°C",
        "YES",
        0.08,
        65,
        5.2,
        "d0_xgb_yes_lotto_fixed_tp",
        "open",
        None,
        0.0,
        "live",
        "2099-01-01T12:00:00+00:00",
        3.0,
        1,
        0.45,
    ],
)
conn.execute(
    "INSERT INTO v2_tp_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    [
        101,
        11,
        "activation",
        None,
        None,
        0.25,
        0.75,
        "2099-01-01T12:30:00+00:00",
    ],
)
```

Then add assertions:

```python
assert report["summary"]["missed_fixed_tp_trigger_count"] == 1
assert report["summary"]["missed_fixed_tp_trigger_cost"] == 5.2
assert report["missed_fixed_tp_triggers"][0]["city"] == "Toronto"
assert report["missed_fixed_tp_triggers"][0]["trigger_price"] == 0.24
assert report["missed_fixed_tp_triggers"][0]["peak_price"] == 0.45
```

- [ ] **Step 2: Run report test and confirm it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py -q --no-cov
```

Expected:

- FAIL because the report does not expose missed fixed-TP trigger fields.

- [ ] **Step 3: Add missed-trigger SQL rollup**

In `scripts/report_d0_xgb_tp_vs_hold.py`, add this helper:

```python
def _missed_fixed_tp_rows(conn: sqlite3.Connection, *, hours: int, mode: str, now) -> list[dict]:
    since = (_now(now) - timedelta(hours=hours)).isoformat()
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        WITH sell_counts AS (
            SELECT source_position_id AS position_id,
                   COUNT(*) AS sell_orders,
                   SUM(CASE WHEN LOWER(COALESCE(status, '')) IN
                       ('filled', 'partial', 'closed', 'resolved', 'settled')
                       THEN 1 ELSE 0 END) AS filled_sell_orders
            FROM v2_orders
            WHERE UPPER(COALESCE(order_action, '')) = 'SELL'
              AND exit_reason = 'tp_fixed_harvest'
            GROUP BY source_position_id
        ),
        event_peaks AS (
            SELECT position_id,
                   MAX(COALESCE(peak_price, current_price)) AS event_peak,
                   MAX(CASE WHEN event_type='activation' THEN 1 ELSE 0 END) AS activated_event
            FROM v2_tp_events
            GROUP BY position_id
        )
        SELECT p.id AS position_id,
               p.city,
               p.market_date,
               p.bucket,
               p.side,
               p.entry_price,
               p.shares,
               p.cost_basis,
               p.exit_strategy,
               p.tp_activation,
               ROUND(p.entry_price * p.tp_activation, 4) AS trigger_price,
               MAX(COALESCE(p.trail_peak, 0), COALESCE(e.event_peak, 0)) AS peak_price,
               COALESCE(s.sell_orders, 0) AS sell_orders,
               COALESCE(s.filled_sell_orders, 0) AS filled_sell_orders
        FROM v2_positions p
        LEFT JOIN sell_counts s ON s.position_id = p.id
        LEFT JOIN event_peaks e ON e.position_id = p.id
        WHERE p.mode = ?
          AND p.status = 'open'
          AND p.created_at >= ?
          AND p.exit_strategy IN ('d0_xgb_yes_lotto_fixed_tp', 'd0_xgb_no_fixed_tp')
          AND p.tp_activation IS NOT NULL
          AND (COALESCE(p.tp_activated, 0) = 1 OR COALESCE(e.activated_event, 0) = 1)
          AND MAX(COALESCE(p.trail_peak, 0), COALESCE(e.event_peak, 0))
              >= (p.entry_price * p.tp_activation)
          AND COALESCE(s.sell_orders, 0) = 0
        ORDER BY p.created_at DESC
        LIMIT 50
        """,
        [mode, since],
    ).fetchall()
    return [dict(row) for row in rows]
```

- [ ] **Step 4: Include missed-trigger fields in `build_report` summary**

In `build_report`, after summary stats are built, add:

```python
    missed_fixed_tp = _missed_fixed_tp_rows(conn, hours=hours, mode=mode, now=now)
    summary["missed_fixed_tp_trigger_count"] = len(missed_fixed_tp)
    summary["missed_fixed_tp_trigger_cost"] = round(
        sum(_safe_float(row.get("cost_basis")) for row in missed_fixed_tp),
        2,
    )
    report["missed_fixed_tp_triggers"] = missed_fixed_tp
```

If `build_report` currently returns the report dict directly, place `missed_fixed_tp_triggers` in that dict before returning.

- [ ] **Step 5: Render missed-trigger section in Markdown**

In `render_markdown`, add:

```python
    lines.append("")
    lines.append("## Missed Fixed TP Triggers")
    missed = report.get("missed_fixed_tp_triggers", [])
    if not missed:
        lines.append("")
        lines.append("No missed fixed TP triggers.")
    else:
        lines.append("")
        lines.append("| Position | City | Date | Bucket | Side | Entry | Trigger | Peak | Shares | Cost |")
        lines.append("|---:|---|---|---|---|---:|---:|---:|---:|---:|")
        for row in missed[:20]:
            lines.append(
                f"| {row['position_id']} | {row['city']} | {row['market_date']} | "
                f"{row['bucket']} | {row['side']} | {row['entry_price']:.3f} | "
                f"{row['trigger_price']:.3f} | {row['peak_price']:.3f} | "
                f"{row['shares']:.2f} | ${row['cost_basis']:.2f} |"
            )
```

- [ ] **Step 6: Run report tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py -q --no-cov
```

Expected:

- PASS.

---

## Task 5: Fix Dashboard Wording and API Visibility

**Files:**
- Modify: `dashboard_v2_api.py`
- Modify: `static/dashboard.html`
- Modify: `tests/test_d0_xgb_running_max_dashboard.py`
- Modify: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Add dashboard API test for TP status separation**

In `tests/test_d0_xgb_running_max_dashboard.py`, add:

```python
def test_trades_endpoint_separates_tp_strategy_from_sell_execution():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
            price REAL,
            simulated_fill_price REAL,
            lead_hours INTEGER,
            signal_source TEXT,
            edge REAL,
            execution_algo TEXT,
            order_action TEXT,
            exit_reason TEXT,
            source_position_id INTEGER,
            status TEXT,
            mode TEXT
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
            tp_activated INTEGER,
            trail_peak REAL,
            status TEXT,
            exit_price REAL,
            pnl REAL,
            resolution_source TEXT,
            mode TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES "
        "(1, '2099-01-01T10:00:00+00:00', 0.08, NULL, 0, 'xgb', 0.10, "
        "'d0_xgb_running_max_limit_escalation', 'BUY', NULL, NULL, 'filled', 'live')"
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES "
        "(10, 1, 'Toronto', '2099-01-01', '15°C', 'YES', 0.08, 65, 5.20, "
        "'d0_xgb_yes_lotto_fixed_tp', 3.0, 1, 0.45, 'open', NULL, 0.0, NULL, 'live')"
    )
    conn.commit()

    with patch("dashboard_v2_api._get_db", return_value=conn), patch(
        "dashboard_v2_api._get_redis"
    ) as redis_factory:
        redis_factory.return_value.hgetall.return_value = {}
        redis_factory.return_value.close.return_value = None
        result = _run(dashboard_v2_api.trades(mode="live"))

    trade = result["trades"][0]
    assert trade["exit_strategy"] == "d0_xgb_yes_lotto_fixed_tp"
    assert trade["tp_status"] == "triggered_no_sell"
    assert trade["tp_trigger_price"] == 0.24
    assert trade["tp_peak_price"] == 0.45
    assert trade["tp_sell_order_count"] == 0
    assert trade["tp_filled_sell_count"] == 0
```

- [ ] **Step 2: Run dashboard test and confirm it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py::test_trades_endpoint_separates_tp_strategy_from_sell_execution -q --no-cov
```

Expected:

- FAIL because the new dashboard fields do not exist.

- [ ] **Step 3: Update `/api/orders` to include SELL metadata**

In `dashboard_v2_api.orders`, add column expressions:

```python
        action_select = (
            "COALESCE(o.order_action, 'BUY') AS order_action"
            if "order_action" in order_columns
            else "'BUY' AS order_action"
        )
        exit_reason_select = (
            "o.exit_reason AS exit_reason"
            if "exit_reason" in order_columns
            else "NULL AS exit_reason"
        )
        source_position_select = (
            "o.source_position_id AS source_position_id"
            if "source_position_id" in order_columns
            else "NULL AS source_position_id"
        )
```

Add these to the SELECT list:

```sql
{action_select}, {exit_reason_select}, {source_position_select}
```

When building each order item, add:

```python
            item["is_exit_order"] = str(item.get("order_action") or "BUY").upper() == "SELL"
```

- [ ] **Step 4: Update `/api/trades` to include TP execution counts**

Before the main positions query in `dashboard_v2_api.trades`, add:

```python
        tp_counts_sql = """
            LEFT JOIN (
                SELECT source_position_id AS position_id,
                       COUNT(*) AS tp_sell_order_count,
                       SUM(CASE WHEN LOWER(COALESCE(status, '')) IN
                           ('filled', 'partial', 'closed', 'resolved', 'settled')
                           THEN 1 ELSE 0 END) AS tp_filled_sell_count,
                       MAX(exit_reason) AS last_tp_exit_reason
                FROM v2_orders
                WHERE UPPER(COALESCE(order_action, '')) = 'SELL'
                  AND exit_reason IN ('tp_fixed_harvest', 'tp_trailing', 'tp_manual_visibility_test')
                GROUP BY source_position_id
            ) tp ON tp.position_id = p.id
        """
```

Add these SELECT fields:

```sql
COALESCE(tp.tp_sell_order_count, 0) AS tp_sell_order_count,
COALESCE(tp.tp_filled_sell_count, 0) AS tp_filled_sell_count,
tp.last_tp_exit_reason AS last_tp_exit_reason
```

Add `tp_counts_sql` between the `LEFT JOIN v2_orders` and `WHERE`.

When building each trade item, compute:

```python
            tp_trigger_price = None
            if pos["tp_activation"] and entry:
                tp_trigger_price = round(float(entry) * float(pos["tp_activation"]), 4)
            tp_peak_price = round(float(pos["trail_peak"]), 4) if pos["trail_peak"] else None
            tp_sell_order_count = int(pos["tp_sell_order_count"] or 0)
            tp_filled_sell_count = int(pos["tp_filled_sell_count"] or 0)
            if pos["tp_activation"] is None:
                tp_status = "not_configured"
            elif tp_sell_order_count > 0:
                tp_status = "sell_ordered"
            elif pos["tp_activated"]:
                tp_status = "triggered_no_sell"
            else:
                tp_status = "armed"
```

Add fields to the trade dict:

```python
                    "tp_status": tp_status,
                    "tp_trigger_price": tp_trigger_price,
                    "tp_peak_price": tp_peak_price,
                    "tp_sell_order_count": tp_sell_order_count,
                    "tp_filled_sell_count": tp_filled_sell_count,
                    "last_tp_exit_reason": pos["last_tp_exit_reason"],
```

- [ ] **Step 5: Update static dashboard text**

In `static/dashboard.html`, update trade/open-position rendering labels so fixed TP is not shown as proof of a sell. Add visible labels:

```text
TP Strategy
TP Status
TP Sell Orders
TP Filled Sells
```

Keep the existing `exit_strategy` visible, but pair it with `tp_status`. The UI should show `triggered_no_sell` in a warning style.

- [ ] **Step 6: Update dashboard static test**

In `tests/test_dashboard_dry_budget_origin.py::test_dashboard_static_labels_entry_budget_and_rejection_sections`, add:

```python
    assert "TP Strategy" in html
    assert "TP Status" in html
    assert "TP Sell Orders" in html
    assert "triggered_no_sell" in html
```

- [ ] **Step 7: Run dashboard tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py tests/test_dashboard_dry_budget_origin.py -q --no-cov
```

Expected:

- PASS.

---

## Task 6: Add Safe Live Verification Script

**Files:**
- Create: `scripts/verify_fixed_tp_live_sell.py`
- Create: `tests/test_fixed_tp_live_sell_verifier.py`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Add test for verifier safety gates**

Create `tests/test_fixed_tp_live_sell_verifier.py`:

```python
import pytest

from scripts.verify_fixed_tp_live_sell import parse_args, validate_execute_args


def test_verifier_requires_execute_confirmation_for_live_sell():
    args = parse_args(["--position-id", "123", "--execute"])
    with pytest.raises(SystemExit):
        validate_execute_args(args)


def test_verifier_accepts_explicit_confirmation_and_share_cap():
    args = parse_args(
        [
            "--position-id",
            "123",
            "--execute",
            "--confirm",
            "LIVE_FIXED_TP_SELL",
            "--max-shares",
            "5",
        ]
    )
    validate_execute_args(args)
    assert args.max_shares == 5.0


def test_verifier_rejects_more_than_five_shares():
    args = parse_args(
        [
            "--position-id",
            "123",
            "--execute",
            "--confirm",
            "LIVE_FIXED_TP_SELL",
            "--max-shares",
            "6",
        ]
    )
    with pytest.raises(SystemExit):
        validate_execute_args(args)
```

- [ ] **Step 2: Run verifier test and confirm it fails**

Run:

```bash
uv run pytest tests/test_fixed_tp_live_sell_verifier.py -q --no-cov
```

Expected:

- FAIL because `scripts.verify_fixed_tp_live_sell` does not exist.

- [ ] **Step 3: Create verification script**

Create `scripts/verify_fixed_tp_live_sell.py`:

```python
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn
from v2.exchange import Exchange
from v2.oms import OMS

CONFIRM_TEXT = "LIVE_FIXED_TP_SELL"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify fixed TP live SELL plumbing for one existing live position."
    )
    parser.add_argument("--position-id", type=int, required=True)
    parser.add_argument("--max-shares", type=float, default=5.0)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm", default="")
    return parser.parse_args(argv)


def validate_execute_args(args: argparse.Namespace) -> None:
    if not args.execute:
        return
    if args.confirm != CONFIRM_TEXT:
        raise SystemExit(f"--execute requires --confirm {CONFIRM_TEXT}")
    if args.max_shares <= 0 or args.max_shares > 5:
        raise SystemExit("--max-shares must be > 0 and <= 5")


def _load_position(position_id: int) -> dict:
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT p.*, o.clob_token_id AS order_token_id
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.id = ? AND p.mode = 'live' AND p.status = 'open'
            """,
            [position_id],
        ).fetchone()
        if row is None:
            raise SystemExit(f"No open live position found for id={position_id}")
        pos = dict(row)
        pos["clob_token_id"] = pos.get("clob_token_id") or pos.get("order_token_id")
        return pos
    finally:
        conn.close()


async def run(args: argparse.Namespace) -> dict:
    validate_execute_args(args)
    exchange = Exchange()
    oms = OMS(exchange=exchange, mode="live")
    pos = _load_position(args.position_id)
    quote = await oms.get_executable_exit_price(pos)
    price = quote.get("price")
    take_pct = min(float(args.max_shares), float(pos["shares"])) / float(pos["shares"])
    result = {
        "position_id": args.position_id,
        "city": pos["city"],
        "market_date": pos["market_date"],
        "bucket": pos["bucket"],
        "side": pos["side"],
        "shares_before": pos["shares"],
        "max_shares": args.max_shares,
        "quote": quote,
        "execute": args.execute,
    }
    if not args.execute:
        result["status"] = "dry_run"
        return result
    if price is None:
        raise SystemExit(f"No executable bid: {quote}")
    order = await oms.submit_position_exit(
        pos,
        exit_price=float(price),
        take_pct=take_pct,
        exit_reason="tp_live_verification",
    )
    result["status"] = "submitted"
    result["order"] = order
    if order and order.get("clob_order_id"):
        status = await exchange.get_order(order["clob_order_id"])
        result["clob_status"] = status
    return result


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    payload = asyncio.run(run(args))
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Add ops documentation**

In `docs/OPS_COMMANDS.md`, under D0 XGB / TP commands, add:

```bash
# Dry-run verification for one open live fixed-TP position
uv run python -m scripts.verify_fixed_tp_live_sell --position-id <POSITION_ID>

# Execute at most 5 shares; requires explicit confirmation
V2_LIVE_ORDER_PLACEMENT_ENABLED=true uv run python -m scripts.verify_fixed_tp_live_sell \
  --position-id <POSITION_ID> \
  --max-shares 5 \
  --execute \
  --confirm LIVE_FIXED_TP_SELL
```

- [ ] **Step 5: Run verifier tests**

Run:

```bash
uv run pytest tests/test_fixed_tp_live_sell_verifier.py -q --no-cov
```

Expected:

- PASS.

---

## Task 7: Update Recurring Analytics and Ops Docs

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Modify: `tests/test_ops_skills_docs.py`
- Modify: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Update recurring analytics doc**

In `docs/RECURRING_ANALYTICS.md`, update the `D0 XGB TP vs hold` row green condition to include:

```text
missed_fixed_tp_trigger_count must be 0; if nonzero, inspect the listed positions before changing TP policy.
```

- [ ] **Step 2: Update ops command docs test**

In `tests/test_ops_skills_docs.py`, add assertions:

```python
    assert "d0_xgb_tp_vs_hold_daily" in text
    assert "verify_fixed_tp_live_sell" in text
    assert "missed_fixed_tp_trigger_count" in text
```

- [ ] **Step 3: Update recurring analytics tests**

In `tests/test_recurring_analytics.py`, extend `test_d0_xgb_tp_vs_hold_daily_registered`:

```python
    assert report.name == "d0_xgb_tp_vs_hold_daily"
    assert "--format" in report.command
    assert "md" in report.command
```

This ensures the existing TP report remains registered after the report fields change.

- [ ] **Step 4: Run doc/recurring tests**

Run:

```bash
uv run pytest tests/test_ops_skills_docs.py tests/test_recurring_analytics.py -q --no-cov
```

Expected:

- PASS.

---

## Task 8: Regression, E2E, and Runtime Validation

**Files:** no code changes

- [ ] **Step 1: Run targeted TP and dashboard regression**

Run:

```bash
uv run pytest \
  tests/test_exit_monitor_fallback.py \
  tests/test_exit_monitor_fallback_e2e.py \
  tests/test_position_manager.py \
  tests/test_oms.py \
  tests/test_d0_xgb_tp_vs_hold_report.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_dashboard_dry_budget_origin.py \
  tests/test_fixed_tp_live_sell_verifier.py \
  -q --no-cov
```

Expected:

- PASS.

- [ ] **Step 2: Run broad regression**

Run:

```bash
uv run pytest tests/test_v2_config.py tests/test_signal_engine_d0_xgb_dispatch.py tests/test_d0_xgb_running_max_policy.py -q --no-cov
```

Expected:

- PASS.

- [ ] **Step 3: Run recurring TP report**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily
```

Expected:

- Report writes under `reports/recurring/daily/d0_xgb_tp_vs_hold_daily/`.
- Latest report includes `Missed Fixed TP Triggers`.

- [ ] **Step 4: Run health and validation**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Expected:

- No new TP execution errors.
- Existing unrelated reconciliation warnings may remain, but no new fixed-TP missed-trigger errors after fresh data.

---

## Task 9: Code Review, Commit, Merge, Push, Restart, and Live Verification

**Files:** repository state and live process

- [ ] **Step 1: Review diff locally**

Run:

```bash
git diff --stat
git diff -- v2/exit_monitor.py v2/oms.py v2/main.py dashboard_v2_api.py scripts/report_d0_xgb_tp_vs_hold.py scripts/verify_fixed_tp_live_sell.py
```

Check:

- Snapshot fallback cannot sell without executable bid confirmation.
- `submit_position_exit` remains the only live SELL posting path.
- Dashboard no longer labels assigned strategy as a completed sell.
- Recurring report surfaces missed triggers.

- [ ] **Step 2: Request code review with three agents**

Use `superpowers:requesting-code-review`.

Ask reviewers to focus on:

- fallback SELL safety;
- no duplicate SELLs for one position;
- dashboard/report correctness;
- live verification script safety;
- tests proving Polymarket-visible order path.

- [ ] **Step 3: Iterate until no review issues remain**

For each issue:

```bash
uv run pytest <relevant_test_file> -q --no-cov
```

Expected:

- Every addressed issue has a passing focused test.

- [ ] **Step 4: Commit**

Run:

```bash
git add v2/exit_monitor.py v2/oms.py v2/main.py dashboard_v2_api.py static/dashboard.html \
  scripts/report_d0_xgb_tp_vs_hold.py scripts/verify_fixed_tp_live_sell.py \
  scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md \
  tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py \
  tests/test_oms.py tests/test_d0_xgb_tp_vs_hold_report.py \
  tests/test_d0_xgb_running_max_dashboard.py tests/test_dashboard_dry_budget_origin.py \
  tests/test_fixed_tp_live_sell_verifier.py tests/test_ops_skills_docs.py tests/test_recurring_analytics.py
git commit -m "Fix D0 XGB fixed TP fallback execution"
```

- [ ] **Step 5: Merge and push**

Run:

```bash
git switch main
git pull --ff-only
git merge --ff-only fix-d0-xgb-fixed-tp-execution
git push origin main
```

- [ ] **Step 6: Restart V2 and confirm one process**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 10
pgrep -fl 'v2\.main|scheduler\.py'
```

Expected:

- Exactly one `v2.main` process.
- Exactly one scheduler process if scheduler is expected to be running separately.

- [ ] **Step 7: Run post-restart validation**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily
```

Expected:

- Health check passes or only reports pre-existing unrelated warnings.
- TP report shows `missed_fixed_tp_trigger_count`.

- [ ] **Step 8: Execute one small live verification SELL after user approval**

Choose one open live fixed-TP position with a current executable bid and no existing active SELL.

Dry-run first:

```bash
uv run python -m scripts.verify_fixed_tp_live_sell --position-id <POSITION_ID>
```

If dry-run output shows a valid bid, execute:

```bash
V2_LIVE_ORDER_PLACEMENT_ENABLED=true uv run python -m scripts.verify_fixed_tp_live_sell \
  --position-id <POSITION_ID> \
  --max-shares 5 \
  --execute \
  --confirm LIVE_FIXED_TP_SELL
```

Expected:

- Script prints a CLOB order id.
- `v2_orders` row has `order_action='SELL'`.
- `v2_fills` records fill if matched.
- `exchange.get_order(order_id)` returns `side='SELL'` and either `status='MATCHED'` or a visible live/cancelled CLOB state.
- If matched, Polymarket UI order/trade history should show the SELL.

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covers fallback execution, executable bid confirmation, dashboard wording, alert/report, recurring analytics, tests, live verification, restart, and Polymarket-visible SELL confirmation. |
| Placeholder scan | No `TBD`, vague "add tests", or unspecified files remain. |
| Type/signature consistency | Planned signatures use `get_executable_exit_price(position)`, `submit_exit_order(position, exit_price=..., take_pct=..., exit_reason=...)`, and existing `v2_orders.source_position_id`/`v2_tp_events.order_id`. |
| Safety | Snapshot price never becomes execution price. Live SELL requires executable bid and existing `OMS.submit_position_exit`. Verification script requires explicit confirmation and caps sell size at 5 shares. |
