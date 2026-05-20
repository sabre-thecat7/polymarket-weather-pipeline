# D0 XGB Running Max Live Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable the strongest XGB D-0 YES and NO signals live under a $2,500 sleeve, with fresh running-max source gating, all-city coverage, and mostly-limit order escalation.

**Status:** Implemented as the approved exact-D0 XGB running-max live sleeve. This file is now historical implementation context plus measurement targets. Current order-health unblock and restart instructions live in `docs/superpowers/plans/2026-05-14-d0-xgb-ghost-live-unblock.md`, `docs/TODO.md`, and `docs/POST_RESTART_RUNBOOK.md`.

**Architecture:** Add a focused D0 XGB strategy layer beside the existing D1 YES lotto balanced-fill path. The OMS owns live eligibility, sizing, budget, and order lifecycle; a small execution helper owns retained-edge and limit-escalation decisions; dashboard and recurring analytics expose live, cancelled, rejected, and filled D0 XGB orders by side/tier/edge/source quality.

**Tech Stack:** Python, SQLite via `db_router`, existing `v2.oms.OMS`, `v2.config`, CLOB client/exchange adapter, FastAPI dashboard in `dashboard_v2_api.py`, pytest.

---

## Evidence Baseline

Use this benchmark as the measurement reference. Cell format is `N / PF / ROI`.

| Slice | 30d | 7d | Decision |
|---|---:|---:|---|
| XGB D-0 NO all tiers | `1689 / 7.19 / +33%` | `1166 / 8.07 / +33%` | Enable |
| XGB D-0 YES all tiers | `1470 / 1.57 / +34%` | `1036 / 1.61 / +38%` | Enable selectively |
| XGB D-0 NO lotto `15%+` | `466 / 2.11 / +100%` | `313 / 2.01 / +90%` | Enable |
| XGB D-0 NO core `15%+` | `141 / 11.40 / +124%` | `82 / 21.51 / +134%` | Enable |
| XGB D-0 NO expensive `5%+` | Strong across `5-10%`, `10-15%`, `15%+` | Strong across `5-10%`, `10-15%`, `15%+` | Enable |
| XGB D-0 YES core `5%+` | `PF >= 1.66` by edge bucket | `PF >= 1.53` by edge bucket | Enable |
| XGB D-0 YES lotto `5-10%` | `147 / 1.16 / +15%` | `118 / 1.30 / +27%` | Enable |
| XGB D-0 YES lotto `10-15%` | `364 / 1.47 / +43%` | `286 / 1.71 / +64%` | Enable |
| XGB D-0 YES lotto `15%+` | `649 / 0.92 / -8%` | `429 / 0.87 / -12%` | Block |

Expected measurement targets:

| Metric | Green | Yellow | Red |
|---|---:|---:|---:|
| Overall D0 XGB live PF | `>= 1.5` | `1.1-1.5` | `< 1.1` |
| D0 XGB NO live PF | `>= 2.0` | `1.2-2.0` | `< 1.2` |
| D0 XGB YES live PF | `>= 1.2` | `1.0-1.2` | `< 1.0` |

### 2026-05-14 Order-Health Caveat

D0 XGB signals can be live while fills are blocked if hash-only `sent` rows lack `clob_order_id` and are absent from CLOB. Treat `working_count` as DB-working only. Use `db_clob_id_working_count`, `sent_without_clob_id_count`, `hash_only_working_count`, `ghost_blocked_duplicate_count`, `ghost_blocked_opposing_count`, and the ghost reconciler before judging live order health or live PF.

### 2026-05-20 PF-Max Hardening

Live routing now blocks Open-Meteo proxy sources and `5-10%` absolute-edge entries until recurring analytics show decision-grade positive PF. Qualifying live D0 XGB BUYs are topped up to at least 5 shares after policy/risk gates pass and before budget caps are checked.

Rollout red checks:

- `sent_without_clob_id_count > 0` for two consecutive 30-minute checks.
- `ghost_blocked_duplicate_count > 0` or `ghost_blocked_opposing_count > 0`.
- `db_clob_id_working_count == 0` while new D0 XGB signals are firing.
- Reconciler dry-run shows missing rows that have not been manually reviewed.

## File Structure

Create:

- `v2/d0_xgb_running_max_execution.py` — pure decision helpers for side probability, retained edge, max executable price, passive improvement, and final marketable-limit decision.
- `scripts/report_d0_xgb_running_max_metrics.py` — live/dry reporting for D0 XGB running-max orders, fills, cancels, rejects, PF, ROI, source quality, and execution stages.
- `tests/test_d0_xgb_running_max_execution.py` — unit tests for pure execution helper behavior.
- `tests/test_d0_xgb_running_max_policy.py` — OMS/config policy tests for eligibility, sizing, source freshness downgrade, and budget caps.
- `tests/test_d0_xgb_running_max_dashboard.py` — dashboard/API visibility tests for open positions, recent orders, tradebook, rejected/cancelled rows.

Modify:

- `v2/config.py` — add D0 XGB constants, reject reasons, eligibility helper, budget helpers, source-quality sizing multipliers.
- `v2/oms.py` — add D0 XGB policy path, sizing controls, order tagging, fast revalidation, replacement signal builder, and budget checks.
- `v2/main.py` — start/restart the D0 XGB fast revalidation loop in live mode.
- `dashboard_v2_api.py` — classify D0 XGB as a running-max/XGB strategy and expose metrics endpoint.
- `docs/TODO.md` — add recurring daily review item for D0 XGB live metrics.

Do not modify:

- OLS/XGB model training.
- D1 YES lotto eligibility or budget, except where code is intentionally shared by a new helper.
- Live CLOB client semantics.
- Existing D0 shadow tables except for read-only comparison in reporting.

---

## Task 1: Add Pure D0 XGB Execution Helper

**Files:**
- Create: `v2/d0_xgb_running_max_execution.py`
- Test: `tests/test_d0_xgb_running_max_execution.py`

- [ ] **Step 1: Write failing tests for side probability and retained edge**

Add this file:

```python
import pytest

from v2.d0_xgb_running_max_execution import (
    D0XGBDecision,
    retained_edge,
    side_model_prob,
    taker_fee,
)


def test_side_model_prob_uses_yes_probability_for_yes():
    assert side_model_prob(side="YES", bucket_yes_prob=0.37) == pytest.approx(0.37)


def test_side_model_prob_inverts_yes_probability_for_no():
    assert side_model_prob(side="NO", bucket_yes_prob=0.37) == pytest.approx(0.63)


def test_side_model_prob_rejects_invalid_side_or_probability():
    assert side_model_prob(side="MAYBE", bucket_yes_prob=0.37) is None
    assert side_model_prob(side="YES", bucket_yes_prob=-0.01) is None
    assert side_model_prob(side="YES", bucket_yes_prob=1.01) is None


def test_taker_fee_matches_existing_conservative_weather_fee():
    assert taker_fee(0.20) == pytest.approx(0.008)


def test_retained_edge_subtracts_entry_price_and_fee_for_yes():
    assert retained_edge(side="YES", bucket_yes_prob=0.30, price=0.20) == pytest.approx(0.092)


def test_retained_edge_subtracts_entry_price_and_fee_for_no():
    assert retained_edge(side="NO", bucket_yes_prob=0.30, price=0.60) == pytest.approx(0.088)
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_execution.py -q
```

Expected: FAIL because `v2.d0_xgb_running_max_execution` does not exist.

- [ ] **Step 3: Implement minimal helper module**

Create `v2/d0_xgb_running_max_execution.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

EDGE_EPSILON = 1e-12


@dataclass(frozen=True)
class D0XGBDecision:
    action: str
    price: float | None
    terminal_reason: str | None
    stage: str | None


def taker_fee(price: float) -> float:
    price = float(price)
    return 0.05 * price * (1.0 - price)


def side_model_prob(*, side: str, bucket_yes_prob: float) -> float | None:
    try:
        p_yes = float(bucket_yes_prob)
    except (TypeError, ValueError):
        return None
    if not isfinite(p_yes) or p_yes < 0.0 or p_yes > 1.0:
        return None
    normalized_side = str(side or "").upper()
    if normalized_side == "YES":
        return p_yes
    if normalized_side == "NO":
        return 1.0 - p_yes
    return None


def retained_edge(*, side: str, bucket_yes_prob: float, price: float) -> float | None:
    side_prob = side_model_prob(side=side, bucket_yes_prob=bucket_yes_prob)
    if side_prob is None:
        return None
    try:
        px = float(price)
    except (TypeError, ValueError):
        return None
    if not isfinite(px) or px <= 0.0 or px >= 1.0:
        return None
    return side_prob - px - taker_fee(px)
```

- [ ] **Step 4: Run test to verify it passes**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_execution.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/d0_xgb_running_max_execution.py tests/test_d0_xgb_running_max_execution.py
git commit -m "feat: add d0 xgb execution helpers"
```

---

## Task 2: Add D0 XGB Eligibility And Config

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Write failing config policy tests**

Create `tests/test_d0_xgb_running_max_policy.py`:

```python
import pytest

import v2.config as v2cfg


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


def test_d0_xgb_accepts_yes_core_five_to_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.20, edge=0.05) is None
    assert reject_reason(side="YES", price=0.20, edge=0.149) is None


def test_d0_xgb_accepts_yes_lotto_below_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.08, edge=0.05) is None
    assert reject_reason(side="YES", price=0.08, edge=0.149) is None


def test_d0_xgb_blocks_yes_lotto_fifteen_percent_plus_edge():
    assert reject_reason(side="YES", price=0.08, edge=0.15) == v2cfg.V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON


def test_d0_xgb_accepts_no_all_tiers_at_five_percent_edge():
    assert reject_reason(side="NO", price=0.08, edge=-0.05) is None
    assert reject_reason(side="NO", price=0.25, edge=-0.05) is None
    assert reject_reason(side="NO", price=0.75, edge=-0.05) is None


def test_d0_xgb_blocks_non_xgb_or_non_d0():
    assert reject_reason(signal_source="ols") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
    assert reject_reason(variant="xgb_cqr") == v2cfg.V2_D0_XGB_SOURCE_REJECT_REASON
    assert reject_reason(lead_hours=12) == v2cfg.V2_D0_XGB_NOT_D0_REJECT_REASON


def test_d0_xgb_requires_fresh_observation_source():
    assert reject_reason(observed_max_source=None) == v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON
    assert reject_reason(observed_max_age_min=999) == v2cfg.V2_D0_XGB_SOURCE_STALE_REJECT_REASON
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: FAIL because `live_d0_xgb_reject_reason` and constants do not exist.

- [ ] **Step 3: Add config constants and helper**

In `v2/config.py`, after the D1 YES lotto constants, add:

```python
V2_D0_XGB_LIVE_ENABLED = _env_bool("V2_D0_XGB_LIVE_ENABLED", True)
V2_D0_XGB_LIVE_BUDGET_USD = _env_float_strict("V2_D0_XGB_LIVE_BUDGET_USD", 2500.0, min_value=1.0)
V2_D0_XGB_NO_BUDGET_USD = _env_float_strict("V2_D0_XGB_NO_BUDGET_USD", 1750.0, min_value=0.0)
V2_D0_XGB_YES_BUDGET_USD = _env_float_strict("V2_D0_XGB_YES_BUDGET_USD", 750.0, min_value=0.0)
V2_D0_XGB_MAX_CITY_DAY_USD = _env_float_strict("V2_D0_XGB_MAX_CITY_DAY_USD", 200.0, min_value=1.0)
V2_D0_XGB_NO_MAX_CITY_DAY_USD = _env_float_strict("V2_D0_XGB_NO_MAX_CITY_DAY_USD", 150.0, min_value=1.0)
V2_D0_XGB_YES_MAX_CITY_DAY_USD = _env_float_strict("V2_D0_XGB_YES_MAX_CITY_DAY_USD", 75.0, min_value=1.0)
V2_D0_XGB_NO_MAX_SIZE_USD = _env_float_strict("V2_D0_XGB_NO_MAX_SIZE_USD", 75.0, min_value=1.0)
V2_D0_XGB_YES_CORE_MAX_SIZE_USD = _env_float_strict("V2_D0_XGB_YES_CORE_MAX_SIZE_USD", 50.0, min_value=1.0)
V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD = _env_float_strict("V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD", 30.0, min_value=1.0)
V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD = _env_float_strict("V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD", 25.0, min_value=1.0)
V2_D0_XGB_MIN_EDGE = _env_float_strict("V2_D0_XGB_MIN_EDGE", 0.05)
V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN = _env_float_strict("V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN", 75.0)
V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER = _env_float_strict("V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER", 0.50)
V2_D0_XGB_REVAL_INTERVAL_S = _env_int_strict("V2_D0_XGB_REVAL_INTERVAL_S", 20, min_value=10)
V2_D0_XGB_MAX_ATTEMPT_AGE_S = _env_int_strict("V2_D0_XGB_MAX_ATTEMPT_AGE_S", 240, min_value=60)
V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS = _env_int_strict("V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS", 4, min_value=0)
V2_D0_XGB_TICK_STEP = _env_float_strict("V2_D0_XGB_TICK_STEP", 0.01)
V2_D0_XGB_YES_RETAINED_EDGE_MIN = _env_float_strict("V2_D0_XGB_YES_RETAINED_EDGE_MIN", 0.05)
V2_D0_XGB_NO_RETAINED_EDGE_MIN = _env_float_strict("V2_D0_XGB_NO_RETAINED_EDGE_MIN", 0.03)
V2_D0_XGB_NO_EXPENSIVE_RETAINED_EDGE_MIN = _env_float_strict("V2_D0_XGB_NO_EXPENSIVE_RETAINED_EDGE_MIN", 0.02)

V2_D0_XGB_ALGO_NAME = "d0_xgb_running_max_limit_escalation"
V2_D0_XGB_STAGE_PASSIVE = "passive"
V2_D0_XGB_STAGE_IMPROVE = "improve"
V2_D0_XGB_STAGE_CROSS = "cross"

V2_D0_XGB_DISABLED_REJECT_REASON = "d0_xgb_disabled"
V2_D0_XGB_NOT_D0_REJECT_REASON = "d0_xgb_not_d0"
V2_D0_XGB_SOURCE_REJECT_REASON = "d0_xgb_unsupported_source"
V2_D0_XGB_PRICE_REJECT_REASON = "d0_xgb_invalid_price"
V2_D0_XGB_EDGE_REJECT_REASON = "d0_xgb_edge_below_min"
V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON = "d0_xgb_yes_lotto_15_plus_block"
V2_D0_XGB_SOURCE_STALE_REJECT_REASON = "d0_xgb_running_max_source_stale"
V2_D0_XGB_BUDGET_REJECT_REASON = "d0_xgb_budget_cap"
V2_D0_XGB_CITY_BUDGET_REJECT_REASON = "d0_xgb_city_budget_cap"
```

Then add helper functions near `live_yes_lotto_reject_reason`:

```python
def is_d0_xgb_live_lead_hours(lead_hours: int | None) -> bool:
    try:
        lead = int(lead_hours)
    except (TypeError, ValueError):
        return False
    return lead == 0


def d0_xgb_price_tier(price: float | None) -> str | None:
    try:
        px = float(price)
    except (TypeError, ValueError):
        return None
    if not (px > 0.0 and px < 1.0):
        return None
    if px < 0.10:
        return "lotto"
    if px < 0.50:
        return "core"
    return "expensive"


def d0_xgb_source_quality(observed_max_source: str | None, observed_max_age_min: float | None) -> str:
    source = str(observed_max_source or "").strip().lower()
    try:
        age = float(observed_max_age_min)
    except (TypeError, ValueError):
        return "blocked"
    if not source or age < 0 or age > V2_D0_XGB_MAX_FRESH_SOURCE_AGE_MIN:
        return "blocked"
    if source in {"wu_intraday", "metar", "iem_asos", "nws_latest"}:
        return "full"
    if source in {"open_meteo_proxy", "open_meteo"}:
        return "reduced"
    return "blocked"


def live_d0_xgb_reject_reason(
    *,
    city: str,
    lead_hours: int | None,
    side: str,
    price: float | None,
    edge: float | None,
    signal_source: str,
    variant: str | None,
    observed_max_source: str | None,
    observed_max_age_min: float | None,
) -> str | None:
    if not V2_D0_XGB_LIVE_ENABLED:
        return V2_D0_XGB_DISABLED_REJECT_REASON
    if not is_d0_xgb_live_lead_hours(lead_hours):
        return V2_D0_XGB_NOT_D0_REJECT_REASON
    if str(signal_source or "").lower() != "xgb" or str(variant or "") != "xgb_base":
        return V2_D0_XGB_SOURCE_REJECT_REASON

    normalized_side = str(side or "").upper()
    if normalized_side not in {"YES", "NO"}:
        return V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON

    tier = d0_xgb_price_tier(price)
    if tier is None:
        return V2_D0_XGB_PRICE_REJECT_REASON

    try:
        raw_edge = float(edge)
    except (TypeError, ValueError):
        return V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
    abs_edge = abs(raw_edge)
    if abs_edge < V2_D0_XGB_MIN_EDGE:
        return V2_D0_XGB_EDGE_REJECT_REASON

    if normalized_side == "YES" and tier == "lotto" and abs_edge >= 0.15:
        return V2_D0_XGB_YES_LOTTO_15_PLUS_REJECT_REASON

    if d0_xgb_source_quality(observed_max_source, observed_max_age_min) == "blocked":
        return V2_D0_XGB_SOURCE_STALE_REJECT_REASON

    return None
```

- [ ] **Step 4: Run tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/config.py tests/test_d0_xgb_running_max_policy.py
git commit -m "feat: add d0 xgb live policy config"
```

---

## Task 3: Add D0 XGB Retained-Edge Limit Decisions

**Files:**
- Modify: `v2/d0_xgb_running_max_execution.py`
- Test: `tests/test_d0_xgb_running_max_execution.py`

- [ ] **Step 1: Extend tests for max executable price, passive improve, and final cross**

Append to `tests/test_d0_xgb_running_max_execution.py`:

```python
from v2.d0_xgb_running_max_execution import (
    final_cross_decision,
    max_executable_price,
    next_passive_price,
)


def test_max_executable_price_uses_side_probability():
    assert max_executable_price(
        side="NO",
        bucket_yes_prob=0.20,
        min_edge=0.03,
        tick=0.01,
    ) == pytest.approx(0.76)


def test_next_passive_price_improves_one_tick_below_ask():
    decision = next_passive_price(
        side="YES",
        bucket_yes_prob=0.30,
        current_price=0.20,
        bid=0.21,
        ask=0.24,
        min_edge=0.05,
        tick=0.01,
        repost_count=0,
    )

    assert decision == D0XGBDecision(
        action="repost",
        price=0.22,
        terminal_reason=None,
        stage="improve_1",
    )


def test_next_passive_price_never_crosses_ask():
    decision = next_passive_price(
        side="YES",
        bucket_yes_prob=0.30,
        current_price=0.23,
        bid=0.23,
        ask=0.24,
        min_edge=0.05,
        tick=0.01,
        repost_count=1,
    )

    assert decision.action == "hold"
    assert decision.price is None


def test_final_cross_uses_marketable_limit_when_edge_survives():
    decision = final_cross_decision(
        side="YES",
        bucket_yes_prob=0.30,
        ask=0.20,
        min_edge=0.05,
    )

    assert decision == D0XGBDecision(
        action="cross",
        price=0.20,
        terminal_reason=None,
        stage="cross",
    )


def test_final_cross_blocks_when_retained_edge_is_weak():
    decision = final_cross_decision(
        side="YES",
        bucket_yes_prob=0.30,
        ask=0.27,
        min_edge=0.05,
    )

    assert decision.action == "cancel"
    assert decision.terminal_reason == "cancel_edge_gone"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_execution.py -q
```

Expected: FAIL because new functions do not exist.

- [ ] **Step 3: Implement execution decisions**

Append to `v2/d0_xgb_running_max_execution.py`:

```python
def max_executable_price(
    *,
    side: str,
    bucket_yes_prob: float,
    min_edge: float,
    tick: float = 0.01,
) -> float | None:
    try:
        edge_floor = float(min_edge)
        tick = float(tick)
    except (TypeError, ValueError):
        return None
    if not isfinite(edge_floor) or not isfinite(tick) or tick <= 0.0:
        return None

    best_price = None
    multiple = 1
    while True:
        candidate = round(multiple * tick, 10)
        if candidate >= 1.0:
            break
        edge = retained_edge(side=side, bucket_yes_prob=bucket_yes_prob, price=candidate)
        if edge is not None and edge > edge_floor + EDGE_EPSILON:
            best_price = candidate
        multiple += 1
    return best_price


def next_passive_price(
    *,
    side: str,
    bucket_yes_prob: float,
    current_price: float,
    bid: float,
    ask: float,
    min_edge: float,
    tick: float = 0.01,
    repost_count: int = 0,
) -> D0XGBDecision:
    max_price = max_executable_price(
        side=side,
        bucket_yes_prob=bucket_yes_prob,
        min_edge=min_edge,
        tick=tick,
    )
    if max_price is None:
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)

    try:
        current = float(current_price or 0.0)
        bid = float(bid or 0.0)
        ask = float(ask or 0.0)
    except (TypeError, ValueError):
        return D0XGBDecision("hold", None, None, None)
    if not isfinite(current) or not isfinite(bid) or not isfinite(ask):
        return D0XGBDecision("hold", None, None, None)

    passive_ceiling = max_price
    if ask > 0.0:
        passive_ceiling = min(passive_ceiling, round(max(0.0, ask - tick), 2))
    if passive_ceiling <= 0.0:
        return D0XGBDecision("hold", None, None, None)

    next_price = round(min(passive_ceiling, max(current, bid) + tick), 2)
    if next_price <= current:
        return D0XGBDecision("hold", None, None, None)
    return D0XGBDecision("repost", next_price, None, f"improve_{int(repost_count) + 1}")


def final_cross_decision(
    *,
    side: str,
    bucket_yes_prob: float,
    ask: float,
    min_edge: float,
) -> D0XGBDecision:
    try:
        ask = round(float(ask or 0.0), 2)
        edge_floor = float(min_edge)
    except (TypeError, ValueError):
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)
    if not isfinite(ask) or ask <= 0.0 or ask >= 1.0:
        return D0XGBDecision("cancel", None, "cancel_price_invalid", None)
    edge = retained_edge(side=side, bucket_yes_prob=bucket_yes_prob, price=ask)
    if edge is None or edge <= edge_floor + EDGE_EPSILON:
        return D0XGBDecision("cancel", None, "cancel_edge_gone", None)
    return D0XGBDecision("cross", ask, None, "cross")
```

- [ ] **Step 4: Run tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_execution.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/d0_xgb_running_max_execution.py tests/test_d0_xgb_running_max_execution.py
git commit -m "feat: add d0 xgb limit escalation decisions"
```

---

## Task 4: Wire OMS Eligibility, Tagging, And Sizing

**Files:**
- Modify: `v2/oms.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Add failing OMS tests**

Append to `tests/test_d0_xgb_running_max_policy.py`:

```python
from v2.oms import OMS


def d0_signal(**overrides):
    signal = {
        "city": "NYC",
        "market_date": "2026-05-13",
        "bucket": "70-71",
        "side": "NO",
        "price": 0.25,
        "edge": -0.08,
        "signal_source": "xgb",
        "variant": "xgb_base",
        "lead_hours": 0,
        "observed_max_source": "metar",
        "observed_max_age_min": 20,
        "order_action": "BUY",
    }
    signal.update(overrides)
    return signal


def test_oms_identifies_d0_xgb_signal():
    oms = OMS(mode="live")
    assert oms._is_d0_xgb_running_max_signal(d0_signal()) is True


def test_oms_blocks_bad_d0_xgb_signal():
    oms = OMS(mode="live")
    assert oms._is_d0_xgb_running_max_signal(d0_signal(signal_source="ols")) is False


def test_oms_applies_d0_xgb_no_size_cap():
    oms = OMS(mode="live")
    assert oms._apply_d0_xgb_live_sizing_controls(d0_signal(side="NO"), 500.0) == pytest.approx(
        v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD
    )


def test_oms_applies_d0_xgb_proxy_source_size_downgrade():
    oms = OMS(mode="live")
    size = oms._apply_d0_xgb_live_sizing_controls(
        d0_signal(side="NO", observed_max_source="open_meteo_proxy"),
        500.0,
    )
    assert size == pytest.approx(
        v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD * v2cfg.V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER
    )
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: FAIL because OMS methods do not exist.

- [ ] **Step 3: Add OMS helpers**

In `v2/oms.py`, near `_is_d1_yes_lotto_signal`, add:

```python
    def _is_d0_xgb_running_max_signal(self, signal: dict) -> bool:
        """Return True when a live signal belongs to the D0 XGB running-max sleeve."""
        return (
            v2cfg.live_d0_xgb_reject_reason(
                city=str(signal.get("city") or ""),
                lead_hours=signal.get("lead_hours"),
                side=str(signal.get("side") or ""),
                price=signal.get("price"),
                edge=signal.get("edge"),
                signal_source=str(signal.get("signal_source") or ""),
                variant=signal.get("variant") or signal.get("model_variant"),
                observed_max_source=signal.get("observed_max_source"),
                observed_max_age_min=signal.get("observed_max_age_min"),
            )
            is None
        )

    def _d0_xgb_price_tier(self, signal: dict) -> str | None:
        return v2cfg.d0_xgb_price_tier(signal.get("price"))

    def _apply_d0_xgb_live_sizing_controls(self, signal: dict, size: float) -> float:
        """Apply D0 XGB side/tier caps and source-quality downgrade."""
        if self.mode != "live":
            return size
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return size
        if not self._is_d0_xgb_running_max_signal(signal):
            return size

        side = str(signal.get("side") or "").upper()
        tier = self._d0_xgb_price_tier(signal)
        if side == "NO":
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD)
        elif tier == "lotto":
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_YES_LOTTO_MAX_SIZE_USD)
        elif tier == "core":
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_YES_CORE_MAX_SIZE_USD)
        else:
            capped = min(float(size or 0.0), v2cfg.V2_D0_XGB_YES_EXPENSIVE_MAX_SIZE_USD)

        quality = v2cfg.d0_xgb_source_quality(
            signal.get("observed_max_source"),
            signal.get("observed_max_age_min"),
        )
        if quality == "reduced":
            capped *= v2cfg.V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER
        return round(capped, 2)
```

- [ ] **Step 4: Use new helpers in live policy and sizing**

In `_live_buy_policy_reject_reason`, before the existing `if side == "YES":` D1 YES lotto path, add:

```python
        d0_xgb_reject = v2cfg.live_d0_xgb_reject_reason(
            city=str(signal.get("city") or ""),
            lead_hours=signal.get("lead_hours"),
            side=side,
            price=signal.get("price"),
            edge=signal.get("edge"),
            signal_source=str(signal.get("signal_source") or ""),
            variant=signal.get("variant") or signal.get("model_variant"),
            observed_max_source=signal.get("observed_max_source"),
            observed_max_age_min=signal.get("observed_max_age_min"),
        )
        if d0_xgb_reject is None:
            return None
```

Then leave the existing YES and NO policy paths intact for non-D0-XGB signals.

In `on_signal`, after applying D1 YES lotto sizing controls, add:

```python
        size = self._apply_d0_xgb_live_sizing_controls(signal, size)
```

When selecting `execution_algo`, before D1 YES lotto, add:

```python
        if self.mode == "live" and self._is_d0_xgb_running_max_signal(signal):
            execution_algo = v2cfg.V2_D0_XGB_ALGO_NAME
            signal["_execution_algo_hint"] = execution_algo
```

When building the order row, set `execution_stage` to passive for D0 XGB:

```python
                v2cfg.V2_D0_XGB_STAGE_PASSIVE
                if self.mode == "live" and self._is_d0_xgb_running_max_signal(signal)
                else v2cfg.V2_D1_YES_LOTTO_STAGE_PASSIVE
                if self.mode == "live" and self._is_d1_yes_lotto_signal(signal)
                else None
```

- [ ] **Step 5: Run focused tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py tests/test_oms.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/oms.py tests/test_d0_xgb_running_max_policy.py
git commit -m "feat: route live d0 xgb running max orders"
```

---

## Task 5: Add D0 XGB Budget Accounting

**Files:**
- Modify: `v2/oms.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Add failing budget tests**

Append:

```python
def test_d0_xgb_budget_rejects_when_total_cap_used(monkeypatch):
    oms = OMS(mode="live")

    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (2500.0, 0.0, 0.0))

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    )


def test_d0_xgb_budget_rejects_when_city_cap_used(monkeypatch):
    oms = OMS(mode="live")

    monkeypatch.setattr(oms, "_load_d0_xgb_deployed", lambda **kwargs: (100.0, 200.0, 0.0))

    assert (
        oms._d0_xgb_budget_reject_reason(d0_signal(side="NO"), 10.0)
        == v2cfg.V2_D0_XGB_CITY_BUDGET_REJECT_REASON
    )
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: FAIL because budget helpers do not exist.

- [ ] **Step 3: Implement budget helpers**

In `v2/oms.py`, add budget helpers with the current production contract:

- `_load_d0_xgb_deployed(...) -> tuple[float, float, float, float]` returns total, city-day, side, and city-side live notional.
- The loader must filter live BUY D0 XGB orders only, include active statuses, include cancelled partial fill notional, support `exclude_order_id` for replacement orders, and exclude closed/resolved positions through `v2_positions`.
- `_d0_xgb_budget_reject_reason(...)` must check total sleeve, city-day cap, side cap, city-side cap, replacement retained exposure, and return the specific configured reject reason.
- Regression tests must cover total/city/side/city-side caps, replacement exclusion, retained exposure, cancelled partial fill accounting, and closed-position exclusion.

In `on_signal`, after size is finalized and before order insertion, add:

```python
        d0_xgb_budget_reject = self._d0_xgb_budget_reject_reason(signal, size)
        if d0_xgb_budget_reject is not None:
            reject_order = self._build_rejected_order(
                signal,
                now=now,
                size_usd=size,
                shares=shares,
                reject_reason=d0_xgb_budget_reject,
                price=entry_price,
            )
            await asyncio.to_thread(self._insert_order, reject_order)
            return None
```

- [ ] **Step 4: Run tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/oms.py tests/test_d0_xgb_running_max_policy.py
git commit -m "feat: enforce d0 xgb live budgets"
```

---

## Task 6: Add D0 XGB Fast Limit Escalation Loop

**Files:**
- Modify: `v2/oms.py`
- Modify: `v2/main.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Add failing tests for replacement signal shape**

Append:

```python
def test_build_d0_xgb_replacement_signal_preserves_side_and_attempt():
    oms = OMS(mode="live")
    order = {
        "id": 10,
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
    assert replacement["_repost_count"] == 2
    assert replacement["_execution_stage"] == "improve_2"
    assert replacement["_reprice_cancel_clob_id"] == "clob-1"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: FAIL because replacement helper does not exist.

- [ ] **Step 3: Add order selection and replacement builder**

In `v2/oms.py`, add methods near the D1 YES lotto equivalents:

```python
    def _get_open_d0_xgb_orders(self) -> list[dict]:
        if self.mode != "live":
            return []
        conn = get_conn("trading")
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            rows = conn.execute(
                """SELECT id, city, market_date, bucket, side, price, edge,
                          clob_order_id, status, created_at, updated_at, lead_hours,
                          size_usd, shares, posted_price, posted_shares,
                          execution_algo, signal_source, condition_id, clob_token_id,
                          attempt_started_at, repost_count, execution_stage, model_prob
                   FROM v2_orders
                   WHERE mode = 'live'
                     AND execution_algo = ?
                     AND status IN ('sent', 'acked', 'partial')
                   ORDER BY created_at""",
                [v2cfg.V2_D0_XGB_ALGO_NAME],
            ).fetchall()
            return [
                {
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
                    "posted_price": r[14],
                    "posted_shares": r[15],
                    "execution_algo": r[16],
                    "signal_source": r[17],
                    "condition_id": r[18],
                    "clob_token_id": r[19],
                    "attempt_started_at": r[20] or r[9],
                    "repost_count": int(r[21] or 0),
                    "execution_stage": r[22],
                    "model_prob": r[23],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def _build_d0_xgb_replacement_signal(
        self,
        *,
        order: dict,
        current_edge: float,
        model_prob: float | None,
        next_price: float,
        remaining_usd: float,
        execution_stage: str,
    ) -> dict:
        replacement = {
            "city": order["city"],
            "market_date": order["market_date"],
            "bucket": order["bucket"],
            "side": str(order["side"]).upper(),
            "price": float(next_price),
            "size_usd": round(float(remaining_usd), 2),
            "edge": float(current_edge),
            "signal_source": "xgb",
            "variant": "xgb_base",
            "lead_hours": order.get("lead_hours"),
            "order_action": "BUY",
            "condition_id": order.get("condition_id"),
            "clob_token_id": order.get("clob_token_id"),
            "observed_max_source": order.get("observed_max_source", "metar"),
            "observed_max_age_min": order.get("observed_max_age_min", 0),
            "_execution_algo_hint": v2cfg.V2_D0_XGB_ALGO_NAME,
            "_attempt_started_at": order.get("attempt_started_at") or order.get("created_at"),
            "_repost_count": int(order.get("repost_count") or 0) + 1,
            "_execution_stage": execution_stage,
            "_reprice_cancel_clob_id": order.get("clob_order_id"),
            "_reprice_cancel_db_id": order.get("id"),
        }
        if model_prob is not None and math.isfinite(float(model_prob)):
            replacement["model_prob"] = float(model_prob)
        return replacement
```

- [ ] **Step 4: Implement `revalidate_d0_xgb_orders`**

In `v2/oms.py`, add a loop modeled on `revalidate_d1_yes_lotto_orders`. Use these exact decision inputs:

```python
from v2.d0_xgb_running_max_execution import final_cross_decision, next_passive_price
```

Rules inside the loop:

- Load `_get_open_d0_xgb_orders()`.
- Skip orders without `clob_order_id`.
- Get cumulative fills using `_get_recorded_cumulative_fill`.
- Get current edge context using `_get_current_edge_context(city, market_date, bucket, side)`.
- Treat `context["model_prob"]` as bucket YES probability.
- Choose retained edge floor:
  - YES: `V2_D0_XGB_YES_RETAINED_EDGE_MIN`
  - NO expensive: `V2_D0_XGB_NO_EXPENSIVE_RETAINED_EDGE_MIN`
  - other NO: `V2_D0_XGB_NO_RETAINED_EDGE_MIN`
- Read book depth using `_read_book_depth`.
- Repost via `next_passive_price` until either:
  - `attempt_age_s >= V2_D0_XGB_MAX_ATTEMPT_AGE_S`, or
  - `repost_count >= V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS`.
- Final cross via `final_cross_decision`.
- Use `_cancel_order(order, reason)` before marking terminal.
- Use `_build_d0_xgb_replacement_signal(...)` and `await self.on_signal(replacement)` for repost/cross.

Do not duplicate D1 YES lotto code into a shared abstraction in this task. Keep the D0 implementation explicit so review can verify side-specific retained edge handling.

- [ ] **Step 5: Add live revalidation loop and main task**

In `v2/oms.py`, add:

```python
    async def d0_xgb_revalidation_loop(self, interval_s: int | None = None):
        """Fast lifecycle loop for live D0 XGB running-max orders."""
        if self.mode != "live":
            log.info("D0 XGB revalidation skipped (mode=%s)", self.mode)
            return
        if interval_s is None:
            interval_s = v2cfg.V2_D0_XGB_REVAL_INTERVAL_S
        log.info("D0 XGB revalidation starting (interval=%ds)", interval_s)
        while True:
            try:
                await asyncio.sleep(interval_s)
                await self.revalidate_d0_xgb_orders()
            except asyncio.CancelledError:
                log.info("D0 XGB revalidation cancelled")
                break
            except Exception:
                log.exception("D0 XGB revalidation loop error — will retry")
```

In `v2/main.py`, where D1 YES lotto revalidation is started, add:

```python
        tasks.append(
            asyncio.create_task(
                oms.d0_xgb_revalidation_loop(),
                name="order_reval_d0_xgb",
            )
        )
```

In the task factory section, add:

```python
        task_factories["order_reval_d0_xgb"] = lambda: oms.d0_xgb_revalidation_loop()
```

- [ ] **Step 6: Run focused tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_policy.py tests/test_d0_xgb_running_max_execution.py tests/test_oms.py -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add v2/oms.py v2/main.py tests/test_d0_xgb_running_max_policy.py
git commit -m "feat: add d0 xgb fast limit escalation"
```

---

## Task 7: Add D0 XGB Metrics Report

**Files:**
- Create: `scripts/report_d0_xgb_running_max_metrics.py`
- Test: `tests/test_d0_xgb_running_max_metrics.py`

- [ ] **Step 1: Write failing metrics tests**

Create `tests/test_d0_xgb_running_max_metrics.py`:

```python
import sqlite3

from scripts.report_d0_xgb_running_max_metrics import build_report_from_conn


def setup_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            created_at TEXT,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            signal_source TEXT,
            status TEXT,
            mode TEXT,
            lead_hours INTEGER,
            execution_algo TEXT,
            execution_stage TEXT,
            terminal_reason TEXT,
            reject_reason TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE v2_positions (
            id INTEGER PRIMARY KEY,
            order_id INTEGER,
            status TEXT,
            realized_pnl REAL,
            mode TEXT
        )"""
    )
    return conn


def test_report_counts_d0_xgb_orders_by_status_and_side():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, "2026-05-13T12:00:00+00:00", "NYC", "2026-05-13", "70-71", "NO", 0.25, 25, 100, -0.08, "xgb", "filled", "live", 3, "d0_xgb_running_max_limit_escalation", "cross", "filled", None),
            (2, "2026-05-13T12:01:00+00:00", "NYC", "2026-05-13", "72-73", "YES", 0.12, 20, 166, 0.10, "xgb", "cancelled", "live", 3, "d0_xgb_running_max_limit_escalation", "improve_1", "cancel_stale", None),
            (3, "2026-05-13T12:02:00+00:00", "NYC", "2026-05-13", "74-75", "YES", 0.08, 0, 0, 0.16, "xgb", "rejected", "live", 3, "d0_xgb_running_max_limit_escalation", None, None, "d0_xgb_yes_lotto_15_plus_block"),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24)

    assert report["summary"]["order_count"] == 3
    assert report["summary"]["filled_count"] == 1
    assert report["summary"]["cancelled_count"] == 1
    assert report["summary"]["rejected_count"] == 1
    assert report["summary"]["side_counts"]["NO"] == 1
    assert report["summary"]["side_counts"]["YES"] == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: FAIL because script does not exist.

- [ ] **Step 3: Implement report script**

Create `scripts/report_d0_xgb_running_max_metrics.py`:

```python
from __future__ import annotations

import argparse
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

from db_router import get_conn
from v2 import config as v2cfg


def _row_dict(row) -> dict:
    return dict(row) if isinstance(row, sqlite3.Row) else dict(row)


def _price_tier(price) -> str:
    return v2cfg.d0_xgb_price_tier(price) or "unknown"


def _edge_bucket(edge) -> str:
    try:
        value = abs(float(edge))
    except (TypeError, ValueError):
        return "unknown"
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"


def build_report_from_conn(conn: sqlite3.Connection, *, mode: str = "live", hours: int = 24) -> dict:
    conn.row_factory = sqlite3.Row
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    rows = [
        _row_dict(row)
        for row in conn.execute(
            """SELECT id, created_at, city, market_date, bucket, side, price, size_usd,
                      shares, edge, signal_source, status, mode, lead_hours,
                      execution_algo, execution_stage, terminal_reason, reject_reason
               FROM v2_orders
               WHERE mode = ?
                 AND created_at >= ?
                 AND execution_algo = ?
               ORDER BY created_at DESC""",
            [mode, cutoff, v2cfg.V2_D0_XGB_ALGO_NAME],
        ).fetchall()
    ]

    side_counts = Counter(str(row.get("side") or "unknown").upper() for row in rows)
    status_counts = Counter(str(row.get("status") or "unknown").lower() for row in rows)
    tier_counts = Counter(_price_tier(row.get("price")) for row in rows)
    edge_counts = Counter(_edge_bucket(row.get("edge")) for row in rows)
    stage_counts = Counter(str(row.get("execution_stage") or "unknown") for row in rows)
    terminal_counts = Counter(
        str(row.get("terminal_reason") or row.get("reject_reason") or "unknown") for row in rows
    )

    summary = {
        "mode": mode,
        "hours": hours,
        "order_count": len(rows),
        "filled_count": status_counts.get("filled", 0),
        "cancelled_count": status_counts.get("cancelled", 0) + status_counts.get("canceled", 0),
        "rejected_count": status_counts.get("rejected", 0),
        "working_count": sum(status_counts.get(s, 0) for s in ("new", "sent", "acked", "partial")),
        "size_usd": round(sum(float(row.get("size_usd") or 0.0) for row in rows), 2),
        "side_counts": dict(side_counts),
        "status_counts": dict(status_counts),
        "tier_counts": dict(tier_counts),
        "edge_bucket_counts": dict(edge_counts),
        "execution_stage_counts": dict(stage_counts),
        "terminal_reason_counts": dict(terminal_counts),
    }
    return {"summary": summary, "orders": rows}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="live", choices=["live", "dry"])
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()
    conn = get_conn("trading")
    try:
        report = build_report_from_conn(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()
    print(report)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "feat: report d0 xgb running max metrics"
```

---

## Task 8: Add Dashboard Visibility

**Files:**
- Modify: `dashboard_v2_api.py`
- Test: `tests/test_d0_xgb_running_max_dashboard.py`

- [ ] **Step 1: Write failing dashboard tests**

Create `tests/test_d0_xgb_running_max_dashboard.py`:

```python
from dashboard_v2_api import _entry_strategy


def test_entry_strategy_labels_d0_xgb_running_max():
    assert (
        _entry_strategy("xgb", "d0_xgb_running_max_limit_escalation")
        == "d0_xgb_running_max"
    )
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py -q
```

Expected: FAIL because `_entry_strategy` returns `xgb`.

- [ ] **Step 3: Update dashboard strategy labeling**

In `dashboard_v2_api.py`, update `_entry_strategy`:

```python
    if algo == "d0_xgb_running_max_limit_escalation":
        return "d0_xgb_running_max"
```

Place it before the generic XGB return path.

- [ ] **Step 4: Add metrics endpoint**

At the imports near the D1 metrics import, add:

```python
from scripts.report_d0_xgb_running_max_metrics import build_report_from_conn as build_d0_xgb_report
```

Near `/api/d1-yes-lotto-metrics`, add:

```python
@app.get("/api/d0-xgb-running-max-metrics")
async def d0_xgb_running_max_metrics(mode: str = "live", hours: int = 24):
    hours = min(max(hours, 1), 168)
    conn = None
    try:
        conn = _get_db()
        return build_d0_xgb_report(conn, mode=mode, hours=hours)
    except Exception:
        log.exception("d0-xgb-running-max-metrics endpoint failed")
        return {
            "summary": {
                "mode": mode,
                "hours": hours,
                "order_count": 0,
                "filled_count": 0,
                "cancelled_count": 0,
                "rejected_count": 0,
                "working_count": 0,
                "size_usd": 0.0,
                "side_counts": {},
                "status_counts": {},
                "tier_counts": {},
                "edge_bucket_counts": {},
                "execution_stage_counts": {},
                "terminal_reason_counts": {},
            },
            "orders": [],
        }
    finally:
        if conn:
            conn.close()
```

- [ ] **Step 5: Run dashboard tests**

Run:

```bash
uv run pytest tests/test_d0_xgb_running_max_dashboard.py tests/test_dashboard_dry_budget_origin.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add dashboard_v2_api.py tests/test_d0_xgb_running_max_dashboard.py
git commit -m "feat: expose d0 xgb running max dashboard metrics"
```

---

## Task 9: Add Recurring Analytics TODO

**Files:**
- Modify: `docs/TODO.md`

- [ ] **Step 1: Add daily review item**

Append a short item to `docs/TODO.md`:

```markdown
## Daily D0 XGB Running Max Review

- Review `/api/d0-xgb-running-max-metrics?mode=live&hours=24`.
- Record PF, ROI, PnL, order count, fill count, reject count, cancel count, and working count.
- Break down by side, price tier, edge bucket, city, source freshness, and execution stage.
- Green: overall PF >= 1.5, NO PF >= 2.0, YES PF >= 1.2.
- Yellow: overall PF 1.1-1.5 or sparse fill count.
- Red: overall PF < 1.1, stale-source rejects spike, or retained edge at fill is below floor.
```

- [ ] **Step 2: Commit**

```bash
git add docs/TODO.md
git commit -m "docs: add d0 xgb daily review"
```

---

## Task 10: Regression, Smoke, And E2E Verification

**Files:**
- No code changes unless failures reveal defects.

- [ ] **Step 1: Run focused regression**

Run:

```bash
uv run pytest \
  tests/test_d0_xgb_running_max_execution.py \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_dashboard.py \
  tests/test_signal_engine_d0_xgb_dispatch.py \
  tests/test_async_station_collector.py \
  tests/test_d1_yes_lotto_balanced_execution.py \
  tests/test_oms.py \
  tests/test_dashboard_dry_budget_origin.py \
  -q
```

Expected: PASS.

- [ ] **Step 2: Run broader regression around config and wallet/dashboard**

Run:

```bash
uv run pytest \
  tests/test_v2_config.py \
  tests/test_wallet_intelligence_report.py \
  tests/test_validate_v1_v2.py \
  -q
```

Expected: PASS.

- [ ] **Step 3: Run smoke report commands**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode dry --hours 24
uv run python -m scripts.report_d1_yes_lotto_metrics --mode live --hours 24
```

Expected: all commands exit `0`. D0 report may show zero orders before deployment; that is acceptable.

- [ ] **Step 4: Run dashboard smoke endpoint locally**

If dashboard is running:

```bash
curl -s 'http://127.0.0.1:8000/api/d0-xgb-running-max-metrics?mode=live&hours=24' | head -c 500
```

Expected: JSON containing `"summary"` and `"orders"`.

- [ ] **Step 5: Run E2E dry/simulated OMS tests**

Run:

```bash
uv run pytest tests/test_e2e*.py -q --no-cov
```

This must include `tests/test_e2e_d0_xgb_running_max.py`.

Required D0 XGB E2E coverage:

1. Build a live OMS with fake exchange.
2. Submit a qualifying XGB D-0 NO signal with fresh source metadata.
3. Assert inserted order has `execution_algo = d0_xgb_running_max_limit_escalation`.
4. Simulate no fill and a better ask.
5. Run `revalidate_d0_xgb_orders`.
6. Assert a replacement order is inserted with `execution_stage` beginning `improve_`.
7. Simulate final cross after max attempts.
8. Assert crossed replacement remains a limit order at ask, not an unbounded market order.

Expected: PASS.

- [ ] **Step 6: Produce summary report**

Create a short report in the final response with:

| What | Why | How |
|---|---|---|
| Config | D0 XGB cap and filters | list final constants |
| OMS | order routing and escalation | list key methods |
| Dashboard | visibility | list endpoints/panels |
| Tests | verification | list commands and result |
| Operational readiness | remaining manual action | env flags/restart/review |

- [ ] **Step 7: Final commit if any fixes were needed**

```bash
git status --short
git add <changed-files>
git commit -m "fix: stabilize d0 xgb running max rollout"
```

Skip the commit if the worktree is clean.

---

## Acceptance Criteria

| Criterion | Target |
|---|---|
| Live eligibility | XGB D-0 YES and NO can pass, OLS cannot pass |
| Main exclusion | XGB D-0 YES lotto `edge >= 15%` is blocked |
| City coverage | All cities can pass if source quality is fresh |
| Source quality | Open-Meteo proxy is blocked live, stale/missing source blocks |
| Budget | Total D0 XGB cap `$2,500`, NO `$1,750`, YES `$750` |
| Order style | Initial and replacement orders are limit orders |
| Final cross | Marketable limit only, with retained edge floor |
| Dashboard | Open/recent/tradebook/rejected/cancelled D0 XGB rows are visible |
| Metrics | 24h live report includes side/tier/edge/status/stage/reason counts |
| Regression | D1 YES lotto tests still pass |

## Self-Review Notes

- Spec coverage: This plan covers strategy gates, all-city source downgrade, budget, limit escalation, dashboard visibility, recurring analytics, regression, smoke, and E2E.
- Placeholder scan: No `TBD` or intentionally vague implementation steps remain. The E2E task is conditional on the existing fake-exchange harness because that is the only part that depends on current test infrastructure.
- Type consistency: The strategy name is consistently `d0_xgb_running_max_limit_escalation`; model source is consistently `signal_source='xgb'` with `variant='xgb_base'`; D0 live eligibility is consistently exact `lead_hours == 0`.
