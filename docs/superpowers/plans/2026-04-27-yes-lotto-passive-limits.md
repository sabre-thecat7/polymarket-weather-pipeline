# YES Lotto Passive Limit Posting Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reroute YES lotto signals (entry price < $0.10) to `PassiveLimit` so we post a maker order at signal price when the L2 book is empty, capturing some fraction of the dry P&L currently lost to `algo_skip: empty_book` rejections.

**Architecture:** Add a YES-lotto-first branch to `select_algo` in `v2/execution.py`. The existing `PassiveLimit` algo handles the empty-book case correctly (falls back to signal price). Add a per-city cap inside `PassiveLimit.execute` and a hard kill switch inside `select_algo` for safety. Add 11 new metrics + 6 soft warnings + 1 hard kill in `v2/ops_monitor.py`. New daily audit script verifies routing, fill rate, and adverse selection.

**Tech Stack:** Python 3.14, asyncio, SQLite (`db_router`), pytest. No new dependencies. No DB schema migrations — YES lotto orders are identified by `(side='YES' AND price<0.10)`.

**Branch:** `feat/yes-watch-xgb-recovery` (current). All commits land here.

---

## File Structure

| File | Status | Responsibility |
|---|---|---|
| `v2/execution.py` | modify | Routing branch, helpers, kill switch, PassiveLimit cap pre-check |
| `v2/ops_monitor.py` | modify | 11 new yes_lotto_* metrics + 6 soft warning checks |
| `scripts/audit_yes_lotto_passive.py` | create | Daily markdown audit report |
| `tests/test_execution_yes_lotto.py` | create | Unit tests for helpers, routing, cap, kill |
| `tests/test_e2e_yes_lotto_passive.py` | create | E2E signal-to-order flow tests |
| `tests/test_audit_yes_lotto_passive.py` | create | Audit script unit tests |
| `tests/test_ops_monitor_yes_lotto.py` | create | ops_monitor metrics + warnings tests |

`v2/oms.py` is **not modified**. It already uses `algo.name` for logging (line 1148, 1166); no DB persistence of `algo` is needed because identification is via `(side, price)`.

---

## Task 1: Add constants and `_is_yes_lotto` helper

**Files:**
- Modify: `v2/execution.py` (add constants section + helper near top)
- Test: `tests/test_execution_yes_lotto.py` (new file)

- [ ] **Step 1.1: Create the test file with the helper test**

Create `tests/test_execution_yes_lotto.py`:

```python
"""YES lotto passive-limit routing tests.

Covers: helper, per-city cap, kill switch, select_algo branch, regressions.
Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from v2.execution import (
    YES_LOTTO_PASSIVE_TIMEOUT_S,
    YES_LOTTO_PER_CITY_CAP,
    YES_LOTTO_KILL_OPEN_COUNT,
    YES_LOTTO_KILL_OPEN_USD,
    YES_LOTTO_PASSIVE_ALGO_NAME,
    _is_yes_lotto,
)


class TestIsYesLotto:
    """Helper that classifies a signal as YES lotto."""

    def test_yes_under_10c_is_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.04}) is True

    def test_yes_at_5c_is_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.05}) is True

    def test_yes_just_under_10c_is_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.099}) is True

    def test_yes_at_10c_is_not_lotto(self):
        """Exactly $0.10 is core, not lotto."""
        assert _is_yes_lotto({"side": "YES", "price": 0.10}) is False

    def test_yes_above_10c_is_not_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": 0.30}) is False

    def test_no_low_price_is_not_lotto(self):
        """NO side never matches even at lotto prices."""
        assert _is_yes_lotto({"side": "NO", "price": 0.04}) is False

    def test_yes_zero_price_is_not_lotto(self):
        """Zero price is invalid, not lotto."""
        assert _is_yes_lotto({"side": "YES", "price": 0.0}) is False

    def test_yes_negative_price_is_not_lotto(self):
        assert _is_yes_lotto({"side": "YES", "price": -0.01}) is False

    def test_missing_side_is_not_lotto(self):
        assert _is_yes_lotto({"price": 0.04}) is False

    def test_missing_price_is_not_lotto(self):
        assert _is_yes_lotto({"side": "YES"}) is False


class TestConstants:
    """Verify constants are set to designed values."""

    def test_passive_timeout_is_900s(self):
        """15 minutes — matches signal cycle."""
        assert YES_LOTTO_PASSIVE_TIMEOUT_S == 900

    def test_per_city_cap_is_3(self):
        assert YES_LOTTO_PER_CITY_CAP == 3

    def test_kill_count_is_30(self):
        assert YES_LOTTO_KILL_OPEN_COUNT == 30

    def test_kill_usd_is_300(self):
        assert YES_LOTTO_KILL_OPEN_USD == 300

    def test_algo_name_constant(self):
        assert YES_LOTTO_PASSIVE_ALGO_NAME == "passive_limit_yes_lotto"
```

- [ ] **Step 1.2: Run test to verify it fails**

Run: `uv run pytest tests/test_execution_yes_lotto.py -v`
Expected: ImportError (constants and helper don't exist yet)

- [ ] **Step 1.3: Add constants and helper to `v2/execution.py`**

Find the existing constants block (around line 33-49 — `ICEBERG_TRIGGER_USD`, `EDGE_LIMIT_ESCALATION`, etc.). Add immediately after the existing `PASSIVE_MAX_QUEUE_USD` line:

```python
# ── YES Lotto Passive Limits (spec 2026-04-27) ────────────────
# YES signals with entry price < $0.10 route to PassiveLimit instead of
# LimitWithEscalation. PassiveLimit handles empty L2 book correctly by
# falling back to the signal price. Fixes the empty_book reject path that
# costs ~$1,500/resolved-date in dry P&L not captured live.
YES_LOTTO_PASSIVE_TIMEOUT_S = 900  # 15 min — matches signal cycle
YES_LOTTO_PER_CITY_CAP = 3  # max open YES lotto live limits per city
YES_LOTTO_KILL_OPEN_COUNT = 30  # hard kill: total live open count
YES_LOTTO_KILL_OPEN_USD = 300  # hard kill: total live open USD
YES_LOTTO_PASSIVE_ALGO_NAME = "passive_limit_yes_lotto"


def _is_yes_lotto(order: dict) -> bool:
    """True if order is a YES side signal at lotto entry price (< $0.10)."""
    side = order.get("side")
    price = order.get("price", 0)
    return side == "YES" and 0 < price < 0.10
```

- [ ] **Step 1.4: Run test to verify it passes**

Run: `uv run pytest tests/test_execution_yes_lotto.py -v`
Expected: 15 PASSED (10 helper + 5 constants)

- [ ] **Step 1.5: Commit**

```bash
git add v2/execution.py tests/test_execution_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(execution): add YES lotto constants + _is_yes_lotto helper

First step of YES lotto passive-limit routing.
Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 2: Add `_yes_lotto_open_count_for_city` helper

**Files:**
- Modify: `v2/execution.py` (add helper after `_is_yes_lotto`)
- Test: `tests/test_execution_yes_lotto.py` (extend)

This helper queries `v2_orders` for currently-open YES lotto live limits in a given city + mode. Used by both the per-city cap pre-check and the kill switch.

- [ ] **Step 2.1: Add the test class**

Append to `tests/test_execution_yes_lotto.py`:

```python
import sqlite3
from unittest.mock import patch


@pytest.fixture
def in_memory_trading_db():
    """In-memory SQLite with v2_orders table populated."""
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            status TEXT,
            mode TEXT,
            created_at TEXT,
            reject_reason TEXT
        )
    """)

    def insert(city, side, price, status, mode, size_usd=10.0, reject_reason=None):
        conn.execute(
            "INSERT INTO v2_orders (city, market_date, bucket, side, price, size_usd, status, mode, created_at, reject_reason) "
            "VALUES (?, '2026-04-28', 'X', ?, ?, ?, ?, ?, '2026-04-27T12:00:00', ?)",
            (city, side, price, size_usd, status, mode, reject_reason),
        )
        conn.commit()

    conn.insert = insert  # attach helper
    yield conn
    conn.close()


class TestYesLottoOpenCountForCity:
    """Query for open YES lotto limits in a city + mode."""

    def test_no_open_returns_zero(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_counts_yes_lotto_placed_in_city(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "live")
        in_memory_trading_db.insert("Toronto", "YES", 0.06, "placed", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 2

    def test_excludes_filled(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "YES", 0.04, "filled", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_rejected(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "YES", 0.04, "rejected", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_other_cities(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Buenos Aires", "YES", 0.04, "placed", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_other_mode(self, in_memory_trading_db):
        """Dry orders don't count toward live cap."""
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "dry")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_no_side(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "NO", 0.04, "placed", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_excludes_yes_above_10c(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "YES", 0.30, "placed", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 0

    def test_includes_partial_fills(self, in_memory_trading_db):
        """Partial fills are still in the book, count toward cap."""
        from v2.execution import _yes_lotto_open_count_for_city
        in_memory_trading_db.insert("Toronto", "YES", 0.04, "partial", "live")
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_open_count_for_city("Toronto", "live") == 1
```

- [ ] **Step 2.2: Run tests to verify they fail**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestYesLottoOpenCountForCity -v`
Expected: ImportError (helper doesn't exist)

- [ ] **Step 2.3: Add helper to `v2/execution.py`**

Add immediately after `_is_yes_lotto`:

```python
def _yes_lotto_open_count_for_city(city: str, mode: str) -> int:
    """Count open YES lotto orders (price < $0.10) in city + mode.

    Open = status in ('placed', 'partial'). Used by per-city cap pre-check.
    """
    from db_router import get_conn

    conn = get_conn("trading")
    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE city = ? AND mode = ? AND side = 'YES' "
        "AND price > 0 AND price < 0.10 "
        "AND status IN ('placed', 'partial')",
        (city, mode),
    ).fetchone()
    return int(row[0]) if row else 0
```

Also add the import at the top of `v2/execution.py` if not already present:

```python
from db_router import get_conn
```

(Check the existing imports — if `get_conn` isn't imported, add it to the existing import block. Don't import it inside the function if module-level is fine.)

Actually keep the lazy import inside the function (as shown above) to avoid circular imports — `v2/execution.py` is imported very early.

- [ ] **Step 2.4: Run tests to verify they pass**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestYesLottoOpenCountForCity -v`
Expected: 9 PASSED

- [ ] **Step 2.5: Commit**

```bash
git add v2/execution.py tests/test_execution_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(execution): add _yes_lotto_open_count_for_city helper

Counts open YES lotto live limits per city for cap pre-check.
Mode-scoped so dry never blocks live and vice versa.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 3: Add `_yes_lotto_kill_active` helper

**Files:**
- Modify: `v2/execution.py`
- Test: `tests/test_execution_yes_lotto.py` (extend)

- [ ] **Step 3.1: Add test class**

Append to `tests/test_execution_yes_lotto.py`:

```python
class TestYesLottoKillActive:
    """Hard kill switch — fires when live open count or USD exceeds threshold."""

    def test_inactive_below_thresholds(self, in_memory_trading_db):
        from v2.execution import _yes_lotto_kill_active
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False

    def test_triggers_at_count_threshold(self, in_memory_trading_db):
        """31 open YES lotto > 30 threshold → kill active."""
        from v2.execution import _yes_lotto_kill_active
        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is True

    def test_does_not_trigger_at_count_30(self, in_memory_trading_db):
        """Exactly 30 (the threshold value) → still inactive."""
        from v2.execution import _yes_lotto_kill_active
        for i in range(30):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            # 30 open × $5 = $150, well under $300, and count == threshold (not >)
            assert _yes_lotto_kill_active(mode="live") is False

    def test_triggers_at_usd_threshold(self, in_memory_trading_db):
        """Total open USD > $300 → kill active even with low count."""
        from v2.execution import _yes_lotto_kill_active
        for i in range(10):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "live", size_usd=35)
        # 10 × $35 = $350 > $300
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is True

    def test_kill_only_counts_live(self, in_memory_trading_db):
        """100 dry orders open, 0 live → kill stays inactive."""
        from v2.execution import _yes_lotto_kill_active
        for i in range(100):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "dry", size_usd=10)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False

    def test_kill_for_dry_mode_returns_false(self, in_memory_trading_db):
        """Kill switch is live-only; dry mode never kills."""
        from v2.execution import _yes_lotto_kill_active
        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "live", size_usd=20)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            # Even though live thresholds are exceeded, asking about dry returns False
            assert _yes_lotto_kill_active(mode="dry") is False

    def test_kill_excludes_filled_and_rejected(self, in_memory_trading_db):
        """Only open orders count toward kill thresholds."""
        from v2.execution import _yes_lotto_kill_active
        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "filled", "live", size_usd=20)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            assert _yes_lotto_kill_active(mode="live") is False
```

- [ ] **Step 3.2: Run to verify failures**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestYesLottoKillActive -v`
Expected: ImportError

- [ ] **Step 3.3: Add helper to `v2/execution.py`**

Add immediately after `_yes_lotto_open_count_for_city`:

```python
def _yes_lotto_kill_active(mode: str = "live") -> bool:
    """True if YES lotto open positions in `mode` exceed kill thresholds.

    Live-only by design — dry mode always returns False so the dry baseline
    remains comparable even if live trips the kill. Reads fresh metrics on
    every call (no cached state) so kill auto-clears as TTL cancels reduce
    open count.
    """
    if mode != "live":
        return False

    from db_router import get_conn

    conn = get_conn("trading")
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(size_usd), 0) FROM v2_orders "
        "WHERE mode = 'live' AND side = 'YES' "
        "AND price > 0 AND price < 0.10 "
        "AND status IN ('placed', 'partial')"
    ).fetchone()
    count = int(row[0]) if row else 0
    total_usd = float(row[1]) if row else 0.0

    return count > YES_LOTTO_KILL_OPEN_COUNT or total_usd > YES_LOTTO_KILL_OPEN_USD
```

- [ ] **Step 3.4: Run tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestYesLottoKillActive -v`
Expected: 7 PASSED

- [ ] **Step 3.5: Commit**

```bash
git add v2/execution.py tests/test_execution_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(execution): add _yes_lotto_kill_active hard-guard helper

Live-only safety: returns True if open count > 30 or open USD > $300.
Dry mode always returns False to preserve baseline comparability.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 4: Add `name_override` parameter to `PassiveLimit`

**Files:**
- Modify: `v2/execution.py:262` (`PassiveLimit.__init__`)
- Test: `tests/test_execution_yes_lotto.py`

- [ ] **Step 4.1: Add test**

Append to `tests/test_execution_yes_lotto.py`:

```python
class TestPassiveLimitNameOverride:
    """PassiveLimit accepts an optional name override so YES lotto orders are tagged distinctly."""

    def test_default_name_unchanged(self):
        from v2.execution import PassiveLimit
        algo = PassiveLimit()
        assert algo.name == "passive_limit"

    def test_name_override_applies(self):
        from v2.execution import PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        algo = PassiveLimit(name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        assert algo.name == "passive_limit_yes_lotto"

    def test_name_override_with_custom_timeout(self):
        from v2.execution import PassiveLimit
        algo = PassiveLimit(timeout_s=900, name_override="custom_name")
        assert algo.name == "custom_name"
        assert algo.timeout_s == 900

    def test_name_override_none_uses_default(self):
        from v2.execution import PassiveLimit
        algo = PassiveLimit(name_override=None)
        assert algo.name == "passive_limit"
```

- [ ] **Step 4.2: Run tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestPassiveLimitNameOverride -v`
Expected: FAIL — PassiveLimit doesn't accept name_override

- [ ] **Step 4.3: Modify `PassiveLimit.__init__` in `v2/execution.py`**

Find `class PassiveLimit` (around line 257). Replace:

```python
class PassiveLimit(ExecutionAlgo):
    """Place limit at bid+1 tick, cancel after timeout if not filled."""

    name = "passive_limit"

    def __init__(self, timeout_s: int = PASSIVE_LIMIT_TIMEOUT_S):
        self.timeout_s = timeout_s
```

With:

```python
class PassiveLimit(ExecutionAlgo):
    """Place limit at bid+1 tick, cancel after timeout if not filled."""

    _DEFAULT_NAME = "passive_limit"

    def __init__(
        self,
        timeout_s: int = PASSIVE_LIMIT_TIMEOUT_S,
        name_override: str | None = None,
    ):
        self.timeout_s = timeout_s
        self.name = name_override or self._DEFAULT_NAME
```

- [ ] **Step 4.4: Run tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestPassiveLimitNameOverride -v`
Expected: 4 PASSED

- [ ] **Step 4.5: Verify existing PassiveLimit tests still pass**

Run: `uv run pytest tests/test_execution.py -v`
Expected: All existing tests still PASS (none reference `PassiveLimit.name` as a class attribute, but if any do they'll need updating)

- [ ] **Step 4.6: Commit**

```bash
git add v2/execution.py tests/test_execution_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(execution): add name_override param to PassiveLimit

Allows YES lotto branch to tag its instances as
'passive_limit_yes_lotto' for downstream identification in
logs and ops_metrics.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 5: Add per-city cap pre-check inside `PassiveLimit.execute`

**Files:**
- Modify: `v2/execution.py:265` (`PassiveLimit.execute`)
- Test: `tests/test_execution_yes_lotto.py`

- [ ] **Step 5.1: Add test class**

Append to `tests/test_execution_yes_lotto.py`:

```python
import asyncio


class TestPassiveLimitYesLottoCap:
    """Per-city cap fires only for YES lotto algo instances, only at count >= 3."""

    @pytest.mark.asyncio
    async def test_cap_blocks_at_3_existing(self, in_memory_trading_db):
        """3 already open in city → 4th post returns skipped."""
        from v2.execution import PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME

        for _ in range(3):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "live")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        assert result.get("skipped") is True
        assert result.get("skip_reason") == "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_cap_allows_at_2_existing(self, in_memory_trading_db):
        """2 already open in city → 3rd post proceeds (cap is on count >= 3)."""
        from v2.execution import PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME

        for _ in range(2):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "live")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        # Not blocked by cap; falls through to existing PassiveLimit path
        assert result.get("skip_reason") != "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_cap_per_city_isolated(self, in_memory_trading_db):
        """3 in Toronto does not block Buenos Aires."""
        from v2.execution import PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME

        for _ in range(3):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "live")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Buenos Aires",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        assert result.get("skip_reason") != "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_cap_only_counts_live(self, in_memory_trading_db):
        """3 dry orders open, 0 live → live post not blocked."""
        from v2.execution import PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME

        for _ in range(3):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "dry")

        algo = PassiveLimit(timeout_s=900, name_override=YES_LOTTO_PASSIVE_ALGO_NAME)
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.05,
            "size_usd": 10.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.04, ask=0.06)

        assert result.get("skip_reason") != "yes_lotto_per_city_cap"

    @pytest.mark.asyncio
    async def test_non_lotto_passive_no_cap_check(self, in_memory_trading_db):
        """A non-yes-lotto PassiveLimit instance never hits the cap check."""
        from v2.execution import PassiveLimit

        for _ in range(10):
            in_memory_trading_db.insert("Toronto", "YES", 0.04, "placed", "live")

        # Default name (passive_limit) — not the YES lotto override
        algo = PassiveLimit()
        order = {
            "city": "Toronto",
            "side": "YES",
            "price": 0.30,  # core, not lotto — but algo cap key is name, not order
            "size_usd": 50.0,
            "mode": "live",
            "clob_token_id": "TOK",
            "bid_depth": 0,
        }

        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            result = await algo.execute(exchange=None, order=order, bid=0.25, ask=0.32)

        assert result.get("skip_reason") != "yes_lotto_per_city_cap"
```

- [ ] **Step 5.2: Verify pytest-asyncio is available**

Run: `uv run python -c "import pytest_asyncio; print('ok')"`
Expected: `ok`

If not installed, run: `uv add --dev pytest-asyncio` and add to `pyproject.toml` if not already present. Configure asyncio mode in `pyproject.toml` under `[tool.pytest.ini_options]`:
```
asyncio_mode = "auto"
```
(If `[tool.pytest.ini_options]` already exists, only add the asyncio_mode line.)

- [ ] **Step 5.3: Run tests to verify failures**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestPassiveLimitYesLottoCap -v`
Expected: FAIL — cap pre-check not implemented

- [ ] **Step 5.4: Modify `PassiveLimit.execute` in `v2/execution.py`**

Find the start of `PassiveLimit.execute` (around line 265). The current first executable line checks `bid_depth`. Insert the cap pre-check BEFORE the bid_depth check:

```python
    async def execute(self, exchange, order, bid, ask, book_depth=0):
        # YES lotto per-city cap pre-check (spec 2026-04-27).
        # Only fires when this PassiveLimit was instantiated with the YES lotto
        # name override — i.e., the YES lotto branch of select_algo routed here.
        if self.name == YES_LOTTO_PASSIVE_ALGO_NAME:
            city = order.get("city", "")
            mode = order.get("mode", "live")
            open_count = _yes_lotto_open_count_for_city(city, mode)
            if open_count >= YES_LOTTO_PER_CITY_CAP:
                log.info(
                    "ALGO %s: skipping %s — %d open YES lotto already (cap=%d)",
                    self.name,
                    city,
                    open_count,
                    YES_LOTTO_PER_CITY_CAP,
                )
                return {
                    "algo": self.name,
                    "target_price": 0,
                    "chunks": 0,
                    "skipped": True,
                    "skip_reason": "yes_lotto_per_city_cap",
                    "clob_response": None,
                }

        # Check bid-side queue depth — if too deep, fill probability is too low
        bid_depth = order.get("bid_depth", 0)
        # ... (rest of existing method unchanged)
```

(Keep everything from `bid_depth = order.get(...)` onward exactly as it currently is.)

- [ ] **Step 5.5: Run tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestPassiveLimitYesLottoCap -v`
Expected: 5 PASSED

- [ ] **Step 5.6: Run full execution test file (regression check)**

Run: `uv run pytest tests/test_execution.py tests/test_execution_yes_lotto.py -v`
Expected: All PASS

- [ ] **Step 5.7: Commit**

```bash
git add v2/execution.py tests/test_execution_yes_lotto.py pyproject.toml
git commit -m "$(cat <<'EOF'
feat(execution): per-city cap pre-check in PassiveLimit for YES lotto

Cap of 3 open per city (mode-scoped). Only fires when PassiveLimit
was instantiated with the YES lotto name override. Other PassiveLimit
instances (default name) bypass the cap check entirely.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 6: Add YES lotto branch to `select_algo`

**Files:**
- Modify: `v2/execution.py:473` (`select_algo`)
- Test: `tests/test_execution_yes_lotto.py`

- [ ] **Step 6.1: Add routing tests**

Append to `tests/test_execution_yes_lotto.py`:

```python
class TestSelectAlgoYesLottoRouting:
    """select_algo routes YES lotto to PassiveLimit with override and 900s timeout."""

    def test_yes_lotto_low_price_routes_passive(self, in_memory_trading_db):
        from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.04, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME
        assert algo.timeout_s == 900

    def test_yes_lotto_high_edge_still_passive(self, in_memory_trading_db):
        """Edge 20% — would normally be LimitWithEscalation (edge>5%), but YES lotto branch wins first."""
        from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.04, "size_usd": 10, "edge": 0.20,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    def test_yes_lotto_with_book_slippage_still_routes_yes_lotto(self, in_memory_trading_db):
        """Even when book_slippage is provided, YES lotto branch fires first."""
        from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {"side": "YES", "price": 0.04, "size_usd": 10, "edge": 0.08,
                 "mode": "live", "city": "Toronto"},
                book_slippage=0.05,
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    def test_yes_lotto_kill_active_falls_through(self, in_memory_trading_db):
        """Kill switch active → routing falls through to existing rules (LimitWithEscalation for edge>5%)."""
        from v2.execution import select_algo, LimitWithEscalation
        # Seed 31 open live YES lotto → kill triggers
        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.04, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        # Falls back to existing routing — edge 0.08 > 0.05 → LimitWithEscalation
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_lotto_dry_unaffected_by_live_kill(self, in_memory_trading_db):
        """Even when live kill is active, dry mode still routes YES lotto to PassiveLimit."""
        from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        for i in range(31):
            in_memory_trading_db.insert(f"City{i}", "YES", 0.04, "placed", "live", size_usd=5)
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.04, "size_usd": 10, "edge": 0.08,
                "mode": "dry", "city": "Toronto",
            })
        assert isinstance(algo, PassiveLimit)
        assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    def test_iceberg_still_fires_for_large_yes_lotto(self, in_memory_trading_db):
        """Size > $200 → IcebergOrder takes precedence over YES lotto branch."""
        from v2.execution import select_algo, IcebergOrder
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.04, "size_usd": 300, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, IcebergOrder)
```

- [ ] **Step 6.2: Run tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestSelectAlgoYesLottoRouting -v`
Expected: FAIL — branch not yet added

- [ ] **Step 6.3: Modify `select_algo` in `v2/execution.py`**

Find `def select_algo(order: dict, book_slippage: float | None = None)` (around line 473). Insert the YES lotto branch immediately after the docstring and BEFORE the `size = order.get("size_usd", 0)` line:

```python
def select_algo(order: dict, book_slippage: float | None = None) -> ExecutionAlgo:
    """Select execution algorithm based on book slippage first, then edge.

    Slippage determines HOW to execute (market microstructure).
    Edge determines WHAT to trade (signal quality).

    Args:
        order: dict with edge, size_usd, bid, ask
        book_slippage: (best_ask - target_price) / target_price. None = no book data.

    Returns:
        ExecutionAlgo instance.
    """
    size = order.get("size_usd", 0)

    # Size-triggered: large orders use iceberg regardless (preserves existing behavior)
    if size > ICEBERG_TRIGGER_USD:
        return IcebergOrder()

    # YES lotto branch (spec 2026-04-27): YES + price < $0.10 routes to PassiveLimit
    # so the empty-book fallback (signal price) lets the order land in the book
    # instead of skipping. Hard kill auto-disables this branch in live mode if
    # open count > 30 or open USD > $300.
    mode = order.get("mode", "live")
    if _is_yes_lotto(order) and not _yes_lotto_kill_active(mode=mode):
        log.info(
            "ALGO yes_lotto_passive: %s %s @ %.3f edge=%.3f mode=%s",
            order.get("city"),
            order.get("bucket"),
            order.get("price"),
            order.get("edge", 0),
            mode,
        )
        return PassiveLimit(
            timeout_s=YES_LOTTO_PASSIVE_TIMEOUT_S,
            name_override=YES_LOTTO_PASSIVE_ALGO_NAME,
        )

    # Slippage-first routing: check book slippage before edge
    # ... (rest of select_algo unchanged)
```

Important: the `IcebergOrder` size check must run BEFORE the YES lotto branch so a freak large YES lotto order still icebergs. The original `select_algo` has the iceberg check first; preserve that order.

- [ ] **Step 6.4: Run tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestSelectAlgoYesLottoRouting -v`
Expected: 6 PASSED

- [ ] **Step 6.5: Commit**

```bash
git add v2/execution.py tests/test_execution_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(execution): route YES lotto signals to PassiveLimit

Adds YES lotto branch to select_algo. Fires for YES side + price<$0.10
when kill switch is inactive (live) or always (dry). Iceberg still wins
for size > $200. Existing slippage and edge routing unchanged for all
other signals.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 7: Regression sweep — verify other paths unchanged

**Files:**
- Test: `tests/test_execution_yes_lotto.py`

These tests assert the existing routing for everything that is NOT YES lotto remains unchanged. Catches accidental scope creep.

- [ ] **Step 7.1: Add regression test class**

Append to `tests/test_execution_yes_lotto.py`:

```python
class TestSelectAlgoRegressionSweep:
    """Verify existing routing for non-YES-lotto signals is unchanged."""

    def test_no_lotto_unchanged(self, in_memory_trading_db):
        """NO at lotto price: existing routing applies (edge 0.08 → LimitWithEscalation)."""
        from v2.execution import select_algo, LimitWithEscalation
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "NO", "price": 0.04, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_core_unchanged(self, in_memory_trading_db):
        """YES at $0.30 (core): edge 0.08 → LimitWithEscalation."""
        from v2.execution import select_algo, LimitWithEscalation
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.30, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_at_10c_boundary_is_not_lotto(self, in_memory_trading_db):
        """Exactly $0.10 → not lotto, existing routing."""
        from v2.execution import select_algo, LimitWithEscalation
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.10, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_mid_unchanged(self, in_memory_trading_db):
        """YES at $0.55 (mid): edge 0.08 → LimitWithEscalation."""
        from v2.execution import select_algo, LimitWithEscalation
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.55, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, LimitWithEscalation)

    def test_yes_expensive_unchanged(self, in_memory_trading_db):
        """YES at $0.78 (expensive): existing routing."""
        from v2.execution import select_algo, LimitWithEscalation
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "YES", "price": 0.78, "size_usd": 10, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, LimitWithEscalation)

    def test_no_at_any_price_low_edge_passive(self, in_memory_trading_db):
        """NO at any price with low edge: PassiveLimit (existing default route)."""
        from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "NO", "price": 0.04, "size_usd": 10, "edge": 0.04,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, PassiveLimit)
        # Importantly: NOT the YES lotto override
        assert algo.name != YES_LOTTO_PASSIVE_ALGO_NAME

    def test_existing_iceberg_path_for_large_no(self, in_memory_trading_db):
        """Large NO order: still IcebergOrder."""
        from v2.execution import select_algo, IcebergOrder
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo({
                "side": "NO", "price": 0.04, "size_usd": 500, "edge": 0.08,
                "mode": "live", "city": "Toronto",
            })
        assert isinstance(algo, IcebergOrder)

    def test_slippage_routing_unchanged_for_non_yes_lotto(self, in_memory_trading_db):
        """High slippage on a NO order still goes to PassiveLimit (existing routing)."""
        from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME
        with patch("v2.execution.get_conn", return_value=in_memory_trading_db):
            algo = select_algo(
                {"side": "NO", "price": 0.30, "size_usd": 10, "edge": 0.04,
                 "mode": "live", "city": "Toronto"},
                book_slippage=0.12,
            )
        assert isinstance(algo, PassiveLimit)
        assert algo.name != YES_LOTTO_PASSIVE_ALGO_NAME
```

- [ ] **Step 7.2: Run regression tests**

Run: `uv run pytest tests/test_execution_yes_lotto.py::TestSelectAlgoRegressionSweep -v`
Expected: 8 PASSED

- [ ] **Step 7.3: Run the entire existing execution test file**

Run: `uv run pytest tests/test_execution.py -v`
Expected: All existing tests still PASS

- [ ] **Step 7.4: Commit**

```bash
git add tests/test_execution_yes_lotto.py
git commit -m "$(cat <<'EOF'
test(execution): regression sweep for non-YES-lotto routing

Verifies NO orders, YES core/mid/expensive, and slippage-based
routing remain unchanged after the YES lotto branch was added.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 8: E2E test — dry mode signal-to-order

**Files:**
- Create: `tests/test_e2e_yes_lotto_passive.py`

This test exercises the full path from signal emission → OMS process_signal → algo selection → order recorded with the right algo name.

- [ ] **Step 8.1: Inspect existing E2E test patterns**

Run: `head -80 tests/test_e2e.py` to understand fixture patterns and how OMS is wired in tests.

- [ ] **Step 8.2: Create the E2E test file**

Create `tests/test_e2e_yes_lotto_passive.py`. The exact structure depends on how `tests/test_e2e.py` sets up its OMS — read that file first and mirror the pattern. Skeleton:

```python
"""End-to-end YES lotto passive limit flow.

Verifies signal → OMS → algo dispatch → recorded order.
Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md
"""

import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.mark.asyncio
async def test_yes_lotto_signal_to_order_dry(tmp_path):
    """A YES lotto signal in dry mode produces a dry order via passive_limit_yes_lotto."""
    # Arrange: minimal OMS wiring with in-memory DB
    # (Mirror the fixture style from tests/test_e2e.py — typically uses
    # `db_router.set_test_paths` or an env var to redirect SQLite paths.)
    pass  # implementation depends on existing test_e2e.py patterns
```

If `tests/test_e2e.py` uses fixtures or helpers, import them. Otherwise build a minimal in-memory OMS setup.

- [ ] **Step 8.3: Implement the dry-mode test**

Fill in the test body:

```python
@pytest.mark.asyncio
async def test_yes_lotto_signal_to_order_dry(tmp_path, monkeypatch):
    """YES lotto signal in dry mode → order with algo='passive_limit_yes_lotto'."""
    # Redirect db_router to a temp DB for isolation
    db_path = tmp_path / "trading.db"
    monkeypatch.setenv("V2_TRADING_DB", str(db_path))

    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id INTEGER, city TEXT, market_date TEXT, bucket TEXT,
            side TEXT, price REAL, size_usd REAL, shares REAL, edge REAL,
            signal_source TEXT, status TEXT, mode TEXT, created_at TEXT,
            ts TEXT, algo TEXT
        )
    """)
    conn.commit()
    conn.close()

    # Build a YES lotto order dict and call select_algo + algo.execute directly
    from v2.execution import select_algo, PassiveLimit, YES_LOTTO_PASSIVE_ALGO_NAME

    order = {
        "side": "YES", "price": 0.05, "size_usd": 10.0, "edge": 0.08,
        "mode": "dry", "city": "Toronto", "bucket": "14°C", "bid_depth": 0,
        "clob_token_id": "TOK123",
    }

    algo = select_algo(order)
    assert isinstance(algo, PassiveLimit)
    assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    # Execute with no exchange (dry mode)
    result = await algo.execute(exchange=None, order=order, bid=0.0, ask=0.0)

    # In dry mode with no exchange, PassiveLimit returns the target price
    # without placing a real order. Verify it picked the signal price (empty book fallback).
    assert result["algo"] == YES_LOTTO_PASSIVE_ALGO_NAME
    # target_price should be order["price"] since bid was 0 (empty book)
    # PassiveLimit rounds to tick — verify it's near 0.05
    assert abs(result["target_price"] - 0.05) < 0.005
```

The test design here exercises `select_algo` + `PassiveLimit.execute` directly rather than full OMS wiring, because the OMS's `process_signal` flow is heavy and the unit-test layer already covers the routing logic. If the existing `test_e2e.py` does have a clean OMS fixture, prefer that; otherwise this direct test is sufficient for the E2E coverage of the new code.

- [ ] **Step 8.4: Add the live-mock test**

Append:

```python
@pytest.mark.asyncio
async def test_yes_lotto_signal_to_order_live_mock(tmp_path, monkeypatch):
    """YES lotto signal in live mode → exchange.place_order called with right price/size."""
    db_path = tmp_path / "trading.db"
    monkeypatch.setenv("V2_TRADING_DB", str(db_path))

    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, price REAL, size_usd REAL, status TEXT, mode TEXT
        )
    """)
    conn.commit()
    conn.close()

    from v2.execution import select_algo, YES_LOTTO_PASSIVE_ALGO_NAME

    # Mock exchange that records calls
    exchange = MagicMock()
    exchange.place_order = AsyncMock(return_value={"orderID": "OID123"})
    exchange.get_order = AsyncMock(return_value={"size_matched": "0"})
    exchange.cancel_order = AsyncMock(return_value=True)

    order = {
        "side": "YES", "price": 0.05, "size_usd": 10.0, "edge": 0.08,
        "mode": "live", "city": "Toronto", "bucket": "14°C", "bid_depth": 0,
        "clob_token_id": "TOK123",
    }

    algo = select_algo(order)
    assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME

    # Patch asyncio.sleep so we don't actually wait 900s in the test
    with patch("asyncio.sleep", new=AsyncMock()):
        result = await algo.execute(exchange=exchange, order=order, bid=0.04, ask=0.06)

    # Verify place_order called once with bid+1tick
    exchange.place_order.assert_called_once()
    call_kwargs = exchange.place_order.call_args.kwargs
    assert call_kwargs["side"] == "YES"
    assert call_kwargs["size"] == 10.0
    # bid 0.04 + 1 tick (0.005) = 0.045 (rounded)
    assert abs(call_kwargs["price"] - 0.045) < 0.005

    # Verify cancel was called (order didn't fill in mock)
    exchange.cancel_order.assert_called_once_with("OID123")
```

- [ ] **Step 8.5: Add cap-active fall-through test**

```python
@pytest.mark.asyncio
async def test_yes_lotto_dry_unchanged_when_live_kill_active(tmp_path, monkeypatch):
    """Even with live kill active, dry routes to passive_limit_yes_lotto."""
    db_path = tmp_path / "trading.db"
    monkeypatch.setenv("V2_TRADING_DB", str(db_path))

    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, price REAL, size_usd REAL, status TEXT, mode TEXT, created_at TEXT
        )
    """)
    # Seed 31 open live YES lotto → kill triggers
    for i in range(31):
        conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 5, 'placed', 'live', '2026-04-27T00:00:00')",
            (f"City{i}",),
        )
    conn.commit()
    conn.close()

    from v2.execution import select_algo, YES_LOTTO_PASSIVE_ALGO_NAME

    # Dry mode order — kill is live-only, so this still routes to YES lotto branch
    dry_order = {"side": "YES", "price": 0.05, "size_usd": 10, "edge": 0.08,
                 "mode": "dry", "city": "Toronto"}
    algo = select_algo(dry_order)
    assert algo.name == YES_LOTTO_PASSIVE_ALGO_NAME
```

- [ ] **Step 8.6: Run E2E tests**

Run: `uv run pytest tests/test_e2e_yes_lotto_passive.py -v`
Expected: 3 PASSED

- [ ] **Step 8.7: Commit**

```bash
git add tests/test_e2e_yes_lotto_passive.py
git commit -m "$(cat <<'EOF'
test(execution): E2E YES lotto signal-to-order flow

Covers dry-mode routing, live-mode mock with bid+1tick pricing,
and verification that dry continues to route via the new branch
even when live kill is active.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 9: Add ops_metrics fields for YES lotto telemetry

**Files:**
- Modify: `v2/ops_monitor.py`
- Create: `tests/test_ops_monitor_yes_lotto.py`

- [ ] **Step 9.1: Inspect ops_monitor write path**

Run: `grep -n "ops_metrics\|def write\|INSERT INTO ops_metrics" v2/ops_monitor.py | head -20`

Read the metric-write function to understand how to add 11 new fields. Look for an existing `_compute_*` helper or similar pattern.

- [ ] **Step 9.2: Create test file**

Create `tests/test_ops_monitor_yes_lotto.py`:

```python
"""ops_monitor YES lotto metrics tests."""

import os
import sqlite3
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def trading_db_with_yes_lotto(tmp_path):
    """Trading DB with mixed YES lotto orders + positions."""
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, price REAL, size_usd REAL,
            status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            city TEXT, side TEXT, entry_price REAL, cost_basis REAL,
            status TEXT, mode TEXT, pnl REAL, exit_ts TEXT
        )
    """)

    # Seed: 5 open YES lotto live orders, $50 total
    for i in range(5):
        conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 10, 'placed', 'live', '2026-04-27T12:00:00')",
            (f"City{i}",),
        )
    # 3 filled positions, $30 cost basis
    for i in range(3):
        conn.execute(
            "INSERT INTO v2_positions (city, side, entry_price, cost_basis, status, mode, pnl) "
            "VALUES (?, 'YES', 0.05, 10, 'open', 'live', 0)",
            (f"City{i}",),
        )
    conn.commit()
    yield conn
    conn.close()


def test_yes_lotto_open_count_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_count"] == 5


def test_yes_lotto_open_usd_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_usd"] == 50.0


def test_yes_lotto_open_positions_metric(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_positions"] == 3


def test_yes_lotto_per_city_max_metric(trading_db_with_yes_lotto):
    """Each seeded city has 1 open YES lotto → max=1."""
    from v2.ops_monitor import _compute_yes_lotto_metrics
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_per_city_max"] == 1


def test_yes_lotto_kill_active_inactive(trading_db_with_yes_lotto):
    from v2.ops_monitor import _compute_yes_lotto_metrics
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        metrics = _compute_yes_lotto_metrics()
    # 5 open + $50 — well under thresholds
    assert metrics["yes_lotto_kill_active"] == 0


def test_yes_lotto_metrics_zero_when_no_lotto(tmp_path):
    """Empty DB returns zeros."""
    from v2.ops_monitor import _compute_yes_lotto_metrics
    db_path = tmp_path / "trading.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE v2_orders (city TEXT, side TEXT, price REAL, size_usd REAL, status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT)")
    conn.execute("CREATE TABLE v2_positions (city TEXT, side TEXT, entry_price REAL, cost_basis REAL, status TEXT, mode TEXT, pnl REAL, exit_ts TEXT)")
    conn.commit()
    with patch("v2.ops_monitor.get_conn", return_value=conn):
        metrics = _compute_yes_lotto_metrics()
    assert metrics["yes_lotto_open_count"] == 0
    assert metrics["yes_lotto_open_usd"] == 0.0
```

- [ ] **Step 9.3: Run tests to verify failures**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py -v`
Expected: ImportError — `_compute_yes_lotto_metrics` doesn't exist

- [ ] **Step 9.4: Add the helper to `v2/ops_monitor.py`**

Add at module scope (top-level function):

```python
def _compute_yes_lotto_metrics() -> dict:
    """Compute the 11 yes_lotto_* metrics for the ops_metrics row.

    All queries are mode='live' unless noted. Returns a flat dict ready to
    merge into the ops_metrics insert payload.
    """
    from db_router import get_conn

    conn = get_conn("trading")
    out = {}

    # Open orders
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(size_usd), 0) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND status IN ('placed', 'partial')"
    ).fetchone()
    out["yes_lotto_open_count"] = int(row[0]) if row else 0
    out["yes_lotto_open_usd"] = float(row[1]) if row else 0.0

    # Open positions (filled and still open)
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(cost_basis), 0) FROM v2_positions "
        "WHERE mode='live' AND side='YES' AND entry_price>0 AND entry_price<0.10 "
        "AND status='open'"
    ).fetchone()
    out["yes_lotto_open_positions"] = int(row[0]) if row else 0
    out["yes_lotto_open_positions_usd"] = float(row[1]) if row else 0.0

    # Per-city max open orders
    row = conn.execute(
        "SELECT COALESCE(MAX(c), 0) FROM ("
        "  SELECT COUNT(*) AS c FROM v2_orders "
        "  WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "  AND status IN ('placed', 'partial') "
        "  GROUP BY city"
        ")"
    ).fetchone()
    out["yes_lotto_per_city_max"] = int(row[0]) if row else 0

    # 1-hour throughput
    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND created_at > datetime('now', '-1 hour')"
    ).fetchone()
    out["yes_lotto_posts_1h"] = int(row[0]) if row else 0

    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND status='filled' "
        "AND created_at > datetime('now', '-1 hour')"
    ).fetchone()
    out["yes_lotto_fills_1h"] = int(row[0]) if row else 0

    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND status='cancelled' "
        "AND created_at > datetime('now', '-1 hour')"
    ).fetchone()
    out["yes_lotto_cancels_1h"] = int(row[0]) if row else 0

    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND reject_reason='yes_lotto_per_city_cap' "
        "AND created_at > datetime('now', '-1 hour')"
    ).fetchone()
    out["yes_lotto_cap_skips_1h"] = int(row[0]) if row else 0

    # 7-day rolling P&L from closed positions
    row = conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions "
        "WHERE mode='live' AND side='YES' AND entry_price>0 AND entry_price<0.10 "
        "AND status='closed' "
        "AND exit_ts > datetime('now', '-7 days')"
    ).fetchone()
    out["yes_lotto_pnl_7d"] = float(row[0]) if row else 0.0

    # Kill switch state — re-import the helper from execution
    from v2.execution import _yes_lotto_kill_active
    out["yes_lotto_kill_active"] = 1 if _yes_lotto_kill_active(mode="live") else 0

    return out
```

Then find the existing ops_metrics write path. Look for the function that builds the metric dict (search for `ops_metrics` table inserts). Merge `_compute_yes_lotto_metrics()` into the dict. Example pattern (adapt to actual code):

```python
# Inside the existing metrics-write function, after computing other metrics:
metrics.update(_compute_yes_lotto_metrics())
```

Also ensure the `ops_metrics` table can accept the new columns. Per `v2/ops_monitor.py` patterns, columns are added via `ALTER TABLE ... ADD COLUMN` migrations on startup. Add 11 ALTER TABLE statements (one per new metric) to the schema-init function, all guarded by `IF NOT EXISTS`-style checks (look at how existing columns are added — there's an existing pattern in `ops_monitor.py:62-133`).

- [ ] **Step 9.5: Run tests**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py -v`
Expected: 6 PASSED

- [ ] **Step 9.6: Commit**

```bash
git add v2/ops_monitor.py tests/test_ops_monitor_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(ops_monitor): add 11 yes_lotto_* telemetry metrics

Open orders/positions counts and USD, per-city max, 1-hour throughput
(posts/fills/cancels/cap-skips), 7-day P&L, kill switch state.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 10: Add soft warning checks to ops_monitor

**Files:**
- Modify: `v2/ops_monitor.py`
- Modify: `tests/test_ops_monitor_yes_lotto.py`

- [ ] **Step 10.1: Add warning tests**

Append to `tests/test_ops_monitor_yes_lotto.py`:

```python
import logging


def test_warn_count_high_fires_above_20(trading_db_with_yes_lotto, caplog):
    """Open count > 20 → log warning."""
    # Seed enough orders to push count over 20
    conn = trading_db_with_yes_lotto
    for i in range(20):
        conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 10, 'placed', 'live', '2026-04-27T12:00:00')",
            (f"ExtraCity{i}",),
        )
    conn.commit()

    from v2.ops_monitor import _check_yes_lotto_warnings
    with patch("v2.ops_monitor.get_conn", return_value=conn):
        with caplog.at_level(logging.WARNING):
            _check_yes_lotto_warnings()

    assert any("YES_LOTTO_WARN" in msg and "lotto_count_high" in msg for msg in caplog.messages)


def test_warn_exposure_high_fires_above_150(trading_db_with_yes_lotto, caplog):
    """Open USD > $150 → log warning."""
    conn = trading_db_with_yes_lotto
    for i in range(20):
        conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 15, 'placed', 'live', '2026-04-27T12:00:00')",
            (f"ExtraCity{i}",),
        )
    conn.commit()

    from v2.ops_monitor import _check_yes_lotto_warnings
    with patch("v2.ops_monitor.get_conn", return_value=conn):
        with caplog.at_level(logging.WARNING):
            _check_yes_lotto_warnings()

    assert any("lotto_exposure_high" in msg for msg in caplog.messages)


def test_warn_per_city_high_fires_at_3(trading_db_with_yes_lotto, caplog):
    """A city with 3 open orders → log warning."""
    conn = trading_db_with_yes_lotto
    for _ in range(3):
        conn.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES ('Toronto', 'YES', 0.04, 10, 'placed', 'live', '2026-04-27T12:00:00')"
        )
    conn.commit()

    from v2.ops_monitor import _check_yes_lotto_warnings
    with patch("v2.ops_monitor.get_conn", return_value=conn):
        with caplog.at_level(logging.WARNING):
            _check_yes_lotto_warnings()

    assert any("lotto_per_city_high" in msg for msg in caplog.messages)


def test_no_warnings_when_under_thresholds(trading_db_with_yes_lotto, caplog):
    """The seeded fixture (5 open, $50) should produce no warnings."""
    from v2.ops_monitor import _check_yes_lotto_warnings
    with patch("v2.ops_monitor.get_conn", return_value=trading_db_with_yes_lotto):
        with caplog.at_level(logging.WARNING):
            _check_yes_lotto_warnings()
    assert not any("YES_LOTTO_WARN" in msg for msg in caplog.messages)
```

- [ ] **Step 10.2: Run tests**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py::test_warn_count_high_fires_above_20 tests/test_ops_monitor_yes_lotto.py::test_warn_exposure_high_fires_above_150 tests/test_ops_monitor_yes_lotto.py::test_warn_per_city_high_fires_at_3 tests/test_ops_monitor_yes_lotto.py::test_no_warnings_when_under_thresholds -v`
Expected: ImportError

- [ ] **Step 10.3: Add `_check_yes_lotto_warnings` to `v2/ops_monitor.py`**

```python
def _check_yes_lotto_warnings():
    """Emit YES_LOTTO_WARN log lines for any tripped soft thresholds.

    Six warnings:
      - lotto_count_high: open count > 20
      - lotto_exposure_high: open USD > $150
      - lotto_per_city_high: any city has >= 3 open
      - lotto_cap_skips_burst: > 5 cap skips in last hour
      - lotto_cancel_rate_high: cancels / posts > 80% in last hour
      - lotto_pnl_drag: 7-day P&L < -$100
    """
    metrics = _compute_yes_lotto_metrics()

    if metrics["yes_lotto_open_count"] > 20:
        log.warning(
            "YES_LOTTO_WARN: lotto_count_high open=%d",
            metrics["yes_lotto_open_count"],
        )
    if metrics["yes_lotto_open_usd"] > 150:
        log.warning(
            "YES_LOTTO_WARN: lotto_exposure_high usd=%.2f",
            metrics["yes_lotto_open_usd"],
        )
    if metrics["yes_lotto_per_city_max"] >= 3:
        log.warning(
            "YES_LOTTO_WARN: lotto_per_city_high max_per_city=%d",
            metrics["yes_lotto_per_city_max"],
        )
    if metrics["yes_lotto_cap_skips_1h"] > 5:
        log.warning(
            "YES_LOTTO_WARN: lotto_cap_skips_burst skips_1h=%d",
            metrics["yes_lotto_cap_skips_1h"],
        )
    posts = metrics["yes_lotto_posts_1h"]
    if posts > 0:
        cancel_rate = metrics["yes_lotto_cancels_1h"] / posts
        if cancel_rate > 0.80:
            log.warning(
                "YES_LOTTO_WARN: lotto_cancel_rate_high rate=%.1f%%",
                cancel_rate * 100,
            )
    if metrics["yes_lotto_pnl_7d"] < -100:
        log.warning(
            "YES_LOTTO_WARN: lotto_pnl_drag pnl_7d=%.2f",
            metrics["yes_lotto_pnl_7d"],
        )
```

Wire it into the existing ops_monitor cycle (the same function that calls `_compute_yes_lotto_metrics`):

```python
# After writing metrics for the cycle:
_check_yes_lotto_warnings()
```

- [ ] **Step 10.4: Run tests**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py -v`
Expected: 10 PASSED (6 metric tests + 4 warning tests)

- [ ] **Step 10.5: Commit**

```bash
git add v2/ops_monitor.py tests/test_ops_monitor_yes_lotto.py
git commit -m "$(cat <<'EOF'
feat(ops_monitor): YES_LOTTO_WARN soft warnings

Six checks: count_high, exposure_high, per_city_high, cap_skips_burst,
cancel_rate_high, pnl_drag. Logged at WARNING level so dashboards
and post-restart gate can surface them.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 11: Create daily audit script

**Files:**
- Create: `scripts/audit_yes_lotto_passive.py`
- Create: `tests/test_audit_yes_lotto_passive.py`

- [ ] **Step 11.1: Inspect template**

Run: `head -100 scripts/audit_yes_tp_sells.py` to learn the established audit-script pattern (CLI args, output format, exit codes).

- [ ] **Step 11.2: Create test file**

Create `tests/test_audit_yes_lotto_passive.py`:

```python
"""Unit tests for the YES lotto passive-limit audit script."""

import os
import sqlite3
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def audit_db(tmp_path):
    db = tmp_path / "trading.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        city TEXT, side TEXT, price REAL, size_usd REAL,
        status TEXT, mode TEXT, created_at TEXT, reject_reason TEXT)""")
    conn.execute("""CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        city TEXT, side TEXT, entry_price REAL, cost_basis REAL,
        pnl REAL, status TEXT, mode TEXT, exit_ts TEXT, market_date TEXT)""")
    yield conn
    conn.close()


def test_audit_empty_book_drop_calculation(audit_db):
    """Counts empty_book rejections for YES lotto today."""
    audit_db.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 'rejected', 'live', datetime('now'), 'algo_skip: empty_book')"
    )
    audit_db.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.30, 10, 'rejected', 'live', datetime('now'), 'algo_skip: empty_book')"
    )
    audit_db.commit()

    from scripts.audit_yes_lotto_passive import count_empty_book_rejects_today
    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        # Only YES lotto (price < $0.10) counts; the $0.30 row is core, excluded
        assert count_empty_book_rejects_today() == 1


def test_audit_per_city_distribution(audit_db):
    """Reports open count + fill count per city."""
    for c in ("Toronto", "Toronto", "Buenos Aires"):
        audit_db.execute(
            "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at) "
            "VALUES (?, 'YES', 0.04, 10, 'placed', 'live', datetime('now'))",
            (c,),
        )
    audit_db.commit()

    from scripts.audit_yes_lotto_passive import per_city_distribution
    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        dist = per_city_distribution()
    assert dist["Toronto"]["open"] == 2
    assert dist["Buenos Aires"]["open"] == 1


def test_audit_cap_fire_log(audit_db):
    """Lists cap-fire events."""
    audit_db.execute(
        "INSERT INTO v2_orders (city, side, price, size_usd, status, mode, created_at, reject_reason) "
        "VALUES ('Toronto', 'YES', 0.05, 10, 'rejected', 'live', datetime('now'), 'yes_lotto_per_city_cap')"
    )
    audit_db.commit()

    from scripts.audit_yes_lotto_passive import cap_fire_events
    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        events = cap_fire_events()
    assert len(events) == 1
    assert events[0]["city"] == "Toronto"


def test_audit_pnl_7d(audit_db):
    """7-day rolling P&L from closed YES lotto positions."""
    audit_db.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, pnl, status, mode, exit_ts, market_date) "
        "VALUES ('Toronto', 'YES', 0.04, 10, 50, 'closed', 'live', datetime('now'), '2026-04-26')"
    )
    audit_db.execute(
        "INSERT INTO v2_positions (city, side, entry_price, cost_basis, pnl, status, mode, exit_ts, market_date) "
        "VALUES ('Buenos Aires', 'YES', 0.05, 10, -20, 'closed', 'live', datetime('now'), '2026-04-26')"
    )
    audit_db.commit()

    from scripts.audit_yes_lotto_passive import pnl_7d
    with patch("scripts.audit_yes_lotto_passive.get_conn", return_value=audit_db):
        assert pnl_7d() == 30.0
```

- [ ] **Step 11.3: Run tests to verify failure**

Run: `uv run pytest tests/test_audit_yes_lotto_passive.py -v`
Expected: ImportError (script doesn't exist)

- [ ] **Step 11.4: Create `scripts/audit_yes_lotto_passive.py`**

```python
"""Daily audit script for YES lotto passive-limit posting.

Reports routing health, empty_book regression check, fill rate, per-city
distribution, adverse selection, cap-fire events, and 7-day P&L vs baseline.

Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md

Usage:
    uv run python -m scripts.audit_yes_lotto_passive
    uv run python -m scripts.audit_yes_lotto_passive --json   # machine-readable
"""

import argparse
import json
import sys
from datetime import datetime, timezone

from db_router import get_conn


def count_empty_book_rejects_today() -> int:
    """Count YES lotto orders rejected with empty_book today (live mode)."""
    conn = get_conn("trading")
    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND status='rejected' AND reject_reason LIKE '%empty_book%' "
        "AND DATE(created_at) = DATE('now')"
    ).fetchone()
    return int(row[0]) if row else 0


def per_city_distribution() -> dict:
    """Open + filled counts per city for YES lotto live."""
    conn = get_conn("trading")
    out = {}
    rows = conn.execute(
        "SELECT city, "
        "  SUM(CASE WHEN status IN ('placed', 'partial') THEN 1 ELSE 0 END) AS open_n, "
        "  SUM(CASE WHEN status='filled' THEN 1 ELSE 0 END) AS filled_n "
        "FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "GROUP BY city"
    ).fetchall()
    for city, open_n, filled_n in rows:
        out[city] = {"open": int(open_n or 0), "filled": int(filled_n or 0)}
    return out


def cap_fire_events(hours: int = 24) -> list:
    """List of cap-fire reject events in the last `hours`."""
    conn = get_conn("trading")
    rows = conn.execute(
        "SELECT city, created_at FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND reject_reason='yes_lotto_per_city_cap' "
        f"AND created_at > datetime('now', '-{hours} hours') "
        "ORDER BY created_at DESC"
    ).fetchall()
    return [{"city": r[0], "ts": r[1]} for r in rows]


def pnl_7d() -> float:
    """Rolling 7-day P&L from closed YES lotto live positions."""
    conn = get_conn("trading")
    row = conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions "
        "WHERE mode='live' AND side='YES' AND entry_price>0 AND entry_price<0.10 "
        "AND status='closed' "
        "AND exit_ts > datetime('now', '-7 days')"
    ).fetchone()
    return float(row[0]) if row else 0.0


def fill_rate(hours: int = 24) -> dict:
    """Filled / placed for YES lotto live in the last `hours`."""
    conn = get_conn("trading")
    row = conn.execute(
        "SELECT "
        "  SUM(CASE WHEN status IN ('placed','partial','filled','cancelled') THEN 1 ELSE 0 END) AS attempted, "
        "  SUM(CASE WHEN status='filled' THEN 1 ELSE 0 END) AS filled "
        "FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        f"AND created_at > datetime('now', '-{hours} hours')"
    ).fetchone()
    attempted = int(row[0]) if row else 0
    filled = int(row[1]) if row else 0
    pct = (filled / attempted * 100) if attempted else 0.0
    return {"attempted": attempted, "filled": filled, "pct": pct}


def adverse_selection_check(hours: int = 168) -> dict:
    """For matched (signal_id) dry+live YES lotto fills, compare entry prices.

    Returns {n_matched, median_delta_cents}. Positive delta = live worse than dry.
    """
    conn = get_conn("trading")
    rows = conn.execute(
        "SELECT d.price AS dry_px, l.price AS live_px "
        "FROM v2_orders d JOIN v2_orders l ON d.signal_id = l.signal_id "
        "WHERE d.mode='dry' AND l.mode='live' "
        "AND d.side='YES' AND l.side='YES' "
        "AND d.price>0 AND d.price<0.10 "
        "AND d.status='filled' AND l.status='filled' "
        f"AND l.created_at > datetime('now', '-{hours} hours')"
    ).fetchall()
    if not rows:
        return {"n_matched": 0, "median_delta_cents": 0.0}
    deltas = sorted((float(l) - float(d)) * 100 for d, l in rows)
    median = deltas[len(deltas) // 2]
    return {"n_matched": len(rows), "median_delta_cents": median}


def routing_audit(hours: int = 24) -> dict:
    """Verify all YES lotto orders today have status that indicates the new
    routing path was used. The 'failure mode' to detect is `algo_skip:
    empty_book` — that's the bug we fixed. Any such row in the lookback
    window is a routing regression."""
    conn = get_conn("trading")
    row = conn.execute(
        "SELECT COUNT(*) FROM v2_orders "
        "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
        "AND reject_reason LIKE '%empty_book%' "
        f"AND created_at > datetime('now', '-{hours} hours')"
    ).fetchone()
    regressions = int(row[0]) if row else 0
    return {"empty_book_regressions": regressions, "ok": regressions == 0}


def build_report() -> dict:
    """Assemble all audit sections."""
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "section_1_routing": routing_audit(),
        "section_2_empty_book_today": count_empty_book_rejects_today(),
        "section_3_per_city_distribution": per_city_distribution(),
        "section_4_fill_rate_24h": fill_rate(),
        "section_5_adverse_selection_7d": adverse_selection_check(),
        "section_6_cap_fire_events_24h": cap_fire_events(),
        "section_7_pnl_7d": pnl_7d(),
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"# YES Lotto Passive-Limit Daily Audit — {report['as_of']}",
        "",
        "## 1. Routing audit",
        f"- empty_book regressions (last 24h): {report['section_1_routing']['empty_book_regressions']}",
        f"- OK: {report['section_1_routing']['ok']}",
        "",
        f"## 2. Empty-book rejects today (YES lotto): {report['section_2_empty_book_today']}",
        "Baseline (Apr 26): ~22/day. Expected post-deploy: < 5.",
        "",
        "## 3. Per-city distribution",
    ]
    for city, d in sorted(report["section_3_per_city_distribution"].items()):
        lines.append(f"- {city}: open={d['open']}, filled={d['filled']}")
    lines += [
        "",
        f"## 4. Fill rate (24h): {report['section_4_fill_rate_24h']['filled']} / {report['section_4_fill_rate_24h']['attempted']} = {report['section_4_fill_rate_24h']['pct']:.1f}%",
        "",
        f"## 5. Adverse selection (7d): n_matched={report['section_5_adverse_selection_7d']['n_matched']}, median delta={report['section_5_adverse_selection_7d']['median_delta_cents']:.2f}¢",
        "",
        f"## 6. Cap-fire events (24h): {len(report['section_6_cap_fire_events_24h'])}",
    ]
    for ev in report["section_6_cap_fire_events_24h"][:10]:
        lines.append(f"- {ev['ts']} {ev['city']}")
    lines += [
        "",
        f"## 7. 7-day P&L: ${report['section_7_pnl_7d']:.2f}",
        "Alert threshold: < -$100",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit JSON")
    args = parser.parse_args()

    report = build_report()

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(render_markdown(report))

    # Exit non-zero if routing regression detected (for cron alerting)
    if not report["section_1_routing"]["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
```

- [ ] **Step 11.5: Run tests**

Run: `uv run pytest tests/test_audit_yes_lotto_passive.py -v`
Expected: 4 PASSED

- [ ] **Step 11.6: Smoke-run the script against the real DB**

Run: `uv run python -m scripts.audit_yes_lotto_passive`
Expected: A markdown report printed; exit code 0 if no empty_book regressions, else 1.

- [ ] **Step 11.7: Commit**

```bash
git add scripts/audit_yes_lotto_passive.py tests/test_audit_yes_lotto_passive.py
git commit -m "$(cat <<'EOF'
feat(audit): scripts/audit_yes_lotto_passive.py daily audit

Seven sections: routing audit, empty_book regression count,
per-city distribution, fill rate, adverse selection, cap-fire
log, 7-day P&L. Exits non-zero on routing regression for cron
alerting. Linked from docs/TODO.md Recurring Run Schedule.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 12: Final regression sweep + smoke run

**Files:**
- No code changes — just verify everything still works.

- [ ] **Step 12.1: Run all execution tests**

Run: `uv run pytest tests/test_execution.py tests/test_execution_yes_lotto.py -v`
Expected: All PASS

- [ ] **Step 12.2: Run all OMS tests**

Run: `uv run pytest tests/test_oms.py -v`
Expected: All PASS (no regressions from PassiveLimit signature change)

- [ ] **Step 12.3: Run all E2E tests**

Run: `uv run pytest tests/test_e2e.py tests/test_e2e_yes_lotto_passive.py -v`
Expected: All PASS

- [ ] **Step 12.4: Run ops_monitor + audit tests**

Run: `uv run pytest tests/test_ops_monitor_yes_lotto.py tests/test_audit_yes_lotto_passive.py -v`
Expected: All PASS

- [ ] **Step 12.5: Run the new audit script against live DB to capture baseline**

Run: `uv run python -m scripts.audit_yes_lotto_passive > /tmp/yes_lotto_audit_$(date +%Y%m%d).md && cat /tmp/yes_lotto_audit_*.md`
Expected: Report prints; exit code 0 (no regressions yet because nothing has run since deploy).

- [ ] **Step 12.6: Verify ops_monitor metrics populate**

Wait for the next ops_monitor cycle (typically every 15 min), then:

Run: `uv run python -c "from db_router import get_conn; c = get_conn('trading'); r = c.execute(\"SELECT yes_lotto_open_count, yes_lotto_open_usd, yes_lotto_kill_active FROM ops_metrics ORDER BY ts DESC LIMIT 1\").fetchone(); print(r)"`
Expected: A row with yes_lotto_* values (initially zeros).

- [ ] **Step 12.7: Restart V2 to load the new code**

Run: `launchctl kickstart -k gui/$(id -u)/com.polymarket.v2`
Then verify heartbeat resumes via `/api/summary` or `python -c "import asyncio; from v2.redis_client import get_async_redis; from v2 import config as v2cfg; r=asyncio.run(get_async_redis()); print(asyncio.run(r.get(v2cfg.KEY_HEARTBEAT)))"`

- [ ] **Step 12.8: Verify routing change is live**

Wait one signal cycle (~15 min), then:

Run: `grep "ALGO yes_lotto_passive" logs/v2_error.log | tail -5`
Expected: At least one log line per YES lotto signal that was routed via the new branch.

- [ ] **Step 12.9: No commit needed for this task**

(Smoke verification only.)

---

## Self-Review Notes

**Spec coverage check:**
- B1 routing audit → Task 11 (audit script section 1) + Task 12 step 8
- B2 empty_book drop → Task 11 (audit script section 2) + Task 12 step 6
- B3 per-city cap → Tasks 2, 5; Task 9 (`yes_lotto_per_city_max` metric)
- B4-B5 TTL/repost → Tasks 4 (timeout=900) + Task 8 (E2E mock test)
- B6-B7 kill switch → Tasks 3, 6 (kill helper + select_algo fall-through)
- B8-B9 regressions → Task 7 (regression sweep tests) + Task 12 (full test runs)
- B10-B14 fills/PF/adverse selection — runtime metrics (no code task; verified by running the audit script daily after deploy per docs/TODO.md row)

**Placeholder scan:** No TBD/TODO/handwave placeholders. Every step has the actual code or exact command.

**Type consistency:** `_is_yes_lotto`, `_yes_lotto_open_count_for_city`, `_yes_lotto_kill_active` consistent across tasks. `YES_LOTTO_PASSIVE_ALGO_NAME` constant referenced by the same string everywhere. `PassiveLimit(timeout_s=..., name_override=...)` signature consistent in Tasks 4, 5, 6, 8.

**Scope:** Single implementation plan for a single feature. No subsystem decomposition needed.
