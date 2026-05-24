# D0 XGB Fixed-Harvest TP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add source-gated D0 XGB fixed take-profit exits and recurring analytics that compare TP performance against a no-TP hold baseline.

**Architecture:** Keep entry routing unchanged. Add a small TP policy helper that classifies only clean D0 XGB positions into fixed-harvest segments, then extend `PositionManager` to sell the configured share immediately when the executable bid reaches the threshold. Add one recurring analytics report named `d0_xgb_tp_vs_hold_daily` so live TP results can be compared against hold-to-resolution/no-TP behavior by side, source, tier, edge bucket, and city.

**Tech Stack:** Python, SQLite, existing `v2_positions`/`v2_orders`/`v2_tp_events`, existing ExitMonitor/OMS tracked SELL path, pytest, recurring analytics runner.

---

## Current Decision

| What | Why | How |
|---|---|---|
| METAR is D0 running-max priority 2 right now | WU intraday is not reliably wired as live priority 0; IEM/ASOS is the best current airport observation feed, then METAR | Current posture is: WU intraday if fresh/wired, IEM/ASOS rank 1, METAR rank 2, NWS reduced fallback, Open-Meteo proxy blocked for live D0 XGB |
| YES D0 XGB lotto gets live fixed TP | Recent clean XGB D0 YES lotto hold underperformed, but fixed 3x harvest improved PF strongly | Sell 75% immediately when YES bid is at least `entry_price * 3.0`; keep 25% runner |
| NO D0 XGB gets live fixed TP only on clean sources | Broad NO 2x TP was bad, but XGB D0 NO fixed 1.05x worked on IEM/ASOS and METAR; NWS was weak | Sell 75% immediately when NO bid is at least `entry_price * 1.05`, only for `lead_hours == 0`, XGB, edge >= 10%, entry >= 10c, source in `iem_asos` or `metar` |
| NWS/Open-Meteo NO TP stays shadow | NWS NO TP slice was negative; Open-Meteo is proxy and blocked for live D0 XGB | Report these slices, but do not route live NO TP SELLs from those sources |

## File Map

| File | Role |
|---|---|
| `v2/tp_policy.py` | New pure policy helper for D0 XGB TP segment selection, source gates, and fixed-vs-trailing style |
| `v2/position_manager.py` | Wire TP policy into position creation, open-position refresh, and fixed-harvest SELL submission |
| `v2/config.py` | Add fixed TP segment names to the allowed live TP set and update stale NO TP warning text |
| `scripts/report_d0_xgb_tp_vs_hold.py` | New recurring analytics report comparing actual/simulated fixed TP against no-TP hold baseline |
| `scripts/recurring_analytics.py` | Register `d0_xgb_tp_vs_hold_daily` |
| `docs/RECURRING_ANALYTICS.md` | Document report frequency, command, output path, and action threshold |
| `docs/OPS_COMMANDS.md` | Add the report to operator review flow |
| `tests/test_tp_policy.py` | Unit tests for pure TP policy |
| `tests/test_position_manager.py` | Position creation, refresh, fixed-harvest activation, and SELL dedupe tests |
| `tests/test_recurring_analytics.py` | Registry test for the new report |
| `tests/test_d0_xgb_tp_vs_hold_report.py` | Report tests with small SQLite fixtures |

## Safety Boundaries

- Do not change D0 XGB BUY criteria in this plan.
- Do not change D1/D2 OLS TP behavior in this plan.
- Do not enable NO 2x TP.
- Do not enable Open-Meteo proxy as a full-confidence source.
- Do not make NWS a live NO TP source.
- Do not mutate settled PnL rows except through existing tracked SELL fill handling.
- Live SELL execution must use the existing tracked OMS SELL path and must dedupe on `(source_position_id, exit_reason, mode)`.

## Task 1: Add Pure TP Policy

**Files:**
- Create: `v2/tp_policy.py`
- Create: `tests/test_tp_policy.py`

- [ ] **Step 1: Write failing policy tests**

Create `tests/test_tp_policy.py`:

```python
from v2.tp_policy import (
    D0_XGB_NO_FIXED_TP,
    D0_XGB_YES_LOTTO_FIXED_TP,
    TP_EXIT_STYLE_FIXED,
    TP_EXIT_STYLE_TRAILING,
    select_tp_segment_for_order,
    tp_exit_style_for_segment,
)


def test_d0_xgb_yes_lotto_gets_fixed_3x_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "YES",
        "price": 0.04,
        "edge": 0.12,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_YES_LOTTO_FIXED_TP
    assert tp_exit_style_for_segment(D0_XGB_YES_LOTTO_FIXED_TP) == TP_EXIT_STYLE_FIXED


def test_d0_xgb_no_metar_edge_10_plus_gets_fixed_105_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "metar",
        "observed_max_age_min": 30,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP
    assert tp_exit_style_for_segment(D0_XGB_NO_FIXED_TP) == TP_EXIT_STYLE_FIXED


def test_d0_xgb_no_iem_edge_15_plus_gets_fixed_105_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.35,
        "edge": -0.22,
        "observed_max_source": "iem_asos",
        "observed_max_age_min": 12,
    }
    assert select_tp_segment_for_order(order) == D0_XGB_NO_FIXED_TP


def test_d0_xgb_no_nws_stays_legacy_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "nws_latest",
        "observed_max_age_min": 5,
    }
    assert select_tp_segment_for_order(order) is None


def test_d0_xgb_no_open_meteo_stays_legacy_segment():
    order = {
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "side": "NO",
        "price": 0.55,
        "edge": -0.14,
        "observed_max_source": "open_meteo_proxy",
        "observed_max_age_min": 5,
    }
    assert select_tp_segment_for_order(order) is None


def test_non_d0_or_non_xgb_stays_legacy_segment():
    assert select_tp_segment_for_order({"signal_source": "ols", "lead_hours": 0}) is None
    assert select_tp_segment_for_order({"signal_source": "xgb", "variant": "xgb_base", "lead_hours": 24}) is None


def test_existing_segments_remain_trailing_or_hold():
    assert tp_exit_style_for_segment("yes_lotto") == TP_EXIT_STYLE_TRAILING
    assert tp_exit_style_for_segment("no_mid") == "hold"
```

- [ ] **Step 2: Run failing tests**

Run:

```bash
uv run pytest tests/test_tp_policy.py -q
```

Expected: fail with `ModuleNotFoundError: No module named 'v2.tp_policy'`.

- [ ] **Step 3: Implement policy helper**

Create `v2/tp_policy.py`:

```python
from __future__ import annotations

import math
from typing import Any

from v2 import config as v2cfg

D0_XGB_YES_LOTTO_FIXED_TP = "d0_xgb_yes_lotto_fixed_tp"
D0_XGB_NO_FIXED_TP = "d0_xgb_no_fixed_tp"

TP_EXIT_STYLE_FIXED = "fixed_harvest"
TP_EXIT_STYLE_TRAILING = "trailing"
TP_EXIT_STYLE_HOLD = "hold"

_D0_XGB_NO_TP_SOURCES = {"iem_asos", "metar"}
_FIXED_TP_SEGMENTS = {D0_XGB_YES_LOTTO_FIXED_TP, D0_XGB_NO_FIXED_TP}
_HOLD_SEGMENTS = {"no_core", "no_mid", "no_expensive"}


def _float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_d0_xgb_order(order: dict[str, Any]) -> bool:
    return (
        str(order.get("signal_source") or "").lower() == "xgb"
        and str(order.get("variant") or "xgb_base") == "xgb_base"
        and _int(order.get("lead_hours")) == 0
    )


def select_tp_segment_for_order(order: dict[str, Any]) -> str | None:
    """Return a special TP segment for clean D0 XGB orders, else None.

    None means caller should use the legacy segment classifier.
    """
    if not _is_d0_xgb_order(order):
        return None

    side = str(order.get("side") or "").upper()
    price = _float(order.get("price"))
    edge = _float(order.get("edge"))
    if price is None or edge is None:
        return None

    if side == "YES" and price < 0.10 and edge > 0:
        return D0_XGB_YES_LOTTO_FIXED_TP

    if side != "NO":
        return None

    source = v2cfg.normalize_observation_source(order.get("observed_max_source"))
    source_age = _float(order.get("observed_max_age_min"))
    if source not in _D0_XGB_NO_TP_SOURCES:
        return None
    if source_age is None or source_age < 0:
        return None
    if v2cfg.d0_xgb_source_quality(source, source_age) != "full":
        return None
    if price < 0.10:
        return None
    if edge > -0.10:
        return None
    return D0_XGB_NO_FIXED_TP


def tp_exit_style_for_segment(segment: str | None) -> str:
    if segment in _FIXED_TP_SEGMENTS:
        return TP_EXIT_STYLE_FIXED
    if segment in _HOLD_SEGMENTS:
        return TP_EXIT_STYLE_HOLD
    return TP_EXIT_STYLE_TRAILING
```

- [ ] **Step 4: Verify policy tests pass**

Run:

```bash
uv run pytest tests/test_tp_policy.py -q
```

Expected: all tests pass.

## Task 2: Wire Fixed TP Segments Into Position Creation

**Files:**
- Modify: `v2/position_manager.py`
- Modify: `v2/config.py`
- Modify: `tests/test_position_manager.py`

- [ ] **Step 1: Add position creation tests**

Append to `tests/test_position_manager.py`:

```python
class TestD0XgbFixedTpAssignment:
    def test_d0_xgb_yes_lotto_position_uses_fixed_tp_segment(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "side": "YES",
            "price": 0.04,
            "edge": 0.12,
            "bucket": "≥50",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "d0_xgb_yes_lotto_fixed_tp"
        assert cfg["tp_activation"] == 3.0
        assert cfg["tp_pullback"] == 0.0
        assert cfg["tp_take_pct"] == 0.75

    def test_d0_xgb_no_metar_position_uses_fixed_tp_segment(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": 0,
            "side": "NO",
            "price": 0.55,
            "edge": -0.12,
            "bucket": "60-61",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "d0_xgb_no_fixed_tp"
        assert cfg["tp_activation"] == 1.05
        assert cfg["tp_pullback"] == 0.0
        assert cfg["tp_take_pct"] == 0.75

    def test_ols_d1_no_still_has_no_tp_activation(self):
        from v2.position_manager import choose_exit_segment_for_order, get_exit_config

        order = {
            "signal_source": "ols",
            "variant": "ols",
            "lead_hours": 24,
            "side": "NO",
            "price": 0.55,
            "edge": -0.12,
            "bucket": "60-61",
            "observed_max_source": "metar",
            "observed_max_age_min": 15,
        }
        segment = choose_exit_segment_for_order(order)
        cfg = get_exit_config(segment)
        assert segment == "no_mid"
        assert cfg["tp_activation"] is None
```

- [ ] **Step 2: Run failing tests**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbFixedTpAssignment -q
```

Expected: fail because `choose_exit_segment_for_order` and fixed segments do not exist yet.

- [ ] **Step 3: Implement segment selection and configs**

In `v2/position_manager.py`, add imports:

```python
from v2.tp_policy import (
    D0_XGB_NO_FIXED_TP,
    D0_XGB_YES_LOTTO_FIXED_TP,
    select_tp_segment_for_order,
)
```

Add to `EXIT_RULES`:

```python
    D0_XGB_YES_LOTTO_FIXED_TP: (3.0, 0.0, 0.75),
    D0_XGB_NO_FIXED_TP: (1.05, 0.0, 0.75),
```

Add this function below `classify_exit_segment`:

```python
def choose_exit_segment_for_order(order: dict) -> str:
    """Choose TP segment from order metadata, with D0 XGB overrides first."""
    d0_xgb_segment = select_tp_segment_for_order(order)
    if d0_xgb_segment:
        return d0_xgb_segment
    return classify_exit_segment(
        side=order.get("side", ""),
        edge=order.get("edge", 0),
        price=order.get("price", 0),
        bucket=order.get("bucket", ""),
    )
```

Update `create_position()` to use:

```python
        segment = choose_exit_segment_for_order(order)
```

In `v2/config.py`, update default TP segments:

```python
TP_SHADOW_EXECUTE_SEGMENTS = _env_csv_set(
    "V2_TP_SHADOW_EXECUTE_SEGMENTS",
    "yes_lotto,yes_lotto_tail,yes_edge_5_plus,d0_xgb_yes_lotto_fixed_tp,d0_xgb_no_fixed_tp",
)
```

Replace the old NO warning with:

```python
_NO_LEGACY_HARMFUL_SEGMENTS = {"no_core", "no_mid", "no_expensive", "safety"}
if TP_SHADOW_EXECUTE_SEGMENTS & _NO_LEGACY_HARMFUL_SEGMENTS:
    import logging as _log

    _log.getLogger(__name__).warning(
        "TP_SHADOW_EXECUTE_SEGMENTS contains broad legacy NO segments %s. "
        "Only d0_xgb_no_fixed_tp is approved for live NO TP.",
        TP_SHADOW_EXECUTE_SEGMENTS & _NO_LEGACY_HARMFUL_SEGMENTS,
    )
```

- [ ] **Step 4: Verify assignment tests pass**

Run:

```bash
uv run pytest tests/test_tp_policy.py tests/test_position_manager.py::TestD0XgbFixedTpAssignment -q
```

Expected: all tests pass.

## Task 3: Execute Fixed Harvest Immediately At Activation

**Files:**
- Modify: `v2/position_manager.py`
- Modify: `tests/test_position_manager.py`

- [ ] **Step 1: Add fixed-harvest realtime SELL tests**

Append to `tests/test_position_manager.py`:

```python
class TestD0XgbFixedHarvestExecution:
    def _create_db(self, tmp_path):
        db_path = tmp_path / "fixed_harvest.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            city TEXT NOT NULL,
            market_date TEXT NOT NULL,
            bucket TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            shares REAL NOT NULL,
            cost_basis REAL NOT NULL,
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            trail_peak REAL,
            tp_activated INTEGER DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price REAL,
            exit_ts TEXT,
            pnl REAL,
            mode TEXT NOT NULL DEFAULT 'dry',
            clob_token_id TEXT,
            resolution_source TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            source_position_id INTEGER,
            exit_reason TEXT,
            mode TEXT,
            order_action TEXT,
            status TEXT
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_tp_events (
            id INTEGER PRIMARY KEY,
            position_id INTEGER,
            event_type TEXT,
            trigger_source TEXT,
            current_price REAL,
            current_yes_price REAL,
            peak_price REAL,
            activation_multiple REAL,
            pullback_pct REAL,
            take_pct REAL,
            order_id INTEGER,
            order_status TEXT,
            exit_reason TEXT,
            ts TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO v2_positions (
            id, order_id, city, market_date, bucket, side, entry_price, shares,
            cost_basis, exit_strategy, tp_activation, tp_pullback, tp_take_pct,
            trail_peak, tp_activated, status, pnl, mode, clob_token_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                1,
                10,
                "NYC",
                "2099-01-01",
                "≥50",
                "YES",
                0.04,
                100.0,
                4.0,
                "d0_xgb_yes_lotto_fixed_tp",
                3.0,
                0.0,
                0.75,
                0.04,
                0,
                "open",
                0.0,
                "live",
                "token-yes",
                now,
                now,
            ],
        )
        conn.commit()
        conn.close()
        return db_path

    def test_fixed_harvest_submits_sell_immediately_at_activation(self, tmp_path):
        db_path = self._create_db(tmp_path)
        submitted = []

        def submitter(pos, *, exit_price, take_pct, exit_reason):
            submitted.append((pos["id"], exit_price, take_pct, exit_reason))
            return {"id": 99, "status": "new"}

        with patch("v2.position_manager.get_conn", side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path)):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(submitter)
            result = pm.check_single_trailing(1, current_yes_price=0.12)

        assert result["activated"] is True
        assert result["exit_order_submitted"] is True
        assert submitted == [(1, 0.12, 0.75, "tp_fixed_harvest")]

    def test_fixed_harvest_dedupes_existing_exit_order(self, tmp_path):
        db_path = self._create_db(tmp_path)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO v2_orders (id, source_position_id, exit_reason, mode, order_action, status) VALUES (?, ?, ?, ?, ?, ?)",
            [99, 1, "tp_fixed_harvest", "live", "SELL", "new"],
        )
        conn.commit()
        conn.close()

        submitted = []
        with patch("v2.position_manager.get_conn", side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path)):
            pm = PositionManager(mode="live")
            pm.set_exit_order_submitter(lambda *args, **kwargs: submitted.append(kwargs))
            result = pm.check_single_trailing(1, current_yes_price=0.12)

        assert result["activated"] is True
        assert result.get("exit_order_submitted") is None
        assert submitted == []
```

- [ ] **Step 2: Run failing fixed-harvest tests**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbFixedHarvestExecution -q
```

Expected: first test fails because current code only activates and waits for pullback.

- [ ] **Step 3: Implement fixed-harvest submit path**

In `v2/position_manager.py`, import:

```python
from v2.tp_policy import TP_EXIT_STYLE_FIXED, tp_exit_style_for_segment
```

Replace `_submit_trailing_exit_order` with a generic helper:

```python
    def _submit_tp_exit_order(
        self,
        conn: sqlite3.Connection,
        pos: sqlite3.Row,
        current_price: float,
        take_pct: float,
        exit_reason: str,
    ) -> dict | None:
        if self._exit_order_submitter is None:
            log.error(
                "TP exit triggered with no tracked-exit submitter: pos=%d %s %s",
                pos["id"],
                pos["city"],
                pos["bucket"],
            )
            return None
        if self._has_active_exit_order(conn, pos["id"], exit_reason):
            return None
        try:
            return self._exit_order_submitter(
                dict(pos),
                exit_price=current_price,
                take_pct=take_pct,
                exit_reason=exit_reason,
            )
        except Exception:
            log.exception("Failed to submit tracked TP exit order for position %d", pos["id"])
            return None
```

Keep backward compatibility:

```python
    def _submit_trailing_exit_order(
        self,
        conn: sqlite3.Connection,
        pos: sqlite3.Row,
        current_price: float,
        take_pct: float,
    ) -> dict | None:
        return self._submit_tp_exit_order(conn, pos, current_price, take_pct, "tp_trailing")
```

In `check_single_trailing()`, after activation event recording, add:

```python
                if tp_exit_style_for_segment(pos["exit_strategy"]) == TP_EXIT_STYLE_FIXED:
                    if self._should_execute_trailing_exit(pos):
                        conn.commit()
                        exit_order = self._submit_tp_exit_order(
                            conn,
                            pos,
                            current_price,
                            take_pct,
                            "tp_fixed_harvest",
                        )
                        if exit_order:
                            self._record_tp_event(
                                conn,
                                pos,
                                event_type="exit_order",
                                trigger_source="realtime",
                                current_yes_price=current_yes_price,
                                current_price=current_price,
                                peak_price=current_price,
                                activation=activation,
                                pullback=pullback,
                                take_pct=take_pct,
                                order_id=exit_order.get("id"),
                                exit_reason="tp_fixed_harvest",
                                order_status=exit_order.get("status"),
                            )
                            result["exit_order_submitted"] = True
                    conn.commit()
                    return result
```

Add the same fixed-harvest branch in `check_trailing_exits()` after batch activation. Use `trigger_source="batch"` and `exit_reason="tp_fixed_harvest"`. Batch still returns `[]` in live mode today, so this mainly protects dry/e2e behavior.

- [ ] **Step 4: Verify fixed-harvest tests pass**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbFixedHarvestExecution -q
```

Expected: all tests pass.

## Task 4: Allow D0 XGB Fixed TP Live Across US And International Cities

**Files:**
- Modify: `v2/position_manager.py`
- Modify: `tests/test_position_manager.py`

- [ ] **Step 1: Add execution-gate tests**

Append to `tests/test_position_manager.py`:

```python
class TestD0XgbFixedTpLiveExecutionGate:
    def test_live_fixed_tp_can_execute_for_us_city(self):
        row = {
            "id": 1,
            "city": "NYC",
            "exit_strategy": "d0_xgb_yes_lotto_fixed_tp",
        }
        pm = PositionManager(mode="live")
        assert pm._should_execute_trailing_exit(row) is True

    def test_live_legacy_tp_still_requires_celsius_city(self):
        row = {
            "id": 1,
            "city": "NYC",
            "exit_strategy": "yes_lotto",
        }
        pm = PositionManager(mode="live")
        assert pm._should_execute_trailing_exit(row) is False
```

- [ ] **Step 2: Run failing gate tests**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbFixedTpLiveExecutionGate -q
```

Expected: first test fails because current live TP execution requires Celsius city.

- [ ] **Step 3: Update execution gate**

In `_should_execute_trailing_exit()`, replace live branch with:

```python
        if self.mode == "live":
            if segment in {"d0_xgb_yes_lotto_fixed_tp", "d0_xgb_no_fixed_tp"}:
                return segment in v2cfg.TP_SHADOW_EXECUTE_SEGMENTS
            if not config.is_celsius_city(str(pos["city"] or "")):
                return False
            return segment in v2cfg.TP_SHADOW_EXECUTE_SEGMENTS
```

- [ ] **Step 4: Verify gate tests pass**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbFixedTpLiveExecutionGate -q
```

Expected: all tests pass.

## Task 5: Refresh Open Positions From Original Order Metadata

**Files:**
- Modify: `v2/position_manager.py`
- Modify: `tests/test_position_manager.py`

- [ ] **Step 1: Add refresh tests**

Append to `tests/test_position_manager.py`:

```python
class TestD0XgbOpenTpRefresh:
    def test_refresh_promotes_open_d0_xgb_yes_lotto_to_fixed_tp(self, tmp_path):
        db_path = tmp_path / "refresh_tp.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY, order_id INTEGER, city TEXT, market_date TEXT,
            bucket TEXT, side TEXT, entry_price REAL, shares REAL, cost_basis REAL,
            exit_strategy TEXT, tp_activation REAL, tp_pullback REAL, tp_take_pct REAL,
            trail_peak REAL, tp_activated INTEGER, status TEXT, mode TEXT, clob_token_id TEXT,
            created_at TEXT, updated_at TEXT
        )"""
        )
        conn.execute(
            """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY, city TEXT, market_date TEXT, bucket TEXT, side TEXT,
            price REAL, edge REAL, signal_source TEXT, variant TEXT, lead_hours INTEGER,
            observed_max_source TEXT, observed_max_age_min REAL, mode TEXT
        )"""
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [10, "NYC", "2099-01-01", "≥50", "YES", 0.04, 0.12, "xgb", "xgb_base", 0, "metar", 10, "live"],
        )
        conn.execute(
            "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [1, 10, "NYC", "2099-01-01", "≥50", "YES", 0.04, 100, 4, "yes_lotto", 4.0, 0.15, 0.75, 0.04, 0, "open", "live", "token", now, now],
        )
        conn.commit()
        conn.close()

        with patch("v2.position_manager.get_conn", side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path)):
            updated = PositionManager(mode="live").refresh_open_tp_configs()

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT exit_strategy, tp_activation, tp_pullback, tp_take_pct FROM v2_positions WHERE id = 1").fetchone()
        conn.close()
        assert updated == 1
        assert row == ("d0_xgb_yes_lotto_fixed_tp", 3.0, 0.0, 0.75)
```

- [ ] **Step 2: Run failing refresh test**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbOpenTpRefresh -q
```

Expected: fail because refresh does not join `v2_orders`.

- [ ] **Step 3: Implement order-aware refresh**

In `refresh_open_tp_configs()`, replace the SELECT with:

```sql
SELECT p.id, p.order_id, p.city, p.market_date, p.bucket, p.side, p.entry_price,
       p.exit_strategy, p.tp_activation, p.tp_pullback, p.tp_take_pct,
       p.tp_activated, p.trail_peak,
       o.price, o.edge, o.signal_source, o.variant, o.lead_hours,
       o.observed_max_source, o.observed_max_age_min
FROM v2_positions p
LEFT JOIN v2_orders o ON o.id = p.order_id
WHERE p.status = 'open' AND p.mode = ?
```

In the refresh loop, build:

```python
                order_metadata = {
                    "side": pos["side"],
                    "price": pos["price"] if "price" in pos.keys() and pos["price"] is not None else pos["entry_price"],
                    "edge": pos["edge"] if "edge" in pos.keys() else 0.0,
                    "bucket": pos["bucket"],
                    "signal_source": pos["signal_source"] if "signal_source" in pos.keys() else "",
                    "variant": pos["variant"] if "variant" in pos.keys() else "",
                    "lead_hours": pos["lead_hours"] if "lead_hours" in pos.keys() else None,
                    "observed_max_source": pos["observed_max_source"] if "observed_max_source" in pos.keys() else None,
                    "observed_max_age_min": pos["observed_max_age_min"] if "observed_max_age_min" in pos.keys() else None,
                }
                desired_segment = select_tp_segment_for_order(order_metadata) or self._resolve_open_tp_segment(pos)
```

- [ ] **Step 4: Verify refresh test passes**

Run:

```bash
uv run pytest tests/test_position_manager.py::TestD0XgbOpenTpRefresh -q
```

Expected: all tests pass.

## Task 6: Add D0 XGB TP-vs-Hold Recurring Analytics

**Files:**
- Create: `scripts/report_d0_xgb_tp_vs_hold.py`
- Create: `tests/test_d0_xgb_tp_vs_hold_report.py`
- Modify: `scripts/recurring_analytics.py`
- Modify: `tests/test_recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Write report tests**

Create `tests/test_d0_xgb_tp_vs_hold_report.py`:

```python
import sqlite3
from pathlib import Path
from unittest.mock import patch

from scripts.report_d0_xgb_tp_vs_hold import build_report


def test_tp_vs_hold_report_splits_by_side_source_and_segment(tmp_path):
    db_path = tmp_path / "tp_vs_hold.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE v2_orders (
        id INTEGER PRIMARY KEY,
        city TEXT, market_date TEXT, bucket TEXT, side TEXT, price REAL, shares REAL,
        size_usd REAL, edge REAL, signal_source TEXT, variant TEXT, lead_hours INTEGER,
        observed_max_source TEXT, observed_max_age_min REAL, status TEXT, mode TEXT,
        order_action TEXT, created_at TEXT, source_position_id INTEGER, exit_reason TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
        id INTEGER PRIMARY KEY,
        order_id INTEGER, city TEXT, market_date TEXT, bucket TEXT, side TEXT,
        entry_price REAL, shares REAL, cost_basis REAL, exit_strategy TEXT,
        status TEXT, pnl REAL, mode TEXT, created_at TEXT
    )"""
    )
    conn.execute(
        """CREATE TABLE v2_tp_events (
        id INTEGER PRIMARY KEY,
        position_id INTEGER, event_type TEXT, exit_reason TEXT, order_id INTEGER,
        current_price REAL, take_pct REAL, ts TEXT
    )"""
    )
    conn.execute(
        "INSERT INTO v2_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [1, "NYC", "2099-01-01", "≥50", "YES", 0.04, 100, 4, 0.12, "xgb", "xgb_base", 0, "metar", 10, "filled", "live", "BUY", "2099-01-01T10:00:00+00:00", None, None],
    )
    conn.execute(
        "INSERT INTO v2_positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [10, 1, "NYC", "2099-01-01", "≥50", "YES", 0.04, 25, 1, "tp_hold", "open", 8.0, "live", "2099-01-01T10:00:00+00:00"],
    )
    conn.execute(
        "INSERT INTO v2_tp_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [100, 10, "exit_order", "tp_fixed_harvest", 2, 0.12, 0.75, "2099-01-01T11:00:00+00:00"],
    )
    conn.commit()
    conn.close()

    with patch("scripts.report_d0_xgb_tp_vs_hold.get_conn", side_effect=lambda *_args, **_kwargs: sqlite3.connect(db_path)):
        report = build_report(hours=24, mode="live")

    assert report["summary"]["mode"] == "live"
    assert report["summary"]["xgb_d0_buy_count"] == 1
    assert report["summary"]["fixed_tp_exit_count"] == 1
    assert report["groups"][0]["group"] in {"side", "observed_max_source", "exit_strategy", "edge_bucket", "price_tier", "city"}
```

- [ ] **Step 2: Run failing report test**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py -q
```

Expected: fail because the report module does not exist.

- [ ] **Step 3: Implement report**

Create `scripts/report_d0_xgb_tp_vs_hold.py` with:

```python
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from db_router import get_conn
from v2.config import d0_xgb_edge_bucket, d0_xgb_price_tier, normalize_observation_source


def _pf(pnl_values: list[float]) -> float | None:
    gains = sum(v for v in pnl_values if v > 0)
    losses = -sum(v for v in pnl_values if v < 0)
    if losses <= 0:
        return None if gains <= 0 else 999.0
    return gains / losses


def _rows(conn: sqlite3.Connection, *, hours: int, mode: str) -> list[sqlite3.Row]:
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    conn.row_factory = sqlite3.Row
    return conn.execute(
        """SELECT
              o.id AS order_id, o.city, o.market_date, o.bucket, o.side,
              o.price, o.size_usd, o.edge, o.signal_source, o.variant, o.lead_hours,
              o.observed_max_source, o.observed_max_age_min, o.created_at,
              p.id AS position_id, p.exit_strategy, p.status AS position_status,
              COALESCE(p.pnl, 0) AS realized_pnl,
              COUNT(CASE WHEN e.exit_reason = 'tp_fixed_harvest' THEN 1 END) AS fixed_tp_events
           FROM v2_orders o
           LEFT JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
           LEFT JOIN v2_tp_events e ON e.position_id = p.id
           WHERE o.mode = ?
             AND o.order_action = 'BUY'
             AND o.status IN ('filled', 'partial', 'closed')
             AND lower(o.signal_source) = 'xgb'
             AND o.variant = 'xgb_base'
             AND o.lead_hours = 0
             AND o.created_at >= ?
           GROUP BY o.id, p.id
           ORDER BY o.created_at DESC""",
        [mode, since],
    ).fetchall()


def _group_key(row: sqlite3.Row, group: str) -> str:
    if group == "side":
        return str(row["side"] or "unknown")
    if group == "observed_max_source":
        return normalize_observation_source(row["observed_max_source"]) or "unknown"
    if group == "exit_strategy":
        return str(row["exit_strategy"] or "none")
    if group == "edge_bucket":
        return d0_xgb_edge_bucket(row["edge"])
    if group == "price_tier":
        return d0_xgb_price_tier(row["price"]) or "unknown"
    if group == "city":
        return str(row["city"] or "unknown")
    return "unknown"


def build_report(*, hours: int, mode: str) -> dict[str, Any]:
    conn = get_conn("trading")
    try:
        rows = _rows(conn, hours=hours, mode=mode)
    finally:
        conn.close()

    pnl_values = [float(row["realized_pnl"] or 0.0) for row in rows]
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "hours": hours,
        "xgb_d0_buy_count": len(rows),
        "fixed_tp_exit_count": sum(1 for row in rows if int(row["fixed_tp_events"] or 0) > 0),
        "realized_pnl": round(sum(pnl_values), 2),
        "realized_pf": _pf(pnl_values),
        "note": "Hold/no-TP comparison uses realized open-position PnL until settlement; settled hold baseline improves as more rows close.",
    }

    groups = []
    for group in ["side", "observed_max_source", "exit_strategy", "edge_bucket", "price_tier", "city"]:
        buckets: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            buckets.setdefault(_group_key(row, group), []).append(row)
        for value, bucket_rows in sorted(buckets.items()):
            bucket_pnl = [float(row["realized_pnl"] or 0.0) for row in bucket_rows]
            groups.append(
                {
                    "group": group,
                    "value": value,
                    "orders": len(bucket_rows),
                    "fixed_tp_events": sum(1 for row in bucket_rows if int(row["fixed_tp_events"] or 0) > 0),
                    "realized_pnl": round(sum(bucket_pnl), 2),
                    "realized_pf": _pf(bucket_pnl),
                }
            )
    return {"summary": summary, "groups": groups}


def render_markdown(report: dict[str, Any]) -> str:
    lines = ["# D0 XGB TP vs Hold", ""]
    summary = report["summary"]
    lines.append("| Metric | Value |")
    lines.append("|---|---:|")
    for key, value in summary.items():
        lines.append(f"| {key} | {value} |")
    lines.extend(["", "| Group | Value | Orders | Fixed TP Events | Realized PnL | Realized PF |"])
    lines.append("|---|---|---:|---:|---:|---:|")
    for row in report["groups"]:
        lines.append(
            f"| {row['group']} | {row['value']} | {row['orders']} | "
            f"{row['fixed_tp_events']} | {row['realized_pnl']:.2f} | {row['realized_pf']} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--format", default="json", choices=["json", "md"])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    report = build_report(hours=args.hours, mode=args.mode)
    content = json.dumps(report, indent=2, sort_keys=True) if args.format == "json" else render_markdown(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(content, encoding="utf-8")
    else:
        print(content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Register recurring report**

In `scripts/recurring_analytics.py`, add after `d0_xgb_live_24h`:

```python
    RecurringReport(
        name="d0_xgb_tp_vs_hold_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_tp_vs_hold",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose="D0 XGB fixed-harvest TP performance versus no-TP hold baseline by side, source, tier, edge, and city.",
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_tp_vs_hold_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_tp_vs_hold",
                    "--mode",
                    "live",
                    "--hours",
                    "24",
                    "--format",
                    "json",
                ],
                output_format="json",
            ),
        ),
    ),
```

- [ ] **Step 5: Add registry test**

In `tests/test_recurring_analytics.py`, add:

```python
def test_d0_xgb_tp_vs_hold_daily_registered():
    from scripts.recurring_analytics import REPORTS

    report = next(r for r in REPORTS if r.name == "d0_xgb_tp_vs_hold_daily")
    assert report.cadence == "daily"
    assert "scripts.report_d0_xgb_tp_vs_hold" in report.command
    assert report.companion_outputs[0].name == "d0_xgb_tp_vs_hold_daily_json"
```

- [ ] **Step 6: Update recurring analytics docs**

In `docs/RECURRING_ANALYTICS.md`, add this row after D0 XGB live PF-max review:

```markdown
| Daily | D0 XGB TP vs hold | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily` | `reports/recurring/daily/d0_xgb_tp_vs_hold_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_tp_vs_hold_daily_json/` | Compare fixed-harvest TP against no-TP hold baseline by side, source, city, edge bucket, and tier; action if fixed TP PF < hold PF for 2 clean days or if NWS/Open-Meteo live TP events appear |
```

In `docs/OPS_COMMANDS.md`, add `d0_xgb_tp_vs_hold_daily` to the `/edge-analysis` or D0 XGB review command bundle.

- [ ] **Step 7: Verify report and registry tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_tp_vs_hold_report.py tests/test_recurring_analytics.py -q
```

Expected: all tests pass.

## Task 7: Regression, Smoke, And E2E Checks

**Files:**
- No code file changes unless tests expose a defect.

- [ ] **Step 1: Run targeted regression**

Run:

```bash
uv run pytest \
  tests/test_tp_policy.py \
  tests/test_position_manager.py \
  tests/test_exit_monitor_fallback.py \
  tests/test_oms.py \
  tests/test_d0_xgb_tp_vs_hold_report.py \
  tests/test_recurring_analytics.py \
  -q
```

Expected: all tests pass.

- [ ] **Step 2: Run D0 XGB recurring smoke**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily --stamp smoke_d0_xgb_tp
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h --stamp smoke_d0_xgb_live
uv run python -m scripts.run_recurring_analytics --name d0_xgb_timestamp_alignment_daily --stamp smoke_d0_xgb_alignment
```

Expected: each command prints `OK` and writes under `reports/recurring/`.

- [ ] **Step 3: Run operations validation**

Run:

```bash
uv run python -m scripts.validate_v1_v2 --json
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.post_restart_gate --json
```

Expected: no new TP policy violations, no duplicate active SELLs for the same source position, and no live Open-Meteo/NWS NO fixed TP events.

- [ ] **Step 4: Run full regression if targeted suite is clean**

Run:

```bash
uv run pytest -q
```

Expected: all tests pass or only pre-existing unrelated failures are recorded with exact test names and reason.

## Task 8: Deployment Handoff

**Files:**
- No planned code changes in this task.

- [ ] **Step 1: Commit implementation branch**

Run:

```bash
git status --short
git add v2/tp_policy.py v2/position_manager.py v2/config.py scripts/report_d0_xgb_tp_vs_hold.py scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_tp_policy.py tests/test_position_manager.py tests/test_d0_xgb_tp_vs_hold_report.py tests/test_recurring_analytics.py
git commit -m "feat: add d0 xgb fixed tp harvest"
```

Expected: commit succeeds.

- [ ] **Step 2: Merge to main using the repo's normal branch workflow**

Run:

```bash
git checkout main
git pull --ff-only
git merge --ff-only <implementation-branch>
git push
```

Expected: main contains the new commit and push succeeds.

- [ ] **Step 3: Restart v2 and verify one process**

Use `docs/OPS_COMMANDS.md` post-restart commands. Then run:

```bash
pgrep -af "v2.main"
uv run python -m scripts.post_restart_gate --json
uv run python -m scripts.validate_v2_execution --hours 2
uv run python -m scripts.run_recurring_analytics --name d0_xgb_tp_vs_hold_daily --stamp post_restart_d0_xgb_tp
```

Expected: exactly one v2 process, clean post-restart gate, no duplicate active fixed TP SELLs, and the report runs.

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Source priority, YES TP, NO TP, NWS/Open-Meteo shadow posture, fixed-vs-hold analytics, recurring docs, tests, and restart checks are covered |
| Placeholder scan | No placeholder markers, no vague "add tests", no hidden implementation step without a command or code snippet |
| Type consistency | Segment names are consistent: `d0_xgb_yes_lotto_fixed_tp`, `d0_xgb_no_fixed_tp`, and `tp_fixed_harvest` |
| Analytics separation | New report is named `d0_xgb_tp_vs_hold_daily`, separate from existing D0 XGB live PF and timestamp/source reports |
