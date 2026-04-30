# V3 Phase 1 Skeleton And Core Types Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the first `weather_quant/` package slice with no production side effects: import-safe package skeleton, Pydantic boundary contracts, core time/temp utilities, stable IDs, and focused tests.

**Architecture:** V3 starts as a parallel package. V2 remains production and must not import `weather_quant` during Phase 1. Phase 1 only creates local pure-Python types/utilities and tests; it does not read or write production DBs, connect to Redis/Valkey, call CLOB, alter OMS/risk, or train models.

**Tech Stack:** Python 3.12+, `uv`, `pytest`, `ruff`, `pydantic>=2`, standard-library `dataclasses`, `datetime`, `zoneinfo`, `hashlib`, and `json`.

---

## File Structure

Create:

- `weather_quant/__init__.py` - package metadata only; no imports with side effects.
- `weather_quant/contracts.py` - Pydantic boundary payloads for forecast, market surface, payoff, decision, and order intent.
- `weather_quant/core/__init__.py` - core package marker.
- `weather_quant/core/config.py` - V3 namespace constants and import-safety rules.
- `weather_quant/core/ids.py` - deterministic IDs for markets, forecasts, surfaces, decisions, and evaluation runs.
- `weather_quant/core/temperature.py` - Celsius/Fahrenheit conversion, WU-style rounding, and simple bucket matching.
- `weather_quant/core/time.py` - UTC parsing and local market-day boundary helpers.
- `weather_quant/core/types.py` - shared literals and small dataclasses.
- `tests/test_weather_quant_import.py` - no-side-effect import guard.
- `tests/test_weather_quant_contracts.py` - contract validation and serialization tests.
- `tests/test_weather_quant_core.py` - IDs, time, and temperature tests.

Modify:

- `docs/STORIES.md` - add active V3 Phase 1 stories.
- `docs/TODO.md` - point the Phase 1 TODO at this plan and story section.

---

### Task 1: Package Skeleton And Import Guard

**Files:**
- Create: `weather_quant/__init__.py`
- Create: `weather_quant/core/__init__.py`
- Create: `weather_quant/core/config.py`
- Test: `tests/test_weather_quant_import.py`

- [ ] **Step 1: Write the failing import-safety tests**

```python
from __future__ import annotations

import importlib
import pkgutil
import sys


def test_weather_quant_imports_without_v2_or_db_router_side_effects():
    for name in list(sys.modules):
        if name == "weather_quant" or name.startswith("weather_quant."):
            sys.modules.pop(name)

    module = importlib.import_module("weather_quant")

    assert module.__version__
    assert "v2.main" not in sys.modules
    assert "db_router" not in sys.modules
    assert "trading.redeem" not in sys.modules


def test_weather_quant_submodules_import_cleanly():
    package = importlib.import_module("weather_quant")
    names = [item.name for item in pkgutil.walk_packages(package.__path__, "weather_quant.")]

    for name in names:
        importlib.import_module(name)

    assert "v2.main" not in sys.modules
    assert "db_router" not in sys.modules
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_weather_quant_import.py -q --override-ini addopts=""
```

Expected: FAIL with `ModuleNotFoundError: No module named 'weather_quant'`.

- [ ] **Step 3: Add minimal import-safe package files**

`weather_quant/__init__.py`:

```python
from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
```

`weather_quant/core/__init__.py`:

```python
from __future__ import annotations

__all__: list[str] = []
```

`weather_quant/core/config.py`:

```python
from __future__ import annotations

V3_REDIS_NAMESPACE = "pm:v3"
V3_MARKET_KEY_HIGHEST_TEMPERATURE = "highest_temperature"
V3_IMPORT_SAFETY_PROHIBITED_MODULES = frozenset(
    {
        "v2.main",
        "db_router",
        "trading.redeem",
    }
)
```

- [ ] **Step 4: Run test to verify it passes**

Run:

```bash
uv run pytest tests/test_weather_quant_import.py -q --override-ini addopts=""
```

Expected: `2 passed`.

- [ ] **Step 5: Run focused lint**

```bash
uv run ruff check weather_quant tests/test_weather_quant_import.py
uv run ruff format --check weather_quant tests/test_weather_quant_import.py
```

Expected: both pass.

- [ ] **Step 6: Commit**

```bash
git add weather_quant tests/test_weather_quant_import.py
git commit -m "feat: add weather quant package skeleton"
```

---

### Task 2: Pydantic Contract Layer

**Files:**
- Create: `weather_quant/contracts.py`
- Create: `weather_quant/core/types.py`
- Test: `tests/test_weather_quant_contracts.py`

- [ ] **Step 1: Write failing contract tests**

```python
from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from weather_quant.contracts import (
    BucketQuote,
    CandidateOrder,
    ForecastDistribution,
    MarketDecision,
    MarketSurface,
    OrderIntent,
    PayoffVector,
)


def test_forecast_distribution_requires_probabilities_sum_to_one():
    forecast = ForecastDistribution(
        forecast_distribution_id="forecast:test",
        market_key="highest_temperature",
        city="Taipei",
        market_date=date(2026, 5, 1),
        horizon_hours=24,
        model_version_id="ols:2026-04-30",
        calibration_version_id="cal:2026-04-30",
        cutoff_at=datetime(2026, 4, 30, 0, 0, tzinfo=UTC),
        bucket_probabilities={"31C": 0.4, "32C": 0.6},
    )

    assert forecast.bucket_probabilities == {"31C": 0.4, "32C": 0.6}

    with pytest.raises(ValidationError, match="sum to 1.0"):
        ForecastDistribution(
            forecast_distribution_id="forecast:bad",
            market_key="highest_temperature",
            city="Taipei",
            market_date=date(2026, 5, 1),
            horizon_hours=24,
            model_version_id="ols:2026-04-30",
            calibration_version_id="cal:2026-04-30",
            cutoff_at=datetime(2026, 4, 30, 0, 0, tzinfo=UTC),
            bucket_probabilities={"31C": 0.4, "32C": 0.4},
        )


def test_market_surface_rejects_crossed_or_missing_quotes():
    quote = BucketQuote(
        bucket="31C",
        yes_bid=0.20,
        yes_ask=0.22,
        no_bid=0.78,
        no_ask=0.80,
        yes_token_id="yes-token",
        no_token_id="no-token",
    )
    surface = MarketSurface(
        market_surface_id="surface:test",
        market_key="highest_temperature",
        city="Taipei",
        market_date=date(2026, 5, 1),
        captured_at=datetime(2026, 4, 30, 0, 1, tzinfo=UTC),
        quotes=(quote,),
    )

    assert surface.quotes[0].bucket == "31C"

    with pytest.raises(ValidationError, match="yes_bid must be <= yes_ask"):
        BucketQuote(bucket="31C", yes_bid=0.25, yes_ask=0.20, no_bid=0.75, no_ask=0.80)


def test_market_decision_trade_requires_selected_orders_and_payoff():
    order = CandidateOrder(bucket="31C", side="YES", limit_price=0.22, size=10.0)
    payoff = PayoffVector(
        payoff_vector_id="payoff:test",
        outcome_payoffs={"31C": 7.8, "32C": -2.2},
        expected_value=1.8,
        worst_case=-2.2,
        cost=2.2,
        max_exposure=2.2,
    )
    decision = MarketDecision(
        decision_id="decision:test",
        market_key="highest_temperature",
        city="Taipei",
        market_date=date(2026, 5, 1),
        horizon_hours=24,
        decided_at=datetime(2026, 4, 30, 0, 2, tzinfo=UTC),
        data_cutoff_at=datetime(2026, 4, 30, 0, 0, tzinfo=UTC),
        forecast_distribution_id="forecast:test",
        market_surface_id="surface:test",
        bucket_probabilities={"31C": 0.4, "32C": 0.6},
        candidate_orders=(order,),
        selected_orders=(order,),
        payoff_vector=payoff,
        decision="trade",
        reason_codes=("positive_ev",),
        model_version_ids=("ols:2026-04-30",),
        calibration_version_ids=("cal:2026-04-30",),
    )

    assert decision.decision == "trade"

    with pytest.raises(ValidationError, match="trade decisions require selected_orders"):
        decision.model_copy(update={"selected_orders": ()}, deep=True)


def test_order_intent_serializes_v2_oms_vocabulary_without_placing_order():
    intent = OrderIntent(
        order_intent_id="intent:test",
        decision_id="decision:test",
        market_key="highest_temperature",
        city="Taipei",
        market_date=date(2026, 5, 1),
        bucket="31C",
        side="YES",
        limit_price=0.22,
        size=10.0,
        time_in_force="GTC",
        trade_mode="shadow",
    )

    payload = intent.model_dump(mode="json")

    assert payload["trade_mode"] == "shadow"
    assert payload["side"] == "YES"
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_weather_quant_contracts.py -q --override-ini addopts=""
```

Expected: FAIL because `weather_quant.contracts` does not exist.

- [ ] **Step 3: Add shared type literals**

`weather_quant/core/types.py`:

```python
from __future__ import annotations

from typing import Literal

MarketKey = Literal["highest_temperature"]
OrderSide = Literal["YES", "NO"]
DecisionType = Literal["trade", "pass"]
TradeMode = Literal["shadow", "dry", "live"]
TimeInForce = Literal["GTC"]
```

- [ ] **Step 4: Add contract models**

Implement `weather_quant/contracts.py` with Pydantic `BaseModel` classes named in the tests. Use `ConfigDict(frozen=True)`, `field_validator` for price/probability bounds, and `model_validator(mode="after")` for cross-field checks:

- `ForecastDistribution`: bucket probabilities are finite, non-negative, and sum to `1.0` within `1e-6`.
- `BucketQuote`: bids/asks are in `[0, 1]`; `yes_bid <= yes_ask`; `no_bid <= no_ask`.
- `MarketSurface`: at least one quote.
- `CandidateOrder`: side is `YES`/`NO`; price in `(0, 1)`; size positive.
- `PayoffVector`: non-empty outcome payoffs and finite EV/worst/cost/exposure.
- `MarketDecision`: trade decisions require selected orders; pass decisions require no selected orders; probabilities sum to `1.0`.
- `OrderIntent`: `trade_mode` defaults to `shadow`; no method places an order.

- [ ] **Step 5: Run test to verify it passes**

Run:

```bash
uv run pytest tests/test_weather_quant_contracts.py -q --override-ini addopts=""
```

Expected: `4 passed`.

- [ ] **Step 6: Commit**

```bash
git add weather_quant/contracts.py weather_quant/core/types.py tests/test_weather_quant_contracts.py
git commit -m "feat: add v3 boundary contracts"
```

---

### Task 3: Core Time Utilities

**Files:**
- Create: `weather_quant/core/time.py`
- Test: `tests/test_weather_quant_core.py`

- [ ] **Step 1: Add failing UTC/local-day tests**

Add to `tests/test_weather_quant_core.py`:

```python
from __future__ import annotations

from datetime import UTC, datetime

from weather_quant.core.time import ensure_utc, local_market_day_start_utc


def test_ensure_utc_rejects_naive_datetime():
    naive = datetime(2026, 5, 1, 0, 0)

    try:
        ensure_utc(naive)
    except ValueError as exc:
        assert "timezone-aware" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_local_market_day_start_handles_dst_boundaries():
    spring = local_market_day_start_utc("America/New_York", "2026-03-08")
    fall = local_market_day_start_utc("America/New_York", "2026-11-01")

    assert spring == datetime(2026, 3, 8, 5, 0, tzinfo=UTC)
    assert fall == datetime(2026, 11, 1, 4, 0, tzinfo=UTC)
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_weather_quant_core.py -q --override-ini addopts=""
```

Expected: FAIL because `weather_quant.core.time` does not exist.

- [ ] **Step 3: Implement UTC/local-day helpers**

`weather_quant/core/time.py`:

```python
from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC)


def parse_market_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def local_market_day_start_utc(timezone_name: str, market_date: str | date) -> datetime:
    local_zone = ZoneInfo(timezone_name)
    local_date = parse_market_date(market_date)
    local_start = datetime.combine(local_date, time.min, tzinfo=local_zone)
    return local_start.astimezone(UTC)
```

- [ ] **Step 4: Run focused tests**

Run:

```bash
uv run pytest tests/test_weather_quant_core.py -q --override-ini addopts=""
```

Expected: time tests pass.

- [ ] **Step 5: Commit**

```bash
git add weather_quant/core/time.py tests/test_weather_quant_core.py
git commit -m "feat: add v3 time utilities"
```

---

### Task 4: Temperature And Bucket Utilities

**Files:**
- Create: `weather_quant/core/temperature.py`
- Test: `tests/test_weather_quant_core.py`

- [ ] **Step 1: Add failing temperature tests**

Append:

```python
from weather_quant.core.temperature import (
    c_to_f,
    f_to_c,
    temperature_matches_bucket,
    wu_round_c,
    wu_round_f,
)


def test_temperature_conversions_and_wu_rounding():
    assert c_to_f(0) == 32
    assert round(f_to_c(32), 6) == 0
    assert wu_round_f(72.5) == 73
    assert wu_round_c(31.49) == 31


def test_temperature_bucket_matching():
    assert temperature_matches_bucket(31, "31C")
    assert temperature_matches_bucket(31, "31°C")
    assert temperature_matches_bucket(31, "30-32C")
    assert temperature_matches_bucket(31, ">=31C")
    assert temperature_matches_bucket(31, "≤31C")
    assert not temperature_matches_bucket(30, "31C")
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_weather_quant_core.py -q --override-ini addopts=""
```

Expected: FAIL because `weather_quant.core.temperature` does not exist.

- [ ] **Step 3: Implement temperature helpers**

`weather_quant/core/temperature.py`:

```python
from __future__ import annotations

import math
import re


def c_to_f(value_c: float) -> float:
    return value_c * 9.0 / 5.0 + 32.0


def f_to_c(value_f: float) -> float:
    return (value_f - 32.0) * 5.0 / 9.0


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


def wu_round_f(value_f: float) -> int:
    return _round_half_up(value_f)


def wu_round_c(value_c: float) -> int:
    return _round_half_up(value_c)


def _bucket_numbers(bucket: str) -> list[int]:
    return [int(item) for item in re.findall(r"-?\d+", bucket)]


def temperature_matches_bucket(rounded_temp: int, bucket: str) -> bool:
    normalized = bucket.replace("°", "").replace(" ", "").upper()
    numbers = _bucket_numbers(normalized)
    if not numbers:
        return False
    if normalized.startswith((">=", "≥")):
        return rounded_temp >= numbers[0]
    if normalized.startswith(("<=", "≤")):
        return rounded_temp <= numbers[0]
    if "-" in normalized and len(numbers) >= 2:
        return numbers[0] <= rounded_temp <= numbers[1]
    return rounded_temp == numbers[0]
```

- [ ] **Step 4: Run focused tests**

Run:

```bash
uv run pytest tests/test_weather_quant_core.py -q --override-ini addopts=""
```

Expected: time and temperature tests pass.

- [ ] **Step 5: Commit**

```bash
git add weather_quant/core/temperature.py tests/test_weather_quant_core.py
git commit -m "feat: add v3 temperature utilities"
```

---

### Task 5: Stable IDs And Serialization Primitives

**Files:**
- Create: `weather_quant/core/ids.py`
- Test: `tests/test_weather_quant_core.py`

- [ ] **Step 1: Add failing ID tests**

Append:

```python
from weather_quant.core.ids import stable_id


def test_stable_id_is_deterministic_and_ordered():
    first = stable_id("market", city="Taipei", market_date="2026-05-01", bucket="31C")
    second = stable_id("market", bucket="31C", market_date="2026-05-01", city="Taipei")

    assert first == second
    assert first.startswith("market:")
    assert stable_id("market", city="Taipei") != stable_id("decision", city="Taipei")
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_weather_quant_core.py -q --override-ini addopts=""
```

Expected: FAIL because `weather_quant.core.ids` does not exist.

- [ ] **Step 3: Implement deterministic IDs**

`weather_quant/core/ids.py`:

```python
from __future__ import annotations

import hashlib
import json
from typing import Any


def stable_id(prefix: str, **parts: Any) -> str:
    if not prefix or ":" in prefix:
        raise ValueError("prefix must be non-empty and must not contain ':'")
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{digest}"
```

- [ ] **Step 4: Run focused tests**

Run:

```bash
uv run pytest tests/test_weather_quant_core.py -q --override-ini addopts=""
```

Expected: all core tests pass.

- [ ] **Step 5: Commit**

```bash
git add weather_quant/core/ids.py tests/test_weather_quant_core.py
git commit -m "feat: add v3 stable ids"
```

---

### Task 6: Phase 1 Story Tracker And Final Verification

**Files:**
- Modify: `docs/STORIES.md`
- Modify: `docs/TODO.md`
- Modify: `docs/CHANGELOG.md`

- [ ] **Step 1: Update story status after implementation**

In `docs/STORIES.md`, mark each Phase 1 story chunk complete only after its tests pass. Keep V2 production status explicit.

- [ ] **Step 2: Update changelog**

Add a `2026-04-30` entry summarizing the Phase 1 skeleton and explicitly stating:

- No live trading behavior changed.
- No OMS/risk/CLOB code changed.
- No DB files or migrations changed.
- `weather_quant` is not imported by V2 runtime modules.

- [ ] **Step 3: Run final focused verification**

```bash
uv run pytest tests/test_weather_quant_import.py tests/test_weather_quant_contracts.py tests/test_weather_quant_core.py -q --override-ini addopts=""
uv run ruff check weather_quant tests/test_weather_quant_import.py tests/test_weather_quant_contracts.py tests/test_weather_quant_core.py
uv run ruff format --check weather_quant tests/test_weather_quant_import.py tests/test_weather_quant_contracts.py tests/test_weather_quant_core.py
rg -n "weather_quant" v2 trading scripts dashboard_v2_api.py
git diff --check
git diff --name-only -- '*.db' 'data/**'
```

Expected:

- Focused tests pass.
- Ruff passes.
- `rg` shows no V2 runtime imports of `weather_quant`; script/doc/test mentions are acceptable if intentionally added.
- `git diff --check` has no output.
- DB/data diff has no output.

- [ ] **Step 4: Commit**

```bash
git add docs/STORIES.md docs/TODO.md docs/CHANGELOG.md
git commit -m "docs: update v3 phase1 story status"
```

---

## Self-Review Checklist

- Spec coverage: covers Phase 1 steps 1.1, 1.1a, 1.2, 1.3, and 1.4 from `docs/REFACTOR_GUIDE.md`.
- Production safety: no V2 runtime imports, no DB writes, no CLOB/OMS/Redis/launchd changes.
- TDD: every implementation task starts with a failing test and ends with focused verification.
- Placeholder scan: no `TBD`, `TODO`, or unspecified implementation steps remain.
