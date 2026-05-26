# Maker-First TP Sell Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make currently enabled TP strategies post real live maker limit SELL orders with CLOB proof instead of only recording TP peaks.

**Architecture:** Add pure TP policy helpers for D0 XGB fixed-TP eligibility, maker limit price selection, and 5-share exit sizing. Wire those helpers into OMS, ExitMonitor snapshot fallback, and PositionManager TP execution so D0 XGB fixed TP creates tracked live SELL rows only when a current executable bid exists and the returned CLOB order is visible. Update dashboard and recurring analytics so TP tracking, blocked TP, posted SELL, filled SELL, cancelled SELL, and rejected SELL are not conflated.

**Tech Stack:** Python, SQLite, pytest, existing `db_router`, `v2.oms`, `v2.exit_monitor`, `v2.position_manager`, FastAPI dashboard API, recurring analytics scripts.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/tp_policy.py` | Pure TP helpers: segment scope, maker trigger price, 5-share exit size, block reason constants |
| `v2/oms.py` | Apply TP exit share floor before inserting live SELL orders |
| `v2/exit_monitor.py` | Snapshot fallback posts maker-first TP SELL on activation for eligible D0 XGB fixed-TP segments when executable bid and CLOB proof are available |
| `v2/position_manager.py` | Realtime/batch TP activation path uses same maker-first helpers for eligible segments |
| `dashboard_v2_api.py` | Expose explicit TP state labels instead of ambiguous `triggered_no_clob_sell` |
| `scripts/report_d0_xgb_tp_vs_hold.py` | Count posted, filled, cancelled, rejected, blocked, and triggered-without-sell TP rows |
| `docs/RECURRING_ANALYTICS.md` | Document the repaired TP report and green conditions |
| `docs/OPS_COMMANDS.md` | Add operator command for TP sell proof review |
| `tests/test_tp_policy.py` | Pure helper tests |
| `tests/test_oms.py` | TP exit share floor tests |
| `tests/test_exit_monitor_fallback.py` | Snapshot fallback maker-first TP tests |
| `tests/test_exit_monitor_fallback_e2e.py` | E2E monitor-to-SELL-row test |
| `tests/test_position_manager.py` | Realtime/batch maker-first TP behavior tests |
| `tests/test_d0_xgb_running_max_dashboard.py` | Dashboard TP state tests |
| `tests/test_d0_xgb_tp_vs_hold_report.py` | Recurring TP analytics tests |

---

### Task 1: Add Pure TP Policy Helpers

**Files:**
- Modify: `v2/tp_policy.py`
- Modify: `tests/test_tp_policy.py`

- [ ] **Step 1: Write failing tests for exit sizing and maker price**

Add these imports to `tests/test_tp_policy.py`:

```python
from v2.tp_policy import (
    TP_BLOCKED_MIN_SHARES,
    compute_tp_exit_shares,
    is_activation_harvest_segment,
    maker_first_tp_price,
)
```

Add these tests:

```python
def test_compute_tp_exit_shares_uses_desired_when_above_minimum():
    shares, reason = compute_tp_exit_shares(
        position_shares=100.0,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares == 75.0
    assert reason is None


def test_compute_tp_exit_shares_floors_to_five_when_position_can_support_it():
    shares, reason = compute_tp_exit_shares(
        position_shares=5.99,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares == 5.0
    assert reason is None


def test_compute_tp_exit_shares_blocks_when_position_is_below_minimum():
    shares, reason = compute_tp_exit_shares(
        position_shares=4.99,
        take_pct=0.75,
        min_order_shares=5.0,
    )
    assert shares is None
    assert reason == TP_BLOCKED_MIN_SHARES


def test_maker_first_tp_price_uses_activation_trigger_not_missing_bid():
    price, reason = maker_first_tp_price(
        entry_price=0.08,
        tp_activation=3.0,
        snapshot_price=0.31,
    )
    assert price == 0.24
    assert reason is None


def test_maker_first_tp_price_blocks_invalid_trigger_inputs():
    price, reason = maker_first_tp_price(
        entry_price=0.0,
        tp_activation=3.0,
        snapshot_price=0.31,
    )
    assert price is None
    assert reason == "blocked:missing_price"


def test_activation_harvest_scope_includes_d0_fixed_and_enabled_yes_segments():
    assert is_activation_harvest_segment("d0_xgb_yes_lotto_fixed_tp") is True
    assert is_activation_harvest_segment("d0_xgb_no_fixed_tp") is True
    assert is_activation_harvest_segment("yes_lotto") is True
    assert is_activation_harvest_segment("yes_lotto_tail") is True
    assert is_activation_harvest_segment("yes_edge_5_plus") is True
    assert is_activation_harvest_segment("no_mid") is False
```

- [ ] **Step 2: Run helper tests and confirm failure**

Run:

```bash
uv run pytest tests/test_tp_policy.py -q --no-cov
```

Expected: FAIL because `compute_tp_exit_shares`, `maker_first_tp_price`, `TP_BLOCKED_MIN_SHARES`, and `is_activation_harvest_segment` do not exist.

- [ ] **Step 3: Implement pure helpers**

Add to `v2/tp_policy.py` after `_HOLD_SEGMENTS`:

```python
TP_BLOCKED_MIN_SHARES = "blocked:min_shares"
TP_BLOCKED_MISSING_PRICE = "blocked:missing_price"

_YES_ACTIVATION_HARVEST_SEGMENTS = {"yes_lotto", "yes_lotto_tail", "yes_edge_5_plus"}
_ACTIVATION_HARVEST_SEGMENTS = _FIXED_TP_SEGMENTS | _YES_ACTIVATION_HARVEST_SEGMENTS


def is_activation_harvest_segment(segment: str | None) -> bool:
    return str(segment or "") in _ACTIVATION_HARVEST_SEGMENTS


def compute_tp_exit_shares(
    *,
    position_shares: Any,
    take_pct: Any,
    min_order_shares: float = 5.0,
) -> tuple[float | None, str | None]:
    shares = _float(position_shares)
    take = _float(take_pct)
    if shares is None or take is None or shares <= 0 or take <= 0:
        return None, TP_BLOCKED_MIN_SHARES
    if shares + 1e-9 < min_order_shares:
        return None, TP_BLOCKED_MIN_SHARES
    desired = shares * take
    return min(shares, max(desired, min_order_shares)), None


def maker_first_tp_price(
    *,
    entry_price: Any,
    tp_activation: Any,
    snapshot_price: Any | None = None,
) -> tuple[float | None, str | None]:
    entry = _float(entry_price)
    activation = _float(tp_activation)
    if entry is None or activation is None or entry <= 0 or activation <= 0:
        return None, TP_BLOCKED_MISSING_PRICE
    trigger = entry * activation
    if not math.isfinite(trigger) or trigger <= 0:
        return None, TP_BLOCKED_MISSING_PRICE
    return min(max(trigger, 0.01), 0.99), None
```

- [ ] **Step 4: Run helper tests**

Run:

```bash
uv run pytest tests/test_tp_policy.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit helper changes**

```bash
git add v2/tp_policy.py tests/test_tp_policy.py
git commit -m "Add TP maker-first policy helpers"
```

---

### Task 2: Apply TP Exit Share Floor in OMS

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Add failing OMS tests**

Add these tests inside `class TestTrackedExitOrders` in `tests/test_oms.py`:

```python
    @pytest.mark.asyncio
    async def test_submit_position_exit_floors_small_partial_exit_to_five_shares(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 881,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": 5.99,
            "clob_token_id": "token-881",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order", return_value=88101) as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
            )
            await asyncio.sleep(0.01)

        assert result is not None
        inserted = mock_insert.call_args.args[0]
        assert inserted["shares"] == pytest.approx(5.0)
        assert inserted["size_usd"] == pytest.approx(4.15)
        mock_place.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_submit_position_exit_blocks_position_below_five_shares(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 882,
            "city": "Ankara",
            "market_date": "2099-01-01",
            "bucket": "19°C",
            "side": "NO",
            "shares": 4.99,
            "clob_token_id": "token-882",
        }

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order") as mock_insert,
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            result = await oms.submit_position_exit(
                position,
                exit_price=0.83,
                take_pct=0.75,
                exit_reason="tp_fixed_harvest",
            )

        assert result is None
        mock_insert.assert_not_called()
        mock_place.assert_not_called()
```

- [ ] **Step 2: Run the two OMS tests and confirm failure**

Run:

```bash
uv run pytest \
  tests/test_oms.py::TestTrackedExitOrders::test_submit_position_exit_floors_small_partial_exit_to_five_shares \
  tests/test_oms.py::TestTrackedExitOrders::test_submit_position_exit_blocks_position_below_five_shares \
  -q --no-cov
```

Expected: first test FAILS because OMS currently inserts `4.4925` shares; second test may pass or fail for the wrong reason.

- [ ] **Step 3: Use policy helper in `submit_position_exit`**

In `v2/oms.py`, add import inside `submit_position_exit`:

```python
        from v2.tp_policy import TP_BLOCKED_MIN_SHARES, compute_tp_exit_shares
```

Replace:

```python
        shares_to_sell = float(position.get("shares", 0.0) or 0.0) * float(take_pct)
```

with:

```python
        min_order_shares = self._resolve_min_order_shares({})
        shares_to_sell, block_reason = compute_tp_exit_shares(
            position_shares=position.get("shares", 0.0),
            take_pct=take_pct,
            min_order_shares=min_order_shares,
        )
        if block_reason == TP_BLOCKED_MIN_SHARES:
            log.warning(
                "Exit order skipped: position %s %s %s %.2f shares below %.0f-share minimum",
                position.get("city", ""),
                position.get("bucket", ""),
                position.get("side", ""),
                float(position.get("shares", 0.0) or 0.0) * float(take_pct),
                min_order_shares,
            )
            return None
        shares_to_sell = float(shares_to_sell or 0.0)
```

Then remove the later duplicate block:

```python
        min_order_shares = self._resolve_min_order_shares({})
        if shares_to_sell < min_order_shares:
            ...
            return None
```

- [ ] **Step 4: Run OMS tests**

Run:

```bash
uv run pytest \
  tests/test_oms.py::TestTrackedExitOrders::test_submit_position_exit_creates_tracked_sell_order \
  tests/test_oms.py::TestTrackedExitOrders::test_submit_position_exit_floors_small_partial_exit_to_five_shares \
  tests/test_oms.py::TestTrackedExitOrders::test_submit_position_exit_blocks_position_below_five_shares \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit OMS sizing fix**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "Floor TP exit sells to exchange minimum"
```

---

### Task 3: Make Snapshot Fallback Post Maker-First TP SELL

**Files:**
- Modify: `v2/exit_monitor.py`
- Modify: `tests/test_exit_monitor_fallback.py`
- Modify: `tests/test_exit_monitor_fallback_e2e.py`

- [ ] **Step 1: Keep missing-bid fallback fail-closed**

In `tests/test_exit_monitor_fallback.py`, replace `test_sweep_records_attempt_when_executable_quote_missing` with:

```python
    @pytest.mark.asyncio
    async def test_sweep_posts_maker_fixed_tp_exit_when_executable_quote_missing(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=3.0,
            tp_activated=0,
            trail_peak=0.08,
            entry_price=0.08,
            exit_strategy="d0_xgb_yes_lotto_fixed_tp",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.26

        async def fake_get_executable_exit_price(position):
            return {"price": None, "source": "mock_book", "reason": "missing_bid"}

        async def fake_submit_exit_order(position, *, exit_price, take_pct, exit_reason):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9003, "status": "new"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["exit_attempts"] == 1
        assert result["exit_orders"] == 1
        assert result["exit_blocked"] == 0
        assert submitted == [(pos_id, 0.24, 0.75, "tp_fixed_harvest")]
```

Current implementation note: this plan was tightened during review. Missing executable bids remain `blocked:missing_bid`; fixed TP sells require a current bid and CLOB-visible proof.

- [ ] **Step 2: Keep live fixed-harvest SELL execution scoped to D0 XGB fixed TP**

Add to `tests/test_exit_monitor_fallback.py`:

```python
    @pytest.mark.asyncio
    async def test_sweep_posts_maker_exit_for_enabled_yes_edge_activation(self, fallback_db):
        from v2.exit_monitor import _snapshot_fallback_sweep_impl

        pos_id = _seed_position(
            fallback_db,
            tp_activation=2.0,
            tp_activated=0,
            trail_peak=0.10,
            entry_price=0.10,
            exit_strategy="yes_edge_5_plus",
        )
        submitted = []

        async def fake_get_snapshot(city, market_date, bucket):
            return 0.97

        async def fake_get_executable_exit_price(position):
            return {"price": None, "source": "mock_book", "reason": "missing_bid"}

        async def fake_submit_exit_order(position, *, exit_price, take_pct, exit_reason):
            submitted.append((position["id"], exit_price, take_pct, exit_reason))
            return {"id": 9004, "status": "new"}

        with patch("v2.exit_monitor.get_conn", return_value=fallback_db):
            result = await _snapshot_fallback_sweep_impl(
                last_rt_ts={"TOK_TORONTO_19C": 0.0},
                now_monotonic=1000.0,
                get_snapshot_price=fake_get_snapshot,
                get_executable_exit_price=fake_get_executable_exit_price,
                submit_exit_order=fake_submit_exit_order,
            )

        assert result["activated"] == 1
        assert result["exit_orders"] == 1
        assert submitted == [(pos_id, 0.20, 0.75, "tp_fixed_harvest")]
```

- [ ] **Step 3: Run fallback tests and confirm failure**

Run:

```bash
uv run pytest \
  tests/test_exit_monitor_fallback.py::TestFallbackSweep::test_sweep_posts_maker_fixed_tp_exit_when_executable_quote_missing \
  tests/test_exit_monitor_fallback.py::TestFallbackSweep::test_sweep_posts_maker_exit_for_enabled_yes_edge_activation \
  -q --no-cov
```

Expected: FAIL because fallback currently requires an executable bid and only fixed segments submit.

- [ ] **Step 4: Implement maker-first fallback**

In `v2/exit_monitor.py`, update imports inside `_maybe_submit_fallback_fixed_tp_exit`:

```python
    from v2.tp_policy import (
        TP_BLOCKED_MIN_SHARES,
        is_activation_harvest_segment,
        maker_first_tp_price,
    )
```

Replace:

```python
    if tp_exit_style_for_segment(pos.get("exit_strategy")) != TP_EXIT_STYLE_FIXED:
        return "skip", None
```

with:

```python
    if not is_activation_harvest_segment(pos.get("exit_strategy")):
        return "skip", None
```

Replace the executable-bid block with:

```python
    quote = await get_executable_exit_price(pos)
    reason = "missing_bid"
    if isinstance(quote, dict):
        reason = quote.get("reason") or reason

    exit_price, price_reason = maker_first_tp_price(
        entry_price=pos.get("entry_price"),
        tp_activation=pos.get("tp_activation"),
        snapshot_price=snapshot_price,
    )
    if exit_price is None:
        record_event(
            event_type="exit_attempt",
            current_price=0.0,
            order_id=None,
            order_status="attempting",
        )
        record_event(
            event_type="exit_blocked",
            current_price=0.0,
            order_id=None,
            order_status=price_reason or "blocked:missing_price",
        )
        return "blocked", None

    record_event(
        event_type="exit_attempt",
        current_price=exit_price,
        order_id=None,
        order_status=f"attempting:maker_first:{reason}",
    )
```

Call submit with `exit_price=exit_price`. When `order` is false, change the blocked status:

```python
        pos_shares = float(pos.get("shares") or 0.0)
        blocked_reason = TP_BLOCKED_MIN_SHARES if pos_shares < 5.0 else "blocked:submit_returned_none"
        record_event(
            event_type="exit_blocked",
            current_price=exit_price,
            order_id=None,
            order_status=blocked_reason,
        )
```

- [ ] **Step 5: Run fallback unit and e2e tests**

Run:

```bash
uv run pytest tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit fallback sell repair**

```bash
git add v2/exit_monitor.py tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py
git commit -m "Post maker TP sells from snapshot fallback"
```

---

### Task 4: Wire Maker-First Activation Harvest into PositionManager

**Files:**
- Modify: `v2/position_manager.py`
- Modify: `tests/test_position_manager.py`

- [ ] **Step 1: Add failing PositionManager activation-harvest test**

Add a test near existing TP execution tests in `tests/test_position_manager.py`:

```python
def test_live_yes_edge_activation_posts_fixed_harvest_sell(monkeypatch, tmp_path):
    from v2.position_manager import PositionManager

    submitted = []

    def fake_submit_exit(position, *, exit_price, take_pct, exit_reason):
        submitted.append((position["id"], exit_price, take_pct, exit_reason))
        return {"id": 44, "status": "new"}

    pm = PositionManager(mode="live", exit_order_submitter=fake_submit_exit)
    pos = {
        "id": 44,
        "city": "Ankara",
        "market_date": "2099-01-01",
        "bucket": "21°C",
        "side": "YES",
        "entry_price": 0.10,
        "shares": 18.79,
        "cost_basis": 1.88,
        "exit_strategy": "yes_edge_5_plus",
        "tp_activation": 2.0,
        "tp_pullback": 0.15,
        "tp_take_pct": 0.75,
        "tp_activated": 0,
        "trail_peak": 0.10,
        "status": "open",
        "mode": "live",
    }

    assert pm._submit_activation_harvest_exit_if_needed(pos, current_price=0.97) == {
        "id": 44,
        "status": "new",
    }
    assert submitted == [(44, 0.20, 0.75, "tp_fixed_harvest")]
```

- [ ] **Step 2: Run test and confirm failure**

Run:

```bash
uv run pytest tests/test_position_manager.py::test_live_yes_edge_activation_posts_fixed_harvest_sell -q --no-cov
```

Expected: FAIL because `_submit_activation_harvest_exit_if_needed` does not exist.

- [ ] **Step 3: Add PositionManager helper**

In `v2/position_manager.py`, import:

```python
from v2.tp_policy import is_activation_harvest_segment, maker_first_tp_price
```

Add method near `_submit_tp_exit_order`:

```python
    def _submit_activation_harvest_exit_if_needed(
        self,
        conn,
        pos,
        *,
        current_price: float,
    ) -> dict | None:
        if not is_activation_harvest_segment(pos["exit_strategy"]):
            return None
        if not self._should_execute_trailing_exit(pos):
            return None
        trigger = float(pos["entry_price"]) * float(pos["tp_activation"])
        if current_price + 1e-9 < trigger:
            return None
        exit_price, reason = maker_first_tp_price(
            entry_price=pos["entry_price"],
            tp_activation=pos["tp_activation"],
            snapshot_price=current_price,
        )
        if exit_price is None:
            return None
        return self._submit_tp_exit_order(
            conn,
            pos,
            exit_price,
            float(pos["tp_take_pct"]),
            "tp_fixed_harvest",
        )
```

- [ ] **Step 4: Call helper when TP activates**

In `check_trailing_exits`, immediately after recording an activation event, call:

```python
                        exit_order = self._submit_activation_harvest_exit_if_needed(
                            conn,
                            pos,
                            current_price=current_price,
                        )
                        if exit_order:
                            self._record_tp_event(
                                conn,
                                pos,
                                event_type="exit_order",
                                trigger_source="batch",
                                current_yes_price=current_yes,
                                current_price=exit_order["price"],
                                peak_price=current_price,
                                activation=activation,
                                pullback=pullback,
                                take_pct=take_pct,
                                order_id=exit_order.get("id"),
                                exit_reason="tp_fixed_harvest",
                                order_status=exit_order.get("status"),
                                ts=now,
                            )
                            continue
```

Apply this in `check_trailing_exits` in the block that sets `tp_activated = 1`.

- [ ] **Step 5: Run PositionManager TP tests**

Run:

```bash
uv run pytest tests/test_position_manager.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit PositionManager activation-harvest repair**

```bash
git add v2/position_manager.py tests/test_position_manager.py
git commit -m "Submit maker TP sells on activation"
```

---

### Task 5: Make Dashboard TP States Explicit

**Files:**
- Modify: `dashboard_v2_api.py`
- Modify: `tests/test_d0_xgb_running_max_dashboard.py`

- [ ] **Step 1: Update dashboard tests to use explicit states**

In `tests/test_d0_xgb_running_max_dashboard.py`, update old assertions:

```python
assert trade["tp_status"] == "triggered_no_clob_sell"
```

to:

```python
assert trade["tp_status"] == "TP_TRACKED"
```

Update sell proof assertions:

```python
assert trade["tp_status"] == "sell_ordered"
```

to:

```python
assert trade["tp_status"] == "SELL_POSTED"
```

Add a cancelled sell test row with live CLOB proof and status `cancelled`, then assert:

```python
assert trade["tp_status"] == "SELL_CANCELLED"
```

- [ ] **Step 2: Run dashboard tests and confirm failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py -q --no-cov
```

Expected: FAIL because dashboard still emits old lowercase statuses and does not distinguish cancelled/rejected.

- [ ] **Step 3: Extend TP order rollup**

In `dashboard_v2_api.py`, update `_tp_order_rollup_sql` select to include:

```sql
SUM(CASE WHEN {live_clob_sell_expr}
          AND {status_expr} IN ('new', 'sent', 'acked', 'partial')
    THEN 1 ELSE 0 END) AS tp_live_posted_sell_count,
SUM(CASE WHEN {live_clob_sell_expr}
          AND {status_expr} IN ('filled', 'closed', 'resolved', 'settled')
    THEN 1 ELSE 0 END) AS tp_live_filled_sell_count,
SUM(CASE WHEN {live_clob_sell_expr}
          AND {status_expr} = 'cancelled'
    THEN 1 ELSE 0 END) AS tp_live_cancelled_sell_count,
SUM(CASE WHEN {live_sell_expr}
          AND {status_expr} = 'rejected'
    THEN 1 ELSE 0 END) AS tp_live_rejected_sell_count
```

Add `COALESCE(...)` fields to both positions and trades endpoint selects and response dicts.

- [ ] **Step 4: Replace `_tp_dashboard_status`**

Change signature:

```python
def _tp_dashboard_status(
    *,
    mode: str,
    tp_activation,
    tp_activated,
    tp_sell_order_count: int,
    tp_live_clob_sell_count: int,
    tp_live_trigger_count: int,
    tp_live_posted_sell_count: int = 0,
    tp_live_filled_sell_count: int = 0,
    tp_live_cancelled_sell_count: int = 0,
    tp_live_rejected_sell_count: int = 0,
) -> str:
```

Use this body:

```python
    if tp_live_filled_sell_count > 0:
        return "SELL_FILLED"
    if tp_live_posted_sell_count > 0:
        return "SELL_POSTED"
    if tp_live_cancelled_sell_count > 0:
        return "SELL_CANCELLED"
    if tp_live_rejected_sell_count > 0:
        return "SELL_REJECTED"
    if mode == "live" and (tp_live_trigger_count > 0 or bool(tp_activated)):
        return "TP_TRACKED"
    if mode != "live" and tp_sell_order_count > 0:
        return "DRY_TP_FILLED"
    if tp_activation is None:
        return "NOT_CONFIGURED"
    if tp_activated:
        return "TP_TRIGGERED"
    return "ARMED"
```

- [ ] **Step 5: Run dashboard tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py tests/test_dashboard_dry_budget_origin.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit dashboard TP state changes**

```bash
git add dashboard_v2_api.py tests/test_d0_xgb_running_max_dashboard.py tests/test_dashboard_dry_budget_origin.py
git commit -m "Clarify dashboard TP sell states"
```

---

### Task 6: Update Recurring TP Analytics

**Files:**
- Modify: `scripts/report_d0_xgb_tp_vs_hold.py`
- Modify: `tests/test_d0_xgb_tp_vs_hold_report.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Add failing report assertions for posted/blocked states**

In `tests/test_d0_xgb_tp_vs_hold_report.py`, extend `test_tp_vs_hold_report_counts_live_fixed_tp_clob_proof_metrics` to assert:

```python
    assert report["summary"]["live_fixed_tp_sell_posted_count"] == 1
    assert report["summary"]["live_fixed_tp_sell_filled_count"] == 0
    assert report["summary"]["live_fixed_tp_sell_cancelled_count"] == 0
    assert report["summary"]["live_fixed_tp_sell_rejected_count"] == 0
    assert report["summary"]["live_fixed_tp_blocked_count"] == 0
```

Add a `v2_tp_events` row with `event_type='exit_blocked'`, `order_status='blocked:min_shares'`, then assert:

```python
    assert report["summary"]["live_fixed_tp_blocked_count"] == 1
    assert report["summary"]["live_fixed_tp_blocked_min_shares_count"] == 1
```

- [ ] **Step 2: Run report test and confirm failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py::test_tp_vs_hold_report_counts_live_fixed_tp_clob_proof_metrics -q --no-cov
```

Expected: FAIL because the new summary keys do not exist.

- [ ] **Step 3: Extend `_live_fixed_tp_proof_metrics`**

In `scripts/report_d0_xgb_tp_vs_hold.py`, initialize these keys:

```python
"live_fixed_tp_sell_posted_count": 0,
"live_fixed_tp_sell_filled_count": 0,
"live_fixed_tp_sell_cancelled_count": 0,
"live_fixed_tp_sell_rejected_count": 0,
"live_fixed_tp_blocked_count": 0,
"live_fixed_tp_blocked_min_shares_count": 0,
"live_fixed_tp_blocked_missing_price_count": 0,
"live_fixed_tp_blocked_submit_failed_count": 0,
```

Add CTEs or correlated subqueries that count:

```sql
LOWER(status) IN ('new', 'sent', 'acked', 'partial') AND proof
LOWER(status) IN ('filled', 'closed', 'resolved', 'settled') AND proof
LOWER(status) = 'cancelled' AND proof
LOWER(status) = 'rejected'
event_type = 'exit_blocked'
order_status = 'blocked:min_shares'
order_status = 'blocked:missing_price'
order_status = 'blocked:submit_returned_none'
```

- [ ] **Step 4: Update docs**

In `docs/RECURRING_ANALYTICS.md`, replace the D0 XGB TP green condition with:

```markdown
Green requires `live_fixed_tp_triggered_no_clob_sell_count == 0` for positions with at least 5 shares, `live_fixed_tp_blocked_count == 0` except explicit sub-5-share rows, and no `TP_TRACKED` rows older than one monitor cycle after trigger.
```

In `docs/OPS_COMMANDS.md`, add:

```bash
uv run python -m scripts.report_d0_xgb_tp_vs_hold --mode live --hours 48 --format json
```

under the TP review section.

- [ ] **Step 5: Run recurring analytics tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py tests/test_recurring_analytics.py tests/test_ops_skills_docs.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit recurring analytics updates**

```bash
git add scripts/report_d0_xgb_tp_vs_hold.py tests/test_d0_xgb_tp_vs_hold_report.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_recurring_analytics.py tests/test_ops_skills_docs.py
git commit -m "Report TP sell proof and block reasons"
```

---

### Task 7: Add Controlled Live TP Verification Path

**Files:**
- Modify: `scripts/verify_fixed_tp_live_sell.py`
- Modify: `tests/test_fixed_tp_live_sell_verifier.py`

- [ ] **Step 1: Add verifier assertion for posted proof state**

In `tests/test_fixed_tp_live_sell_verifier.py`, add:

```python
@pytest.mark.asyncio
async def test_verifier_requires_live_tp_sell_proof_for_success(monkeypatch):
    position = _position()
    oms = FakeOMS(
        order={
            "id": 999,
            "status": "acked",
            "order_action": "SELL",
            "mode": "live",
            "order_hash": "0xhash",
            "clob_order_id": "0xorder",
        }
    )
    monkeypatch.setattr(verifier, "load_one_open_live_fixed_tp_position", lambda position_id=None: position)

    result = await verifier.verify_fixed_tp_live_sell(
        position_id=101,
        max_shares=5.0,
        execute=True,
        confirm="LIVE_FIXED_TP_SELL",
        oms=oms,
    )

    assert result["status"] == "sell_posted"
    assert result["order"]["order_action"] == "SELL"
    assert result["order"]["mode"] == "live"
    assert result["order"]["clob_order_id"] == "0xorder"
```

- [ ] **Step 2: Run verifier tests**

Run:

```bash
uv run pytest tests/test_fixed_tp_live_sell_verifier.py -q --no-cov
```

Expected: PASS if existing verifier already supports this; otherwise FAIL until implementation is tightened.

- [ ] **Step 3: Tighten verifier output if needed**

In `scripts/verify_fixed_tp_live_sell.py`, ensure success requires:

```python
has_clob_identity = bool(order.get("clob_order_id"))
is_live_sell = order.get("mode") == "live" and order.get("order_action") == "SELL"
if execute and is_live_sell and has_clob_identity:
    status = "sell_posted"
```

If any condition fails, return:

```python
{"status": "sell_not_proven", "order": order}
```

- [ ] **Step 4: Run verifier tests again**

Run:

```bash
uv run pytest tests/test_fixed_tp_live_sell_verifier.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit verifier update**

```bash
git add scripts/verify_fixed_tp_live_sell.py tests/test_fixed_tp_live_sell_verifier.py
git commit -m "Verify live TP sell proof explicitly"
```

---

### Task 8: Final Regression, E2E, Live Ops Verification

**Files:**
- No planned code edits unless tests reveal defects.

- [ ] **Step 1: Run targeted regression**

Run:

```bash
uv run pytest \
  tests/test_tp_policy.py \
  tests/test_oms.py::TestTrackedExitOrders \
  tests/test_exit_monitor_fallback.py \
  tests/test_exit_monitor_fallback_e2e.py \
  tests/test_position_manager.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_d0_xgb_tp_vs_hold_report.py \
  tests/test_fixed_tp_live_sell_verifier.py \
  tests/test_recurring_analytics.py \
  tests/test_ops_skills_docs.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 2: Run broader regression**

Run:

```bash
uv run pytest tests/test_oms.py tests/test_position_manager.py tests/test_validate_v1_v2.py tests/test_v2_config.py -q --no-cov
```

Expected: PASS. If unrelated known failures appear, document exact failing tests and confirm they predate this branch.

- [ ] **Step 3: Run operations validation**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.report_d0_xgb_tp_vs_hold --mode live --hours 48 --format json
```

Expected:

- `/health` overall `GO` or only documented non-blocking warnings.
- `/validate` no new TP or order lifecycle failures.
- TP report shows block reasons explicitly; after the code is live for one cycle, no eligible `shares >= 5` TP trigger should remain without posted sell proof.

- [ ] **Step 4: Commit any final fixes**

If fixes were needed:

```bash
git status --short
git add v2/tp_policy.py v2/oms.py v2/exit_monitor.py v2/position_manager.py dashboard_v2_api.py scripts/report_d0_xgb_tp_vs_hold.py scripts/verify_fixed_tp_live_sell.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_tp_policy.py tests/test_oms.py tests/test_exit_monitor_fallback.py tests/test_exit_monitor_fallback_e2e.py tests/test_position_manager.py tests/test_d0_xgb_running_max_dashboard.py tests/test_d0_xgb_tp_vs_hold_report.py tests/test_fixed_tp_live_sell_verifier.py tests/test_recurring_analytics.py tests/test_ops_skills_docs.py
git commit -m "Stabilize maker-first TP sell repair"
```

- [ ] **Step 5: Controlled live verification after merge/restart**

After the implementation branch is merged and V2 restarted, run:

```bash
POSITION_ID=$(sqlite3 data/trading.db "SELECT id FROM v2_positions WHERE mode='live' AND status='open' AND exit_strategy IN ('d0_xgb_yes_lotto_fixed_tp','d0_xgb_no_fixed_tp') AND shares >= 5 ORDER BY created_at DESC LIMIT 1")
echo "$POSITION_ID"
uv run python -m scripts.verify_fixed_tp_live_sell --position-id "$POSITION_ID"
V2_LIVE_ORDER_PLACEMENT_ENABLED=true uv run python -m scripts.verify_fixed_tp_live_sell \
  --position-id "$POSITION_ID" \
  --max-shares 5 \
  --execute \
  --confirm LIVE_FIXED_TP_SELL
```

Expected:

- JSON status is `sell_posted`.
- The order has `mode='live'`.
- The order has `order_action='SELL'`.
- The order has non-empty `clob_order_id`.
- The order appears in Polymarket UI history/open orders.

---

## Self-Review

| Spec Requirement | Covered By |
|---|---|
| Maker-first sell when TP triggers | Tasks 1, 3, 4 |
| No new OLS D1/D2 live TP enablement | File scope and Task 4 segment helper only cover existing TP-enabled segments |
| 5-share TP exit floor | Tasks 1, 2 |
| Dashboard distinguishes tracked vs posted vs filled | Task 5 |
| Recurring analytics exposes missed/block reasons | Task 6 |
| Controlled live verification | Task 7 and Task 8 |
| Regression/e2e coverage | Tasks 2 through 8 |

Self-review scan complete: no unresolved markers intentionally left.
