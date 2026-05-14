# D0 XGB Ghost Live Unblock Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Unblock live D0 XGB trading by safely clearing hash-only ghost orders, preventing deterministic CLOB rejects from becoming ghosts, and exposing confirmed order-health metrics.

**Architecture:** Keep `_is_duplicate()` DB-only and fast. Clean stale D0 XGB hash-only rows before they can block fresh signals: deterministic CLOB post failures become immediate rejects, ambiguous post outcomes remain hash-only briefly, and runtime auto-terminalizes only after two consecutive CLOB absence proofs with a successful open-order/fingerprint preflight. Older/backfill rows remain manual-apply only.

**Tech Stack:** Python 3, SQLite, pytest, existing `v2.OMS`, `v2.Exchange`, `scripts.reconcile_d0_xgb_ghost_orders`, dashboard API/static HTML, launchctl runbook.

---

## Current Evidence

| What | Why | How |
|---|---|---|
| D0 XGB is firing but not filling post-restart | Live performance is blocked by order lifecycle state, not signal generation | Since restart: many `rejected`, many hash-only `sent`, zero confirmed fills in clean post-restart slice. |
| Hash-only `sent` rows block fresh orders | `sent` participates in the active partial unique index and `_is_duplicate()` active-order query | `v2/oms.py` active statuses include `new/sent/acked/partial`; rows without `clob_order_id` cannot be repriced/cancelled by normal dedup. |
| CLOB says those rows are absent | The ghost dry-run finds hash-only D0 XGB rows with no open-order ID or fingerprint match | `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20` reported `missing_on_clob=20`, `present_in_open_orders=0`, `mutated=0`. |
| Some failures are deterministic | Region/auth/invalid 4xx errors likely mean the post never landed, but `post_signed_order()` currently returns `None` | OMS treats `None` after hash persist as ambiguous and leaves `sent`. |
| Hash recovery must stay disabled | Historical validation proved `order_hash != orderID` | Use open-order fingerprint proof instead of trusting hash equality. |

## File Structure

| File | Responsibility |
|---|---|
| `v2/exchange.py` | Classify deterministic CLOB post rejects separately from ambiguous post failures. |
| `v2/d0_xgb_ghosts.py` | Shared pure helpers for D0 XGB hash-only ghost detection, open-order normalization, fingerprint matching, proof recording, and safe terminalization. |
| `scripts/reconcile_d0_xgb_ghost_orders.py` | CLI wrapper around shared ghost helpers; dry-run by default, guarded bounded `--apply --limit 20` for manual batches. |
| `v2/oms.py` | Runtime hybrid auto-reconcile in D0 XGB revalidation; reject deterministic post failures immediately. |
| `scripts/report_d0_xgb_running_max_metrics.py` | Metrics for hash-only working rows, confirmed working rows, ghost-blocked duplicates, and rates. |
| `dashboard_v2_api.py` | Empty/default fields for new D0 XGB order-health metrics. |
| `static/dashboard.html` | D0 XGB panel fields for sent-without-CLOB, confirmed working, ghost duplicate blocks, and working health. |
| `docs/TODO.md` | Recurring review thresholds and commands. |
| `docs/CHANGELOG.md` | Operator-facing summary of the live unblock and rollout steps. |
| `tests/test_exchange_v2_adapter.py` | Unit coverage for deterministic post-reject classification. |
| `tests/test_d0_xgb_ghost_reconcile.py` | Shared ghost helper and CLI reconciliation coverage. |
| `tests/test_d0_xgb_running_max_policy.py` | OMS runtime auto-reconcile and deterministic reject behavior. |
| `tests/test_d0_xgb_running_max_metrics.py` | New order-health metric coverage. |
| `tests/test_d0_xgb_running_max_dashboard.py` | Dashboard API/static render coverage. |
| `tests/test_e2e_d0_xgb_running_max.py` | E2E confirmation that hash-only rows no longer block fresh D0 XGB orders after two proofs. |

## Safety Boundary

- Do not make `_is_duplicate()` call CLOB.
- Do not re-enable hash recovery.
- Do not auto-terminalize if `get_open_orders()` fails or returns `None`.
- Do not auto-terminalize if `get_order(order_hash)` returns `None`; treat that as lookup failure, not absence proof.
- Do not auto-terminalize if open-orders contains the hash or a matching fingerprint.
- Do not auto-terminalize rows older than `V2_D0_XGB_GHOST_AUTO_MAX_AGE_S`; leave them for explicit reviewed `--apply --limit 20` batches.
- Do not run CodeRabbit.

---

### Task 1: Emergency Bounded Reconciliation Runbook

**Files:**
- No code changes.
- Read: `scripts/reconcile_d0_xgb_ghost_orders.py`
- Read: `data/trading.db`

- [ ] **Step 1: Run first dry-run sample**

Run:

```bash
uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20
```

Expected:
- JSON output has `"mode": "dry-run"`.
- `"preflight_open_orders_ok": true`.
- `"mutated": 0`.
- `"present_in_open_orders": 0`.
- `"fingerprint_match_count": 0`.
- `"lookup_failed": 0`.

- [ ] **Step 2: Run second dry-run sample**

Run:

```bash
uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20
```

Expected:
- The `order_ids` list is stable or only shrinks because the live loop changed rows.
- `"preflight_open_orders_ok": true`.
- `"present_in_open_orders": 0`.
- `"fingerprint_match_count": 0`.
- `"lookup_failed": 0`.

- [ ] **Step 3: Apply the first bounded reconciliation batch**

Run only if Step 1 and Step 2 satisfy the expected conditions:

```bash
uv run python -m scripts.reconcile_d0_xgb_ghost_orders --apply --limit 20
```

Expected:
- `"mode": "apply"`.
- `"mutated"` equals the number of missing CLOB rows that passed proof.
- `"skipped_race": 0` or explainable race rows.

- [ ] **Step 4: Verify remaining hash-only D0 XGB blockers**

Run:

```bash
sqlite3 -header -column data/trading.db "
SELECT COUNT(*) AS hash_only_working
FROM v2_orders
WHERE mode='live'
  AND execution_algo='d0_xgb_running_max_limit_escalation'
  AND status IN ('sent','acked','partial')
  AND COALESCE(clob_order_id,'')=''
  AND COALESCE(order_hash,'')!='';
"
```

Expected:
- Count decreases after the apply batch.

- [ ] **Step 5: Repeat bounded apply until sample is clean**

Run Steps 1-4 until the dry-run output has `"scanned": 0` or only rows with `present_in_open_orders > 0`, `fingerprint_match_count > 0`, or `lookup_failed > 0`.

- [ ] **Step 6: Confirm fresh D0 XGB is no longer duplicate-blocked by old ghosts**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2
```

Expected:
- `summary.terminal_reason_counts.duplicate_order_exists` stops rising only from old hash-only same-key rows.
- New `sent` rows may appear, but they must either gain `clob_order_id`, become terminal, or be captured by the runtime two-proof flow after later tasks.

- [ ] **Step 7: Commit nothing**

This task is operational only. Do not commit DB changes.

---

### Task 2: Deterministic CLOB Post Reject Classification

**Files:**
- Modify: `v2/exchange.py`
- Modify: `v2/oms.py`
- Test: `tests/test_exchange_v2_adapter.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Add failing exchange classification tests**

Append to `tests/test_exchange_v2_adapter.py`:

```python
class FakePostErrorClient(FakeV2Client):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def post_order(self, signed_order, order_type):
        raise self.exc


class FakeApiError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def test_post_signed_order_returns_terminal_reject_for_region_restriction(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostErrorClient(FakeApiError("Trading restricted in your region", 403))
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10)
    )

    assert result == {
        "rejected": True,
        "reject_reason": "clob_region_restricted",
        "status_code": 403,
    }


def test_post_signed_order_keeps_network_timeout_ambiguous(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    fake = FakePostErrorClient(TimeoutError("socket timed out"))
    exchange = Exchange(client_factory=lambda: fake)

    result = asyncio.run(
        exchange.post_signed_order(FakeSignedOrder(), side="NO", token_id="token", price=0.5, size=10)
    )

    assert result is None
```

- [ ] **Step 2: Run exchange tests to verify failure**

Run:

```bash
uv run pytest tests/test_exchange_v2_adapter.py::test_post_signed_order_returns_terminal_reject_for_region_restriction tests/test_exchange_v2_adapter.py::test_post_signed_order_keeps_network_timeout_ambiguous -q --no-cov
```

Expected:
- First test fails because `post_signed_order()` currently returns `None`.

- [ ] **Step 3: Implement deterministic reject classifier**

In `v2/exchange.py`, add this helper above `class Exchange`:

```python
def _exception_status_code(exc: Exception) -> int | None:
    for attr in ("status_code", "status"):
        value = getattr(exc, attr, None)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    return None


def _classify_post_reject(exc: Exception) -> dict[str, object] | None:
    status_code = _exception_status_code(exc)
    text = str(exc).lower()
    if status_code == 403 and "trading restricted" in text:
        return {
            "rejected": True,
            "reject_reason": "clob_region_restricted",
            "status_code": status_code,
        }
    if status_code in {401, 403} and ("auth" in text or "api key" in text):
        return {
            "rejected": True,
            "reject_reason": "clob_auth_rejected",
            "status_code": status_code,
        }
    if status_code in {400, 422} and any(
        marker in text
        for marker in (
            "invalid",
            "insufficient",
            "allowance",
            "balance",
            "minimum",
            "tick",
            "signature",
        )
    ):
        return {
            "rejected": True,
            "reject_reason": "clob_deterministic_reject",
            "status_code": status_code,
        }
    return None
```

In `post_signed_order()`, replace the broad exception handler body with:

```python
        except Exception as exc:
            terminal_reject = _classify_post_reject(exc)
            if terminal_reject is not None:
                log.warning(
                    "CLOB post_signed_order terminal reject: %s %s @ %.3f reason=%s status=%s",
                    side,
                    token_id[:8] if token_id else "?",
                    price,
                    terminal_reject["reject_reason"],
                    terminal_reject["status_code"],
                )
                return terminal_reject
            log.exception(
                "CLOB post_signed_order ambiguous failure: %s %s @ %.3f",
                side,
                token_id[:8] if token_id else "?",
                price,
            )
            return None
```

In `place_order()`, after `resp = await self.post_signed_order(...)`, replace the non-None check with:

```python
                if resp is not None:
                    if resp.get("rejected"):
                        return None
                    return resp
```

- [ ] **Step 4: Add failing OMS deterministic reject test**

Append to `tests/test_d0_xgb_running_max_policy.py`:

```python
@pytest.mark.asyncio
async def test_live_single_order_terminal_post_reject_does_not_leave_sent(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2.oms import OMS

    exchange = MagicMock()
    exchange.create_signed_order.return_value = {
        "signed_order": object(),
        "order_hash": "0x" + "ab" * 32,
        "rounded_price": 0.5,
        "shares": 20.0,
    }
    exchange.post_signed_order = AsyncMock(
        return_value={
            "rejected": True,
            "reject_reason": "clob_region_restricted",
            "status_code": 403,
        }
    )
    oms = OMS(mode="live", exchange=exchange)
    order = {
        "id": 777,
        "city": "NYC",
        "market_date": "2026-05-14",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.5,
        "size_usd": 10.0,
        "bid": 0.49,
        "ask": 0.51,
        "book_depth": 100.0,
        "clob_token_id": "token-no",
        "condition_id": "condition",
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
    }

    with (
        patch.object(oms, "_live_order_placement_enabled", return_value=True),
        patch.object(oms, "_update_order_status", return_value=True),
        patch.object(oms, "_persist_pre_post_order_identity", return_value=True),
        patch.object(oms, "_mark_order_rejected", return_value=True) as mark_rejected,
    ):
        await oms._place_live_order(order)

    mark_rejected.assert_called_once_with(777, "clob_region_restricted")
    assert order["status"] == "rejected"
```

- [ ] **Step 5: Run OMS test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py::test_live_single_order_terminal_post_reject_does_not_leave_sent -q --no-cov
```

Expected:
- FAIL because `_place_live_order()` treats terminal reject as hash-only ambiguity.

- [ ] **Step 6: Mark terminal post rejects immediately in OMS**

In `v2/oms.py`, inside `_place_live_order()` after the `clob_response and clob_response.get("orderID")` branch and before the `elif is_single_order_algo and order.get("order_hash")` branch, add:

```python
            elif clob_response and clob_response.get("rejected"):
                transition(OrderState.SENT, OrderState.REJECTED)
                order["status"] = OrderState.REJECTED.value
                reason = str(clob_response.get("reject_reason") or "clob_terminal_reject")
                await asyncio.to_thread(self._mark_order_rejected, order["id"], reason)
                log.warning(
                    "Live order terminal CLOB reject: order=%s reason=%s status=%s",
                    order["id"],
                    reason,
                    clob_response.get("status_code"),
                )
```

- [ ] **Step 7: Run deterministic reject tests**

Run:

```bash
uv run pytest tests/test_exchange_v2_adapter.py tests/test_d0_xgb_running_max_policy.py::test_live_single_order_terminal_post_reject_does_not_leave_sent -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 8: Commit deterministic reject classification**

Run:

```bash
git add v2/exchange.py v2/oms.py tests/test_exchange_v2_adapter.py tests/test_d0_xgb_running_max_policy.py
git commit -m "fix: reject deterministic clob post failures"
```

---

### Task 3: Shared D0 XGB Ghost Proof Helpers

**Files:**
- Create: `v2/d0_xgb_ghosts.py`
- Modify: `scripts/reconcile_d0_xgb_ghost_orders.py`
- Test: `tests/test_d0_xgb_ghost_reconcile.py`

- [ ] **Step 1: Add failing shared-helper import test**

Append to `tests/test_d0_xgb_ghost_reconcile.py`:

```python
def test_shared_fetch_hash_only_orders_supports_age_window(tmp_path):
    from datetime import timedelta

    from v2.d0_xgb_ghosts import fetch_hash_only_orders

    conn = _setup_db(tmp_path)
    now = datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc)
    _insert_order(conn, order_hash="0xyoung")
    conn.execute(
        "UPDATE v2_orders SET updated_at = ? WHERE order_hash = ?",
        ((now - timedelta(seconds=30)).isoformat(), "0xyoung"),
    )
    _insert_order(conn, order_hash="0xold")
    conn.execute(
        "UPDATE v2_orders SET updated_at = ? WHERE order_hash = ?",
        ((now - timedelta(seconds=300)).isoformat(), "0xold"),
    )
    conn.commit()

    rows = fetch_hash_only_orders(conn, min_age_s=120, now=now)

    assert [row["order_hash"] for row in rows] == ["0xold"]
```

- [ ] **Step 2: Run helper import test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_ghost_reconcile.py::test_shared_fetch_hash_only_orders_supports_age_window -q --no-cov
```

Expected:
- FAIL with `ModuleNotFoundError: No module named 'v2.d0_xgb_ghosts'`.

- [ ] **Step 3: Create shared helper module**

Create `v2/d0_xgb_ghosts.py` with:

```python
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from v2 import config as v2cfg

GHOST_STATUSES = ("sent", "acked", "partial")
TERMINAL_REASON = "reconciled_no_clob_order_found"


@dataclass(frozen=True)
class GhostProof:
    outcome: str
    clob_order_id: str | None = None
    fingerprint_matches: int = 0


def utc_now_iso(now: datetime | None = None) -> str:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def safe_float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def fetch_hash_only_orders(
    conn: sqlite3.Connection,
    *,
    limit: int | None = None,
    min_age_s: int | None = None,
    max_age_s: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    sql = """
        SELECT id, order_hash, clob_order_id, status, city, market_date, bucket, side,
               clob_token_id, posted_price, posted_shares, created_at, updated_at,
               COALESCE(attempt_started_at, created_at) AS attempt_started_at,
               COALESCE(ghost_proof_count, 0) AS ghost_proof_count,
               ghost_last_proof_at
        FROM v2_orders
        WHERE mode = 'live'
          AND execution_algo = ?
          AND LOWER(status) IN ('sent', 'acked', 'partial')
          AND COALESCE(order_hash, '') != ''
          AND COALESCE(clob_order_id, '') = ''
        ORDER BY id
    """
    params: list[Any] = [v2cfg.V2_D0_XGB_ALGO_NAME]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
    if min_age_s is None and max_age_s is None:
        return rows
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    filtered = []
    for row in rows:
        started = parse_dt(row.get("attempt_started_at") or row.get("created_at"))
        if started is None:
            continue
        age_s = (now_dt.astimezone(timezone.utc) - started).total_seconds()
        if min_age_s is not None and age_s < min_age_s:
            continue
        if max_age_s is not None and age_s > max_age_s:
            continue
        filtered.append(row)
    return filtered


def is_not_found_response(status: Any) -> bool:
    if status == {}:
        return True
    if not isinstance(status, dict):
        return False
    text = " ".join(str(status.get(key, "")).lower() for key in ("status", "error", "message"))
    return "not found" in text or text.strip() in {"missing", "unknown", "404"}


def clob_order_id_from_status(status: Any) -> str | None:
    if not isinstance(status, dict):
        return None
    for key in ("orderID", "order_id", "id"):
        value = status.get(key)
        if value:
            return str(value)
    return None


def normalize_open_orders(open_orders: Any) -> list[dict[str, Any]]:
    if not isinstance(open_orders, list):
        raise TypeError("CLOB open-orders payload must be a list")
    normalized = []
    for order in open_orders:
        if not isinstance(order, dict):
            continue
        order_id = order.get("id") or order.get("orderID") or order.get("order_id")
        token_id = (
            order.get("asset_id")
            or order.get("assetId")
            or order.get("token_id")
            or order.get("tokenID")
            or order.get("tokenId")
            or order.get("clob_token_id")
        )
        normalized.append(
            {
                "id": str(order_id) if order_id else None,
                "token_id": str(token_id) if token_id else None,
                "side": str(order.get("side") or order.get("side_type") or "").strip().upper(),
                "price": safe_float(order.get("price") or order.get("limit_price") or order.get("limitPrice")),
                "shares": safe_float(
                    order.get("original_size")
                    or order.get("originalSize")
                    or order.get("size")
                    or order.get("quantity")
                ),
            }
        )
    return normalized


def open_order_keys(open_orders: list[dict[str, Any]]) -> set[str]:
    return {str(order["id"]) for order in open_orders if order.get("id")}


def fingerprint_matches(order: dict[str, Any], open_orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    token_id = str(order.get("clob_token_id") or "")
    posted_price = safe_float(order.get("posted_price"))
    posted_shares = safe_float(order.get("posted_shares"))
    if not token_id or posted_price is None or posted_shares is None:
        return []
    matches = []
    for open_order in open_orders:
        if open_order.get("token_id") != token_id:
            continue
        side = str(open_order.get("side") or "").upper()
        if side and side not in {"BUY", "BID", str(order.get("side") or "").upper()}:
            continue
        if open_order.get("price") is None or open_order.get("shares") is None:
            continue
        if not math.isclose(open_order["price"], posted_price, abs_tol=1e-6):
            continue
        if not math.isclose(open_order["shares"], posted_shares, abs_tol=1e-6):
            continue
        matches.append(open_order)
    return matches


def prove_hash_only_order_absence(
    order: dict[str, Any],
    *,
    get_order_status: Any,
    normalized_open_orders: list[dict[str, Any]],
) -> GhostProof:
    order_hash = str(order.get("order_hash") or "")
    if is_not_found_response(get_order_status):
        matches = fingerprint_matches(order, normalized_open_orders)
        if order_hash in open_order_keys(normalized_open_orders) or matches:
            return GhostProof("present_in_open_orders", fingerprint_matches=len(matches))
        return GhostProof("missing")
    if get_order_status is None:
        return GhostProof("lookup_failed")
    clob_order_id = clob_order_id_from_status(get_order_status)
    if clob_order_id:
        return GhostProof("attach_clob_id", clob_order_id=clob_order_id)
    return GhostProof("present_without_id")
```

- [ ] **Step 4: Refactor script imports to shared module**

In `scripts/reconcile_d0_xgb_ghost_orders.py`, replace local helper definitions with imports:

```python
from v2.d0_xgb_ghosts import (
    TERMINAL_REASON,
    clob_order_id_from_status,
    fetch_hash_only_orders,
    normalize_open_orders,
    open_order_keys,
    prove_hash_only_order_absence,
    utc_now_iso,
)
```

Replace `fetch_ghost_orders()` body with:

```python
def fetch_ghost_orders(
    conn: sqlite3.Connection, *, limit: int | None = None
) -> list[dict[str, Any]]:
    return fetch_hash_only_orders(conn, limit=limit)
```

Inside `reconcile_ghost_orders()`, replace direct `_normalize_open_orders`, `_open_order_keys`, `_is_not_found_response`, `_fingerprint_matches`, and `_clob_order_id` calls with the shared functions.

- [ ] **Step 5: Run ghost reconciliation tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_ghost_reconcile.py -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 6: Commit shared ghost helpers**

Run:

```bash
git add v2/d0_xgb_ghosts.py scripts/reconcile_d0_xgb_ghost_orders.py tests/test_d0_xgb_ghost_reconcile.py
git commit -m "refactor: share d0 xgb ghost proof helpers"
```

---

### Task 4: Runtime Hybrid Auto-Reconcile With Two Proofs

**Files:**
- Modify: `v2/config.py`
- Modify: `v2/oms.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`
- Test: `tests/test_e2e_d0_xgb_running_max.py`

- [ ] **Step 1: Add config constants**

In `v2/config.py`, near existing D0 XGB constants, add:

```python
V2_D0_XGB_GHOST_AUTO_RECONCILE_ENABLED = True
V2_D0_XGB_GHOST_AUTO_MIN_AGE_S = V2_D0_XGB_MAX_ATTEMPT_AGE_S
V2_D0_XGB_GHOST_AUTO_MAX_AGE_S = 6 * 60 * 60
V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS = 2
V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON = "auto_reconciled_no_clob_order_found"
```

- [ ] **Step 2: Add failing schema migration test**

Append to `tests/test_d0_xgb_running_max_policy.py`:

```python
def test_v2_orders_schema_includes_d0_xgb_ghost_proof_columns(tmp_path):
    from v2.oms import OMS

    db_path = tmp_path / "oms_schema.db"
    with patch("v2.oms.get_conn", side_effect=lambda tier="trading": sqlite3.connect(db_path)):
        OMS(mode="live")
        conn = sqlite3.connect(db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}
        conn.close()

    assert "ghost_proof_count" in cols
    assert "ghost_last_proof_at" in cols
```

- [ ] **Step 3: Run schema test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py::test_v2_orders_schema_includes_d0_xgb_ghost_proof_columns -q --no-cov
```

Expected:
- FAIL because the columns do not exist.

- [ ] **Step 4: Add schema columns and migration**

In `v2/oms.py`, add `ghost_proof_count INTEGER DEFAULT 0` and `ghost_last_proof_at TEXT` to the `v2_orders` table definition.

In the idempotent schema migration section, add:

```python
        try:
            conn.execute("ALTER TABLE v2_orders ADD COLUMN ghost_proof_count INTEGER DEFAULT 0")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                log.error("Failed to add ghost_proof_count column: %s", e)

        try:
            conn.execute("ALTER TABLE v2_orders ADD COLUMN ghost_last_proof_at TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                log.error("Failed to add ghost_last_proof_at column: %s", e)
```

- [ ] **Step 5: Add failing runtime auto-reconcile test**

Append to `tests/test_d0_xgb_running_max_policy.py`:

```python
@pytest.mark.asyncio
async def test_d0_xgb_revalidation_auto_terminalizes_hash_only_after_two_absence_proofs(monkeypatch):
    from datetime import timedelta
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2.oms import OMS

    now = datetime(2026, 5, 14, 12, 0, tzinfo=timezone.utc)
    order = {
        "id": 101,
        "city": "NYC",
        "market_date": "2026-05-14",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.5,
        "edge": -0.1,
        "clob_order_id": None,
        "status": "sent",
        "created_at": (now - timedelta(seconds=300)).isoformat(),
        "updated_at": (now - timedelta(seconds=300)).isoformat(),
        "lead_hours": 0,
        "size_usd": 10.0,
        "shares": 20.0,
        "posted_price": 0.5,
        "posted_shares": 20.0,
        "execution_algo": v2cfg.V2_D0_XGB_ALGO_NAME,
        "signal_source": "xgb",
        "condition_id": "condition",
        "clob_token_id": "token-no",
        "attempt_started_at": (now - timedelta(seconds=300)).isoformat(),
        "repost_count": 0,
        "execution_stage": "passive",
        "model_prob": 0.1,
        "observed_max_source": "metar",
        "observed_max_age_min": 10,
        "order_hash": "0xmissing",
        "ghost_proof_count": 1,
        "ghost_last_proof_at": (now - timedelta(seconds=120)).isoformat(),
    }
    exchange = MagicMock()
    exchange.get_open_orders = AsyncMock(return_value=[])
    exchange.get_order = AsyncMock(return_value={})
    oms = OMS(mode="live", exchange=exchange)
    oms.hash_recovery_enabled = False

    with (
        patch.object(oms, "_get_open_d0_xgb_orders", return_value=[order]),
        patch("v2.oms.datetime") as mock_datetime,
        patch.object(oms, "_mark_order_cancelled", return_value=True) as mark_cancelled,
    ):
        mock_datetime.now.return_value = now
        mock_datetime.fromisoformat.side_effect = datetime.fromisoformat
        stats = await oms.revalidate_d0_xgb_orders()

    assert stats["cancelled"] == 1
    mark_cancelled.assert_called_once_with(101, "auto_reconciled_no_clob_order_found")
```

- [ ] **Step 6: Run auto-reconcile test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py::test_d0_xgb_revalidation_auto_terminalizes_hash_only_after_two_absence_proofs -q --no-cov
```

Expected:
- FAIL because current D0 revalidation keeps hash-only rows when hash recovery is unavailable.

- [ ] **Step 7: Implement proof recording helpers in OMS**

In `v2/oms.py`, add methods near `_mark_order_cancelled`:

```python
    def _record_d0_xgb_ghost_proof(self, order_id: int, now_iso: str) -> int:
        conn = get_conn("trading")
        try:
            cur = conn.execute(
                """
                UPDATE v2_orders
                SET ghost_proof_count = COALESCE(ghost_proof_count, 0) + 1,
                    ghost_last_proof_at = ?,
                    updated_at = ?
                WHERE id = ?
                  AND mode = 'live'
                  AND execution_algo = ?
                  AND COALESCE(clob_order_id, '') = ''
                  AND status IN ('sent','acked','partial')
                """,
                [now_iso, now_iso, order_id, v2cfg.V2_D0_XGB_ALGO_NAME],
            )
            conn.commit()
            if cur.rowcount <= 0:
                return 0
            row = conn.execute(
                "SELECT COALESCE(ghost_proof_count, 0) FROM v2_orders WHERE id = ?",
                [order_id],
            ).fetchone()
            return int(row[0] or 0) if row else 0
        finally:
            conn.close()
```

- [ ] **Step 8: Implement runtime hybrid path**

In `revalidate_d0_xgb_orders()`, load the open-order snapshot once before the per-order loop:

```python
        normalized_open_orders = None
        if self.exchange:
            try:
                from v2.d0_xgb_ghosts import normalize_open_orders

                open_orders_payload = await self.exchange.get_open_orders()
                if open_orders_payload is not None:
                    normalized_open_orders = normalize_open_orders(open_orders_payload)
            except Exception:
                normalized_open_orders = None
```

Replace the `if not clob_order_id:` hash-only block with logic that:

```python
                    from v2.d0_xgb_ghosts import prove_hash_only_order_absence, utc_now_iso

                    if order_hash and self.exchange:
                        hash_status = await self.exchange.get_order(order_hash)
                        proof = (
                            prove_hash_only_order_absence(
                                order,
                                get_order_status=hash_status,
                                normalized_open_orders=normalized_open_orders,
                            )
                            if normalized_open_orders is not None
                            else None
                        )
                        if proof and proof.outcome == "attach_clob_id" and proof.clob_order_id:
                            clob_order_id = proof.clob_order_id
                            order["clob_order_id"] = clob_order_id
                            await asyncio.to_thread(
                                self._update_order_acked,
                                int(order["id"]),
                                clob_order_id,
                                v2cfg.V2_D0_XGB_ALGO_NAME,
                            )
                        elif (
                            proof
                            and proof.outcome == "missing"
                            and v2cfg.V2_D0_XGB_GHOST_AUTO_RECONCILE_ENABLED
                            and attempt_age_s >= v2cfg.V2_D0_XGB_GHOST_AUTO_MIN_AGE_S
                            and attempt_age_s <= v2cfg.V2_D0_XGB_GHOST_AUTO_MAX_AGE_S
                        ):
                            proof_count = await asyncio.to_thread(
                                self._record_d0_xgb_ghost_proof,
                                int(order["id"]),
                                utc_now_iso(now),
                            )
                            if proof_count >= v2cfg.V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS:
                                await _mark_cancelled_and_count(
                                    order,
                                    v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON,
                                )
                            else:
                                stats["kept"] += 1
                            continue
                        else:
                            stats["kept"] += 1
                            continue
```

Keep the existing `clob_order_id` path unchanged after this block.

- [ ] **Step 9: Run runtime auto-reconcile tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py::test_v2_orders_schema_includes_d0_xgb_ghost_proof_columns tests/test_d0_xgb_running_max_policy.py::test_d0_xgb_revalidation_auto_terminalizes_hash_only_after_two_absence_proofs -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 10: Add E2E hash-only unblock test**

Append this concrete test to `tests/test_e2e_d0_xgb_running_max.py`:

```python
@pytest.mark.asyncio
async def test_d0_xgb_hash_only_ghost_unblocks_fresh_signal_after_auto_reconcile(tmp_path, monkeypatch):
    """Hash-only rows absent from CLOB become terminal after two proofs, so fresh same-key signal can enter."""
    import v2.oms as oms_module
    from v2 import config as v2cfg
    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_ghost_unblock.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 14, 14, 0, tzinfo=timezone.utc)
    market_date = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class Redis:
        async def hgetall(self, key):
            if "pm:market" in key:
                return {"Will the high be between 70-71°F on May 14?": "0.50"}
            if "pm:forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": now.isoformat()}
            if key == "pm:obs:NYC":
                return {
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": (now - timedelta(minutes=5)).isoformat(),
                    "observed_market_local_date": market_date,
                }
            return {}

    class Exchange:
        def __init__(self):
            self.posts = []

        def create_signed_order(self, token_id, side, price, size, condition_id=None):
            return {
                "order_hash": "0xnewhash",
                "rounded_price": price,
                "shares": size / price,
                "signed_order": {"hash": "0xnewhash"},
            }

        async def post_signed_order(self, signed_order, side, token_id, price, size):
            self.posts.append({"side": side, "token_id": token_id, "price": price, "size": size})
            return {"orderID": "0xnewclob"}

        async def get_order(self, order_id):
            if order_id == "0xghost":
                return {}
            return {"size_matched": "0", "status": "LIVE"}

        async def get_open_orders(self):
            return []

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 120)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MAX_AGE_S", 6 * 60 * 60)
    monkeypatch.setattr(oms_module, "datetime", FixedDateTime)

    exchange = Exchange()
    redis = Redis()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, redis=redis, model_server=None, mode="live")
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   id, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, mode, lead_hours, execution_algo,
                   condition_id, clob_token_id, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   ghost_last_proof_at, created_at, updated_at, order_action
               ) VALUES (
                   1, 'NYC', ?, '70-71', 'NO', 0.50, 10.0, 20.0,
                   -0.10, 'xgb', 'sent', 'live', 0, ?,
                   'cond', 'token-no', '0xghost', 0.50,
                   20.0, ?, 1, ?, ?, ?, 'BUY'
               )""",
            (
                market_date,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                (now - timedelta(seconds=300)).isoformat(),
                (now - timedelta(seconds=180)).isoformat(),
                (now - timedelta(seconds=300)).isoformat(),
                (now - timedelta(seconds=300)).isoformat(),
            ),
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()

        conn = _conn()
        ghost_row = conn.execute(
            "SELECT status, terminal_reason FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

        async def depth(token_id):
            return {"bid": 0.48, "ask": 0.52, "ask_depth": 100, "bid_depth": 100}

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_read_book_depth", side_effect=depth),
        ):
            fresh_order = await oms.on_signal(
                {
                    "signal_id": 2,
                    "city": "NYC",
                    "market_date": market_date,
                    "bucket": "70-71",
                    "side": "NO",
                    "price": 0.50,
                    "size_usd": 10.0,
                    "edge": -0.10,
                    "signal_source": "xgb",
                    "variant": "xgb_base",
                    "lead_hours": 0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 5.0,
                    "order_action": "BUY",
                    "condition_id": "cond",
                    "clob_token_id": "token-no",
                }
            )

    assert stats["cancelled"] == 1
    assert ghost_row["status"] == "cancelled"
    assert ghost_row["terminal_reason"] == "auto_reconciled_no_clob_order_found"
    assert fresh_order is not None
    assert fresh_order["status"] in {"sent", "acked", "rejected"}
    assert fresh_order.get("reject_reason") != "duplicate_order_exists"
```

- [ ] **Step 11: Run D0 E2E**

Run:

```bash
uv run pytest tests/test_e2e_d0_xgb_running_max.py -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 12: Commit runtime hybrid auto-reconcile**

Run:

```bash
git add v2/config.py v2/oms.py tests/test_d0_xgb_running_max_policy.py tests/test_e2e_d0_xgb_running_max.py
git commit -m "fix: auto-reconcile d0 xgb hash-only ghosts"
```

---

### Task 5: Metrics and Dashboard Order-Health Visibility

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Modify: `dashboard_v2_api.py`
- Modify: `static/dashboard.html`
- Test: `tests/test_d0_xgb_running_max_metrics.py`
- Test: `tests/test_d0_xgb_running_max_dashboard.py`

- [ ] **Step 1: Add failing metrics test**

Extend `setup_conn()` in `tests/test_d0_xgb_running_max_metrics.py` with columns:

```sql
clob_order_id TEXT,
order_hash TEXT,
ghost_proof_count INTEGER,
ghost_last_proof_at TEXT
```

Add this test:

```python
def test_report_counts_hash_only_and_ghost_blocked_duplicates():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min,
            parent_order_id, root_signal_id, model_variant, clob_order_id, order_hash,
            ghost_proof_count, ghost_last_proof_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, "2026-05-14T12:00:00+00:00", "NYC", "2026-05-14", "70-71", "NO", 0.5, 10, 20, -0.1, "xgb", "sent", "live", 0, "d0_xgb_running_max_limit_escalation", "passive", None, None, "metar", 10, None, 1, "xgb_base", None, "0xhash", 1, "2026-05-14T12:01:00+00:00"),
            (2, "2026-05-14T12:02:00+00:00", "NYC", "2026-05-14", "70-71", "NO", 0.51, 10, 20, -0.1, "xgb", "rejected", "live", 0, "d0_xgb_running_max_limit_escalation", None, None, "duplicate_order_exists", "metar", 10, None, 2, "xgb_base", None, None, None, None),
            (3, "2026-05-14T12:03:00+00:00", "NYC", "2026-05-14", "70-71", "YES", 0.20, 10, 50, 0.1, "xgb", "rejected", "live", 0, "d0_xgb_running_max_limit_escalation", None, None, "opposing_order_exists", "metar", 10, None, 3, "xgb_base", None, None, None, None),
            (4, "2026-05-14T12:04:00+00:00", "NYC", "2026-05-14", "72-73", "NO", 0.4, 10, 25, -0.1, "xgb", "acked", "live", 0, "d0_xgb_running_max_limit_escalation", "passive", None, None, "metar", 10, None, 4, "xgb_base", "0xclob", "0xhash2", 0, None),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-14T13:00:00+00:00")

    assert report["summary"]["hash_only_working_count"] == 1
    assert report["summary"]["sent_without_clob_id_count"] == 1
    assert report["summary"]["confirmed_working_count"] == 1
    assert report["summary"]["ghost_blocked_duplicate_count"] == 1
    assert report["summary"]["ghost_blocked_opposing_count"] == 1
    assert report["summary"]["ghost_rate"] == 0.5
```

- [ ] **Step 2: Run metrics test to verify failure**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py::test_report_counts_hash_only_and_ghost_blocked_duplicates -q --no-cov
```

Expected:
- FAIL because the summary keys do not exist.

- [ ] **Step 3: Select order identity columns in report**

In `scripts/report_d0_xgb_running_max_metrics.py`, extend the SELECT with:

```python
{clob_order_id}, {order_hash}, {ghost_proof_count}, {ghost_last_proof_at}
```

and extend `.format()` with:

```python
clob_order_id=_select_column(order_columns, "clob_order_id"),
order_hash=_select_column(order_columns, "order_hash"),
ghost_proof_count=_select_column(order_columns, "ghost_proof_count", "0"),
ghost_last_proof_at=_select_column(order_columns, "ghost_last_proof_at"),
```

- [ ] **Step 4: Add order-health summary counters**

In `build_report_from_conn()`, add:

```python
    def _key(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
        return (
            str(row.get("city") or ""),
            str(row.get("market_date") or ""),
            str(row.get("bucket") or ""),
            str(row.get("side") or "").upper(),
            str(row.get("mode") or ""),
        )

    working_rows = [
        row for row in rows if str(row.get("status") or "").lower() in WORKING_STATUSES
    ]
    hash_only_working_rows = [
        row
        for row in working_rows
        if str(row.get("order_hash") or "").strip()
        and not str(row.get("clob_order_id") or "").strip()
    ]
    hash_only_keys = {_key(row) for row in hash_only_working_rows}
    hash_only_opposing_keys = {
        (city, mdate, bucket, "YES" if side == "NO" else "NO", mode)
        for city, mdate, bucket, side, mode in hash_only_keys
    }
    ghost_blocked_duplicate_count = sum(
        1
        for row in rows
        if str(row.get("status") or "").lower() == "rejected"
        and str(row.get("reject_reason") or row.get("terminal_reason") or "") == "duplicate_order_exists"
        and _key(row) in hash_only_keys
    )
    ghost_blocked_opposing_count = sum(
        1
        for row in rows
        if str(row.get("status") or "").lower() == "rejected"
        and str(row.get("reject_reason") or row.get("terminal_reason") or "") == "opposing_order_exists"
        and _key(row) in hash_only_opposing_keys
    )
```

Add these fields to `summary`:

```python
        "hash_only_working_count": len(hash_only_working_rows),
        "sent_without_clob_id_count": sum(
            1
            for row in rows
            if str(row.get("status") or "").lower() == "sent"
            and not str(row.get("clob_order_id") or "").strip()
        ),
        "confirmed_working_count": sum(
            1 for row in working_rows if str(row.get("clob_order_id") or "").strip()
        ),
        "ghost_blocked_duplicate_count": ghost_blocked_duplicate_count,
        "ghost_blocked_opposing_count": ghost_blocked_opposing_count,
        "ghost_rate": (
            round(len(hash_only_working_rows) / len(working_rows), 4) if working_rows else 0.0
        ),
```

- [ ] **Step 5: Run metrics tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 6: Add dashboard API fallback keys**

In `dashboard_v2_api.py`, find the D0 XGB empty summary fallback and add:

```python
"hash_only_working_count": 0,
"sent_without_clob_id_count": 0,
"confirmed_working_count": 0,
"ghost_blocked_duplicate_count": 0,
"ghost_blocked_opposing_count": 0,
"ghost_rate": 0.0,
```

- [ ] **Step 7: Add dashboard rendering fields**

In `static/dashboard.html`, add D0 XGB panel fields:

```html
<div class="metric">
  <span class="label">Sent no CLOB</span>
  <span id="d0-xgb-sent-no-clob">0</span>
</div>
<div class="metric">
  <span class="label">Confirmed working</span>
  <span id="d0-xgb-confirmed-working">0</span>
</div>
<div class="metric">
  <span class="label">Ghost dupes</span>
  <span id="d0-xgb-ghost-dupes">0</span>
</div>
<div class="metric">
  <span class="label">Ghost rate</span>
  <span id="d0-xgb-ghost-rate">0.0%</span>
</div>
```

In the D0 XGB render function, set:

```javascript
setText('d0-xgb-sent-no-clob', summary.sent_without_clob_id_count || 0);
setText('d0-xgb-confirmed-working', summary.confirmed_working_count || 0);
setText('d0-xgb-ghost-dupes', summary.ghost_blocked_duplicate_count || 0);
setText('d0-xgb-ghost-rate', `${(((summary.ghost_rate || 0) * 100).toFixed(1))}%`);
```

- [ ] **Step 8: Add dashboard tests**

In `tests/test_d0_xgb_running_max_dashboard.py`, add assertions that the static dashboard includes:

```python
assert "d0-xgb-sent-no-clob" in html
assert "d0-xgb-confirmed-working" in html
assert "d0-xgb-ghost-dupes" in html
assert "d0-xgb-ghost-rate" in html
```

Add API fallback assertions:

```python
assert payload["summary"]["sent_without_clob_id_count"] == 0
assert payload["summary"]["confirmed_working_count"] == 0
assert payload["summary"]["ghost_blocked_duplicate_count"] == 0
assert payload["summary"]["ghost_rate"] == 0.0
```

- [ ] **Step 9: Run dashboard tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 10: Commit metrics and dashboard**

Run:

```bash
git add scripts/report_d0_xgb_running_max_metrics.py dashboard_v2_api.py static/dashboard.html tests/test_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_dashboard.py
git commit -m "feat: expose d0 xgb ghost order health"
```

---

### Task 6: Docs, Recurring Analytics, and Rollout Verification

**Files:**
- Modify: `docs/TODO.md`
- Modify: `docs/CHANGELOG.md`
- Modify: `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md`
- Modify: `docs/superpowers/plans/2026-05-14-d0-xgb-ghost-live-unblock.md`

- [x] **Step 1: Update recurring analytics**

In `docs/TODO.md`, add this row to the recurring analytics table:

```markdown
| Every 30 minutes during D0 XGB rollout, daily after stable | D0 XGB live order-health: hash-only working rows, confirmed working rows, ghost-blocked duplicates, deterministic CLOB rejects, and post-restart fills | `uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2`; red if `sent_without_clob_id_count > 0` for two checks, `ghost_blocked_duplicate_count > 0`, or `confirmed_working_count == 0` while new D0 XGB signals are firing |
```

- [x] **Step 2: Update changelog**

At the top of `docs/CHANGELOG.md`, add:

```markdown
## [2026-05-14] — D0 XGB Ghost Order Live Unblock

### Fixed
- Classified deterministic CLOB post rejects so region/auth/invalid 4xx failures no longer leave hash-only `sent` rows.
- Added hybrid D0 XGB ghost reconciliation: auto-terminalizes only after two CLOB absence proofs with open-order/fingerprint preflight, while older rows remain manual-apply.
- Added D0 XGB dashboard metrics for sent-without-CLOB, confirmed working, ghost-blocked duplicates, and ghost rate.

### Operations
- Restart V2 and dashboard after deployment.
- Run `uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20` before any `--apply --limit 20`.
```

- [x] **Step 3: Update D0 XGB live plan caveat section**

In `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md`, add a status note:

```markdown
### 2026-05-14 Order-Health Caveat

D0 XGB signals can be live while fills are blocked if hash-only `sent` rows lack `clob_order_id` and are absent from CLOB. Treat `working_count` as DB-working only. Use `confirmed_working_count`, `sent_without_clob_id_count`, `ghost_blocked_duplicate_count`, and the ghost reconciler before judging live order health.
```

- [x] **Step 4: Run focused regression, E2E, smoke, and coverage**

Run:

```bash
uv run pytest \
  tests/test_exchange_v2_adapter.py \
  tests/test_d0_xgb_ghost_reconcile.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_e2e_d0_xgb_running_max.py \
  -q --no-cov
```

Expected:
- PASS.

Run:

```bash
uv run pytest tests/test_e2e_d0_xgb_running_max.py -q --no-cov
```

Expected:
- PASS.

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2
```

Expected:
- JSON includes `sent_without_clob_id_count`, `confirmed_working_count`, `ghost_blocked_duplicate_count`, and `ghost_rate`.

Run:

```bash
uv run pytest \
  tests/test_exchange_v2_adapter.py \
  tests/test_d0_xgb_ghost_reconcile.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_e2e_d0_xgb_running_max.py \
  --override-ini addopts='' \
  --cov=v2 --cov=scripts --cov-report=term --cov-fail-under=0
```

Expected:
- PASS.
- Coverage report prints.

- [x] **Step 5: Run full regression**

Run:

```bash
uv run pytest -q --no-cov
```

Expected:
- PASS.

- [x] **Step 6: Commit docs**

Run:

```bash
git add docs/TODO.md docs/CHANGELOG.md docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md docs/superpowers/plans/2026-05-14-d0-xgb-ghost-live-unblock.md
git commit -m "docs: add d0 xgb ghost order runbook"
```

---

### Task 7: Final Review, Merge, Restart, and Live Verification

**Files:**
- No source edits unless review finds a defect.

- [x] **Step 1: Run grumpy engineer review agents**

Spawn three review agents with read-only instructions:

```text
Review D0 XGB ghost live unblock changes. Do not use CodeRabbit. Focus on money-risk bugs, concurrency races, CLOB ambiguity, DB mutation guards, and tests. Return findings only with file/line references.
```

Expected:
- All actionable findings are fixed or explicitly rejected with evidence.

- [ ] **Step 2: Re-run focused tests after review fixes**

Run:

```bash
uv run pytest \
  tests/test_exchange_v2_adapter.py \
  tests/test_d0_xgb_ghost_reconcile.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_e2e_d0_xgb_running_max.py \
  -q --no-cov
```

Expected:
- PASS.

- [ ] **Step 3: Commit review fixes if any**

If files changed:

```bash
git status --short
git add v2/exchange.py v2/oms.py v2/config.py v2/d0_xgb_ghosts.py scripts/reconcile_d0_xgb_ghost_orders.py scripts/report_d0_xgb_running_max_metrics.py dashboard_v2_api.py static/dashboard.html tests/test_exchange_v2_adapter.py tests/test_d0_xgb_ghost_reconcile.py tests/test_d0_xgb_running_max_policy.py tests/test_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_dashboard.py tests/test_e2e_d0_xgb_running_max.py docs/TODO.md docs/CHANGELOG.md docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md docs/superpowers/plans/2026-05-14-d0-xgb-ghost-live-unblock.md
git commit -m "fix: address d0 xgb ghost review findings"
```

Expected:
- Commit created only if there are changed files.

- [ ] **Step 4: Merge to main**

If executing from a feature branch:

```bash
git checkout main
git merge --ff-only feat/d0-xgb-ghost-live-unblock
```

Expected:
- Fast-forward merge succeeds.

- [ ] **Step 5: Restart V2 and dashboard**

Run:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
launchctl kickstart -k gui/$(id -u)/com.polymarket.dashboard
```

Expected:
- Commands exit successfully.

- [ ] **Step 6: Verify only one V2 process is running**

Run:

```bash
ps aux | rg 'python.*v2\.main|dashboard_v2_api|uvicorn|python.*dashboard' | rg -v rg
```

Expected:
- Exactly one `python -m v2.main`.
- Exactly one `dashboard_v2_api`.
- Any `mm_dashboard_api` process is separate and not counted as V2 placement.

- [ ] **Step 7: Run post-restart health**

Run:

```bash
uv run python -m scripts.health_check --post-restart
```

Expected:
- `Overall: GO`.
- V2 heartbeat present.
- Redis connected.

- [ ] **Step 8: Verify D0 XGB order health**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2
uv run python -m scripts.reconcile_d0_xgb_ghost_orders --limit 20
```

Expected:
- Metrics show `sent_without_clob_id_count` not growing unchecked.
- Metrics show `ghost_blocked_duplicate_count` falling after auto/manual reconciliation.
- Reconciler dry-run shows `"mutated": 0`.
- If dry-run still shows safe missing rows, apply only in bounded batches from Task 1.

- [ ] **Step 9: Final exact-D0 audit**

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

Expected:
- Only `lead_hours = 0`.

## Execution Record

| Task | Status | Evidence |
|---|---|---|
| Task 1 emergency bounded reconciliation | Complete | Cleared 43 live D0 XGB hash-only working rows in bounded apply batches after stable dry-runs; final hash-only working count was `0`. |
| Task 2 deterministic CLOB rejects | Complete | Region/auth/no-status auth/400-422 deterministic response failures become terminal rejects; timeout/network remains ambiguous. Focused exchange/OMS tests passed. |
| Task 3 shared ghost proof helpers | Complete | `v2/d0_xgb_ghosts.py` now owns schema-safe hash-only lookup, open-order normalization, fingerprint matching, and absence proof helpers. Reconciler apply refreshes open orders before mutation. |
| Task 4 runtime auto-reconcile | Complete | Live D0 XGB hash-only rows are auto-terminalized only after two absence proofs with age, open-order, fingerprint, proof-spacing, and scoped DB guards. Focused policy/E2E tests passed. |
| Task 5 dashboard and metrics | Complete | D0 XGB report/dashboard now expose hash-only working, sent-without-CLOB, confirmed working, ghost-blocked duplicate/opposing rejects, ghost rate, and confirmed working rate. |
| Task 6 verification | Complete | Focused regression passed; standalone D0 E2E passed; coverage run passed `103 passed`; full regression passed. Live metrics smoke exposed pre-restart unhealthy live state: `hash_only_working_count=17`, `sent_without_clob_id_count=17`, `confirmed_working_count=0`. |
| Task 7 final review/restart | In progress | Four read-only reviewers ran with no CodeRabbit. Actionable findings are being fixed: final `get_order()` proof before manual apply mutation, hash-guarded consecutive runtime proofs, guarded CLOB id attachment, old-ghost blocker metrics, dashboard filled/rejected visibility, and docs/runbook cleanup. Merge/restart still pending. |

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covers emergency unblock, deterministic reject classification, shared ghost proof, runtime hybrid auto-reconcile, metrics/dashboard visibility, recurring analytics, review, restart, and live verification. |
| Placeholder scan | No `TBD`; no open-ended “add tests”; every task has concrete files, commands, and expected results. |
| Type consistency | Uses `order_hash`, `clob_order_id`, `posted_price`, `posted_shares`, `ghost_proof_count`, `ghost_last_proof_at`, `sent_without_clob_id_count`, `confirmed_working_count`, `ghost_blocked_duplicate_count`, and `ghost_rate` consistently. |
| Safety | Auto-terminalization requires consecutive hash-matched proofs, fresh open-order and `get_order()` checks before proof/terminalization, no fingerprint match, local no-fill check, recent row age, exact D0 XGB algo, and guarded DB update. |
| Live risk | The plan keeps hash recovery disabled, avoids CLOB calls inside dedup, and treats deterministic 4xx rejects as terminal before they create ghosts. |

## Execution Mode

Subagent-driven execution was selected. Review findings are being tracked in Task 7 and fixed before merge/restart.
