# D1 YES Lotto Sleeve Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a narrow D1-only YES lotto sleeve for the reviewed 19-city set, with separate allocations, hard safety gates, dashboard visibility, recurring analytics, and regression coverage.

**Architecture:** Keep this as a named sleeve, not a broad YES re-enable. Add explicit config helpers for D1 YES lotto eligibility and budget, route only qualifying live YES buys through OMS, cap live size separately from NO sizing, and expose the sleeve in dashboard/ops views. Existing NO D1/D2 policy remains unchanged.

**Tech Stack:** Python, SQLite, FastAPI dashboard backend, static HTML dashboard, pytest.

---

## Scope And Safety Boundary

This plan implements a D1 YES lotto sleeve with these exact requirements:

- Side: `YES` only.
- Lead: D1 only, using the existing rolling lead bucket `12 <= lead_hours <= 24`.
- Entry price: `0 < entry_price < 0.10`.
- Edge: `0 < edge < 0.15`. Negative or zero-edge YES buys are blocked even if they arrive from a non-standard dispatch path.
- Model source: allow `ols` and `xgb`, but track source separately.
- City set: exactly the 19 cities below.
- Initial allocation: equal weight across the 19-city sleeve.
- Initial cap: aggressive sleeve cap, separate from D1/D2 NO budget.
- Execution: use an edge-aware passive limit ladder. Post the full intended residual size, cancel stale unfilled residual quickly, refresh book and edge, then repost at a better passive limit only if the remaining order still has positive all-in YES edge. Never cross the ask; cap replacement prices at least one tick below best ask.
- Visibility: open positions, recent orders, tradebook, risk rejects, and sleeve summary.

City list:

```python
D1_YES_LOTTO_CITIES = (
    "Austin",
    "Buenos Aires",
    "Chengdu",
    "Chicago",
    "Chongqing",
    "Dallas",
    "Denver",
    "Hong Kong",
    "Istanbul",
    "Jakarta",
    "Mexico City",
    "Moscow",
    "Paris",
    "Shanghai",
    "Shenzhen",
    "Singapore",
    "Taipei",
    "Tel Aviv",
    "Toronto",
)
```

Safety defaults:

```python
V2_D1_YES_LOTTO_LIVE_ENABLED = True
V2_D1_YES_LOTTO_LIVE_BUDGET_USD = 1500.0
V2_D1_YES_LOTTO_MAX_SIZE_USD = 100.0
V2_D1_YES_LOTTO_MAX_ENTRY_PRICE = 0.10
V2_D1_YES_LOTTO_MIN_EDGE = 0.00
V2_D1_YES_LOTTO_MAX_ABS_EDGE = 0.15
V2_D1_YES_LOTTO_PASSIVE_TTL_S = 120
V2_D1_YES_LOTTO_ESCALATION_ENABLED = True
V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S = 30
V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS = 4
V2_D1_YES_LOTTO_ESCALATION_TICK_STEP = 0.01
V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE = 0.00
```

The global `V2_LIVE_ORDER_PLACEMENT_ENABLED` master switch still controls whether live CLOB orders may post. If that global switch is false, the sleeve will log rejects and remain non-posting.

## Findings Applied To This Plan

The current reviewed resolved slice supports a narrow D1 YES lotto sleeve, but only with hard filters and source-aware reporting.

| Finding | Plan Impact |
|---|---|
| OLS deduped latest D1 YES lotto slice had PF `1.41` equal-cost and `1.77` logged-size. | Allow OLS, but dedupe repeated same market/bucket/source events. |
| XGB deduped latest D1 YES lotto slice had PF `1.20` equal-cost and `1.11` logged-size. | Allow XGB, but monitor separately from OLS. |
| Both-source overlap had PF `1.38` equal-cost, but logged-size PF was roughly flat. | Do not require model agreement as a hard gate yet; use it as a dashboard dimension. |
| XGB qualifies while OLS latest says NO had PF `0.48` equal-cost and `0.35` logged-size. | Start that disagreement slice as shadow-only or blocked until fresh analytics says otherwise. |
| Raw repeated OLS events had PF below `1.0`. | Add per `(city, market_date, bucket, side, signal_source)` re-entry guard unless price/edge materially improves. |
| Passive GTC limits can be adversely selected. | Replace simple passive TTL with a short edge-aware cancel/reprice ladder that stays below the ask. |

The execution rule is not "post once and give up." The rule is "keep trying only while the edge still pays for the worse fill."

## File Structure

- Modify: `v2/config.py`
  - Add D1 YES lotto city roster, equal-weight allocations, budget constants, reject reasons, and eligibility helpers.
  - Expand default `V2_LIVE_CITIES` to include D1 YES lotto cities without merging YES lotto budget into NO allocations.

- Modify: `v2/oms.py`
  - Replace the blanket live YES reject with the D1 YES lotto policy helper.
  - Add D1 YES lotto live sizing cap before order insertion.
  - Add D1 YES lotto edge-aware order escalation: cancel stale residuals, refresh edge/book, and repost only if all-in edge remains positive.
  - Add a same-key re-entry guard so repeated OLS/XGB signals do not stack stale orders for the same market/bucket/source.
  - Preserve all existing NO D1/D2 policy behavior.

- Modify: `v2/execution.py`
  - Keep passive routing maker-first by preventing `PassiveLimit` from crossing the ask.
  - Add D1 YES lotto escalation constants/name only if OMS needs a distinct execution tag for dashboard and revalidation.

- Modify: `v2/clob_ws.py`
  - Include `best_bid` and `best_ask` in the Redis depth payload so OMS revalidation can refresh the book before reposting stale residuals.

- Modify: `v2/signal_engine.py`
  - Enforce the D1 YES lotto budget as a separate `$1,500` sleeve from D1/D2 NO.
  - Block non-qualifying live YES candidates before OMS dispatch and log `v2_signal_blocks` reasons.
  - Cap qualifying D1 YES lotto candidate size to the sleeve max.

- Modify: `dashboard_v2_api.py`
  - Add a D1 YES lotto sleeve summary endpoint and include sleeve fields on order/trade rows.

- Modify: `static/dashboard.html`
  - Add a compact D1 YES lotto panel and order filter.
  - Display the sleeve name in open positions, recent orders, and tradebook rows.

- Create: `scripts/report_d1_yes_lotto_metrics.py`
  - Produce recurring 24h/48h/7d markdown or JSON metrics from `v2_orders` and `v2_positions`.

- Modify: `tests/test_v2_config.py`
  - Test city roster, allocation sum, env overrides, and helper functions.

- Modify: `tests/test_oms.py`
  - Test live YES lotto policy allows only the intended sleeve and rejects non-qualifying YES.
  - Test stale D1 YES lotto orders cancel and reprice only when refreshed edge remains positive.
  - Test repeated same-key OLS events do not create stacked live orders.

- Modify: `tests/test_execution_yes_lotto.py`
  - Keep existing passive routing tests, add one assertion that D1 sleeve-qualified orders select `d1_yes_lotto_limit_escalation` when escalation is enabled.

- Create: `tests/test_d1_yes_lotto_sleeve.py`
  - Test dashboard API summary and report script.

- Modify: `tests/test_e2e_yes_lotto_passive.py`
  - Add one E2E live-mock flow for D1 YES lotto sleeve policy through OMS to passive order placement.

---

### Task 1: Add D1 YES Lotto Config And Allocation Helpers

**Files:**
- Modify: `v2/config.py`
- Modify: `tests/test_v2_config.py`

- [ ] **Step 1: Write failing config tests**

Append these tests to `tests/test_v2_config.py`:

```python
def test_d1_yes_lotto_default_city_set_and_allocations(monkeypatch):
    monkeypatch.delenv("V2_LIVE_CITIES", raising=False)
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    expected = {
        "Austin",
        "Buenos Aires",
        "Chengdu",
        "Chicago",
        "Chongqing",
        "Dallas",
        "Denver",
        "Hong Kong",
        "Istanbul",
        "Jakarta",
        "Mexico City",
        "Moscow",
        "Paris",
        "Shanghai",
        "Shenzhen",
        "Singapore",
        "Taipei",
        "Tel Aviv",
        "Toronto",
    }

    assert cfg.V2_D1_YES_LOTTO_LIVE_CITIES == expected
    assert "NYC" not in cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    assert "Wuhan" not in cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    assert set(cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS) == expected
    assert sum(cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS.values()) == pytest.approx(1.0)
    for city in expected:
        assert cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS[city] == pytest.approx(1.0 / 19.0)
    assert expected <= cfg.V2_LIVE_CITIES
    assert cfg.V2_D1_YES_LOTTO_LIVE_BUDGET_USD == pytest.approx(1500.0)
    assert cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD == pytest.approx(100.0)
    assert cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE == pytest.approx(0.10)
    assert cfg.V2_D1_YES_LOTTO_MIN_EDGE == pytest.approx(0.00)
    assert cfg.V2_D1_YES_LOTTO_MAX_ABS_EDGE == pytest.approx(0.15)
    assert cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S == 120
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED is True
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S == 30
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS == 4
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP == pytest.approx(0.01)
    assert cfg.V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE == pytest.approx(0.00)


def test_d1_yes_lotto_env_city_override_uses_equal_weights(monkeypatch):
    monkeypatch.setenv("V2_D1_YES_LOTTO_LIVE_CITIES", "Austin,Toronto")

    cfg = _reload_v2_config()

    assert cfg.V2_D1_YES_LOTTO_LIVE_ALLOCATIONS == {
        "Austin": pytest.approx(0.5),
        "Toronto": pytest.approx(0.5),
    }
    assert cfg.V2_D1_YES_LOTTO_LIVE_CITIES == {"Austin", "Toronto"}


def test_d1_yes_lotto_policy_helper(monkeypatch):
    monkeypatch.delenv("V2_D1_YES_LOTTO_LIVE_CITIES", raising=False)

    cfg = _reload_v2_config()

    assert cfg.live_yes_lotto_reject_reason(
        city="Austin",
        lead_hours=24,
        side="YES",
        price=0.09,
        edge=0.10,
        signal_source="ols",
    ) is None
    assert cfg.live_yes_lotto_reject_reason(
        city="NYC",
        lead_hours=24,
        side="YES",
        price=0.09,
        edge=0.10,
        signal_source="ols",
    ) == cfg.V2_D1_YES_LOTTO_CITY_REJECT_REASON
    assert cfg.live_yes_lotto_reject_reason(
        city="Austin",
        lead_hours=48,
        side="YES",
        price=0.09,
        edge=0.10,
        signal_source="ols",
    ) == cfg.V2_LIVE_BUY_NOT_D1_REJECT_REASON
    assert cfg.live_yes_lotto_reject_reason(
        city="Austin",
        lead_hours=24,
        side="YES",
        price=0.10,
        edge=0.10,
        signal_source="ols",
    ) == cfg.V2_D1_YES_LOTTO_PRICE_REJECT_REASON
    assert cfg.live_yes_lotto_reject_reason(
        city="Austin",
        lead_hours=24,
        side="YES",
        price=0.09,
        edge=0.0,
        signal_source="ols",
    ) == cfg.V2_D1_YES_LOTTO_EDGE_REJECT_REASON
    assert cfg.live_yes_lotto_reject_reason(
        city="Austin",
        lead_hours=24,
        side="YES",
        edge=0.15,
        price=0.09,
        signal_source="ols",
    ) == cfg.V2_D1_YES_LOTTO_EDGE_REJECT_REASON
    assert cfg.live_yes_lotto_reject_reason(
        city="Austin",
        lead_hours=24,
        side="YES",
        price=0.09,
        edge=0.10,
        signal_source="unknown",
    ) == cfg.V2_D1_YES_LOTTO_SOURCE_REJECT_REASON
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
pytest tests/test_v2_config.py::test_d1_yes_lotto_default_city_set_and_allocations \
  tests/test_v2_config.py::test_d1_yes_lotto_env_city_override_uses_equal_weights \
  tests/test_v2_config.py::test_d1_yes_lotto_policy_helper -v
```

Expected: FAIL with missing `V2_D1_YES_LOTTO_*` attributes.

- [ ] **Step 3: Add config constants and helpers**

In `v2/config.py`, after `V2_NO_EMPTY_BOOK_PASSIVE_REJECT_REASON`, add:

```python
V2_D1_YES_LOTTO_LIVE_ENABLED = _env_bool("V2_D1_YES_LOTTO_LIVE_ENABLED", True)
V2_D1_YES_LOTTO_LIVE_BUDGET_USD = _env_float_strict(
    "V2_D1_YES_LOTTO_LIVE_BUDGET_USD",
    1500.0,
    min_value=1.0,
)
V2_D1_YES_LOTTO_MAX_SIZE_USD = _env_float_strict(
    "V2_D1_YES_LOTTO_MAX_SIZE_USD",
    100.0,
    min_value=1.0,
)
V2_D1_YES_LOTTO_MAX_ENTRY_PRICE = _env_float_strict(
    "V2_D1_YES_LOTTO_MAX_ENTRY_PRICE",
    0.10,
)
V2_D1_YES_LOTTO_MIN_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_MIN_EDGE",
    0.0,
)
V2_D1_YES_LOTTO_MAX_ABS_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_MAX_ABS_EDGE",
    0.15,
)
V2_D1_YES_LOTTO_PASSIVE_TTL_S = _env_int_strict(
    "V2_D1_YES_LOTTO_PASSIVE_TTL_S",
    120,
    min_value=30,
)
V2_D1_YES_LOTTO_ESCALATION_ENABLED = _env_bool("V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S = _env_int_strict(
    "V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S",
    30,
    min_value=10,
)
V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS = _env_int_strict(
    "V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS",
    4,
    min_value=1,
)
V2_D1_YES_LOTTO_ESCALATION_TICK_STEP = _env_float_strict(
    "V2_D1_YES_LOTTO_ESCALATION_TICK_STEP",
    0.01,
)
V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE = _env_float_strict(
    "V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE",
    0.0,
)
V2_D1_YES_LOTTO_DISABLED_REJECT_REASON = "d1_yes_lotto_disabled"
V2_D1_YES_LOTTO_CITY_REJECT_REASON = "d1_yes_lotto_city_not_live"
V2_D1_YES_LOTTO_PRICE_REJECT_REASON = "d1_yes_lotto_price_not_lotto"
V2_D1_YES_LOTTO_EDGE_REJECT_REASON = "d1_yes_lotto_abs_edge_too_high"
V2_D1_YES_LOTTO_SOURCE_REJECT_REASON = "d1_yes_lotto_unsupported_source"
```

After `_DEFAULT_D2_NO_LIVE_ALLOCATIONS`, add:

```python
_DEFAULT_D1_YES_LOTTO_LIVE_CITY_LIST = (
    "Austin",
    "Buenos Aires",
    "Chengdu",
    "Chicago",
    "Chongqing",
    "Dallas",
    "Denver",
    "Hong Kong",
    "Istanbul",
    "Jakarta",
    "Mexico City",
    "Moscow",
    "Paris",
    "Shanghai",
    "Shenzhen",
    "Singapore",
    "Taipei",
    "Tel Aviv",
    "Toronto",
)
_DEFAULT_D1_YES_LOTTO_LIVE_ALLOCATIONS = {
    city: 1.0 / len(_DEFAULT_D1_YES_LOTTO_LIVE_CITY_LIST)
    for city in _DEFAULT_D1_YES_LOTTO_LIVE_CITY_LIST
}
```

After `V2_D2_NO_LIVE_ALLOCATIONS`, add:

```python
V2_D1_YES_LOTTO_LIVE_ALLOCATIONS = _allocations_from_env_or_default(
    "V2_D1_YES_LOTTO_LIVE_CITIES",
    _DEFAULT_D1_YES_LOTTO_LIVE_ALLOCATIONS,
)
V2_D1_YES_LOTTO_LIVE_CITIES = set(V2_D1_YES_LOTTO_LIVE_ALLOCATIONS)
```

Change:

```python
_DEFAULT_LIVE_CITIES = set(_DEFAULT_LIVE_ALLOCATIONS)
```

to:

```python
_DEFAULT_LIVE_CITIES = set(_DEFAULT_LIVE_ALLOCATIONS) | V2_D1_YES_LOTTO_LIVE_CITIES
```

After `live_no_budget_for_lead`, add:

```python
def is_d1_yes_lotto_live_lead_hours(lead_hours: int | None) -> bool:
    """Return True for D1 YES lotto live policy lead."""
    return live_no_lead_bucket(lead_hours) == 24


def live_yes_lotto_budget_for_lead(lead_hours: int | None) -> float:
    """Return configured D1 YES lotto sleeve budget in USD."""
    if is_d1_yes_lotto_live_lead_hours(lead_hours):
        return V2_D1_YES_LOTTO_LIVE_BUDGET_USD
    return 0.0


def live_yes_lotto_allocation_for_city(city: str) -> float:
    """Return D1 YES lotto city allocation for sleeve sizing."""
    return V2_D1_YES_LOTTO_LIVE_ALLOCATIONS.get(city, 0.0)


def live_yes_lotto_reject_reason(
    *,
    city: str,
    lead_hours: int | None,
    side: str,
    price: float | None,
    edge: float | None,
    signal_source: str,
) -> str | None:
    """Return reject reason for live YES buys, or None for D1 YES lotto sleeve."""
    if not V2_D1_YES_LOTTO_LIVE_ENABLED:
        return V2_D1_YES_LOTTO_DISABLED_REJECT_REASON
    if str(side or "").upper() != "YES":
        return V2_LIVE_BUY_INVALID_SIDE_REJECT_REASON
    if not is_d1_yes_lotto_live_lead_hours(lead_hours):
        return V2_LIVE_BUY_NOT_D1_REJECT_REASON
    if city not in V2_D1_YES_LOTTO_LIVE_CITIES:
        return V2_D1_YES_LOTTO_CITY_REJECT_REASON
    if str(signal_source or "ols").lower() not in {"ols", "xgb"}:
        return V2_D1_YES_LOTTO_SOURCE_REJECT_REASON
    try:
        entry_price = float(price)
    except (TypeError, ValueError):
        return V2_LIVE_NO_MISSING_PRICE_REJECT_REASON
    if not (entry_price > 0.0 and entry_price < V2_D1_YES_LOTTO_MAX_ENTRY_PRICE):
        return V2_D1_YES_LOTTO_PRICE_REJECT_REASON
    try:
        raw_edge = float(edge)
    except (TypeError, ValueError):
        return V2_LIVE_NO_MISSING_EDGE_REJECT_REASON
    if not (raw_edge > V2_D1_YES_LOTTO_MIN_EDGE and raw_edge < V2_D1_YES_LOTTO_MAX_ABS_EDGE):
        return V2_D1_YES_LOTTO_EDGE_REJECT_REASON
    return None
```

- [ ] **Step 4: Run config tests**

Run:

```bash
pytest tests/test_v2_config.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add v2/config.py tests/test_v2_config.py
git commit -m "feat: add d1 yes lotto sleeve config"
```

---

### Task 2: Allow Only D1 YES Lotto Through Live OMS Policy

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write failing OMS policy tests**

Append these tests inside the existing live policy test class in `tests/test_oms.py`:

```python
def test_live_buy_allows_d1_yes_lotto_sleeve(self, monkeypatch):
    from unittest.mock import MagicMock

    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    oms = OMS(exchange=MagicMock(), mode="live")

    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "size_usd": 25.0,
        "edge": 0.12,
        "signal_source": "ols",
        "lead_hours": 24,
    }

    assert oms._live_buy_policy_reject_reason(signal) is None


def test_live_buy_rejects_yes_lotto_outside_roster(self):
    from unittest.mock import MagicMock

    from v2 import config as v2cfg
    from v2.oms import OMS

    oms = OMS(exchange=MagicMock(), mode="live")
    signal = {
        "city": "NYC",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "size_usd": 25.0,
        "edge": 0.12,
        "signal_source": "ols",
        "lead_hours": 24,
    }

    assert oms._live_buy_policy_reject_reason(signal) == v2cfg.V2_D1_YES_LOTTO_CITY_REJECT_REASON


def test_live_buy_rejects_yes_lotto_high_edge(self):
    from unittest.mock import MagicMock

    from v2 import config as v2cfg
    from v2.oms import OMS

    oms = OMS(exchange=MagicMock(), mode="live")
    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "size_usd": 25.0,
        "edge": 0.16,
        "signal_source": "xgb",
        "lead_hours": 24,
    }

    assert oms._live_buy_policy_reject_reason(signal) == v2cfg.V2_D1_YES_LOTTO_EDGE_REJECT_REASON


def test_live_d1_yes_lotto_size_is_capped(self, monkeypatch):
    import asyncio
    import uuid
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_SIZE_USD", 100.0)
    oms = OMS(exchange=MagicMock(), mode="live")

    signal = {
        "signal_id": 5151,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": f"test_d1_yes_lotto_{uuid.uuid4().hex[:6]}",
        "side": "YES",
        "price": 0.09,
        "size_usd": 250.0,
        "edge": 0.12,
        "signal_source": "xgb",
        "lead_hours": 24,
        "local_hour": 9,
        "hours_to_peak": 6.0,
        "clob_token_id": "token_d1_yes_lotto",
    }

    async def _run():
        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_insert_order", return_value=5151) as mock_insert,
            patch.object(
                oms,
                "_read_book_depth",
                new_callable=AsyncMock,
                return_value={"ask_depth": 0, "bid_depth": 0},
            ),
            patch.object(oms, "_place_live_order", new_callable=AsyncMock),
        ):
            result = await oms.on_signal(signal)
        return result, mock_insert

    result, mock_insert = asyncio.run(_run())

    assert result is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted["size_usd"] == pytest.approx(100.0)
    assert inserted["shares"] == pytest.approx(100.0 / 0.09)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
pytest tests/test_oms.py::TestLiveBuyPolicy::test_live_buy_allows_d1_yes_lotto_sleeve \
  tests/test_oms.py::TestLiveBuyPolicy::test_live_buy_rejects_yes_lotto_outside_roster \
  tests/test_oms.py::TestLiveBuyPolicy::test_live_buy_rejects_yes_lotto_high_edge \
  tests/test_oms.py::TestLiveBuyPolicy::test_live_d1_yes_lotto_size_is_capped -v
```

Expected: FAIL because live YES is still blanket-rejected.

- [ ] **Step 3: Replace blanket live YES reject with D1 YES lotto helper**

In `v2/oms.py`, inside `_live_buy_policy_reject_reason`, replace:

```python
if side == "YES":
    return v2cfg.V2_YES_LIVE_BUY_DISABLED_REJECT_REASON
```

with:

```python
if side == "YES":
    return v2cfg.live_yes_lotto_reject_reason(
        city=str(signal.get("city") or ""),
        lead_hours=signal.get("lead_hours"),
        side=side,
        price=signal.get("price"),
        edge=signal.get("edge"),
        signal_source=str(signal.get("signal_source", "ols") or "ols"),
    )
```

- [ ] **Step 4: Add OMS D1 YES lotto sizing cap**

In `v2/oms.py`, after `_apply_xgb_live_sizing_controls`, add:

```python
def _apply_d1_yes_lotto_live_sizing_controls(self, signal: dict, size: float) -> float:
    """Apply the D1 YES lotto sleeve max order size in live mode only."""
    if self.mode != "live":
        return size
    order_action = str(signal.get("order_action", "BUY") or "BUY").upper()
    if order_action != "BUY":
        return size
    if str(signal.get("side") or "").upper() != "YES":
        return size
    reject_reason = v2cfg.live_yes_lotto_reject_reason(
        city=str(signal.get("city") or ""),
        lead_hours=signal.get("lead_hours"),
        side=str(signal.get("side") or ""),
        price=signal.get("price"),
        edge=signal.get("edge"),
        signal_source=str(signal.get("signal_source", "ols") or "ols"),
    )
    if reject_reason is not None:
        return size
    return round(min(float(size or 0.0), v2cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD), 2)
```

In `on_signal`, immediately after:

```python
size = self._apply_xgb_live_sizing_controls(signal, size)
```

add:

```python
size = self._apply_d1_yes_lotto_live_sizing_controls(signal, size)
```

- [ ] **Step 5: Run OMS tests**

Run:

```bash
pytest tests/test_oms.py tests/test_execution_yes_lotto.py tests/test_e2e_yes_lotto_passive.py -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: allow d1 yes lotto live policy"
```

---

### Task 2A: Add Edge-Aware D1 YES Lotto Limit Escalation

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write failing edge-aware escalation tests**

Append these tests near `TestOrderRevalidation` in `tests/test_oms.py`:

```python
def test_d1_yes_lotto_revalidation_ttl_uses_sleeve_ttl(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    oms = OMS(exchange=None, mode="live")

    order = {
        "side": "YES",
        "price": 0.09,
        "lead_hours": 24,
        "execution_algo": "d1_yes_lotto_limit_escalation",
    }

    assert oms._revalidation_ttl_for_order(order, 21600) == 120


def test_d1_yes_lotto_all_in_edge_includes_taker_fee(monkeypatch):
    from v2.oms import OMS

    oms = OMS(exchange=None, mode="live")
    signal = {
        "price": 0.08,
        "edge": 0.03,
    }

    # implied model probability = 0.11.
    # taker fee at 0.09 = 0.05 * 0.09 * 0.91 = 0.004095.
    # all-in edge = 0.11 - 0.09 - 0.004095 = 0.015905.
    assert oms._d1_yes_lotto_all_in_edge(signal, 0.09) == pytest.approx(0.015905)


def test_d1_yes_lotto_max_executable_price_caps_at_lotto_price(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_ENTRY_PRICE", 0.10)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE", 0.00)
    oms = OMS(exchange=None, mode="live")

    signal = {
        "price": 0.07,
        "edge": 0.05,
    }

    assert oms._d1_yes_lotto_max_executable_price(signal) == pytest.approx(0.09)


def test_d1_yes_lotto_next_price_uses_best_ask_when_edge_positive(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_TICK_STEP", 0.01)
    oms = OMS(exchange=None, mode="live")
    signal = {
        "price": 0.07,
        "edge": 0.05,
    }

    assert oms._d1_yes_lotto_next_limit_price(
        signal=signal,
        current_price=0.07,
        bid=0.07,
        ask=0.09,
    ) == pytest.approx(0.09)


def test_d1_yes_lotto_next_price_returns_none_when_edge_disappears(monkeypatch):
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_TICK_STEP", 0.01)
    oms = OMS(exchange=None, mode="live")
    signal = {
        "price": 0.09,
        "edge": 0.001,
    }

    assert oms._d1_yes_lotto_next_limit_price(
        signal=signal,
        current_price=0.09,
        bid=0.09,
        ask=0.10,
    ) is None


def test_d1_yes_lotto_revalidation_cancels_stale_order(monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock, patch

    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    oms = OMS(exchange=None, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    orders = [
        {
            "id": 9901,
            "city": "Austin",
            "market_date": "2099-01-02",
            "bucket": "99+",
            "side": "YES",
            "price": 0.09,
            "edge": 0.12,
            "clob_order_id": "clob-d1-yes-lotto-stale",
            "status": "acked",
            "created_at": old_time,
            "lead_hours": 24,
            "size_usd": 10.0,
            "execution_algo": "d1_yes_lotto_limit_escalation",
        }
    ]

    async def _run():
        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=orders),
            patch.object(oms, "_cancel_order", new_callable=AsyncMock, return_value=True) as mock_cancel,
        ):
            stats = await oms.revalidate_open_orders()
        return stats, mock_cancel

    stats, mock_cancel = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["cancelled"] == 1
    assert stats["kept"] == 0
    assert "ttl_expired" in mock_cancel.call_args.args[1]
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
pytest tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_revalidation_ttl_uses_sleeve_ttl \
  tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_all_in_edge_includes_taker_fee \
  tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_max_executable_price_caps_at_lotto_price \
  tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_next_price_uses_best_ask_when_edge_positive \
  tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_next_price_returns_none_when_edge_disappears \
  tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_revalidation_cancels_stale_order -v
```

Expected: FAIL because D1 YES lotto still uses the generic `YES_LOTTO_PASSIVE_TIMEOUT_S` of 900 seconds and the OMS has no sleeve-specific edge-aware escalation helpers yet.

- [ ] **Step 3: Add D1 YES lotto stale TTL predicate and edge helpers**

In `v2/oms.py`, after `_is_live_d1_d2_no_order`, add:

```python
def _is_live_d1_yes_lotto_order(self, order: dict) -> bool:
    """Return True for live D1 YES lotto open orders."""
    if self.mode != "live":
        return False
    if str(order.get("side") or "").upper() != "YES":
        return False
    try:
        price = float(order.get("price"))
    except (TypeError, ValueError):
        return False
    if not (price > 0.0 and price < v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE):
        return False
    if not v2cfg.is_d1_yes_lotto_live_lead_hours(order.get("lead_hours")):
        return False
    return order.get("execution_algo") in (
        "passive_limit_yes_lotto",
        "d1_yes_lotto_limit_escalation",
    )


def _d1_yes_lotto_implied_model_prob(self, signal: dict) -> float | None:
    """Return model YES probability implied by price + edge."""
    for key in ("model_prob", "prob", "yes_prob", "p_yes"):
        value = signal.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
    try:
        return float(signal.get("price")) + float(signal.get("edge"))
    except (TypeError, ValueError):
        return None


def _d1_yes_lotto_taker_fee_per_share(self, price: float) -> float:
    """Conservative weather taker fee estimate in probability-price units."""
    return 0.05 * float(price) * (1.0 - float(price))


def _d1_yes_lotto_all_in_edge(self, signal: dict, candidate_price: float) -> float | None:
    """Return edge after paying candidate price and conservative taker fee."""
    model_prob = self._d1_yes_lotto_implied_model_prob(signal)
    if model_prob is None:
        return None
    price = float(candidate_price)
    return model_prob - price - self._d1_yes_lotto_taker_fee_per_share(price)


def _d1_yes_lotto_max_executable_price(self, signal: dict) -> float | None:
    """Highest lotto-limit price that still keeps positive all-in edge."""
    tick = 0.01
    max_strict_lotto_price = v2cfg.V2_D1_YES_LOTTO_MAX_ENTRY_PRICE - tick
    best_price = None
    cents = int(round(max_strict_lotto_price * 100))
    for cent in range(1, cents + 1):
        candidate_price = round(cent / 100.0, 2)
        all_in_edge = self._d1_yes_lotto_all_in_edge(signal, candidate_price)
        if all_in_edge is None:
            continue
        if all_in_edge > v2cfg.V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE:
            best_price = candidate_price
    return best_price


def _d1_yes_lotto_next_limit_price(
    self,
    signal: dict,
    current_price: float,
    bid: float,
    ask: float,
) -> float | None:
    """Choose the next D1 YES lotto replacement limit price.

    This can improve the passive bid only when all-in edge remains positive
    after conservative taker-fee accounting. It never posts at or above the
    10c lotto cap, and it stays at least one tick below the best ask.
    """
    max_price = self._d1_yes_lotto_max_executable_price(signal)
    if max_price is None:
        return None

    current_price = float(current_price or 0.0)
    bid = float(bid or 0.0)
    ask = float(ask or 0.0)
    step = float(v2cfg.V2_D1_YES_LOTTO_ESCALATION_TICK_STEP)

    if ask > 0:
        passive_ceiling = round(max(0.0, ask - step), 2)
        if passive_ceiling <= 0.0:
            return None
        max_price = min(max_price, passive_ceiling)

    base = max(current_price, bid)
    next_price = round(min(max_price, base + step), 2)
    if next_price <= current_price:
        return None
    return next_price
```

- [ ] **Step 4: Use sleeve TTL before the generic YES lotto TTL**

In `_revalidation_ttl_for_order`, replace:

```python
if self.mode == "live":
```

with:

```python
if self._is_live_d1_yes_lotto_order(order):
    return v2cfg.V2_D1_YES_LOTTO_PASSIVE_TTL_S

if self.mode == "live":
```

This preserves the generic YES lotto TTL for other segments while making this sleeve short-lived.

- [ ] **Step 5: Add an explicit execution tag for this sleeve**

In `v2/execution.py`, after `YES_LOTTO_PASSIVE_ALGO_NAME`, add:

```python
D1_YES_LOTTO_ESCALATION_ALGO_NAME = "d1_yes_lotto_limit_escalation"
```

In `v2/oms.py`, use this tag for qualifying D1 YES lotto orders when escalation is enabled:

```python
if (
    v2cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED
    and str(signal.get("side") or "").upper() == "YES"
    and v2cfg.live_yes_lotto_reject_reason(
        city=str(signal.get("city") or ""),
        lead_hours=signal.get("lead_hours"),
        side=str(signal.get("side") or ""),
        price=signal.get("price"),
        edge=signal.get("edge"),
        signal_source=str(signal.get("signal_source", "ols") or "ols"),
    ) is None
):
    signal["_execution_algo_hint"] = "d1_yes_lotto_limit_escalation"
```

This makes the order visible in dashboard and tradebook as an escalation-managed D1 YES lotto order, not a generic passive YES lotto order.

- [ ] **Step 6: Run revalidation tests**

Run:

```bash
pytest tests/test_oms.py::TestOrderRevalidation -v
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add v2/oms.py v2/execution.py tests/test_oms.py
git commit -m "feat: add d1 yes lotto edge-aware escalation"
```

---

### Task 2B: Add Same-Key Re-Entry Guard

**Files:**
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write failing duplicate-order test**

Append this test near the D1 YES lotto OMS tests in `tests/test_oms.py`:

```python
def test_live_buy_rejects_duplicate_active_d1_yes_lotto_key(monkeypatch, tmp_path):
    from datetime import datetime, timezone

    from db_router import get_conn
    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    oms = OMS(exchange=None, mode="live")

    conn = get_conn("trading")
    conn.execute(
        """
        INSERT INTO v2_orders
            (city, market_date, bucket, side, price, size_usd, status, mode,
             signal_source, lead_hours, execution_algo, created_at, updated_at)
        VALUES
            ('Austin', '2099-01-02', '99+', 'YES', 0.08, 10.0, 'acked', 'live',
             'ols', 24, 'd1_yes_lotto_limit_escalation', ?, ?)
        """,
        (datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()

    signal = {
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.08,
        "edge": 0.10,
        "lead_hours": 24,
        "signal_source": "ols",
        "order_action": "BUY",
    }

    assert oms._live_buy_policy_reject_reason(signal) == "d1_yes_lotto_duplicate_active_key"
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
pytest tests/test_oms.py::TestLiveBuyPolicy::test_live_buy_rejects_duplicate_active_d1_yes_lotto_key -v
```

Expected: FAIL because the OMS does not yet check active same-key D1 YES lotto exposure.

- [ ] **Step 3: Add duplicate-key helper**

In `v2/oms.py`, add this helper near the live buy policy helpers:

```python
def _has_active_d1_yes_lotto_key(self, signal: dict) -> bool:
    """Return True when this exact sleeve key already has an active live order."""
    if self.mode != "live":
        return False
    if str(signal.get("side") or "").upper() != "YES":
        return False

    key = (
        str(signal.get("city") or ""),
        str(signal.get("market_date") or ""),
        str(signal.get("bucket") or ""),
        str(signal.get("side") or "").upper(),
        str(signal.get("signal_source") or "ols").lower(),
    )
    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            """
            SELECT 1
            FROM v2_orders
            WHERE city = ?
              AND market_date = ?
              AND bucket = ?
              AND side = ?
              AND LOWER(COALESCE(signal_source, 'ols')) = ?
              AND mode = 'live'
              AND status IN ('new', 'sent', 'acked', 'partial')
              AND execution_algo IN ('passive_limit_yes_lotto', 'd1_yes_lotto_limit_escalation')
            LIMIT 1
            """,
            key,
        ).fetchone()
        return row is not None
    finally:
        if conn:
            conn.close()
```

- [ ] **Step 4: Enforce duplicate-key reject after eligibility passes**

In `_live_buy_policy_reject_reason`, after the D1 YES lotto helper returns `None`, add:

```python
if side == "YES" and self._has_active_d1_yes_lotto_key(signal):
    return "d1_yes_lotto_duplicate_active_key"
```

The reprice ladder handles price improvement for an active key. New signal emissions must not stack another live order for the same key.

- [ ] **Step 5: Run OMS live policy tests**

Run:

```bash
pytest tests/test_oms.py::TestLiveBuyPolicy -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/oms.py tests/test_oms.py
git commit -m "feat: guard d1 yes lotto duplicate live keys"
```

---

### Task 2C: Repost Stale Residual When Edge Still Pays

**Files:**
- Modify: `v2/clob_ws.py`
- Modify: `v2/oms.py`
- Modify: `tests/test_oms.py`

- [ ] **Step 1: Write failing stale-repost test**

Append this test near `TestOrderRevalidation` in `tests/test_oms.py`:

```python
def test_d1_yes_lotto_revalidation_reposts_stale_positive_edge_residual(monkeypatch):
    import asyncio
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock, patch

    from v2 import config as v2cfg
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_PASSIVE_TTL_S", 120)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)
    oms = OMS(exchange=None, mode="live")
    old_time = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat()
    order = {
        "id": 9902,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.07,
        "edge": 0.05,
        "clob_order_id": "clob-d1-yes-lotto-stale-positive",
        "status": "acked",
        "created_at": old_time,
        "lead_hours": 24,
        "size_usd": 10.0,
        "execution_algo": "d1_yes_lotto_limit_escalation",
        "signal_source": "ols",
        "condition_id": "cond-1",
        "clob_token_id": "token-1",
    }

    async def _run():
        with (
            patch.object(oms, "_get_open_unfilled_orders", return_value=[order]),
            patch.object(oms, "_get_current_edge", new_callable=AsyncMock, return_value=0.05),
            patch.object(oms, "_read_book_depth", new_callable=AsyncMock, return_value={"bid": 0.07, "ask": 0.09, "bid_depth": 20, "ask_depth": 20}),
            patch.object(oms, "_get_recorded_cumulative_fill", return_value=0.0),
            patch.object(oms, "on_signal", new_callable=AsyncMock, return_value={"id": 9903}) as mock_on_signal,
        ):
            stats = await oms.revalidate_open_orders()
        return stats, mock_on_signal

    stats, mock_on_signal = asyncio.run(_run())

    assert stats["checked"] == 1
    assert stats["reposted"] == 1
    replacement_signal = mock_on_signal.await_args.args[0]
    assert replacement_signal["price"] == pytest.approx(0.09)
    assert replacement_signal["size_usd"] == pytest.approx(10.0)
    assert replacement_signal["_reprice_cancel_clob_id"] == "clob-d1-yes-lotto-stale-positive"
    assert replacement_signal["_reprice_cancel_db_id"] == 9902
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
pytest tests/test_oms.py::TestOrderRevalidation::test_d1_yes_lotto_revalidation_reposts_stale_positive_edge_residual -v
```

Expected: FAIL because stale D1 YES lotto orders are only cancelled, not converted into replacement signals.

- [ ] **Step 3: Add best bid/ask to the Redis depth payload**

In `v2/clob_ws.py`, update `_compute_depth` to include BBO:

```python
return {
    "best_bid": round(best_bid, 4),
    "best_ask": round(best_ask, 4),
    "depth_at_ask": round(depth_at_ask, 2),
    "depth_at_bid": round(depth_at_bid, 2),
    "total_ask_5tick": round(total_ask, 2),
    "total_bid_5tick": round(total_bid, 2),
    "ask_levels": len(asks),
    "bid_levels": len(bids),
}
```

In `v2/oms.py`, update `_read_book_depth` empty fallbacks to include BBO:

```python
return {"ask_depth": 0, "bid_depth": 0, "bid": 0, "ask": 0}
```

and update the Redis return block:

```python
return {
    "ask_depth": float(data.get("total_ask_5tick", 0)),
    "bid_depth": float(data.get("total_bid_5tick", 0)),
    "bid": float(data.get("best_bid", 0)),
    "ask": float(data.get("best_ask", 0)),
}
```

- [ ] **Step 4: Extend open-order load fields**

In `_get_open_unfilled_orders`, include `signal_source`, `condition_id`, and `clob_token_id` in the SELECT and returned dict:

```python
"""SELECT id, city, market_date, bucket, side, price, edge,
          clob_order_id, status, created_at, lead_hours, size_usd,
          execution_algo, signal_source, condition_id, clob_token_id
   FROM v2_orders
   WHERE status IN ('sent', 'acked', 'partial') AND mode = ?
   ORDER BY created_at"""
```

and:

```python
"signal_source": r[13],
"condition_id": r[14],
"clob_token_id": r[15],
```

- [ ] **Step 5: Add replacement-signal builder**

In `v2/oms.py`, add:

```python
def _build_d1_yes_lotto_replacement_signal(
    self,
    order: dict,
    current_edge: float,
    next_price: float,
    remaining_usd: float,
) -> dict:
    """Build a replacement signal that uses the existing OMS reprice path."""
    return {
        "city": order["city"],
        "market_date": order["market_date"],
        "bucket": order["bucket"],
        "side": "YES",
        "price": next_price,
        "size_usd": round(float(remaining_usd), 2),
        "edge": float(current_edge),
        "signal_source": str(order.get("signal_source") or "ols"),
        "lead_hours": order.get("lead_hours"),
        "order_action": "BUY",
        "condition_id": order.get("condition_id"),
        "clob_token_id": order.get("clob_token_id"),
        "_execution_algo_hint": "d1_yes_lotto_limit_escalation",
        "_reprice_cancel_clob_id": order.get("clob_order_id"),
        "_reprice_cancel_db_id": order.get("id"),
    }
```

- [ ] **Step 6: Repost stale positive-edge residuals before plain TTL cancel**

In `revalidate_open_orders`, change the stats initializer to include `reposted`:

```python
stats = {"checked": 0, "cancelled": 0, "kept": 0, "errors": 0, "reposted": 0}
```

Then inside the TTL-expired branch before `_cancel_order`, add:

```python
if self._is_live_d1_yes_lotto_order(order) and v2cfg.V2_D1_YES_LOTTO_ESCALATION_ENABLED:
    current_edge = await self._get_current_edge(
        order["city"], order["market_date"], order["bucket"], order["side"]
    )
    if current_edge is not None and current_edge > v2cfg.V2_D1_YES_LOTTO_MIN_EDGE:
        depth = await self._read_book_depth(order.get("clob_token_id"))
        signal_for_price = {
            "price": float(order.get("price") or 0.0),
            "edge": float(current_edge),
        }
        next_price = self._d1_yes_lotto_next_limit_price(
            signal=signal_for_price,
            current_price=float(order.get("price") or 0.0),
            bid=float(depth.get("bid") or 0.0),
            ask=float(depth.get("ask") or 0.0),
        )
        if next_price is not None:
            filled_shares = self._get_recorded_cumulative_fill(int(order["id"]))
            remaining_usd = max(
                0.0,
                float(order.get("size_usd") or 0.0) - filled_shares * float(order.get("price") or 0.0),
            )
            if remaining_usd >= 5.0:
                replacement = self._build_d1_yes_lotto_replacement_signal(
                    order=order,
                    current_edge=float(current_edge),
                    next_price=float(next_price),
                    remaining_usd=remaining_usd,
                )
                await self.on_signal(replacement)
                stats["reposted"] = stats.get("reposted", 0) + 1
                continue
```

If this branch cannot prove positive edge or cannot produce a valid next price, it falls through to the normal TTL cancel. That prevents stale adverse-selection exposure while preserving live opportunities that still have edge.

- [ ] **Step 7: Run revalidation tests**

Run:

```bash
pytest tests/test_oms.py::TestOrderRevalidation -v
```

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add v2/clob_ws.py v2/oms.py tests/test_oms.py
git commit -m "feat: repost stale d1 yes lotto residuals with edge"
```

---

### Task 3: Apply D1 YES Lotto Budget In Signal Engine

**Files:**
- Modify: `v2/signal_engine.py`
- Create: `tests/test_d1_yes_lotto_sleeve.py`

- [ ] **Step 1: Write focused signal helper tests**

Create `tests/test_d1_yes_lotto_sleeve.py` with:

```python
import pytest


def test_live_city_budget_includes_yes_lotto_for_yes_lotto_city(monkeypatch):
    from v2 import config as v2cfg
    from v2.signal_engine import _live_city_budget_total

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_BUDGET_USD", 1500.0)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ALLOCATIONS", {"Austin": 1.0})

    assert _live_city_budget_total("Austin", 24) >= pytest.approx(1500.0)


def test_live_city_budget_is_zero_for_yes_lotto_city_on_d2(monkeypatch):
    from v2 import config as v2cfg
    from v2.signal_engine import _live_city_budget_total

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_BUDGET_USD", 1500.0)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ALLOCATIONS", {"Austin": 1.0})

    assert _live_city_budget_total("Austin", 48) == pytest.approx(0.0)


def test_live_yes_lotto_candidate_size_cap(monkeypatch):
    from v2 import config as v2cfg
    from v2.signal_engine import _cap_live_yes_lotto_size

    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_MAX_SIZE_USD", 100.0)

    assert _cap_live_yes_lotto_size(
        is_live=True,
        city="Austin",
        lead_hours=24,
        side="YES",
        entry_cost=0.09,
        edge=0.12,
        signal_source="ols",
        size=250.0,
    ) == pytest.approx(100.0)
    assert _cap_live_yes_lotto_size(
        is_live=False,
        city="Austin",
        lead_hours=24,
        side="YES",
        entry_cost=0.09,
        edge=0.12,
        signal_source="ols",
        size=250.0,
    ) == pytest.approx(250.0)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py -v
```

Expected: FAIL because `_live_city_budget_total` and `_cap_live_yes_lotto_size` do not exist.

- [ ] **Step 3: Add signal-engine helpers**

In `v2/signal_engine.py`, after `_d2_live_dispatch_enabled`, add:

```python
def _live_city_budget_total(city: str, lead_hours: int | None) -> float:
    """Return live city budget across enabled sleeves for a city/lead."""
    no_budget = v2cfg.live_no_budget_for_lead(lead_hours) * v2cfg.live_no_allocation_for_lead(
        city,
        lead_hours,
    )
    yes_lotto_budget = (
        v2cfg.live_yes_lotto_budget_for_lead(lead_hours)
        * v2cfg.live_yes_lotto_allocation_for_city(city)
    )
    return no_budget + yes_lotto_budget


def _cap_live_yes_lotto_size(
    *,
    is_live: bool,
    city: str,
    lead_hours: int | None,
    side: str,
    entry_cost: float,
    edge: float,
    signal_source: str,
    size: float,
) -> float:
    """Cap size for live D1 YES lotto candidates."""
    if not is_live:
        return size
    reject_reason = v2cfg.live_yes_lotto_reject_reason(
        city=city,
        lead_hours=lead_hours,
        side=side,
        price=entry_cost,
        edge=edge,
        signal_source=signal_source,
    )
    if reject_reason is not None:
        return size
    return round(min(float(size or 0.0), v2cfg.V2_D1_YES_LOTTO_MAX_SIZE_USD), 2)
```

- [ ] **Step 4: Wire helpers into live budget calculation**

In `v2/signal_engine.py`, replace the live `max_portfolio` assignment:

```python
max_portfolio = (
    v2cfg.V2_D1_D2_NO_LIVE_BUDGET_USD if is_live else bankroll * MAX_PORTFOLIO_EXPOSURE
)
```

with:

```python
max_portfolio = (
    v2cfg.V2_D1_D2_NO_LIVE_BUDGET_USD + v2cfg.V2_D1_YES_LOTTO_LIVE_BUDGET_USD
    if is_live
    else bankroll * MAX_PORTFOLIO_EXPOSURE
)
```

Replace the live budget percentages block:

```python
D0_BUDGET_PCT = max(
    0.0,
    1.0 - v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT - v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT,
)
D1_BUDGET_PCT = v2cfg.V2_D1_NO_LIVE_SLEEVE_BUDGET_PCT
D2_BUDGET_PCT = v2cfg.V2_D2_NO_LIVE_SLEEVE_BUDGET_PCT
```

with:

```python
d1_no_budget_usd = v2cfg.live_no_budget_for_lead(24)
d2_no_budget_usd = v2cfg.live_no_budget_for_lead(48)
d1_yes_lotto_budget_usd = v2cfg.live_yes_lotto_budget_for_lead(24)
D0_BUDGET_PCT = 0.0
D1_BUDGET_PCT = (d1_no_budget_usd + d1_yes_lotto_budget_usd) / max(max_portfolio, 1.0)
D2_BUDGET_PCT = d2_no_budget_usd / max(max_portfolio, 1.0)
```

Replace the live city budget calculation:

```python
city_alloc = v2cfg.live_no_allocation_for_lead(city, lead_hours)
live_city_budget_total = v2cfg.live_no_budget_for_lead(lead_hours) * city_alloc
```

with:

```python
live_city_budget_total = _live_city_budget_total(city, lead_hours)
city_alloc = (
    live_city_budget_total / max(v2cfg.live_no_budget_for_lead(lead_hours), 1.0)
    if live_city_budget_total > 0
    else 0.0
)
```

- [ ] **Step 5: Block non-qualifying live YES before OMS dispatch**

Inside the per-bucket signal loop in `v2/signal_engine.py`, after:

```python
entry_cost = mkt_prob if side == "YES" else (1.0 - mkt_prob)
_shadow_tags = []
```

add:

```python
if is_live and side == "YES":
    yes_lotto_reject = v2cfg.live_yes_lotto_reject_reason(
        city=city,
        lead_hours=lead_hours,
        side=side,
        price=entry_cost,
        edge=edge,
        signal_source=signal_source,
    )
    if yes_lotto_reject is not None:
        blocked_rows.append(
            {
                "bucket": b["short"],
                "side": side,
                "reason": yes_lotto_reject,
                "mkt_prob": mkt_prob,
                "our_prob": our_prob,
                "xgb_prob": None,
            }
        )
        continue
```

After the existing `size *= sizing_mult`, add:

```python
size = _cap_live_yes_lotto_size(
    is_live=is_live,
    city=city,
    lead_hours=lead_hours,
    side=side,
    entry_cost=entry_cost,
    edge=edge,
    signal_source=signal_source,
    size=size,
)
```

- [ ] **Step 6: Run signal tests**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py tests/test_v2_config.py tests/test_oms.py -v
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add v2/signal_engine.py tests/test_d1_yes_lotto_sleeve.py
git commit -m "feat: budget d1 yes lotto sleeve"
```

---

### Task 4: Add Dashboard And API Visibility

**Files:**
- Modify: `dashboard_v2_api.py`
- Modify: `static/dashboard.html`
- Modify: `tests/test_d1_yes_lotto_sleeve.py`

- [ ] **Step 1: Add dashboard API test**

Append to `tests/test_d1_yes_lotto_sleeve.py`:

```python
import asyncio
import sqlite3
from unittest.mock import patch


def _run(coro):
    return asyncio.run(coro)


def _connect(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _create_sleeve_dashboard_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            ts TEXT,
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
            lead_hours INTEGER,
            mode TEXT,
            reject_reason TEXT,
            execution_algo TEXT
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
            pnl REAL,
            status TEXT,
            mode TEXT,
            exit_ts TEXT,
            exit_strategy TEXT
        )"""
    )
    conn.commit()


def test_d1_yes_lotto_sleeve_api_summary(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_sleeve_dashboard_tables(conn)
    conn.execute(
        """INSERT INTO v2_orders
        (id, ts, created_at, city, market_date, bucket, side, price, size_usd, shares,
         edge, signal_source, status, lead_hours, mode, reject_reason, execution_algo)
        VALUES
        (1, '2026-05-11T12:00:00+00:00', '2026-05-11T12:00:00+00:00',
         'Austin', '2026-05-12', '99+', 'YES', 0.09, 9.0, 100.0,
         0.12, 'ols', 'filled', 24, 'dry', NULL, 'passive_limit_yes_lotto'),
        (2, '2026-05-11T12:10:00+00:00', '2026-05-11T12:10:00+00:00',
         'NYC', '2026-05-12', '99+', 'YES', 0.09, 9.0, 100.0,
         0.12, 'ols', 'rejected', 24, 'dry', 'd1_yes_lotto_city_not_live', NULL)
        """
    )
    conn.execute(
        """INSERT INTO v2_positions
        (id, order_id, city, market_date, bucket, side, entry_price, shares,
         cost_basis, pnl, status, mode, exit_ts, exit_strategy)
        VALUES
        (1, 1, 'Austin', '2026-05-12', '99+', 'YES', 0.09, 100.0,
         9.0, 91.0, 'closed', 'dry', '2026-05-12T23:00:00+00:00', 'yes_lotto')
        """
    )
    conn.commit()
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.d1_yes_lotto_sleeve(mode="dry", hours=48))

    assert payload["mode"] == "dry"
    assert payload["orders"] == 2
    assert payload["filled_orders"] == 1
    assert payload["rejected_orders"] == 1
    assert payload["closed_positions"] == 1
    assert payload["net_pnl"] == 91.0
    assert payload["city_count"] == 1
    assert payload["reject_reasons"][0]["reason"] == "d1_yes_lotto_city_not_live"
```

- [ ] **Step 2: Run dashboard API test to verify it fails**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py::test_d1_yes_lotto_sleeve_api_summary -v
```

Expected: FAIL because `/api/d1-yes-lotto-sleeve` handler does not exist.

- [ ] **Step 3: Add dashboard helper and endpoint**

In `dashboard_v2_api.py`, add this helper near the existing helper functions:

```python
def _is_d1_yes_lotto_row(row) -> bool:
    try:
        lead = int(row["lead_hours"] or 0)
        price = float(row["price"] or 0.0)
    except (TypeError, ValueError):
        return False
    city = row["city"]
    return (
        row["side"] == "YES"
        and 12 <= lead <= 24
        and 0.0 < price < 0.10
        and city in v2cfg.V2_D1_YES_LOTTO_LIVE_CITIES
    )
```

Add this endpoint after `/api/orders`:

```python
@app.get("/api/d1-yes-lotto-sleeve")
async def d1_yes_lotto_sleeve(mode: str = "dry", hours: int = 48):
    """D1 YES lotto sleeve scorecard for dashboard monitoring."""
    conn = _get_db()
    try:
        since_expr = f"datetime('now', '-{int(hours)} hours')"
        city_placeholders = ",".join("?" for _ in v2cfg.V2_D1_YES_LOTTO_LIVE_CITIES)
        cities = sorted(v2cfg.V2_D1_YES_LOTTO_LIVE_CITIES)
        order_rows = conn.execute(
            f"""SELECT city, signal_source, status, reject_reason, price, size_usd,
                      edge, lead_hours, execution_algo
               FROM v2_orders
               WHERE mode = ?
                 AND created_at >= {since_expr}
                 AND side = 'YES'
                 AND lead_hours BETWEEN 12 AND 24
                 AND price > 0
                 AND price < 0.10
                 AND city IN ({city_placeholders})""",
            [mode, *cities],
        ).fetchall()
        position_rows = conn.execute(
            f"""SELECT p.city, o.signal_source, p.status, p.pnl, p.cost_basis
               FROM v2_positions p
               JOIN v2_orders o ON o.id = p.order_id
               WHERE p.mode = ?
                 AND o.side = 'YES'
                 AND o.lead_hours BETWEEN 12 AND 24
                 AND o.price > 0
                 AND o.price < 0.10
                 AND o.city IN ({city_placeholders})""",
            [mode, *cities],
        ).fetchall()
        gross_profit = sum(float(r["pnl"] or 0.0) for r in position_rows if float(r["pnl"] or 0.0) > 0)
        gross_loss = abs(sum(float(r["pnl"] or 0.0) for r in position_rows if float(r["pnl"] or 0.0) < 0))
        reject_counts = {}
        for row in order_rows:
            reason = row["reject_reason"]
            if row["status"] == "rejected" and reason:
                reject_counts[reason] = reject_counts.get(reason, 0) + 1
        return {
            "mode": mode,
            "hours": hours,
            "city_roster": cities,
            "orders": len(order_rows),
            "filled_orders": sum(1 for r in order_rows if r["status"] == "filled"),
            "rejected_orders": sum(1 for r in order_rows if r["status"] == "rejected"),
            "open_positions": sum(1 for r in position_rows if r["status"] == "open"),
            "closed_positions": sum(1 for r in position_rows if r["status"] == "closed"),
            "city_count": len({r["city"] for r in order_rows if r["status"] == "filled"}),
            "net_pnl": round(sum(float(r["pnl"] or 0.0) for r in position_rows), 2),
            "gross_profit": round(gross_profit, 2),
            "gross_loss": round(gross_loss, 2),
            "profit_factor": None if gross_loss == 0 else round(gross_profit / gross_loss, 2),
            "reject_reasons": [
                {"reason": reason, "count": count}
                for reason, count in sorted(reject_counts.items(), key=lambda item: item[1], reverse=True)
            ],
            "by_city": [
                {
                    "city": city,
                    "orders": sum(1 for r in order_rows if r["city"] == city),
                    "pnl": round(sum(float(r["pnl"] or 0.0) for r in position_rows if r["city"] == city), 2),
                }
                for city in cities
            ],
        }
    finally:
        conn.close()
```

- [ ] **Step 4: Add UI panel and filter**

In `static/dashboard.html`, add one button beside the existing recent-order filters:

```html
<button onclick="filterOrders('d1_yes_lotto')" class="px-2 py-0.5 text-xs rounded bg-dark-700 hover:bg-dark-600 text-slate-400 order-filter" data-filter="d1_yes_lotto">D1 YES Lotto</button>
```

In `renderOrders`, add:

```javascript
else if (orderFilter === 'd1_yes_lotto') filtered = orders.filter(o =>
    o.side === 'YES' &&
    (o.lead_hours || 0) >= 12 &&
    (o.lead_hours || 0) <= 24 &&
    (o.price || 0) > 0 &&
    (o.price || 0) < 0.10
);
```

In the dashboard load `Promise.all`, add:

```javascript
fetch(mq('/api/d1-yes-lotto-sleeve?hours=48')).then(r => r.json()),
```

Bind the returned payload to a compact card with these fields:

```javascript
function updateD1YesLotto(data) {
    const el = document.getElementById('d1-yes-lotto-panel');
    if (!el) return;
    el.innerHTML = `
        <div class="card-header mb-2">D1 YES Lotto</div>
        <div class="grid grid-cols-2 md:grid-cols-5 gap-2 text-sm">
            <div><div class="text-slate-500">Orders</div><div class="text-white">${data.orders || 0}</div></div>
            <div><div class="text-slate-500">Filled</div><div class="text-white">${data.filled_orders || 0}</div></div>
            <div><div class="text-slate-500">Rejected</div><div class="text-white">${data.rejected_orders || 0}</div></div>
            <div><div class="text-slate-500">PF</div><div class="text-white">${data.profit_factor ?? 'inf'}</div></div>
            <div><div class="text-slate-500">PnL</div><div class="${pnlClass(data.net_pnl || 0)}">${fmt(data.net_pnl || 0)}</div></div>
        </div>
    `;
}
```

Add this HTML panel above Recent Orders:

```html
<section class="mb-6">
    <div id="d1-yes-lotto-panel" class="card p-4"></div>
</section>
```

- [ ] **Step 5: Run dashboard tests**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py tests/test_dashboard_dry_budget_origin.py -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add dashboard_v2_api.py static/dashboard.html tests/test_d1_yes_lotto_sleeve.py
git commit -m "feat: expose d1 yes lotto sleeve dashboard"
```

---

### Task 5: Add Recurring Metrics Report

**Files:**
- Create: `scripts/report_d1_yes_lotto_metrics.py`
- Modify: `tests/test_d1_yes_lotto_sleeve.py`

- [ ] **Step 1: Write report-script test**

Append to `tests/test_d1_yes_lotto_sleeve.py`:

```python
def test_d1_yes_lotto_metrics_report_writes_markdown(tmp_path):
    from scripts import report_d1_yes_lotto_metrics

    db_path = tmp_path / "trading.db"
    output_path = tmp_path / "d1_yes_lotto.md"
    conn = _connect(str(db_path))
    _create_sleeve_dashboard_tables(conn)
    conn.execute(
        """INSERT INTO v2_orders
        (id, ts, created_at, city, market_date, bucket, side, price, size_usd, shares,
         edge, signal_source, status, lead_hours, mode, reject_reason, execution_algo)
        VALUES
        (1, '2026-05-11T12:00:00+00:00', '2026-05-11T12:00:00+00:00',
         'Austin', '2026-05-12', '99+', 'YES', 0.09, 9.0, 100.0,
         0.12, 'ols', 'filled', 24, 'dry', NULL, 'passive_limit_yes_lotto')
        """
    )
    conn.execute(
        """INSERT INTO v2_positions
        (id, order_id, city, market_date, bucket, side, entry_price, shares,
         cost_basis, pnl, status, mode, exit_ts, exit_strategy)
        VALUES
        (1, 1, 'Austin', '2026-05-12', '99+', 'YES', 0.09, 100.0,
         9.0, 91.0, 'closed', 'dry', '2026-05-12T23:00:00+00:00', 'yes_lotto')
        """
    )
    conn.commit()
    conn.close()

    exit_code = report_d1_yes_lotto_metrics.main(
        [
            "--trading-db-path",
            str(db_path),
            "--mode",
            "dry",
            "--hours",
            "48",
            "--output",
            str(output_path),
        ]
    )

    assert exit_code == 0
    text = output_path.read_text()
    assert "# D1 YES Lotto Metrics" in text
    assert "| Orders | 1 |" in text
    assert "| Net PnL | $91.00 |" in text
    assert "Austin" in text
```

- [ ] **Step 2: Run report test to verify it fails**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py::test_d1_yes_lotto_metrics_report_writes_markdown -v
```

Expected: FAIL because script does not exist.

- [ ] **Step 3: Create report script**

Create `scripts/report_d1_yes_lotto_metrics.py`:

```python
"""D1 YES lotto sleeve recurring metrics report."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def _connect(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise FileNotFoundError(f"D1 YES lotto metrics DB not found: {path}")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def build_payload(conn: sqlite3.Connection, *, mode: str, hours: int) -> dict:
    rows = conn.execute(
        f"""SELECT o.city, o.signal_source, o.status, o.reject_reason, o.price,
                  o.size_usd, o.edge, o.lead_hours, p.pnl, p.cost_basis, p.status AS pos_status
           FROM v2_orders o
           LEFT JOIN v2_positions p ON p.order_id = o.id AND p.mode = o.mode
           WHERE o.mode = ?
             AND o.created_at >= datetime('now', '-{int(hours)} hours')
             AND o.side = 'YES'
             AND o.lead_hours BETWEEN 12 AND 24
             AND o.price > 0
             AND o.price < 0.10""",
        [mode],
    ).fetchall()
    gross_profit = sum(float(r["pnl"] or 0.0) for r in rows if float(r["pnl"] or 0.0) > 0)
    gross_loss = abs(sum(float(r["pnl"] or 0.0) for r in rows if float(r["pnl"] or 0.0) < 0))
    by_city = {}
    by_source = {}
    rejects = {}
    for row in rows:
        city = row["city"]
        source = row["signal_source"] or "unknown"
        pnl = float(row["pnl"] or 0.0)
        by_city.setdefault(city, {"orders": 0, "pnl": 0.0})
        by_city[city]["orders"] += 1
        by_city[city]["pnl"] += pnl
        by_source.setdefault(source, {"orders": 0, "pnl": 0.0})
        by_source[source]["orders"] += 1
        by_source[source]["pnl"] += pnl
        if row["status"] == "rejected" and row["reject_reason"]:
            rejects[row["reject_reason"]] = rejects.get(row["reject_reason"], 0) + 1
    return {
        "summary": {
            "mode": mode,
            "hours": hours,
            "orders": len(rows),
            "filled_orders": sum(1 for r in rows if r["status"] == "filled"),
            "rejected_orders": sum(1 for r in rows if r["status"] == "rejected"),
            "closed_positions": sum(1 for r in rows if r["pos_status"] == "closed"),
            "net_pnl": round(sum(float(r["pnl"] or 0.0) for r in rows), 2),
            "gross_profit": round(gross_profit, 2),
            "gross_loss": round(gross_loss, 2),
            "profit_factor": None if gross_loss == 0 else round(gross_profit / gross_loss, 2),
        },
        "by_city": [
            {"city": city, "orders": data["orders"], "pnl": round(data["pnl"], 2)}
            for city, data in sorted(by_city.items())
        ],
        "by_source": [
            {"source": source, "orders": data["orders"], "pnl": round(data["pnl"], 2)}
            for source, data in sorted(by_source.items())
        ],
        "reject_reasons": [
            {"reason": reason, "count": count}
            for reason, count in sorted(rejects.items(), key=lambda item: item[1], reverse=True)
        ],
    }


def build_markdown(payload: dict) -> str:
    summary = payload["summary"]
    pf = "inf" if summary["profit_factor"] is None else f"{summary['profit_factor']:.2f}"
    lines = [
        "# D1 YES Lotto Metrics",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Mode | {summary['mode']} |",
        f"| Hours | {summary['hours']} |",
        f"| Orders | {summary['orders']} |",
        f"| Filled orders | {summary['filled_orders']} |",
        f"| Rejected orders | {summary['rejected_orders']} |",
        f"| Closed positions | {summary['closed_positions']} |",
        f"| Net PnL | ${summary['net_pnl']:.2f} |",
        f"| Gross profit | ${summary['gross_profit']:.2f} |",
        f"| Gross loss | ${summary['gross_loss']:.2f} |",
        f"| Profit factor | {pf} |",
        "",
        "## By City",
        "",
        "| City | Orders | PnL |",
        "|---|---:|---:|",
    ]
    for row in payload["by_city"]:
        lines.append(f"| {row['city']} | {row['orders']} | ${row['pnl']:.2f} |")
    lines.extend(["", "## By Source", "", "| Source | Orders | PnL |", "|---|---:|---:|"])
    for row in payload["by_source"]:
        lines.append(f"| {row['source']} | {row['orders']} | ${row['pnl']:.2f} |")
    lines.extend(["", "## Reject Reasons", "", "| Reason | Count |", "|---|---:|"])
    for row in payload["reject_reasons"]:
        lines.append(f"| {row['reason']} | {row['count']} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report D1 YES lotto sleeve metrics.")
    parser.add_argument("--trading-db-path", type=Path, default=Path("data/trading.sqlite"))
    parser.add_argument("--mode", choices=["dry", "live"], default="dry")
    parser.add_argument("--hours", type=int, default=48)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    conn = _connect(args.trading_db_path)
    try:
        payload = build_payload(conn, mode=args.mode, hours=args.hours)
    finally:
        conn.close()

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    text = build_markdown(payload)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run report tests**

Run:

```bash
pytest tests/test_d1_yes_lotto_sleeve.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/report_d1_yes_lotto_metrics.py tests/test_d1_yes_lotto_sleeve.py
git commit -m "feat: report d1 yes lotto sleeve metrics"
```

---

### Task 6: E2E, Smoke, And Regression Verification

**Files:**
- Modify: `tests/test_e2e_yes_lotto_passive.py`

- [ ] **Step 1: Add E2E live-mock test**

Append to `tests/test_e2e_yes_lotto_passive.py`:

```python
@pytest.mark.asyncio
async def test_d1_yes_lotto_sleeve_live_mock_routes_escalation(trading_db, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2 import config as v2cfg
    from v2.execution import D1_YES_LOTTO_ESCALATION_ALGO_NAME
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_LIVE_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D1_YES_LOTTO_ESCALATION_ENABLED", True)

    exchange = MagicMock()
    exchange.place_order = AsyncMock(return_value={"orderID": "OID-D1-YES-LOTTO"})
    exchange.get_order = AsyncMock(return_value={"size_matched": "0"})
    exchange.cancel_order = AsyncMock(return_value=True)
    oms = OMS(exchange=exchange, mode="live")

    signal = {
        "signal_id": 9001,
        "city": "Austin",
        "market_date": "2099-01-02",
        "bucket": "99+",
        "side": "YES",
        "price": 0.09,
        "size_usd": 9.0,
        "edge": 0.12,
        "signal_source": "ols",
        "lead_hours": 24,
        "local_hour": 8,
        "hours_to_peak": 7.0,
        "condition_id": "cond-d1-yes-lotto",
        "clob_token_id": "token-d1-yes-lotto",
    }

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(
            oms,
            "_read_book_depth",
            new_callable=AsyncMock,
            return_value={"ask_depth": 0, "bid_depth": 0},
        ),
    ):
        result = await oms.on_signal(signal)

    assert result is not None
    assert result["side"] == "YES"
    assert result["lead_hours"] == 24
    exchange.place_order.assert_awaited()
    order_row = trading_db._conn.execute(
        "SELECT execution_algo FROM v2_orders WHERE id = ?",
        [result["id"]],
    ).fetchone()
    assert order_row[0] == D1_YES_LOTTO_ESCALATION_ALGO_NAME
```

- [ ] **Step 2: Run focused E2E**

Run:

```bash
pytest tests/test_e2e_yes_lotto_passive.py::test_d1_yes_lotto_sleeve_live_mock_routes_escalation -v
```

Expected: PASS.

- [ ] **Step 3: Run focused regression**

Run:

```bash
pytest tests/test_v2_config.py tests/test_oms.py tests/test_execution_yes_lotto.py tests/test_e2e_yes_lotto_passive.py tests/test_d1_yes_lotto_sleeve.py -v
```

Expected: PASS.

- [ ] **Step 4: Run smoke checks**

Run:

```bash
python -m scripts.report_d1_yes_lotto_metrics --trading-db-path data/trading.sqlite --mode dry --hours 48 --json
python -m scripts.report_d1_yes_lotto_metrics --trading-db-path data/trading.sqlite --mode live --hours 48 --json
```

Expected: both commands print JSON payloads with `summary`, `by_city`, `by_source`, and `reject_reasons`.

- [ ] **Step 5: Run full regression or documented subset**

Run:

```bash
pytest -q
```

Expected: PASS. If unrelated pre-existing failures appear, record the failing tests and verify the focused suite above still passes.

- [ ] **Step 6: Commit**

```bash
git add tests/test_e2e_yes_lotto_passive.py
git commit -m "test: cover d1 yes lotto sleeve e2e"
```

---

## Deployment Notes

Use this aggressive sleeve allocation for live deployment:

```bash
export V2_D1_YES_LOTTO_LIVE_ENABLED=true
export V2_D1_YES_LOTTO_LIVE_BUDGET_USD=1500
export V2_D1_YES_LOTTO_MAX_SIZE_USD=100
export V2_D1_YES_LOTTO_MAX_ENTRY_PRICE=0.10
export V2_D1_YES_LOTTO_MIN_EDGE=0
export V2_D1_YES_LOTTO_MAX_ABS_EDGE=0.15
export V2_D1_YES_LOTTO_PASSIVE_TTL_S=120
export V2_D1_YES_LOTTO_ESCALATION_ENABLED=true
export V2_D1_YES_LOTTO_ESCALATION_ATTEMPT_TTL_S=30
export V2_D1_YES_LOTTO_ESCALATION_MAX_ATTEMPTS=4
export V2_D1_YES_LOTTO_ESCALATION_TICK_STEP=0.01
export V2_D1_YES_LOTTO_ESCALATION_MIN_EDGE=0
```

The sleeve still needs the global live master switch:

```bash
export V2_LIVE_ORDER_PLACEMENT_ENABLED=true
```

To run dashboard-only dry monitoring without live placement:

```bash
export V2_LIVE_ORDER_PLACEMENT_ENABLED=false
```

Recurring analytics command:

```bash
python -m scripts.report_d1_yes_lotto_metrics \
  --trading-db-path data/trading.sqlite \
  --mode dry \
  --hours 48 \
  --output reports/d1_yes_lotto_metrics_latest.md
```

Promotion review after 48 hours:

- Filled count by city and model source.
- Rejection reasons by count.
- Open and closed notional.
- PF and net PnL.
- Winner concentration by city.
- OLS vs XGB split.
- Average fill price.
- Total live notional versus `$1,500` sleeve cap.

## Self-Review

Spec coverage:

- The 19-city list is explicit and excludes NYC and Wuhan.
- D1-only, YES-only, `entry_price < 0.10`, and `0 < edge < 0.15` are enforced in config and OMS.
- OLS and XGB are allowed and remain source-tagged.
- OLS/XGB disagreement is reported separately; the bad XGB-qualifies/OLS-NO slice is not promoted without a fresh positive benchmark.
- The sleeve has separate allocation and hard budget helpers, so D1 YES cannot borrow unused D1 NO budget.
- D1 YES lotto limit orders use edge-aware passive escalation: cancel stale residuals, refresh edge/book, and repost only while all-in edge remains positive and the next limit stays below best ask.
- Same-key repeated signals are guarded so raw repeated OLS events do not stack duplicate live exposure.
- Redis depth includes BBO so stale-order revalidation can make a fresh reprice decision instead of using stale signal prices.
- Dashboard visibility covers open positions, recent orders, tradebook-compatible order rows, risk rejects, and a sleeve panel.
- Recurring analytics are covered by `scripts/report_d1_yes_lotto_metrics.py`.
- Regression, smoke, and E2E checks are included.

Placeholder scan:

- No task uses unresolved placeholders.
- Every code change step includes concrete code.
- Every test step includes concrete commands and expected outcomes.

Type consistency:

- Config helper names used in OMS and signal engine match the definitions in Task 1.
- Reject reason constants used in tests match the definitions in Task 1.
- Dashboard report fields use existing `v2_orders` and `v2_positions` columns.
