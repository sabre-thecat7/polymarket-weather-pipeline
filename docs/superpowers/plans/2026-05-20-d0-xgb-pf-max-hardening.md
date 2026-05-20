# D0 XGB PF-Max Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tighten the live D0 XGB running-max sleeve to the highest-confidence slices and remove avoidable live-order rejects.

**Architecture:** Keep the live sleeve exact-D0 only (`lead_hours == 0`) and XGB-only. Add explicit live blocks for weak slices and proxy running-max sources in `v2/config.py`, apply a 5-share minimum top-up in `v2/oms.py` after all signal gates pass without bypassing hard per-position or risk sizing caps, and expose the new reject/performance slices through the existing D0 XGB metrics report.

**Tech Stack:** Python 3, SQLite, pytest, existing `v2.config`, `v2.OMS`, and `scripts.report_d0_xgb_running_max_metrics`.

---

## Current Context

Current live D0 XGB behavior lives in:

- `v2/config.py`: D0 XGB eligibility, edge, lead, source-quality, and reject reason helpers.
- `v2/oms.py`: D0 XGB sizing controls, minimum post notional, duplicate/budget checks, and order lifecycle.
- `scripts/report_d0_xgb_running_max_metrics.py`: live/dry D0 XGB reporting.
- `tests/test_d0_xgb_running_max_policy.py`: D0 XGB policy and OMS tests.
- `tests/test_d0_xgb_running_max_metrics.py`: D0 XGB metrics tests.
- `tests/test_e2e_d0_xgb_running_max.py`: E2E D0 XGB lifecycle tests.

Session findings this plan implements:

| Finding | Decision |
|---|---|
| Strong D0 XGB evidence was exact `lead_hours == 0`, not broad same-day. | Keep exact-D0 gate unchanged and add regression coverage around weak slice blocks. |
| Open-Meteo proxy has negative live contribution so far. | Block Open-Meteo D0 XGB live; keep it available for shadow/research. |
| D0 XGB `5-10%` live slices were weak in current live read. | Block live D0 XGB orders with `0.05 <= abs(edge) < 0.10`. |
| YES lotto `15%+` was already blocked. | Keep the existing block and add reporting so it remains visible. |
| `below_min_shares` rejects are wasting otherwise valid signals. | Top up qualifying D0 XGB live BUYs to at least 5 shares after all gates pass, subject to hard sizing and budget caps. |

## Files

- Modify: `v2/config.py`
  - Add D0 XGB block flags and reject reasons.
  - Keep Open-Meteo source quality as `reduced` for shadow/research paths.
  - Add a separate live policy block for Open-Meteo D0 XGB order placement.
  - Add an edge-bucket reject for the weak `5-10%` live slice.
- Modify: `v2/oms.py`
  - Add a D0 XGB 5-share minimum top-up helper.
  - Apply the helper after price rounding/min-share calculation and before the below-min-shares reject.
  - Keep budget caps authoritative after the top-up.
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
  - Add side/edge/tier/source performance summaries.
  - Add explicit counts for Open-Meteo blocks, accepted Open-Meteo violations, accepted `5-10%` violations, and `below_min_shares`.
- Modify: `docs/TODO.md`
  - Update D0 XGB recurring review thresholds and new live blocks.
- Test: `tests/test_d0_xgb_running_max_policy.py`
- Test: `tests/test_d0_xgb_running_max_metrics.py`
- Test: `tests/test_e2e_d0_xgb_running_max.py`

---

### Task 1: Add D0 XGB Live Block Configuration

**Files:**
- Modify: `v2/config.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`

- [ ] **Step 1: Write failing tests for the new live blocks**

Append these tests near the existing D0 XGB reject tests in `tests/test_d0_xgb_running_max_policy.py`:

```python
def test_d0_xgb_blocks_open_meteo_live_source_by_default(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", True)

    assert (
        reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON
    )
    assert (
        reject_reason(observed_max_source="open_meteo", observed_max_age_min=10)
        == v2cfg.V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON
    )


def test_d0_xgb_can_keep_open_meteo_shadow_quality_when_live_block_disabled(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", False)

    assert v2cfg.d0_xgb_source_quality("open_meteo_proxy", 10) == "reduced"
    assert reject_reason(observed_max_source="open_meteo_proxy", observed_max_age_min=10) is None


def test_d0_xgb_blocks_five_to_ten_percent_edge_live_by_default(monkeypatch):
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE", True)

    assert (
        reject_reason(side="YES", price=0.20, edge=0.05)
        == v2cfg.V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON
    )
    assert (
        reject_reason(side="NO", price=0.75, edge=-0.099)
        == v2cfg.V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON
    )
    assert reject_reason(side="YES", price=0.20, edge=0.10) is None
    assert reject_reason(side="NO", price=0.75, edge=-0.10) is None
```

Also update existing acceptance tests in the same file so they reflect the new live floor:

```python
def test_d0_xgb_accepts_yes_core_ten_to_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.20, edge=0.10) is None
    assert reject_reason(side="YES", price=0.20, edge=0.149) is None


def test_d0_xgb_accepts_yes_lotto_ten_to_fifteen_percent_edge():
    assert reject_reason(side="YES", price=0.08, edge=0.10) is None
    assert reject_reason(side="YES", price=0.08, edge=0.149) is None


def test_d0_xgb_accepts_no_all_tiers_at_ten_percent_edge():
    assert reject_reason(side="NO", price=0.08, edge=-0.10) is None
    assert reject_reason(side="NO", price=0.25, edge=-0.10) is None
    assert reject_reason(side="NO", price=0.75, edge=-0.10) is None
```

Update the existing `test_oms_applies_d0_xgb_proxy_source_size_downgrade` so it explicitly tests the legacy disabled-block behavior:

```python
def test_oms_applies_d0_xgb_proxy_source_size_downgrade_when_open_meteo_block_disabled(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", False)
    oms = OMS(mode="live")
    size = oms._apply_d0_xgb_live_sizing_controls(
        d0_signal(side="NO", observed_max_source="open_meteo_proxy"),
        500.0,
    )
    assert size == pytest.approx(
        v2cfg.V2_D0_XGB_NO_MAX_SIZE_USD * v2cfg.V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER
    )
```

Update existing D0 XGB metrics expectations that counted Open-Meteo as `reduced` by default. In `tests/test_d0_xgb_running_max_metrics.py`, replace default expectations like:

```python
assert report["summary"]["source_quality_counts"] == {"full": 1, "reduced": 1, "blocked": 1}
```

with:

```python
assert report["summary"]["source_quality_counts"] == {"full": 1, "blocked": 2}
```

Keep any explicit disabled-block tests expecting `reduced`.

- [ ] **Step 2: Run the focused tests and verify failure**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_policy.py \
  -k "open_meteo_live_source or five_to_ten_percent_edge" -q
```

Expected: FAIL because `V2_D0_XGB_BLOCK_OPEN_METEO_LIVE`, `V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON`, `V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE`, and `V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON` do not exist yet.

- [ ] **Step 3: Add constants and helper logic**

In `v2/config.py`, add these constants after `V2_D0_XGB_PROXY_SOURCE_SIZE_MULTIPLIER`:

```python
V2_D0_XGB_BLOCK_OPEN_METEO_LIVE = _env_bool("V2_D0_XGB_BLOCK_OPEN_METEO_LIVE", True)
V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE = _env_bool("V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE", True)
```

Add these reject reasons near the other D0 XGB reject reasons:

```python
V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON = "d0_xgb_open_meteo_live_block"
V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON = "d0_xgb_edge_5_10_block"
```

Add this helper below `d0_xgb_price_tier`:

```python
def d0_xgb_edge_bucket(edge: float | None) -> str:
    try:
        value = abs(float(edge))
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(value):
        return "unknown"
    if value < 0.05:
        return "0-5%"
    if value < 0.10:
        return "5-10%"
    if value < 0.15:
        return "10-15%"
    return "15%+"
```

Keep the Open-Meteo branch in `d0_xgb_source_quality` as a shadow/research downgrade:

```python
    if source in {"open_meteo_proxy", "open_meteo"}:
        return "reduced"
```

In `live_d0_xgb_reject_reason`, after `abs_edge = abs(raw_edge)`, add the live-only Open-Meteo block:

```python
    source_name = str(observed_max_source or "").strip().lower()
    if V2_D0_XGB_BLOCK_OPEN_METEO_LIVE and source_name in {"open_meteo_proxy", "open_meteo"}:
        return V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON

    if V2_D0_XGB_BLOCK_EDGE_5_TO_10_LIVE and d0_xgb_edge_bucket(raw_edge) == "5-10%":
        return V2_D0_XGB_EDGE_5_TO_10_REJECT_REASON
```

Keep the existing YES lotto `15%+` block immediately after this new weak-edge block.

- [ ] **Step 4: Run focused tests and verify pass**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_policy.py \
  -k "open_meteo_live_source or five_to_ten_percent_edge" -q
```

Expected: PASS.

- [ ] **Step 5: Run all D0 XGB policy tests**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_policy.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add v2/config.py tests/test_d0_xgb_running_max_policy.py
git commit -m "risk: tighten d0 xgb live source and edge gates"
```

---

### Task 2: Add 5-Share Minimum Top-Up for D0 XGB Live Orders

**Files:**
- Modify: `v2/config.py`
- Modify: `v2/oms.py`
- Test: `tests/test_d0_xgb_running_max_policy.py`
- Test: `tests/test_e2e_d0_xgb_running_max.py`

- [ ] **Step 1: Write failing OMS test for 5-share top-up**

Append this test near the D0 XGB sizing tests in `tests/test_d0_xgb_running_max_policy.py`:

```python
@pytest.mark.asyncio
async def test_d0_xgb_live_order_tops_up_to_five_shares_before_below_min_reject(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(exchange=MagicMock(), mode="live")

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_d0_xgb_budget_reject_reason", return_value=None),
        patch.object(oms, "_insert_order", return_value=4242) as mock_insert,
        patch.object(oms, "_read_book_depth", new_callable=AsyncMock, return_value={"ask_depth": 0, "bid_depth": 0}),
        patch.object(oms, "_place_live_order", new_callable=AsyncMock),
    ):
        order = await oms.on_signal(d0_signal(side="NO", price=0.60, edge=-0.10, size_usd=1.20))

    assert order is not None
    inserted = mock_insert.call_args.args[0]
    assert inserted["reject_reason"] is None
    assert inserted["size_usd"] == 3.0
    assert inserted["shares"] == 5.0
```

- [ ] **Step 2: Run the test and verify failure**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_policy.py \
  -k "tops_up_to_five_shares" -q
```

Expected: FAIL because `V2_D0_XGB_MIN_ORDER_SHARES` and the top-up path do not exist.

- [ ] **Step 3: Add the configurable D0 XGB minimum share constant**

In `v2/config.py`, after `V2_D0_XGB_MIN_POST_NOTIONAL_USD`, add:

```python
V2_D0_XGB_MIN_ORDER_SHARES = _env_float_strict(
    "V2_D0_XGB_MIN_ORDER_SHARES",
    5.0,
    min_value=0.0,
)
```

- [ ] **Step 4: Add the OMS top-up helper**

In `v2/oms.py`, add this method below `_apply_d0_xgb_live_min_post_notional`:

```python
    def _apply_d0_xgb_live_min_shares(
        self,
        signal: dict,
        *,
        size: float,
        rounded_price: float,
        min_order_shares: float,
    ) -> float:
        """Top up qualifying D0 XGB live BUYs to the configured CLOB share floor."""
        if self.mode != "live":
            return size
        if str(signal.get("order_action", "BUY") or "BUY").upper() != "BUY":
            return size
        if not self._is_d0_xgb_running_max_signal(signal):
            return size
        if rounded_price <= 0:
            return size

        required_shares = max(float(min_order_shares or 0.0), v2cfg.V2_D0_XGB_MIN_ORDER_SHARES)
        required_size = round(required_shares * rounded_price, 2)
        if required_size <= 0:
            return round(float(size or 0.0), 2)
        return round(max(float(size or 0.0), required_size), 2)
```

- [ ] **Step 5: Apply top-up in `on_signal` before below-min-shares reject**

In `v2/oms.py`, after:

```python
        rounded_price, shares, min_size_usd = self._calculate_order_size_metrics(
            entry_price,
            size,
            min_order_shares,
        )
```

add:

```python
        topped_size = self._apply_d0_xgb_live_min_shares(
            signal,
            size=size,
            rounded_price=rounded_price,
            min_order_shares=min_order_shares,
        )
        if topped_size != size:
            size = topped_size
            rounded_price, shares, min_size_usd = self._calculate_order_size_metrics(
                entry_price,
                size,
                min_order_shares,
            )
```

Do not place this helper before risk/policy gates. It should only top up a signal that already passed live policy, trade enabled, duplicate/opposing checks, D0 XGB sizing caps, and risk gate.

- [ ] **Step 6: Run focused top-up test**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_policy.py \
  -k "tops_up_to_five_shares" -q
```

Expected: PASS.

- [ ] **Step 7: Add budget failure coverage for top-up**

Append this test in `tests/test_d0_xgb_running_max_policy.py`:

```python
@pytest.mark.asyncio
async def test_d0_xgb_min_share_top_up_still_respects_budget_caps(monkeypatch):
    from v2.oms import OMS

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_MIN_ORDER_SHARES", 5.0)
    oms = OMS(exchange=MagicMock(), mode="live")

    def budget_reject(signal, next_size_usd):
        assert next_size_usd == 3.0
        return v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON

    with (
        patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
        patch.object(oms, "_is_duplicate", return_value=False),
        patch.object(oms, "_d0_xgb_budget_reject_reason", side_effect=budget_reject),
        patch.object(oms, "_insert_order", return_value=4243) as mock_insert,
    ):
        result = await oms.on_signal(d0_signal(side="NO", price=0.60, edge=-0.10, size_usd=1.20))

    assert result is None
    inserted = mock_insert.call_args.args[0]
    assert inserted["reject_reason"] == v2cfg.V2_D0_XGB_BUDGET_REJECT_REASON
    assert inserted["size_usd"] == 3.0
```

- [ ] **Step 8: Run D0 XGB policy and E2E tests**

Run:

```bash
uv run python -m pytest \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_e2e_d0_xgb_running_max.py -q
```

Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add v2/config.py v2/oms.py tests/test_d0_xgb_running_max_policy.py tests/test_e2e_d0_xgb_running_max.py
git commit -m "fix: top up d0 xgb live orders to clob minimum shares"
```

---

### Task 3: Expand D0 XGB Metrics for PF-Max Review

**Files:**
- Modify: `scripts/report_d0_xgb_running_max_metrics.py`
- Test: `tests/test_d0_xgb_running_max_metrics.py`

- [ ] **Step 1: Write failing metrics test for grouped performance and reject counts**

Append this test to `tests/test_d0_xgb_running_max_metrics.py`:

```python
def test_report_summarizes_d0_xgb_pf_by_side_edge_tier_and_source():
    conn = setup_conn()
    conn.executemany(
        """INSERT INTO v2_orders
           (id, created_at, city, market_date, bucket, side, price, size_usd, shares,
            edge, signal_source, status, mode, lead_hours, execution_algo, execution_stage,
            terminal_reason, reject_reason, observed_max_source, observed_max_age_min)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, "2026-05-20T12:00:00+00:00", "NYC", "2026-05-20", "70-71", "NO", 0.60, 30, 50, -0.12, "xgb", "filled", "live", 0, "d0_xgb_running_max_limit_escalation", "cross", "filled", None, "metar", 12.0),
            (2, "2026-05-20T12:01:00+00:00", "NYC", "2026-05-20", "72-73", "NO", 0.60, 30, 50, -0.12, "xgb", "filled", "live", 0, "d0_xgb_running_max_limit_escalation", "cross", "filled", None, "metar", 12.0),
            (3, "2026-05-20T12:02:00+00:00", "NYC", "2026-05-20", "74-75", "YES", 0.08, 4, 50, 0.16, "xgb", "rejected", "live", 0, "d0_xgb_running_max_limit_escalation", None, None, "d0_xgb_yes_lotto_15_plus_block", "metar", 12.0),
            (4, "2026-05-20T12:03:00+00:00", "NYC", "2026-05-20", "76-77", "YES", 0.20, 4, 20, 0.06, "xgb", "rejected", "live", 0, "d0_xgb_running_max_limit_escalation", None, None, "below_min_shares", "metar", 12.0),
            (5, "2026-05-20T12:04:00+00:00", "NYC", "2026-05-20", "78-79", "NO", 0.55, 25, 45, -0.11, "xgb", "rejected", "live", 0, "d0_xgb_running_max_limit_escalation", None, None, "d0_xgb_open_meteo_live_block", "open_meteo_proxy", 10.0),
        ],
    )
    conn.executemany(
        """INSERT INTO v2_positions (id, order_id, status, realized_pnl, pnl, mode)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            (1, 1, "closed", 12.0, 12.0, "live"),
            (2, 2, "closed", -6.0, -6.0, "live"),
        ],
    )
    conn.commit()

    report = build_report_from_conn(conn, mode="live", hours=24, now="2026-05-20T13:00:00+00:00")

    assert report["summary"]["below_min_shares_count"] == 1
    assert report["summary"]["open_meteo_block_count"] == 1
    assert report["summary"]["reject_reason_counts"]["d0_xgb_yes_lotto_15_plus_block"] == 1
    key = "NO|10-15%|expensive|metar"
    assert report["summary"]["pf_by_side_edge_tier_source"][key] == {
        "count": 2,
        "gross_loss": 6.0,
        "gross_profit": 12.0,
        "pf": 2.0,
        "pnl": 6.0,
    }
```

- [ ] **Step 2: Run focused metrics test and verify failure**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py \
  -k "pf_by_side_edge_tier_and_source" -q
```

Expected: FAIL because the new summary keys do not exist.

- [ ] **Step 3: Add grouped PF helper**

In `scripts/report_d0_xgb_running_max_metrics.py`, add this helper below `_edge_bucket`:

```python
def _pf_summary(rows: list[dict[str, Any]]) -> dict[str, float | int | None]:
    gross_profit = round(sum(max(0.0, _safe_float(row.get("realized_pnl"))) for row in rows), 2)
    gross_loss = round(abs(sum(min(0.0, _safe_float(row.get("realized_pnl"))) for row in rows)), 2)
    pf = None if gross_loss == 0.0 else round(gross_profit / gross_loss, 3)
    return {
        "count": len(rows),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "pf": pf,
        "pnl": round(sum(_safe_float(row.get("realized_pnl")) for row in rows), 2),
    }
```

In `build_report_from_conn`, before `summary = {`, add:

```python
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = "|".join(
            [
                str(row.get("side") or "unknown").upper(),
                _edge_bucket(row.get("edge")),
                _price_tier(row.get("price")),
                str(row.get("observed_max_source") or "unknown"),
            ]
        )
        grouped[key].append(row)

    pf_by_side_edge_tier_source = {
        key: _pf_summary(group_rows)
        for key, group_rows in sorted(grouped.items())
    }
    reject_reason_counts = Counter(
        str(row.get("reject_reason") or row.get("terminal_reason") or "unknown")
        for row in rows
        if _status(row) == "rejected"
    )
```

Inside `summary`, add:

```python
        "reject_reason_counts": dict(reject_reason_counts),
        "below_min_shares_count": reject_reason_counts.get("below_min_shares", 0),
        "open_meteo_block_count": reject_reason_counts.get(
            getattr(v2cfg, "V2_D0_XGB_OPEN_METEO_SOURCE_REJECT_REASON", "d0_xgb_open_meteo_live_block"),
            0,
        ),
        "pf_by_side_edge_tier_source": pf_by_side_edge_tier_source,
```

- [ ] **Step 4: Run metrics tests**

Run:

```bash
uv run python -m pytest tests/test_d0_xgb_running_max_metrics.py -q
```

Expected: PASS.

- [ ] **Step 5: Run live report smoke**

Run:

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
```

Expected: exits 0 and prints JSON with `summary.reject_reason_counts`, `summary.below_min_shares_count`, `summary.open_meteo_block_count`, and `summary.pf_by_side_edge_tier_source`.

- [ ] **Step 6: Commit**

```bash
git add scripts/report_d0_xgb_running_max_metrics.py tests/test_d0_xgb_running_max_metrics.py
git commit -m "report: add d0 xgb pf-max slices"
```

---

### Task 4: Update Operational Documentation

**Files:**
- Modify: `docs/TODO.md`
- Modify: `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md`

- [ ] **Step 1: Update D0 XGB live safety boundary in the historical plan**

In `docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md`, add this note under `## D0 XGB Live Safety Boundary`:

```markdown
| Weak-slice blocks | Live routing blocks Open-Meteo proxy sources and `5-10%` absolute-edge entries until recurring analytics show decision-grade positive PF. |
| CLOB minimum | Qualifying live D0 XGB BUYs are topped up to at least 5 shares after policy/risk gates pass and before budget caps are checked. |
```

- [ ] **Step 2: Update TODO recurring watch text**

In `docs/TODO.md`, update the `Daily D0 XGB Running Max Review` section with these bullets:

```markdown
- Record `below_min_shares_count`, `open_meteo_block_count`, `accepted_open_meteo_live_d0_xgb_count`, `accepted_edge_5_10_live_d0_xgb_count`, `accepted_policy_violation_count`, and reject reasons grouped by source, edge bucket, and side.
- Treat `5-10%` live blocks and Open-Meteo live blocks as expected policy rejects unless a qualifying row bypasses the new gates.
- Green also requires zero accepted Open-Meteo live D0 XGB BUYs and zero accepted D0 XGB `5-10%` absolute-edge BUYs.
```

- [ ] **Step 3: Commit docs**

```bash
git add docs/TODO.md docs/superpowers/plans/2026-05-13-d0-xgb-running-max-live.md
git commit -m "docs: update d0 xgb pf-max watch"
```

---

### Task 5: Regression, E2E, Smoke, and Runtime Verification

**Files:**
- No code changes.

- [ ] **Step 1: Run focused regression tests**

```bash
uv run python -m pytest \
  tests/test_d0_xgb_running_max_policy.py \
  tests/test_d0_xgb_running_max_metrics.py \
  tests/test_d0_xgb_running_max_execution.py \
  tests/test_signal_engine_d0_xgb_dispatch.py -q
```

Expected: PASS.

- [ ] **Step 2: Run E2E tests**

```bash
uv run python -m pytest tests/test_e2e_d0_xgb_running_max.py -q
```

Expected: PASS.

- [ ] **Step 3: Run live/dry smoke reports**

```bash
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode dry --hours 24
```

Expected: both commands exit 0.

- [ ] **Step 4: Run ops validation**

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Expected: `health_check` returns overall GO or only known warnings; `validate_v2_execution` exits 0.

- [ ] **Step 5: Restart V2 only after merge to main**

After this branch is merged to `main`, restart through launchd:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
sleep 20
pgrep -fl "python.*v2.main|v2.main"
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 2
```

Expected: exactly one `v2.main` process; health GO or known warnings; D0 XGB report exits 0.

## Implementation Closeout

Implemented in `feat/d0-xgb-recurring-cleanup-20260520`.

- D0 XGB live remains exact `lead_hours == 0`, XGB-only, and live BUY-only.
- Open-Meteo is blocked only at the live policy layer; `d0_xgb_source_quality()` keeps Open-Meteo as `reduced` for shadow/research consumers.
- `5-10%` absolute-edge D0 XGB live BUYs are blocked by policy.
- 5-share top-up is applied only when it does not exceed the configured D0 XGB per-order cap, bankroll max-position cap, or risk-gate size-reduction cap.
- D0 metrics now include reject counts, PF by side/edge/tier/source, and explicit accepted-policy violation counters for Open-Meteo and `5-10%` edge rows.
