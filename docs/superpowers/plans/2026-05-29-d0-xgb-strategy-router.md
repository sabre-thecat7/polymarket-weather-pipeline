# D0 XGB Strategy Router Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a live D0 XGB strategy router that preserves D0 XGB volume while labeling and reducing size on weak or high-drawdown slices.

**Architecture:** Add a pure router module that returns deterministic labels and size multipliers from existing D0 XGB signal metadata plus live exposure context. Integrate it into OMS after existing D0 XGB source/freshness gates and before final order sizing, then persist router metadata and report performance by router label.

**Tech Stack:** Python 3.14, SQLite `trading.db`, existing V2 OMS, existing D0 source gate, pytest, existing recurring analytics runner.

---

## File Structure

| File | Responsibility |
|---|---|
| `v2/d0_xgb_strategy_router.py` | Pure strategy router: classify D0 XGB context into label, reasons, size multiplier, max position override, and router version. No DB and no network. |
| `v2/config.py` | Router feature flag, router version, size multipliers, drawdown thresholds, and label constants. |
| `v2/oms.py` | Load live exposure context, call router, apply size multiplier, persist router metadata to `v2_orders`, and carry metadata through D0 XGB replacement orders. |
| `scripts/report_d0_xgb_strategy_router.py` | Daily report for realized and MTM PF/PnL by router label, side, source, edge bucket, price tier, local hour, hours-to-peak, city, and TP state. |
| `scripts/recurring_analytics.py` | Register `d0_xgb_strategy_router_daily` with markdown and JSON outputs. |
| `docs/RECURRING_ANALYTICS.md` | Document the new recurring report and decision use. |
| `docs/OPS_COMMANDS.md` | Add the router report to operator review flow. |
| `tests/test_d0_xgb_strategy_router.py` | Unit tests for router labels and multipliers. |
| `tests/test_oms.py` | OMS schema, persistence, and size adjustment tests. |
| `tests/test_d0_xgb_strategy_router_report.py` | SQLite-backed report tests. |
| `tests/test_recurring_analytics.py` | Registration tests for recurring analytics. |

---

### Task 1: Add Router Config

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_v2_config.py`

- [ ] **Step 1: Add config tests**

Add these tests to `tests/test_v2_config.py`:

```python
import importlib

import v2.config as v2cfg


def test_d0_xgb_strategy_router_defaults(monkeypatch):
    for name in (
        "V2_D0_XGB_STRATEGY_ROUTER_ENABLED",
        "V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER",
        "V2_D0_XGB_YES_LOTTO_MULTIPLIER",
        "V2_D0_XGB_SHORT_PEAK_MULTIPLIER",
        "V2_D0_XGB_LOCAL_NOON_MULTIPLIER",
        "V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER",
        "V2_D0_XGB_IEM_MULTIPLIER",
        "V2_D0_XGB_CITY_DRAWDOWN_USD",
        "V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT",
    ):
        monkeypatch.delenv(name, raising=False)

    cfg = importlib.reload(v2cfg)

    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_ENABLED is True
    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_VERSION == "v1_2026_05_29"
    assert cfg.V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER == 0.25
    assert cfg.V2_D0_XGB_YES_LOTTO_MULTIPLIER == 0.50
    assert cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER == 0.50
    assert cfg.V2_D0_XGB_LOCAL_NOON_MULTIPLIER == 0.50
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER == 0.25
    assert cfg.V2_D0_XGB_IEM_MULTIPLIER == 0.50
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_USD == -40.0
    assert cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT == 2


def test_d0_xgb_strategy_router_env_overrides(monkeypatch):
    monkeypatch.setenv("V2_D0_XGB_STRATEGY_ROUTER_ENABLED", "0")
    monkeypatch.setenv("V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER", "0.40")
    monkeypatch.setenv("V2_D0_XGB_CITY_DRAWDOWN_USD", "-25")

    cfg = importlib.reload(v2cfg)

    assert cfg.V2_D0_XGB_STRATEGY_ROUTER_ENABLED is False
    assert cfg.V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER == 0.40
    assert cfg.V2_D0_XGB_CITY_DRAWDOWN_USD == -25.0
```

- [ ] **Step 2: Run the config tests and verify they fail**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_d0_xgb_strategy_router_defaults tests/test_v2_config.py::test_d0_xgb_strategy_router_env_overrides -q
```

Expected: FAIL because the config constants do not exist.

- [ ] **Step 3: Add config constants**

Add this block in `v2/config.py` near the existing D0 XGB constants:

```python
V2_D0_XGB_STRATEGY_ROUTER_ENABLED = _env_bool(
    "V2_D0_XGB_STRATEGY_ROUTER_ENABLED",
    True,
)
V2_D0_XGB_STRATEGY_ROUTER_VERSION = os.environ.get(
    "V2_D0_XGB_STRATEGY_ROUTER_VERSION",
    "v1_2026_05_29",
)
V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER",
    0.25,
)
V2_D0_XGB_YES_LOTTO_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_YES_LOTTO_MULTIPLIER",
    0.50,
)
V2_D0_XGB_SHORT_PEAK_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_SHORT_PEAK_MULTIPLIER",
    0.50,
)
V2_D0_XGB_LOCAL_NOON_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_LOCAL_NOON_MULTIPLIER",
    0.50,
)
V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER",
    0.25,
)
V2_D0_XGB_IEM_MULTIPLIER = _env_float_strict(
    "V2_D0_XGB_IEM_MULTIPLIER",
    0.50,
)
V2_D0_XGB_CITY_DRAWDOWN_USD = _env_float(
    "V2_D0_XGB_CITY_DRAWDOWN_USD",
    -40.0,
)
V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT = _env_int_strict(
    "V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT",
    2,
)
```

- [ ] **Step 4: Run the config tests and verify they pass**

Run:

```bash
uv run pytest tests/test_v2_config.py::test_d0_xgb_strategy_router_defaults tests/test_v2_config.py::test_d0_xgb_strategy_router_env_overrides -q
```

Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "feat: add d0 xgb strategy router config"
```

---

### Task 2: Add Pure D0 XGB Strategy Router

**Files:**
- Create: `v2/d0_xgb_strategy_router.py`
- Test: `tests/test_d0_xgb_strategy_router.py`

- [ ] **Step 1: Write router unit tests**

Create `tests/test_d0_xgb_strategy_router.py`:

```python
from v2.d0_xgb_strategy_router import (
    D0XGBStrategyContext,
    classify_d0_xgb_strategy,
)


def _ctx(**overrides):
    base = {
        "side": "NO",
        "price": 0.72,
        "edge": -0.18,
        "price_tier": "expensive",
        "edge_bucket": "15%+",
        "local_hour": 14,
        "hours_to_peak": 8.0,
        "observed_max_source": "metar",
        "city_date_open_mtm": 0.0,
        "city_date_near_zero_open_count": 0,
        "router_enabled": True,
    }
    base.update(overrides)
    return D0XGBStrategyContext(**base)


def test_no_standard_preserves_full_size():
    decision = classify_d0_xgb_strategy(_ctx())

    assert decision.label == "d0_xgb_no_standard"
    assert decision.size_multiplier == 1.0
    assert decision.router_version == "v1_2026_05_29"
    assert "no_standard" in decision.reasons


def test_short_peak_no_is_defensive():
    decision = classify_d0_xgb_strategy(_ctx(hours_to_peak=3.0))

    assert decision.label == "d0_xgb_no_short_peak_defensive"
    assert decision.size_multiplier == 0.50
    assert "hours_to_peak<=4.0" in decision.reasons


def test_local_noon_no_is_defensive():
    decision = classify_d0_xgb_strategy(_ctx(local_hour=12))

    assert decision.label == "d0_xgb_no_local_noon_defensive"
    assert decision.size_multiplier == 0.50
    assert "local_hour_10_13" in decision.reasons


def test_yes_lotto_is_small_convex():
    decision = classify_d0_xgb_strategy(
        _ctx(side="YES", price=0.08, price_tier="lotto", edge=0.16)
    )

    assert decision.label == "d0_xgb_yes_lotto_convex_small"
    assert decision.size_multiplier == 0.50
    assert "yes_lotto" in decision.reasons


def test_yes_non_lotto_is_min_defensive():
    decision = classify_d0_xgb_strategy(
        _ctx(side="YES", price=0.24, price_tier="core", edge=0.13)
    )

    assert decision.label == "d0_xgb_yes_defensive_min"
    assert decision.size_multiplier == 0.25
    assert "yes_defensive" in decision.reasons


def test_city_drawdown_uses_lowest_multiplier():
    decision = classify_d0_xgb_strategy(
        _ctx(side="YES", price=0.07, price_tier="lotto", city_date_open_mtm=-45.0)
    )

    assert decision.label == "d0_xgb_city_drawdown_defensive"
    assert decision.size_multiplier == 0.25
    assert "city_date_open_mtm<=-40.0" in decision.reasons


def test_near_zero_cluster_uses_city_drawdown_label():
    decision = classify_d0_xgb_strategy(_ctx(city_date_near_zero_open_count=2))

    assert decision.label == "d0_xgb_city_drawdown_defensive"
    assert decision.size_multiplier == 0.25
    assert "near_zero_open_count>=2" in decision.reasons


def test_iem_source_gets_defensive_multiplier():
    decision = classify_d0_xgb_strategy(_ctx(observed_max_source="iem_asos"))

    assert decision.label == "d0_xgb_iem_defensive"
    assert decision.size_multiplier == 0.50
    assert "source_iem_asos" in decision.reasons


def test_router_disabled_still_labels_without_size_change():
    decision = classify_d0_xgb_strategy(_ctx(router_enabled=False, hours_to_peak=2.0))

    assert decision.label == "d0_xgb_router_disabled"
    assert decision.size_multiplier == 1.0
    assert "router_disabled" in decision.reasons
```

- [ ] **Step 2: Run the router tests and verify they fail**

Run:

```bash
uv run pytest tests/test_d0_xgb_strategy_router.py -q
```

Expected: FAIL because `v2.d0_xgb_strategy_router` does not exist.

- [ ] **Step 3: Implement the router module**

Create `v2/d0_xgb_strategy_router.py`:

```python
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from v2 import config as v2cfg


def _safe_float(value: Any, default: float | None = None) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _safe_int(value: Any, default: int | None = None) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class D0XGBStrategyContext:
    side: str
    price: float | None
    edge: float | None
    price_tier: str | None
    edge_bucket: str | None
    local_hour: int | None
    hours_to_peak: float | None
    observed_max_source: str | None
    city_date_open_mtm: float = 0.0
    city_date_near_zero_open_count: int = 0
    router_enabled: bool = True


@dataclass(frozen=True)
class D0XGBStrategyDecision:
    label: str
    reasons: tuple[str, ...]
    size_multiplier: float
    max_position_usd: float | None
    router_version: str


def _price_tier(price: float | None, supplied: str | None) -> str:
    if supplied:
        return str(supplied).strip().lower()
    value = _safe_float(price, 0.0) or 0.0
    if value < 0.10:
        return "lotto"
    if value < 0.50:
        return "core"
    if value < 0.70:
        return "mid"
    if value < 0.85:
        return "expensive"
    return "very_expensive"


def classify_d0_xgb_strategy(ctx: D0XGBStrategyContext) -> D0XGBStrategyDecision:
    if not ctx.router_enabled:
        return D0XGBStrategyDecision(
            label="d0_xgb_router_disabled",
            reasons=("router_disabled",),
            size_multiplier=1.0,
            max_position_usd=None,
            router_version=v2cfg.V2_D0_XGB_STRATEGY_ROUTER_VERSION,
        )

    side = str(ctx.side or "").upper()
    source = str(ctx.observed_max_source or "").strip().lower()
    tier = _price_tier(ctx.price, ctx.price_tier)
    local_hour = _safe_int(ctx.local_hour)
    hours_to_peak = _safe_float(ctx.hours_to_peak)
    open_mtm = _safe_float(ctx.city_date_open_mtm, 0.0) or 0.0
    near_zero_count = _safe_int(ctx.city_date_near_zero_open_count, 0) or 0

    candidates: list[tuple[str, float, str]] = []

    if open_mtm <= v2cfg.V2_D0_XGB_CITY_DRAWDOWN_USD:
        candidates.append(
            (
                "d0_xgb_city_drawdown_defensive",
                v2cfg.V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER,
                f"city_date_open_mtm<={v2cfg.V2_D0_XGB_CITY_DRAWDOWN_USD}",
            )
        )
    if near_zero_count >= v2cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT:
        candidates.append(
            (
                "d0_xgb_city_drawdown_defensive",
                v2cfg.V2_D0_XGB_CITY_DRAWDOWN_MULTIPLIER,
                f"near_zero_open_count>={v2cfg.V2_D0_XGB_NEAR_ZERO_OPEN_COUNT_LIMIT}",
            )
        )
    if source == "iem_asos":
        candidates.append(
            ("d0_xgb_iem_defensive", v2cfg.V2_D0_XGB_IEM_MULTIPLIER, "source_iem_asos")
        )
    if side == "YES" and tier == "lotto":
        candidates.append(
            (
                "d0_xgb_yes_lotto_convex_small",
                v2cfg.V2_D0_XGB_YES_LOTTO_MULTIPLIER,
                "yes_lotto",
            )
        )
    elif side == "YES":
        candidates.append(
            (
                "d0_xgb_yes_defensive_min",
                v2cfg.V2_D0_XGB_YES_DEFENSIVE_MULTIPLIER,
                "yes_defensive",
            )
        )
    if side == "NO" and hours_to_peak is not None and hours_to_peak <= 4.0:
        candidates.append(
            (
                "d0_xgb_no_short_peak_defensive",
                v2cfg.V2_D0_XGB_SHORT_PEAK_MULTIPLIER,
                "hours_to_peak<=4.0",
            )
        )
    if side == "NO" and local_hour is not None and 10 <= local_hour <= 13:
        candidates.append(
            (
                "d0_xgb_no_local_noon_defensive",
                v2cfg.V2_D0_XGB_LOCAL_NOON_MULTIPLIER,
                "local_hour_10_13",
            )
        )
    if side == "NO" and not candidates:
        candidates.append(("d0_xgb_no_standard", 1.0, "no_standard"))
    if not candidates:
        candidates.append(("d0_xgb_default_standard", 1.0, "default_standard"))

    label, multiplier, _reason = min(candidates, key=lambda item: item[1])
    reasons = tuple(reason for _label, _multiplier, reason in candidates)

    return D0XGBStrategyDecision(
        label=label,
        reasons=reasons,
        size_multiplier=round(float(multiplier), 4),
        max_position_usd=None,
        router_version=v2cfg.V2_D0_XGB_STRATEGY_ROUTER_VERSION,
    )
```

- [ ] **Step 4: Run the router tests and verify they pass**

Run:

```bash
uv run pytest tests/test_d0_xgb_strategy_router.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit Task 2**

```bash
git add v2/d0_xgb_strategy_router.py tests/test_d0_xgb_strategy_router.py
git commit -m "feat: add d0 xgb strategy router"
```

---

### Task 3: Persist Router Metadata In Orders

**Files:**
- Modify: `v2/oms.py`
- Test: `tests/test_oms.py`

- [ ] **Step 1: Add schema/persistence test**

Add this test to `tests/test_oms.py`:

```python
def test_oms_schema_adds_d0_xgb_strategy_router_metadata(monkeypatch):
    oms = OMS(mode="dry")
    oms._ensure_tables()

    conn = get_conn("trading")
    columns = {row[1]: row[2] for row in conn.execute("PRAGMA table_info(v2_orders)").fetchall()}

    assert columns["d0_xgb_strategy_label"] == "TEXT"
    assert columns["d0_xgb_strategy_reasons"] == "TEXT"
    assert columns["d0_xgb_size_multiplier"] == "REAL"
    assert columns["d0_xgb_max_position_usd"] == "REAL"
    assert columns["d0_xgb_router_version"] == "TEXT"
    assert columns["d0_xgb_pre_router_size_usd"] == "REAL"
    assert columns["d0_xgb_post_router_size_usd"] == "REAL"
```

- [ ] **Step 2: Run the schema test and verify it fails**

Run:

```bash
uv run pytest tests/test_oms.py::test_oms_schema_adds_d0_xgb_strategy_router_metadata -q
```

Expected: FAIL because the columns do not exist.

- [ ] **Step 3: Add columns to the base schema**

In `_CREATE_V2_ORDERS` inside `v2/oms.py`, add these columns after `wallet_pattern_pf REAL,`:

```python
    d0_xgb_strategy_label TEXT,
    d0_xgb_strategy_reasons TEXT,
    d0_xgb_size_multiplier REAL,
    d0_xgb_max_position_usd REAL,
    d0_xgb_router_version TEXT,
    d0_xgb_pre_router_size_usd REAL,
    d0_xgb_post_router_size_usd REAL,
```

- [ ] **Step 4: Add idempotent migrations**

In `OMS._ensure_tables`, add these tuples to the existing optional `v2_orders` migration loop:

```python
                ("d0_xgb_strategy_label", "TEXT"),
                ("d0_xgb_strategy_reasons", "TEXT"),
                ("d0_xgb_size_multiplier", "REAL"),
                ("d0_xgb_max_position_usd", "REAL"),
                ("d0_xgb_router_version", "TEXT"),
                ("d0_xgb_pre_router_size_usd", "REAL"),
                ("d0_xgb_post_router_size_usd", "REAL"),
```

- [ ] **Step 5: Extend order insert columns and values**

In `OMS._insert_order`, add these columns after `wallet_pattern_sample_count, wallet_pattern_pf,`:

```python
                 d0_xgb_strategy_label, d0_xgb_strategy_reasons,
                 d0_xgb_size_multiplier, d0_xgb_max_position_usd,
                 d0_xgb_router_version, d0_xgb_pre_router_size_usd,
                 d0_xgb_post_router_size_usd,
```

Add seven matching `?` SQL parameter markers before `created_at, updated_at`.

Add these values after `order.get("wallet_pattern_pf"),`:

```python
                    order.get("d0_xgb_strategy_label"),
                    order.get("d0_xgb_strategy_reasons"),
                    order.get("d0_xgb_size_multiplier"),
                    order.get("d0_xgb_max_position_usd"),
                    order.get("d0_xgb_router_version"),
                    order.get("d0_xgb_pre_router_size_usd"),
                    order.get("d0_xgb_post_router_size_usd"),
```

- [ ] **Step 6: Run schema and OMS tests**

Run:

```bash
uv run pytest tests/test_oms.py::test_oms_schema_adds_d0_xgb_strategy_router_metadata -q
```

Expected: PASS.

- [ ] **Step 7: Commit Task 3**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: persist d0 xgb strategy router metadata"
```

---

### Task 4: Integrate Router Into OMS Sizing

**Files:**
- Modify: `v2/oms.py`
- Test: `tests/test_oms.py`

- [ ] **Step 1: Add OMS integration test**

Add this test to `tests/test_oms.py`:

```python
@pytest.mark.asyncio
async def test_d0_xgb_strategy_router_reduces_size_and_persists_metadata(monkeypatch):
    oms = OMS(mode="live")
    oms._ensure_tables()

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_STRATEGY_ROUTER_ENABLED", True, raising=False)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_SHORT_PEAK_MULTIPLIER", 0.50, raising=False)
    monkeypatch.setattr(oms, "_live_order_placement_enabled", lambda: False)
    monkeypatch.setattr(oms, "_is_trade_enabled", lambda city: (True, None))
    monkeypatch.setattr(oms, "_is_duplicate", lambda signal: False)
    monkeypatch.setattr(oms, "_d0_xgb_signal_matches_current_local_date", lambda signal: True)
    monkeypatch.setattr(
        v2cfg,
        "live_d0_xgb_observed_source_reject_reason",
        lambda source, age: None,
        raising=False,
    )

    signal = {
        "signal_id": 901,
        "city": "Madrid",
        "market_date": "2026-05-29",
        "bucket": "33C",
        "side": "NO",
        "price": 0.72,
        "size_usd": 40.0,
        "edge": -0.18,
        "signal_source": "xgb",
        "model_variant": "xgb_base",
        "lead_hours": 0,
        "local_hour": 12,
        "hours_to_peak": 3.0,
        "condition_id": "cond",
        "clob_token_id": "token",
        "observed_max_source": "metar",
        "observed_max_age_min": 5.0,
    }

    await oms.on_signal(signal)

    conn = get_conn("trading")
    row = conn.execute(
        """
        SELECT size_usd, d0_xgb_strategy_label, d0_xgb_strategy_reasons,
               d0_xgb_size_multiplier, d0_xgb_router_version,
               d0_xgb_pre_router_size_usd, d0_xgb_post_router_size_usd
        FROM v2_orders
        WHERE signal_id = ?
        """,
        [901],
    ).fetchone()

    assert row is not None
    assert row["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
    assert row["d0_xgb_size_multiplier"] == 0.50
    assert row["d0_xgb_pre_router_size_usd"] == 40.0
    assert row["d0_xgb_post_router_size_usd"] == 20.0
```

- [ ] **Step 2: Run the integration test and verify it fails**

Run:

```bash
uv run pytest tests/test_oms.py::test_d0_xgb_strategy_router_reduces_size_and_persists_metadata -q
```

Expected: FAIL because OMS does not call the router.

- [ ] **Step 3: Import router utilities**

Near the top of `v2/oms.py`, add:

```python
from v2.d0_xgb_strategy_router import (
    D0XGBStrategyContext,
    classify_d0_xgb_strategy,
)
```

- [ ] **Step 4: Add context loader helpers**

Add these methods inside `OMS` before `on_signal`:

```python
    def _d0_xgb_price_tier(self, price: float | None) -> str:
        try:
            value = float(price or 0.0)
        except (TypeError, ValueError):
            return "unknown"
        if value < 0.10:
            return "lotto"
        if value < 0.50:
            return "core"
        if value < 0.70:
            return "mid"
        if value < 0.85:
            return "expensive"
        return "very_expensive"

    def _d0_xgb_edge_bucket(self, edge: float | None) -> str:
        try:
            value = abs(float(edge or 0.0))
        except (TypeError, ValueError):
            return "unknown"
        if value < 0.05:
            return "0-5%"
        if value < 0.10:
            return "5-10%"
        if value < 0.15:
            return "10-15%"
        return "15%+"

    def _d0_xgb_city_date_open_context(self, signal: dict) -> dict:
        conn = None
        try:
            conn = get_conn("trading")
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN p.status = 'open'
                        THEN COALESCE(p.current_value, 0) - COALESCE(p.cost_basis, 0)
                        ELSE 0 END), 0) AS open_mtm,
                    COALESCE(SUM(CASE WHEN p.status = 'open'
                         AND COALESCE(p.current_value, 0) <= COALESCE(p.cost_basis, 0) * 0.10
                        THEN 1 ELSE 0 END), 0) AS near_zero_open_count
                FROM v2_positions p
                JOIN v2_orders o ON o.id = p.order_id
                WHERE p.mode = ?
                  AND p.city = ?
                  AND p.market_date = ?
                  AND COALESCE(o.order_action, 'BUY') = 'BUY'
                  AND o.signal_source = 'xgb'
                  AND o.lead_hours = 0
                """,
                [self.mode, signal.get("city"), signal.get("market_date")],
            ).fetchone()
            return {
                "city_date_open_mtm": float(row["open_mtm"] or 0.0) if row else 0.0,
                "city_date_near_zero_open_count": int(row["near_zero_open_count"] or 0)
                if row
                else 0,
            }
        except Exception:
            log.exception("D0 XGB strategy router context lookup failed")
            return {"city_date_open_mtm": 0.0, "city_date_near_zero_open_count": 0}
        finally:
            if conn is not None:
                conn.close()
```

- [ ] **Step 5: Add router application helper**

Add this method inside `OMS`:

```python
    def _apply_d0_xgb_strategy_router(self, signal: dict, size: float) -> tuple[float, dict]:
        if self.mode != "live" or not self._is_d0_xgb_running_max_signal(signal):
            return size, {}

        exposure_context = self._d0_xgb_city_date_open_context(signal)
        decision = classify_d0_xgb_strategy(
            D0XGBStrategyContext(
                side=str(signal.get("side") or ""),
                price=signal.get("price"),
                edge=signal.get("edge"),
                price_tier=signal.get("price_tier")
                or self._d0_xgb_price_tier(signal.get("price")),
                edge_bucket=signal.get("edge_bucket")
                or self._d0_xgb_edge_bucket(signal.get("edge")),
                local_hour=signal.get("local_hour"),
                hours_to_peak=signal.get("hours_to_peak"),
                observed_max_source=signal.get("observed_max_source"),
                city_date_open_mtm=exposure_context["city_date_open_mtm"],
                city_date_near_zero_open_count=exposure_context["city_date_near_zero_open_count"],
                router_enabled=v2cfg.V2_D0_XGB_STRATEGY_ROUTER_ENABLED,
            )
        )
        pre_router_size = round(float(size or 0.0), 2)
        post_router_size = round(pre_router_size * decision.size_multiplier, 2)
        metadata = {
            "d0_xgb_strategy_label": decision.label,
            "d0_xgb_strategy_reasons": ",".join(decision.reasons),
            "d0_xgb_size_multiplier": decision.size_multiplier,
            "d0_xgb_max_position_usd": decision.max_position_usd,
            "d0_xgb_router_version": decision.router_version,
            "d0_xgb_pre_router_size_usd": pre_router_size,
            "d0_xgb_post_router_size_usd": post_router_size,
        }
        signal.update(metadata)
        return post_router_size, metadata
```

- [ ] **Step 6: Call the router after D0 XGB live sizing controls**

In `OMS.on_signal`, after:

```python
        size = self._apply_d0_xgb_live_sizing_controls(signal, size)
```

add:

```python
        router_metadata = {}
        size, router_metadata = self._apply_d0_xgb_strategy_router(signal, size)
```

When building the `order` dict, add:

```python
            "d0_xgb_strategy_label": signal.get("d0_xgb_strategy_label"),
            "d0_xgb_strategy_reasons": signal.get("d0_xgb_strategy_reasons"),
            "d0_xgb_size_multiplier": signal.get("d0_xgb_size_multiplier"),
            "d0_xgb_max_position_usd": signal.get("d0_xgb_max_position_usd"),
            "d0_xgb_router_version": signal.get("d0_xgb_router_version"),
            "d0_xgb_pre_router_size_usd": signal.get("d0_xgb_pre_router_size_usd"),
            "d0_xgb_post_router_size_usd": signal.get("d0_xgb_post_router_size_usd"),
```

- [ ] **Step 7: Run OMS integration tests**

Run:

```bash
uv run pytest tests/test_oms.py::test_d0_xgb_strategy_router_reduces_size_and_persists_metadata tests/test_oms.py::test_oms_schema_adds_d0_xgb_strategy_router_metadata -q
```

Expected: PASS.

- [ ] **Step 8: Commit Task 4**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: apply d0 xgb strategy router sizing"
```

---

### Task 5: Carry Router Metadata Through D0 XGB Replacements

**Files:**
- Modify: `v2/oms.py`
- Test: `tests/test_oms.py`

- [ ] **Step 1: Add replacement metadata test**

Add this test to `tests/test_oms.py`:

```python
def test_d0_xgb_replacement_signal_carries_strategy_router_metadata():
    oms = OMS(mode="live")
    order = {
        "id": 44,
        "signal_id": 1001,
        "model_variant": "xgb_base",
        "city": "London",
        "market_date": "2026-05-29",
        "bucket": "27C",
        "side": "NO",
        "lead_hours": 0,
        "condition_id": "cond",
        "clob_token_id": "token",
        "observed_max_source": "metar",
        "observed_max_age_min": 5.0,
        "d0_xgb_strategy_label": "d0_xgb_no_short_peak_defensive",
        "d0_xgb_strategy_reasons": "hours_to_peak<=4.0",
        "d0_xgb_size_multiplier": 0.5,
        "d0_xgb_router_version": "v1_2026_05_29",
    }

    replacement = oms._build_d0_xgb_replacement_signal(
        order=order,
        current_edge=-0.16,
        model_prob=0.23,
        next_price=0.74,
        remaining_usd=12.0,
        execution_stage=v2cfg.V2_D0_XGB_STAGE_IMPROVE,
    )

    assert replacement["d0_xgb_strategy_label"] == "d0_xgb_no_short_peak_defensive"
    assert replacement["d0_xgb_strategy_reasons"] == "hours_to_peak<=4.0"
    assert replacement["d0_xgb_size_multiplier"] == 0.5
    assert replacement["d0_xgb_router_version"] == "v1_2026_05_29"
```

- [ ] **Step 2: Run the replacement test and verify it fails**

Run:

```bash
uv run pytest tests/test_oms.py::test_d0_xgb_replacement_signal_carries_strategy_router_metadata -q
```

Expected: FAIL because replacement signals do not carry the router metadata.

- [ ] **Step 3: Copy router metadata into replacement signal**

In `OMS._build_d0_xgb_replacement_signal`, add these keys to `replacement`:

```python
            "d0_xgb_strategy_label": order.get("d0_xgb_strategy_label"),
            "d0_xgb_strategy_reasons": order.get("d0_xgb_strategy_reasons"),
            "d0_xgb_size_multiplier": order.get("d0_xgb_size_multiplier"),
            "d0_xgb_max_position_usd": order.get("d0_xgb_max_position_usd"),
            "d0_xgb_router_version": order.get("d0_xgb_router_version"),
            "d0_xgb_pre_router_size_usd": order.get("d0_xgb_pre_router_size_usd"),
            "d0_xgb_post_router_size_usd": order.get("d0_xgb_post_router_size_usd"),
```

- [ ] **Step 4: Select router metadata in D0 XGB revalidation queries**

Where D0 XGB revalidation selects `observed_max_source, observed_max_age_min, order_hash`, add these selected columns:

```sql
                          d0_xgb_strategy_label, d0_xgb_strategy_reasons,
                          d0_xgb_size_multiplier, d0_xgb_max_position_usd,
                          d0_xgb_router_version, d0_xgb_pre_router_size_usd,
                          d0_xgb_post_router_size_usd,
```

Update row-to-dict indexes or row factory access so `order.get("d0_xgb_strategy_label")` works in `_build_d0_xgb_replacement_signal`.

- [ ] **Step 5: Run replacement tests**

Run:

```bash
uv run pytest tests/test_oms.py::test_d0_xgb_replacement_signal_carries_strategy_router_metadata -q
```

Expected: PASS.

- [ ] **Step 6: Commit Task 5**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: carry d0 xgb router metadata through reprices"
```

---

### Task 6: Add Strategy Router Analytics Report

**Files:**
- Create: `scripts/report_d0_xgb_strategy_router.py`
- Test: `tests/test_d0_xgb_strategy_router_report.py`

- [ ] **Step 1: Write report tests**

Create `tests/test_d0_xgb_strategy_router_report.py`:

```python
import sqlite3
from datetime import datetime, timezone

from scripts.report_d0_xgb_strategy_router import build_report_from_conn


def _setup(conn: sqlite3.Connection):
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            mode TEXT,
            order_action TEXT,
            signal_source TEXT,
            model_variant TEXT,
            lead_hours INTEGER,
            side TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            price REAL,
            edge REAL,
            observed_max_source TEXT,
            observed_max_age_min REAL,
            d0_xgb_strategy_label TEXT,
            d0_xgb_strategy_reasons TEXT,
            d0_xgb_size_multiplier REAL,
            d0_xgb_router_version TEXT
        );
        CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            created_at TEXT,
            mode TEXT,
            status TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            entry_price REAL,
            current_price REAL,
            shares REAL,
            cost_basis REAL,
            current_value REAL,
            pnl REAL,
            exit_strategy TEXT
        );
        """
    )


def test_report_groups_realized_and_mtm_by_router_label():
    conn = sqlite3.connect(":memory:")
    _setup(conn)
    now = "2026-05-29T19:00:00+00:00"
    rows = [
        (1, "d0_xgb_no_standard", "NO", "Madrid", "metar", 0.72, -0.18, "closed", 10.0, 15.0, 5.0),
        (2, "d0_xgb_no_standard", "NO", "Madrid", "metar", 0.70, -0.16, "closed", 10.0, 6.0, -4.0),
        (3, "d0_xgb_yes_defensive_min", "YES", "Ankara", "metar", 0.08, 0.18, "open", 10.0, 1.0, None),
    ]
    for order_id, label, side, city, source, price, edge, status, cost, value, pnl in rows:
        conn.execute(
            """
            INSERT INTO v2_orders (
                id, created_at, mode, order_action, signal_source, model_variant,
                lead_hours, side, city, market_date, bucket, price, edge,
                observed_max_source, observed_max_age_min, d0_xgb_strategy_label,
                d0_xgb_size_multiplier, d0_xgb_router_version
            ) VALUES (?, ?, 'live', 'BUY', 'xgb', 'xgb_base', 0, ?, ?, '2026-05-29',
                      '33C', ?, ?, ?, 5.0, ?, 1.0, 'v1_2026_05_29')
            """,
            [order_id, now, side, city, price, edge, source, label],
        )
        conn.execute(
            """
            INSERT INTO v2_positions (
                id, order_id, created_at, mode, status, city, market_date, bucket,
                side, entry_price, current_price, shares, cost_basis, current_value,
                pnl, exit_strategy
            ) VALUES (?, ?, ?, 'live', ?, ?, '2026-05-29', '33C', ?, ?, ?, 10, ?, ?, ?, 'd0_xgb_no_fixed_tp')
            """,
            [order_id, order_id, now, status, city, side, price, price, cost, value, pnl],
        )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=48, now=now)

    assert report["summary"]["orders"] == 3
    assert report["summary"]["realized_pf"] == 1.25
    assert report["summary"]["mtm_pf"] == 0.5
    by_label = {row["value"]: row for row in report["by_strategy_label"]}
    assert by_label["d0_xgb_no_standard"]["closed_pnl"] == 1.0
    assert by_label["d0_xgb_yes_defensive_min"]["open_mtm"] == -9.0
```

- [ ] **Step 2: Run the report test and verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_strategy_router_report.py -q
```

Expected: FAIL because the report script does not exist.

- [ ] **Step 3: Implement report script**

Create `scripts/report_d0_xgb_strategy_router.py` with these functions and CLI:

```python
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from db_router import get_conn  # noqa: E402

TERMINAL_STATUSES = frozenset({"closed", "resolved", "settled"})


def _parse_now(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _sqlite_utc_expr(column: str) -> str:
    return (
        "datetime(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE("
        f"{column}, ''), 'T', ' '), '+00:00', ''), 'Z', ''), ' UTC', ''))"
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _select(columns: set[str], alias: str, column: str, default: str = "NULL") -> str:
    if column in columns:
        return f"{alias}.{column} AS {column}"
    return f"{default} AS {column}"


def _safe_float(value: Any) -> float:
    try:
        parsed = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return parsed if math.isfinite(parsed) else 0.0


def _pf(gross_profit: float, gross_loss: float) -> float | str | None:
    if gross_loss > 0:
        return round(gross_profit / gross_loss, 3)
    if gross_profit > 0:
        return "inf"
    return None


def _price_tier(price: Any) -> str:
    value = _safe_float(price)
    if value < 0.10:
        return "lotto"
    if value < 0.50:
        return "core"
    if value < 0.70:
        return "mid"
    if value < 0.85:
        return "expensive"
    return "very_expensive"


def _edge_bucket(edge: Any) -> str:
    value = abs(_safe_float(edge))
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [row for row in rows if str(row["status"]).lower() in TERMINAL_STATUSES]
    open_rows = [row for row in rows if str(row["status"]).lower() == "open"]
    closed_values = [_safe_float(row.get("pnl")) for row in closed if row.get("pnl") is not None]
    open_mtm_values = [
        _safe_float(row.get("current_value")) - _safe_float(row.get("cost_basis"))
        for row in open_rows
    ]
    realized_profit = sum(value for value in closed_values if value > 0)
    realized_loss = -sum(value for value in closed_values if value < 0)
    mtm_values = closed_values + open_mtm_values
    mtm_profit = sum(value for value in mtm_values if value > 0)
    mtm_loss = -sum(value for value in mtm_values if value < 0)
    return {
        "orders": len(rows),
        "closed_count": len(closed),
        "open_count": len(open_rows),
        "closed_pnl": round(sum(closed_values), 2),
        "open_mtm": round(sum(open_mtm_values), 2),
        "total_pnl": round(sum(mtm_values), 2),
        "realized_pf": _pf(realized_profit, realized_loss),
        "mtm_pf": _pf(mtm_profit, mtm_loss),
        "gross_profit": round(mtm_profit, 2),
        "gross_loss": round(mtm_loss, 2),
    }


def _group(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field) or "unknown")].append(row)
    output = []
    for value, group_rows in grouped.items():
        item = _summarize(group_rows)
        item["value"] = value
        output.append(item)
    return sorted(output, key=lambda item: item["total_pnl"], reverse=True)


def build_report_from_conn(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int,
    now: datetime | str | None = None,
) -> dict[str, Any]:
    conn.row_factory = sqlite3.Row
    order_columns = _columns(conn, "v2_orders")
    cutoff = (_parse_now(now) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    created_expr = _sqlite_utc_expr("COALESCE(p.created_at, o.created_at)")
    rows = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT
                p.id AS position_id,
                p.status,
                p.mode,
                p.city,
                p.market_date,
                p.bucket,
                p.side,
                p.entry_price,
                p.current_price,
                p.shares,
                p.cost_basis,
                p.current_value,
                p.pnl,
                p.exit_strategy,
                p.created_at,
                o.signal_source,
                COALESCE(o.model_variant, 'unknown') AS model_variant,
                o.lead_hours,
                o.price AS order_price,
                o.edge,
                o.local_hour,
                o.hours_to_peak,
                {_select(order_columns, "o", "observed_max_source")},
                {_select(order_columns, "o", "observed_max_age_min")},
                {_select(order_columns, "o", "d0_xgb_strategy_label", "'missing_router_label'")},
                {_select(order_columns, "o", "d0_xgb_strategy_reasons")},
                {_select(order_columns, "o", "d0_xgb_size_multiplier")},
                {_select(order_columns, "o", "d0_xgb_router_version")}
            FROM v2_positions p
            JOIN v2_orders o ON o.id = p.order_id
            WHERE p.mode = ?
              AND COALESCE(o.order_action, 'BUY') = 'BUY'
              AND o.signal_source = 'xgb'
              AND o.lead_hours = 0
              AND {created_expr} >= datetime(?)
            """,
            [mode, cutoff],
        )
    ]
    for row in rows:
        row["price_tier"] = _price_tier(row.get("order_price") or row.get("entry_price"))
        row["edge_bucket"] = _edge_bucket(row.get("edge"))
        row["local_hour_bucket"] = str(row.get("local_hour") or "unknown")
        htp = row.get("hours_to_peak")
        htp_value = _safe_float(htp) if htp is not None else None
        if htp_value is None:
            row["hours_to_peak_bucket"] = "unknown"
        elif htp_value <= 4:
            row["hours_to_peak_bucket"] = "<=4h"
        elif htp_value <= 8:
            row["hours_to_peak_bucket"] = "<=8h"
        else:
            row["hours_to_peak_bucket"] = ">8h"
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "hours": hours,
        "summary": _summarize(rows),
        "by_strategy_label": _group(rows, "d0_xgb_strategy_label"),
        "by_side": _group(rows, "side"),
        "by_source": _group(rows, "observed_max_source"),
        "by_edge_bucket": _group(rows, "edge_bucket"),
        "by_price_tier": _group(rows, "price_tier"),
        "by_local_hour": _group(rows, "local_hour_bucket"),
        "by_hours_to_peak": _group(rows, "hours_to_peak_bucket"),
        "by_city": _group(rows, "city"),
    }


def _render_md(report: dict[str, Any]) -> str:
    lines = [
        "# D0 XGB Strategy Router",
        "",
        f"Generated: `{report['generated_at']}`",
        f"Mode: `{report['mode']}`",
        f"Hours: `{report['hours']}`",
        "",
        "## Summary",
        "",
        "| Orders | Closed | Open | Closed PnL | Open MTM | Total PnL | Realized PF | MTM PF |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    s = report["summary"]
    lines.append(
        f"| {s['orders']} | {s['closed_count']} | {s['open_count']} | "
        f"{s['closed_pnl']:.2f} | {s['open_mtm']:.2f} | {s['total_pnl']:.2f} | "
        f"{s['realized_pf']} | {s['mtm_pf']} |"
    )
    for section, rows in (
        ("By Strategy Label", report["by_strategy_label"]),
        ("By Side", report["by_side"]),
        ("By Source", report["by_source"]),
        ("By Edge Bucket", report["by_edge_bucket"]),
        ("By Price Tier", report["by_price_tier"]),
        ("By City", report["by_city"][:15]),
    ):
        lines.extend(
            [
                "",
                f"## {section}",
                "",
                "| Value | Orders | Closed | Open | Closed PnL | Open MTM | Total PnL | Realized PF | MTM PF |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for row in rows:
            lines.append(
                f"| {row['value']} | {row['orders']} | {row['closed_count']} | "
                f"{row['open_count']} | {row['closed_pnl']:.2f} | {row['open_mtm']:.2f} | "
                f"{row['total_pnl']:.2f} | {row['realized_pf']} | {row['mtm_pf']} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="live")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--format", choices=("json", "md"), default="md")
    args = parser.parse_args()

    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()
    if args.format == "json":
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_render_md(report))


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run report tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_strategy_router_report.py -q
```

Expected: PASS.

- [ ] **Step 5: Run the report against live DB**

Run:

```bash
uv run python -m scripts.report_d0_xgb_strategy_router --mode live --hours 24 --format json
```

Expected: JSON output. Before deployment, old rows may show `missing_router_label`; after deployment, new rows should show router labels.

- [ ] **Step 6: Commit Task 6**

```bash
git add scripts/report_d0_xgb_strategy_router.py tests/test_d0_xgb_strategy_router_report.py
git commit -m "feat: report d0 xgb strategy router performance"
```

---

### Task 7: Register Recurring Analytics And Docs

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`
- Test: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Add recurring analytics registration test**

Add this assertion to the existing recurring analytics tests:

```python
def test_d0_xgb_strategy_router_daily_is_registered():
    from scripts.recurring_analytics import REPORTS

    report = next(item for item in REPORTS if item.name == "d0_xgb_strategy_router_daily")

    assert report.cadence == "daily"
    assert report.command == [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.report_d0_xgb_strategy_router",
        "--mode",
        "live",
        "--hours",
        "24",
        "--format",
        "md",
    ]
    assert report.companion_outputs[0].name == "d0_xgb_strategy_router_daily_json"
```

- [ ] **Step 2: Run the recurring test and verify it fails**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py::test_d0_xgb_strategy_router_daily_is_registered -q
```

Expected: FAIL because the report is not registered.

- [ ] **Step 3: Register the recurring report**

Add this `RecurringReport` after `d0_xgb_concentration_24h` in `scripts/recurring_analytics.py`:

```python
    RecurringReport(
        name="d0_xgb_strategy_router_daily",
        cadence="daily",
        command=[
            "uv",
            "run",
            "python",
            "-m",
            "scripts.report_d0_xgb_strategy_router",
            "--mode",
            "live",
            "--hours",
            "24",
            "--format",
            "md",
        ],
        output_format="md",
        purpose=(
            "D0 XGB strategy-router realized and MTM PF/PnL by label, side, source, "
            "tier, edge bucket, local hour, hours-to-peak, city, and TP state."
        ),
        companion_outputs=(
            CompanionOutput(
                name="d0_xgb_strategy_router_daily_json",
                command=[
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "scripts.report_d0_xgb_strategy_router",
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

- [ ] **Step 4: Update recurring analytics docs**

Add this row to the daily section in `docs/RECURRING_ANALYTICS.md`:

```markdown
| Daily | D0 XGB strategy-router review | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_strategy_router_daily` | `reports/recurring/daily/d0_xgb_strategy_router_daily/` and paired JSON under `reports/recurring/daily/d0_xgb_strategy_router_daily_json/` | Review realized and MTM PF/PnL by router label, side, source, price tier, edge bucket, local hour, hours-to-peak, city, and TP state; green requires new D0 XGB live orders to have non-missing router labels and MTM PF improvement without materially reducing order count |
```

Add this rule:

```markdown
- `d0_xgb_strategy_router_daily` is the live sizing/router scoreboard. Use it with `strategy_performance_daily`, `d0_xgb_concentration_24h`, and `d0_xgb_tp_vs_hold_daily` before changing D0 XGB sizing again.
```

- [ ] **Step 5: Update operator docs**

In `docs/OPS_COMMANDS.md`, add `d0_xgb_strategy_router_daily` to the `/edge-analysis` or recurring analytics checklist with this command:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_strategy_router_daily
```

- [ ] **Step 6: Run recurring tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py::test_d0_xgb_strategy_router_daily_is_registered -q
```

Expected: PASS.

- [ ] **Step 7: Commit Task 7**

```bash
git add scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_recurring_analytics.py
git commit -m "docs: add d0 xgb strategy router recurring analytics"
```

---

### Task 8: Regression, E2E, And Operational Verification

**Files:**
- No new files unless a prior task needs a small test adjustment.

- [ ] **Step 1: Run focused router regression**

Run:

```bash
uv run pytest tests/test_d0_xgb_strategy_router.py tests/test_d0_xgb_strategy_router_report.py -q
```

Expected: PASS.

- [ ] **Step 2: Run OMS regression**

Run:

```bash
uv run pytest tests/test_oms.py tests/test_exit_monitor_fallback_e2e.py -q
```

Expected: PASS.

- [ ] **Step 3: Run recurring analytics regression**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py tests/test_fee_spend_report.py tests/test_live_bankroll_state_report.py -q
```

Expected: PASS.

- [ ] **Step 4: Run D0 source/freshness regression**

Run:

```bash
uv run pytest tests/test_async_station_collector.py tests/test_oms.py::test_d0_xgb_source_metadata_blocks_stale_recorded_market_local_date tests/test_oms.py::test_d0_xgb_source_metadata_allows_matching_recorded_market_local_date -q
```

Expected: PASS.

- [ ] **Step 5: Run full test suite if focused tests pass**

Run:

```bash
uv run pytest -q
```

Expected: PASS.

- [ ] **Step 6: Run live read-only reports before restart**

Run:

```bash
uv run python -m scripts.report_d0_xgb_strategy_router --mode live --hours 24 --format json
uv run python -m scripts.report_strategy_performance --mode live --hours 24 --format json
uv run python -m scripts.report_d0_xgb_concentration --mode live --hours 24 --format json
```

Expected: commands complete. Existing pre-deploy rows may have `missing_router_label`; new post-deploy rows should not.

- [ ] **Step 7: Commit any final test/doc fixes**

```bash
git status --short
git add v2/d0_xgb_strategy_router.py v2/config.py v2/oms.py scripts/report_d0_xgb_strategy_router.py scripts/recurring_analytics.py docs/RECURRING_ANALYTICS.md docs/OPS_COMMANDS.md tests/test_d0_xgb_strategy_router.py tests/test_d0_xgb_strategy_router_report.py tests/test_oms.py tests/test_recurring_analytics.py tests/test_v2_config.py
git commit -m "test: verify d0 xgb strategy router"
```

Only run this commit if there are final changes not already committed.

---

### Task 9: Deploy, Restart, And Check Live

**Files:**
- No code changes.

- [ ] **Step 1: Confirm branch and worktree state**

Run:

```bash
git status --short --branch
```

Expected: no unstaged router changes.

- [ ] **Step 2: Merge and push using the repo's normal git flow**

Run the project's normal merge/push sequence from the current feature branch into `main`. Do not include unrelated untracked docs unless they belong to this plan.

Expected: `main` contains the router commits and remote push succeeds.

- [ ] **Step 3: Restart V2 scheduler**

Use the current repo operator command for V2 restart from `docs/OPS_COMMANDS.md`.

Expected: one V2 process remains running after restart.

- [ ] **Step 4: Run health checks**

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name live_bankroll_order_state
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_2h
uv run python -m scripts.run_recurring_analytics --name d0_xgb_strategy_router_daily
```

Expected:

- one V2 process;
- no D0 XGB stale/disallowed source live fills;
- new D0 XGB rows have router labels;
- old rows may be `missing_router_label` and should be treated as pre-router history.

- [ ] **Step 5: Watch first live D0 XGB order**

Query the newest live D0 XGB BUY row:

```bash
sqlite3 data/trading.db "
SELECT id, created_at, city, market_date, bucket, side, price, size_usd,
       d0_xgb_strategy_label, d0_xgb_size_multiplier, d0_xgb_router_version,
       observed_max_source, observed_max_age_min
FROM v2_orders
WHERE mode='live'
  AND signal_source='xgb'
  AND lead_hours=0
  AND COALESCE(order_action, 'BUY')='BUY'
ORDER BY id DESC
LIMIT 5;
"
```

Expected: post-restart rows have a non-null `d0_xgb_strategy_label`, non-null multiplier, router version `v1_2026_05_29`, and source age `<= 15.0`.

---

## Review Checklist

- [ ] D0 XGB stays live.
- [ ] OLS D1/D2 are not re-enabled.
- [ ] Source gate still blocks NWS/Open-Meteo/stale source live orders.
- [ ] Router applies size changes only after existing policy gates pass.
- [ ] Router metadata persists on accepted and rejected orders where available.
- [ ] Recurring analytics reports realized PF and MTM PF by router label.
- [ ] Dashboard/operator docs distinguish entry router label from exit TP state.
- [ ] Tests pass before restart.
- [ ] Post-restart there is exactly one V2 process.
- [ ] First post-restart D0 XGB order has router metadata.
