# Live Fixed TP Sell Proof Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make live D0 XGB fixed-TP exits complete only when a real Polymarket limit SELL is posted with CLOB proof, and make dashboard/reports clearly show triggered-but-not-posted cases.

**Architecture:** Keep the existing OMS/ExitMonitor/PositionManager path. Add strict proof semantics at the live SELL boundary: `SELL ORDERED` requires `mode='live'`, `order_action='SELL'`, and either `clob_order_id` or `order_hash`. Dashboard and recurring analytics must stop treating dry simulated exits or DB-only TP events as live completion.

**Tech Stack:** Python 3, SQLite trading DB, Redis market book snapshots, Polymarket CLOB exchange adapter, FastAPI dashboard API, static dashboard JavaScript, pytest, ruff.

---

## File Structure

- Modify `v2/oms.py`
  - Add `wait_for_post` support to `OMS.submit_position_exit`.
  - Keep normal live TP execution asynchronous for scheduler use.
  - Let verifier/tests synchronously wait until CLOB post result is persisted.
- Modify `scripts/verify_fixed_tp_live_sell.py`
  - Require CLOB proof for `ok=true` on executed live verification.
  - Return a precise reason when the live SELL row exists but did not post.
- Modify `dashboard_v2_api.py`
  - Expose live TP proof counts separately from dry/simulated TP counts.
  - Compute `tp_status` from live CLOB proof, not only from strategy or event rows.
- Modify `static/dashboard.html`
  - Show `SELL ORDERED` only when live CLOB proof exists.
  - Show `TRIGGERED NO CLOB SELL` when TP fired but no live sell was posted.
  - Show dry/simulated TP labels separately.
- Modify `scripts/report_d0_xgb_tp_vs_hold.py`
  - Add live proof metrics: live trigger count, live posted SELL count, live no-CLOB count.
  - Keep no-TP comparison unchanged.
- Modify `docs/RECURRING_ANALYTICS.md`
  - Add the strict green condition for live TP: triggered live TP rows must have matching live CLOB SELL proof unless blocked with an explicit reason.
- Modify tests:
  - `tests/test_oms.py`
  - `tests/test_fixed_tp_live_sell_verifier.py`
  - `tests/test_d0_xgb_running_max_dashboard.py`
  - `tests/test_d0_xgb_tp_vs_hold_report.py`
  - Add a small e2e test file if no existing test can cover trigger-to-live-CLOB proof cleanly.

---

## Task 1: Make Live Verifier Wait For CLOB Post Completion

**Files:**
- Modify: `tests/test_oms.py`
- Modify: `v2/oms.py`

- [ ] **Step 1: Add a failing OMS test for synchronous live exit posting**

Add this test under `class TestTrackedExitOrders` in `tests/test_oms.py`:

```python
    @pytest.mark.asyncio
    async def test_submit_position_exit_waits_for_live_post_when_requested(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from v2.oms import OMS

        mock_conn = MagicMock()
        mock_conn.execute.return_value.fetchone.return_value = None

        with patch("v2.oms.get_conn", return_value=mock_conn):
            with patch("v2.runtime_state.get_conn", return_value=mock_conn):
                oms = OMS(mode="live", exchange=MagicMock())

        position = {
            "id": 77,
            "city": "Taipei",
            "market_date": "2099-01-01",
            "bucket": "31°C",
            "side": "YES",
            "shares": 100.0,
            "clob_token_id": "token-77",
        }

        async def mark_acked(order):
            order["status"] = "acked"
            order["order_hash"] = "0xhash"
            order["clob_order_id"] = "0xorder"

        with (
            patch.object(oms, "_get_active_exit_order", return_value=None),
            patch.object(oms, "_insert_order", return_value=123),
            patch.object(oms, "_place_live_exit_order", new_callable=AsyncMock) as mock_place,
        ):
            mock_place.side_effect = mark_acked
            result = await oms.submit_position_exit(
                position,
                exit_price=0.80,
                take_pct=0.75,
                wait_for_post=True,
            )

        assert result is not None
        assert result["id"] == 123
        assert result["status"] == "acked"
        assert result["order_hash"] == "0xhash"
        assert result["clob_order_id"] == "0xorder"
        mock_place.assert_awaited_once()
```

- [ ] **Step 2: Run the failing OMS test**

Run:

```bash
uv run pytest tests/test_oms.py::TestTrackedExitOrders::test_submit_position_exit_waits_for_live_post_when_requested -q --no-cov
```

Expected before implementation: FAIL because `submit_position_exit` does not accept or honor `wait_for_post`.

- [ ] **Step 3: Add `wait_for_post` to `OMS.submit_position_exit`**

In `v2/oms.py`, change the signature:

```python
    async def submit_position_exit(
        self,
        position: dict,
        *,
        exit_price: float,
        take_pct: float,
        exit_reason: str = "tp_trailing",
        wait_for_post: bool = False,
    ) -> dict | None:
```

Replace the live async task block at the end of `submit_position_exit` with:

```python
        if wait_for_post:
            await self._place_live_exit_order(order)
        else:
            task = asyncio.ensure_future(self._place_live_exit_order(order))
            task.add_done_callback(
                lambda t: (
                    t.result()
                    if not t.cancelled() and t.exception() is None
                    else log.error("Live exit order task failed: %s", t.exception())
                    if t.exception()
                    else None
                )
            )
        return order
```

- [ ] **Step 4: Run OMS tracked exit tests**

Run:

```bash
uv run pytest tests/test_oms.py::TestTrackedExitOrders -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "Wait for live fixed TP exit post when requested"
```

---

## Task 2: Make Verifier Require Live CLOB Proof

**Files:**
- Modify: `tests/test_fixed_tp_live_sell_verifier.py`
- Modify: `scripts/verify_fixed_tp_live_sell.py`

- [ ] **Step 1: Update fake OMS to return configurable order proof**

In `tests/test_fixed_tp_live_sell_verifier.py`, change `FakeOMS.__init__` and `submit_position_exit`:

```python
class FakeOMS:
    def __init__(self, quote=None, order=None, **kwargs):
        self.quote = quote or {"price": 0.42, "source": "test_book", "reason": None}
        self.order = order or {
            "id": 9001,
            "status": "acked",
            "shares": 5.0,
            "order_hash": "0xhash",
            "clob_order_id": "0xorder",
        }
        self.kwargs = kwargs
        self.submitted = []
```

And return the configured order:

```python
        return dict(self.order)
```

- [ ] **Step 2: Add failing verifier tests for CLOB proof**

Add these tests to `tests/test_fixed_tp_live_sell_verifier.py`:

```python
@pytest.mark.asyncio
async def test_execute_requires_clob_identity_after_submit(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(order={"id": 9001, "status": "new", "shares": 5.0})

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is False
    assert result["reason"] == "live_sell_missing_clob_identity"
    assert result["order"]["id"] == 9001


@pytest.mark.asyncio
async def test_execute_accepts_acked_live_clob_sell(monkeypatch):
    monkeypatch.setattr(
        verifier,
        "load_one_open_live_fixed_tp_position",
        lambda position_id=None: _position(shares=12.0),
    )
    oms = FakeOMS(
        order={
            "id": 9001,
            "status": "acked",
            "shares": 5.0,
            "order_hash": "0xhash",
            "clob_order_id": "0xorder",
        }
    )

    result = await verifier.verify_fixed_tp_live_sell(
        execute=True,
        confirm=verifier.CONFIRM_TOKEN,
        oms=oms,
    )

    assert result["ok"] is True
    assert result["reason"] == "live_sell_clob_posted"
    assert result["order"]["clob_order_id"] == "0xorder"
```

- [ ] **Step 3: Run verifier tests and confirm failure**

Run:

```bash
uv run pytest tests/test_fixed_tp_live_sell_verifier.py -q --no-cov
```

Expected before implementation: FAIL because executed verifier returns `ok=true` for any non-null order.

- [ ] **Step 4: Implement strict verifier result classification**

In `scripts/verify_fixed_tp_live_sell.py`, after `order = await oms.submit_position_exit(...)`, replace the result status block with:

```python
        result["dry_run"] = False
        result["order"] = order
        if order is None:
            result["ok"] = False
            result["reason"] = "submit_position_exit_returned_none"
            return result

        has_clob_identity = bool(order.get("clob_order_id") or order.get("order_hash"))
        status = str(order.get("status") or "").lower()
        if has_clob_identity and status in {"sent", "acked", "partial", "filled"}:
            result["ok"] = True
            result["reason"] = "live_sell_clob_posted"
        else:
            result["ok"] = False
            result["reason"] = "live_sell_missing_clob_identity"
        return result
```

- [ ] **Step 5: Run verifier tests**

Run:

```bash
uv run pytest tests/test_fixed_tp_live_sell_verifier.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit Task 2**

```bash
git add scripts/verify_fixed_tp_live_sell.py tests/test_fixed_tp_live_sell_verifier.py
git commit -m "Require CLOB proof in live TP verifier"
```

---

## Task 3: Separate Live TP Proof From Dry TP Rows In Dashboard API

**Files:**
- Modify: `dashboard_v2_api.py`
- Modify: `tests/test_d0_xgb_running_max_dashboard.py`

- [ ] **Step 1: Add dashboard API test for strict live TP status**

In `tests/test_d0_xgb_running_max_dashboard.py`, add a test that seeds one live position with a TP event but no CLOB SELL, then adds a CLOB SELL and checks the status changes:

```python
def test_positions_api_marks_triggered_no_clob_sell_until_live_sell_has_clob(client, trading_db):
    conn = trading_db
    conn.execute(
        """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_take_pct, trail_peak,
            tp_activated, status, mode, clob_token_id
        ) VALUES (
            101, 201, 'Toronto', '2026-05-25', '21°C', 'YES', 0.07, 20,
            1.40, 'd0_xgb_yes_lotto_fixed_tp', 3.0, 0.75, 0.24,
            1, 'open', 'live', 'token-101'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, size_usd, shares,
            status, mode, order_action, clob_token_id, created_at, updated_at
        ) VALUES (
            201, 'Toronto', '2026-05-25', '21°C', 'YES', 0.07, 1.40, 20,
            'filled', 'live', 'BUY', 'token-101',
            '2026-05-25T01:00:00+00:00', '2026-05-25T01:00:00+00:00'
        )"""
    )
    conn.execute(
        """INSERT INTO v2_tp_events (
            position_id, event_type, trigger_source, city, market_date, bucket,
            side, mode, exit_strategy, current_price, peak_price, exit_reason, ts
        ) VALUES (
            101, 'activation', 'realtime', 'Toronto', '2026-05-25', '21°C',
            'YES', 'live', 'd0_xgb_yes_lotto_fixed_tp', 0.24, 0.24,
            'tp_fixed_harvest', '2026-05-25T02:00:00+00:00'
        )"""
    )
    conn.commit()

    rows = client.get("/api/positions?mode=live").json()["positions"]
    row = next(p for p in rows if p["id"] == 101)
    assert row["tp_status"] == "triggered_no_clob_sell"
    assert row["tp_live_clob_sell_count"] == 0

    conn.execute(
        """INSERT INTO v2_orders (
            id, city, market_date, bucket, side, price, size_usd, shares,
            status, mode, order_action, source_position_id, exit_reason,
            clob_token_id, clob_order_id, order_hash, created_at, updated_at
        ) VALUES (
            301, 'Toronto', '2026-05-25', '21°C', 'YES', 0.21, 3.15, 15,
            'acked', 'live', 'SELL', 101, 'tp_fixed_harvest',
            'token-101', '0xorder', '0xhash',
            '2026-05-25T02:01:00+00:00', '2026-05-25T02:01:00+00:00'
        )"""
    )
    conn.commit()

    rows = client.get("/api/positions?mode=live").json()["positions"]
    row = next(p for p in rows if p["id"] == 101)
    assert row["tp_status"] == "sell_ordered"
    assert row["tp_live_clob_sell_count"] == 1
```

- [ ] **Step 2: Run dashboard test and confirm failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py::test_positions_api_marks_triggered_no_clob_sell_until_live_sell_has_clob -q --no-cov
```

Expected before implementation: FAIL because API does not expose `tp_live_clob_sell_count` or strict status.

- [ ] **Step 3: Update dashboard API TP rollups**

In `dashboard_v2_api.py`, update TP order rollup SQL for `/api/positions` and `/api/trades` to include these fields:

```sql
SUM(CASE
    WHEN o.mode = 'live'
     AND UPPER(COALESCE(o.order_action, '')) = 'SELL'
     AND (o.clob_order_id IS NOT NULL OR o.order_hash IS NOT NULL)
    THEN 1 ELSE 0
END) AS tp_live_clob_sell_count,
SUM(CASE
    WHEN o.mode = 'live'
     AND UPPER(COALESCE(o.order_action, '')) = 'SELL'
    THEN 1 ELSE 0
END) AS tp_live_sell_attempt_count
```

When building `tp_status`, use this order:

```python
if live_clob_sell_count > 0:
    item["tp_status"] = "sell_ordered"
elif live_trigger_count > 0:
    item["tp_status"] = "triggered_no_clob_sell"
elif item.get("tp_activated"):
    item["tp_status"] = "triggered"
else:
    item["tp_status"] = None
```

Keep legacy `tp_sell_order_count` for backward compatibility, but do not use it as live proof.

- [ ] **Step 4: Run dashboard API tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit Task 3**

```bash
git add dashboard_v2_api.py tests/test_d0_xgb_running_max_dashboard.py
git commit -m "Require live CLOB proof for TP dashboard status"
```

---

## Task 4: Fix Dashboard Labels For Live TP Proof

**Files:**
- Modify: `static/dashboard.html`
- Test: existing dashboard API/UI unit tests if present, otherwise smoke via API response and static text check.

- [ ] **Step 1: Add static text regression test**

If `tests/test_d0_xgb_running_max_dashboard.py` already checks dashboard strings, add:

```python
def test_dashboard_distinguishes_live_tp_clob_proof_from_triggered_no_sell():
    text = Path("static/dashboard.html").read_text()
    assert "SELL ORDERED" in text
    assert "TRIGGERED NO CLOB SELL" in text
    assert "DRY TP" in text
```

If `Path` is not imported, add:

```python
from pathlib import Path
```

- [ ] **Step 2: Run the new static text test**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py::test_dashboard_distinguishes_live_tp_clob_proof_from_triggered_no_sell -q --no-cov
```

Expected before implementation: FAIL if the exact wording is not present.

- [ ] **Step 3: Update position TP display labels**

In `static/dashboard.html`, update the `apiTpStatus` branch:

```javascript
if (apiTpStatus === 'sell_ordered') {
    tpStatus = `<span class="text-green-400 font-bold">SELL ORDERED</span>`
        + `<br><span class="text-xs text-slate-500">live CLOB proof</span>`;
} else if (apiTpStatus === 'triggered_no_clob_sell') {
    tpStatus = `<span class="text-red-400 font-bold">TRIGGERED NO CLOB SELL</span>`
        + `<br><span class="text-xs text-slate-500">TP fired, no Polymarket sell id</span>`;
} else if (apiTpStatus === 'dry_tp_filled') {
    tpStatus = `<span class="text-slate-400 font-bold">DRY TP</span>`
        + `<br><span class="text-xs text-slate-500">simulated exit only</span>`;
}
```

Keep existing `TRACK` and `ACTIVE` labels for not-yet-triggered positions.

- [ ] **Step 4: Run dashboard tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 5: Commit Task 4**

```bash
git add static/dashboard.html tests/test_d0_xgb_running_max_dashboard.py
git commit -m "Clarify live TP sell proof in dashboard"
```

---

## Task 5: Add Recurring Analytics For Triggered Live TP Without CLOB Sell

**Files:**
- Modify: `scripts/report_d0_xgb_tp_vs_hold.py`
- Modify: `tests/test_d0_xgb_tp_vs_hold_report.py`
- Modify: `docs/RECURRING_ANALYTICS.md`

- [ ] **Step 1: Add report test for live trigger without CLOB sell**

In `tests/test_d0_xgb_tp_vs_hold_report.py`, seed:
- one live D0 XGB position
- one `v2_tp_events` activation/exit_attempt row
- no matching live CLOB SELL row

Assert:

```python
assert report["summary"]["live_fixed_tp_triggered_no_clob_sell_count"] == 1
assert report["summary"]["live_fixed_tp_clob_sell_count"] == 0
```

- [ ] **Step 2: Run report test and confirm failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py -q --no-cov
```

Expected before implementation: FAIL because the new summary fields do not exist.

- [ ] **Step 3: Implement live TP proof summary**

In `scripts/report_d0_xgb_tp_vs_hold.py`, add a query that counts live triggered TP rows missing CLOB SELL proof:

```sql
WITH live_triggered AS (
    SELECT DISTINCT position_id
    FROM v2_tp_events
    WHERE mode = 'live'
      AND exit_strategy IN ('d0_xgb_yes_lotto_fixed_tp', 'd0_xgb_no_fixed_tp')
      AND event_type IN ('activation', 'exit_attempt', 'exit_order')
),
live_clob_sells AS (
    SELECT DISTINCT source_position_id AS position_id
    FROM v2_orders
    WHERE mode = 'live'
      AND UPPER(COALESCE(order_action, '')) = 'SELL'
      AND exit_reason IN ('tp_fixed_harvest', 'tp_trailing', 'tp_live_verification')
      AND (clob_order_id IS NOT NULL OR order_hash IS NOT NULL)
)
SELECT
    COUNT(*) AS live_fixed_tp_trigger_count,
    SUM(CASE WHEN s.position_id IS NOT NULL THEN 1 ELSE 0 END) AS live_fixed_tp_clob_sell_count,
    SUM(CASE WHEN s.position_id IS NULL THEN 1 ELSE 0 END) AS live_fixed_tp_triggered_no_clob_sell_count
FROM live_triggered t
LEFT JOIN live_clob_sells s ON s.position_id = t.position_id
```

Add the result to `summary`.

- [ ] **Step 4: Update recurring analytics documentation**

In `docs/RECURRING_ANALYTICS.md`, update the D0 XGB TP vs hold row to say:

```markdown
Green requires `missed_fixed_tp_trigger_count == 0` and `live_fixed_tp_triggered_no_clob_sell_count == 0` after any live trigger with executable bid.
```

- [ ] **Step 5: Run report and docs tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py tests/test_recurring_analytics.py -q --no-cov
```

Expected: PASS.

- [ ] **Step 6: Commit Task 5**

```bash
git add scripts/report_d0_xgb_tp_vs_hold.py tests/test_d0_xgb_tp_vs_hold_report.py docs/RECURRING_ANALYTICS.md
git commit -m "Add live TP no-CLOB proof analytics"
```

---

## Task 6: Live Verification And Operational Gate

**Files:**
- No code files unless previous tasks surface a blocker.
- DB update only for stale verifier order cleanup if needed.

- [ ] **Step 1: Run targeted regression**

Run:

```bash
uv run pytest \
  tests/test_fixed_tp_live_sell_verifier.py \
  tests/test_oms.py::TestTrackedExitOrders \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_d0_xgb_tp_vs_hold_report.py \
  tests/test_recurring_analytics.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 2: Run ruff on touched files**

Run:

```bash
uv run ruff check \
  v2/oms.py \
  scripts/verify_fixed_tp_live_sell.py \
  scripts/report_d0_xgb_tp_vs_hold.py \
  dashboard_v2_api.py \
  tests/test_fixed_tp_live_sell_verifier.py \
  tests/test_oms.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_d0_xgb_tp_vs_hold_report.py
```

Expected: PASS.

- [ ] **Step 3: Clean stale verifier order if still present**

Run:

```bash
uv run python - <<'PY'
from datetime import datetime, timezone
from db_router import get_conn

conn = get_conn("trading")
try:
    conn.execute(
        """
        UPDATE v2_orders
           SET status = 'rejected',
               reject_reason = COALESCE(reject_reason, 'verifier_cancelled_before_post'),
               updated_at = ?
         WHERE id = 47338
           AND order_action = 'SELL'
           AND status IN ('new', 'sent', 'cancelled')
           AND clob_order_id IS NULL
           AND order_hash IS NULL
        """,
        (datetime.now(timezone.utc).isoformat(),),
    )
    conn.commit()
finally:
    conn.close()
PY
```

Expected: no output; order `47338` no longer looks like an unproven live sent order.

- [ ] **Step 4: Dry-run live verifier on one eligible position**

Pick an open live fixed-TP position with executable bid:

```bash
uv run python -m scripts.verify_fixed_tp_live_sell --position-id <position_id> --max-shares 5
```

Expected: JSON has `"ok": true`, `"dry_run": true`, and an executable quote.

- [ ] **Step 5: Execute one capped live verification SELL**

Run only after Step 4 is clean:

```bash
V2_LIVE_ORDER_PLACEMENT_ENABLED=true \
uv run python -m scripts.verify_fixed_tp_live_sell \
  --position-id <position_id> \
  --max-shares 5 \
  --execute \
  --confirm LIVE_FIXED_TP_SELL
```

Expected JSON:

```json
{
  "ok": true,
  "reason": "live_sell_clob_posted",
  "order": {
    "status": "acked",
    "order_hash": "0x...",
    "clob_order_id": "0x..."
  }
}
```

- [ ] **Step 6: Verify the sell order is in DB with CLOB proof**

Run:

```bash
uv run python - <<'PY'
from db_router import get_conn
conn = get_conn("trading")
conn.row_factory = __import__("sqlite3").Row
for row in conn.execute(
    """
    SELECT id, status, order_action, source_position_id, exit_reason,
           price, shares, clob_order_id, order_hash, posted_price, posted_shares
    FROM v2_orders
    WHERE order_action = 'SELL'
      AND mode = 'live'
    ORDER BY id DESC
    LIMIT 5
    """
):
    print(dict(row))
conn.close()
PY
```

Expected: newest verifier order has `order_action='SELL'`, `mode='live'`, and either `clob_order_id` or `order_hash`.

- [ ] **Step 7: Restart V2**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 5
pgrep -fl 'v2\.main|scheduler\.py'
```

Expected: exactly one `python -m v2.main` process and one scheduler process.

- [ ] **Step 8: Run operational checks**

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
uv run python -m scripts.post_restart_gate --json
```

Expected:
- `/health`: GO
- `/validate`: PASS
- fill reconciliation: 0 discrepancies
- API reconciliation: 0 discrepancies or documented non-TP mismatch
- post restart gate: no TP sell chain failure

- [ ] **Step 9: Commit operational docs if changed**

If any command docs changed:

```bash
git add docs/OPS_COMMANDS.md docs/RECURRING_ANALYTICS.md
git commit -m "Document live TP sell proof verification"
```

---

## Task 7: Review, Merge, Push

**Files:**
- All touched files from Tasks 1-6.

- [ ] **Step 1: Spawn code review agents**

Spawn at least two review agents:
- Agent A: review OMS/verifier correctness and live execution safety.
- Agent B: review dashboard/report semantics and tests.

Do not use CodeRabbit.

- [ ] **Step 2: Address all review findings**

For every valid finding:
- write or update a test first
- implement the fix
- rerun the affected tests

- [ ] **Step 3: Run final targeted suite**

Run:

```bash
uv run pytest \
  tests/test_exit_monitor_fallback.py \
  tests/test_exit_monitor_fallback_e2e.py \
  tests/test_position_manager.py \
  tests/test_oms.py \
  tests/test_fixed_tp_live_sell_verifier.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_d0_xgb_tp_vs_hold_report.py \
  tests/test_recurring_analytics.py \
  tests/test_post_restart_gate.py \
  -q --no-cov
```

Expected: PASS.

- [ ] **Step 4: Run full regression**

Run:

```bash
uv run pytest tests -q --no-cov
```

Expected: PASS or only documented pre-existing failures reproduced on clean `main`. If pre-existing failures remain, include exact test names in the final report.

- [ ] **Step 5: Merge and push**

Because `main` is checked out in `/Users/sabre/.config/superpowers/worktrees/polymarket/disable-v2-daily-loss-cap`, run:

```bash
git status --short --branch
git log --oneline -5
git -C /Users/sabre/.config/superpowers/worktrees/polymarket/disable-v2-daily-loss-cap merge --ff-only fix-d0-xgb-fixed-tp-execution
git -C /Users/sabre/.config/superpowers/worktrees/polymarket/disable-v2-daily-loss-cap push origin main
```

Expected: branch fast-forwards and push succeeds.

---

## Self-Review

- Spec coverage: covers strict live proof, verifier, dashboard labels, recurring analytics, live verification, review, merge, and restart.
- Placeholder scan: no `TBD`, no unspecified tests, no generic “handle errors” step.
- Type consistency: uses existing names `submit_position_exit`, `wait_for_post`, `clob_order_id`, `order_hash`, `v2_tp_events`, `v2_orders`, `tp_status`, and `d0_xgb_*_fixed_tp`.
- Risk boundary: only one capped live verifier sell is allowed, maximum 5 shares, with explicit confirmation token.
