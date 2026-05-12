# D0 Running Max Dashboard Tracking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make D0 running-max shadow activity visible on the dry-run dashboard, including fills, no-fills, rejection reasons, recurring analytics, and promotion-quality KPIs.

**Architecture:** Keep D0 running-max in the dedicated `d0_shadow_*` ledger and project it into dashboard API responses as synthetic dry-run rows. Do not write synthetic rows into `v2_orders`, `v2_positions`, OMS, CLOB, Redis hot path, bankroll accounting, or live routing. Add reusable dashboard metrics and a recurring report command so operators can see candidate volume, fill rate, no-fill reasons, source quality, settled PF, ROI, and active market-day coverage.

**Tech Stack:** Python 3, FastAPI endpoint functions in `dashboard_v2_api.py`, SQLite, existing `wallet_analytics.d0_shadow_store`, static dashboard HTML/JS, pytest, ruff.

---

## Scope Boundary

This plan fixes visibility and analytics only.

| Surface | Change |
|---|---|
| Open Positions | Show unresolved `paper_filled` D0 running-max rows as synthetic open dry positions |
| Recent Orders | Show all recent D0 running-max candidates as synthetic dry orders: `paper_filled` as filled, `no_fill_*` as rejected/skipped with reason |
| Trade Book | Show `paper_filled` rows as open/closed synthetic trades and `no_fill_*` rows as skipped shadow audit rows |
| Risk Panel | Show D0 shadow counts and no-fill reasons without adding to deployed capital |
| D0 Shadow Monitor | Add status, reason, city, fill-rate, and settlement KPIs |
| Recurring Analytics | Add a report command and docs for daily/weekly operator review |

No OMS dry bridge is part of this plan.

---

## File Structure

| File | Responsibility |
|---|---|
| `dashboard_v2_api.py` | Add D0 shadow overlay helpers and project rows into `/api/positions`, `/api/orders`, `/api/trades`, `/api/risk`, and `/api/d0-shadow-monitor` |
| `wallet_analytics/d0_shadow_store.py` | Extend summary helpers with status/reason/city breakdowns and settled ROI/sample fields |
| `scripts/report_d0_shadow_metrics.py` | New recurring analytics command that emits markdown or JSON summary from `d0_shadow_*` |
| `static/dashboard.html` | Render D0 running-max fills and no-fills clearly in D0 monitor, Recent Orders, Trade Book, and Risk panel |
| `tests/test_dashboard_dry_budget_origin.py` | Focused dashboard API tests for synthetic D0 running-max positions, orders, trades, risk metrics, and static labels |
| `tests/test_d0_shadow_store.py` | Store-level summary tests for breakdowns and KPI fields |
| `tests/test_d0_shadow_metrics_report.py` | New report-command tests using temp SQLite databases |
| `tests/test_story18_diagnostics.py` | Endpoint regression tests for D0 shadow monitor compatibility |
| `docs/TODO.md` | Recurring analytics commands and operator review checklist |
| `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md` | Status update noting dashboard tracking plan |

---

## Task 0: Execution Prep

**Files:**
- Read: `dashboard_v2_api.py`
- Read: `wallet_analytics/d0_shadow_store.py`
- Read: `static/dashboard.html`
- Read: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Confirm branch and dirty state**

Run:

```bash
git status --short --branch
```

Expected: note existing local changes before editing. Do not revert unrelated user work.

- [ ] **Step 2: Create an execution branch if not already on the intended branch**

Run:

```bash
git switch -c d0-running-max-dashboard-tracking
```

Expected: branch is created. If the branch already exists, run:

```bash
git switch d0-running-max-dashboard-tracking
```

---

## Task 1: Add Dashboard Test Fixtures For D0 Shadow Rows

**Files:**
- Modify: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Extend the existing dashboard test schema**

In `_create_dashboard_tables`, add the columns used by `/api/orders` and `/api/trades` so the same fixture can test those endpoints:

```python
def _create_dashboard_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE v2_orders (
            id INTEGER PRIMARY KEY,
            city TEXT,
            market_date TEXT,
            bucket TEXT,
            side TEXT,
            status TEXT,
            price REAL,
            size_usd REAL,
            shares REAL,
            edge REAL,
            lead_hours INTEGER,
            mode TEXT,
            signal_source TEXT,
            reject_reason TEXT,
            order_action TEXT,
            ts TEXT,
            created_at TEXT,
            execution_algo TEXT,
            simulated_fill_price REAL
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
            exit_strategy TEXT,
            tp_activation REAL,
            tp_pullback REAL,
            tp_take_pct REAL,
            tp_activated INTEGER,
            trail_peak REAL,
            pnl REAL,
            status TEXT,
            mode TEXT,
            exit_price REAL,
            resolution_source TEXT,
            exit_ts TEXT,
            market_date_extra TEXT
        )"""
    )
    conn.commit()
```

- [ ] **Step 2: Update existing inserts that target `v2_orders`**

For each existing `INSERT INTO v2_orders` in this test file, add explicit `price`, `shares`, `edge`, and `simulated_fill_price` values. For filled examples use:

```sql
price, size_usd, shares, edge, lead_hours, mode,
...
0.2, ?, ?, 0.06, ?, 'dry',
```

For rejected examples use:

```sql
price, size_usd, shares, edge, lead_hours, mode,
...
0.2, ?, 0.0, 0.0, 5, 'dry',
```

- [ ] **Step 3: Add helper to seed D0 shadow candidates**

Append this helper near the existing test helpers:

```python
def _seed_d0_shadow_candidate(
    conn: sqlite3.Connection,
    *,
    key_suffix: str,
    city: str = "Hong Kong",
    market_date: str = "2026-05-11",
    bucket: str = "25",
    side: str = "NO",
    paper_status: str = "paper_filled",
    paper_reason: str = "crossed_snapshot_ask",
    settled_status: str = "unresolved",
    entry_price: float = 0.39,
    notional: float | None = 39.0,
    replay_ts: str = "2026-05-11T05:16:23+00:00",
) -> None:
    from wallet_analytics.d0_shadow_store import (
        ensure_d0_shadow_schema,
        record_d0_shadow_run,
        upsert_d0_shadow_candidates,
    )

    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-d0-dashboard",
        run_ts=replay_ts,
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=40,
        candidate_count=2,
    )
    is_fill = paper_status == "paper_filled"
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-d0-dashboard",
        candidates=[
            {
                "candidate_key": f"{city}|{market_date}|{bucket}|{side}|{key_suffix}",
                "replay_ts": replay_ts,
                "city": city,
                "market_date": market_date,
                "bucket": bucket,
                "side": side,
                "candidate_class": "d0_dead_bucket_no",
                "strategy_variant": "running_max_only",
                "observed_running_max": 27.0,
                "observed_max_source": "metar",
                "observed_max_age_min": 16.4,
                "remaining_cross_prob": 0.0,
                "entry_price": entry_price,
                "market_yield": round(1.0 - entry_price, 4),
                "price_band": "<85c" if entry_price < 0.85 else "99c+",
                "source_confidence": "ready",
                "wallet_participation": "absent",
                "tail_loss_flag": 0,
                "decision_label": "pre-lock candidate",
                "quote_fetch_ts": replay_ts,
                "paper_status": paper_status,
                "paper_fill_price": entry_price if is_fill else None,
                "paper_fill_shares": 100.0 if is_fill else None,
                "paper_notional": notional if is_fill else None,
                "paper_fill_reason": paper_reason,
            }
        ],
    )
    if settled_status == "settled":
        conn.execute(
            """UPDATE d0_shadow_candidates
               SET settled_status = 'settled',
                   final_wu_max = 27.0,
                   settled_win = 1,
                   gross_profit = 61.0,
                   gross_loss = 0.0,
                   net_pnl = 61.0,
                   settled_at = '2026-05-12T12:00:00+00:00'
               WHERE candidate_key = ?""",
            [f"{city}|{market_date}|{bucket}|{side}|{key_suffix}"],
        )
        conn.commit()
```

- [ ] **Step 4: Run an existing focused test to verify fixture changes did not break it**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_risk_budget_excludes_sell_exits_and_splits_d0_d1_d2 -q
```

Expected: PASS.

- [ ] **Step 5: Commit fixture preparation**

Run:

```bash
git add tests/test_dashboard_dry_budget_origin.py
git commit -m "test: prepare dashboard fixtures for d0 shadow rows"
```

---

## Task 2: Test Recent Orders Visibility For D0 Fills And No-Fills

**Files:**
- Modify: `tests/test_dashboard_dry_budget_origin.py`
- Modify: `dashboard_v2_api.py`

- [ ] **Step 1: Write the failing orders overlay test**

Append this test:

```python
def test_orders_include_d0_running_max_fills_and_no_fills(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="fill",
        bucket="25",
        paper_status="paper_filled",
        paper_reason="crossed_snapshot_ask",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    with patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)):
        payload = _run(dashboard_v2_api.orders(mode="dry"))

    shadow_rows = [row for row in payload["orders"] if row.get("source_table") == "d0_shadow_candidates"]
    assert len(shadow_rows) == 2
    assert {row["status"] for row in shadow_rows} == {"filled", "rejected"}
    assert {row["paper_status"] for row in shadow_rows} == {
        "paper_filled",
        "no_fill_late_price",
    }
    filled = next(row for row in shadow_rows if row["status"] == "filled")
    rejected = next(row for row in shadow_rows if row["status"] == "rejected")
    assert filled["signal_source"] == "running_max"
    assert filled["lead_label"] == "D-0"
    assert filled["synthetic"] is True
    assert filled["size_usd"] == 39.0
    assert filled["simulated_fill_price"] == 0.39
    assert rejected["reject_reason"] == "price_band_99c+"
    assert rejected["size_usd"] == 0.0
    assert payload["d0_shadow_order_counts"] == {
        "filled": 1,
        "rejected": 1,
        "total": 2,
    }
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_orders_include_d0_running_max_fills_and_no_fills -q
```

Expected: FAIL because `/api/orders` does not append D0 shadow candidates.

- [ ] **Step 3: Add D0 shadow overlay helper functions**

In `dashboard_v2_api.py`, add these helpers near `_entry_strategy`:

```python
D0_SHADOW_DASHBOARD_HOURS = 48
D0_SHADOW_DASHBOARD_LIMIT = 500


def _d0_shadow_overlay_enabled(mode: str) -> bool:
    return mode == "dry"


def _safe_float(value: object, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _load_d0_shadow_overlay_candidates(
    conn: sqlite3.Connection,
    *,
    mode: str,
    hours: int = D0_SHADOW_DASHBOARD_HOURS,
    limit: int = D0_SHADOW_DASHBOARD_LIMIT,
) -> list[dict]:
    if not _d0_shadow_overlay_enabled(mode):
        return []
    if not d0_shadow_tables_exist(conn):
        return []
    return load_recent_d0_shadow_candidates(conn, limit=limit, hours=hours)


def _d0_shadow_status(row: dict) -> str:
    return "filled" if row.get("paper_status") == "paper_filled" else "rejected"


def _d0_shadow_reject_reason(row: dict) -> str | None:
    if row.get("paper_status") == "paper_filled":
        return None
    return str(row.get("paper_fill_reason") or row.get("paper_status") or "d0_shadow_no_fill")


def _d0_shadow_entry_price(row: dict) -> float:
    return _safe_float(row.get("paper_fill_price"), _safe_float(row.get("entry_price")))


def _d0_shadow_notional(row: dict) -> float:
    if row.get("paper_status") != "paper_filled":
        return 0.0
    explicit = row.get("paper_notional")
    if explicit is not None:
        return round(_safe_float(explicit), 2)
    return round(_d0_shadow_entry_price(row) * _safe_float(row.get("paper_fill_shares")), 2)


def _d0_shadow_order_row(row: dict) -> dict:
    status = _d0_shadow_status(row)
    entry_price = _d0_shadow_entry_price(row)
    return {
        "id": f"d0-shadow-{row['id']}",
        "order_id": f"d0-shadow-{row['id']}",
        "ts": row.get("quote_fetch_ts") or row.get("replay_ts"),
        "city": row["city"],
        "market_date": row["market_date"],
        "bucket": row["bucket"],
        "side": row["side"],
        "price": round(entry_price, 4),
        "size_usd": _d0_shadow_notional(row),
        "shares": _safe_float(row.get("paper_fill_shares")),
        "edge": 0.0,
        "signal_source": "running_max",
        "status": status,
        "mode": "dry",
        "lead_hours": 0,
        "lead_label": "D-0",
        "simulated_fill_price": round(entry_price, 4) if status == "filled" else None,
        "reject_reason": _d0_shadow_reject_reason(row),
        "order_action": "BUY" if status == "filled" else "SKIP",
        "execution_algo": "d0_shadow",
        "entry_strategy": "running_max",
        "synthetic": True,
        "source_table": "d0_shadow_candidates",
        "paper_status": row.get("paper_status"),
        "paper_fill_reason": row.get("paper_fill_reason"),
        "candidate_class": row.get("candidate_class"),
        "observed_running_max": row.get("observed_running_max"),
        "observed_max_source": row.get("observed_max_source"),
        "observed_max_age_min": row.get("observed_max_age_min"),
        "price_band": row.get("price_band"),
        "source_confidence": row.get("source_confidence"),
    }
```

- [ ] **Step 4: Append synthetic orders in `/api/orders`**

Inside `orders(mode="dry")`, after building `orders = []` from `v2_orders`, append D0 shadow rows:

```python
        d0_shadow_orders = [
            _d0_shadow_order_row(row)
            for row in _load_d0_shadow_overlay_candidates(conn, mode=mode)
        ]
        orders.extend(d0_shadow_orders)
        orders.sort(key=lambda item: str(item.get("ts") or ""), reverse=True)
        orders = orders[:100]
        d0_filled = sum(1 for row in d0_shadow_orders if row["status"] == "filled")
        d0_rejected = sum(1 for row in d0_shadow_orders if row["status"] == "rejected")
```

Add the counts to the return payload:

```python
            "d0_shadow_order_counts": {
                "filled": d0_filled,
                "rejected": d0_rejected,
                "total": len(d0_shadow_orders),
            },
```

- [ ] **Step 5: Run test to verify it passes**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_orders_include_d0_running_max_fills_and_no_fills -q
```

Expected: PASS.

- [ ] **Step 6: Commit orders overlay**

Run:

```bash
git add dashboard_v2_api.py tests/test_dashboard_dry_budget_origin.py
git commit -m "feat: show d0 running max candidates in dry orders"
```

---

## Task 3: Test And Implement Open Positions Visibility

**Files:**
- Modify: `tests/test_dashboard_dry_budget_origin.py`
- Modify: `dashboard_v2_api.py`

- [ ] **Step 1: Write the failing positions overlay test**

Append:

```python
def test_positions_include_unresolved_d0_running_max_paper_fills(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="open",
        paper_status="paper_filled",
        settled_status="unresolved",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="skip",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    class EmptyRedis:
        def hgetall(self, key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=EmptyRedis()),
    ):
        payload = _run(dashboard_v2_api.positions(mode="dry"))

    shadow_positions = [
        row for row in payload["positions"] if row.get("source_table") == "d0_shadow_candidates"
    ]
    assert len(shadow_positions) == 1
    pos = shadow_positions[0]
    assert pos["city"] == "Hong Kong"
    assert pos["lead"] == "D-0"
    assert pos["entry_strategy"] == "running_max"
    assert pos["exit_strategy"] == "running_max"
    assert pos["signal_source"] == "running_max"
    assert pos["cost_basis"] == 39.0
    assert pos["unrealized_pnl"] == 0
    assert pos["synthetic"] is True
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_positions_include_unresolved_d0_running_max_paper_fills -q
```

Expected: FAIL because `/api/positions` does not append synthetic D0 shadow positions.

- [ ] **Step 3: Add position row helper**

In `dashboard_v2_api.py`, add:

```python
def _d0_shadow_position_row(row: dict) -> dict | None:
    if row.get("paper_status") != "paper_filled":
        return None
    if row.get("settled_status") != "unresolved":
        return None
    entry_price = _d0_shadow_entry_price(row)
    shares = _safe_float(row.get("paper_fill_shares"))
    cost_basis = _d0_shadow_notional(row)
    return {
        "id": f"d0-shadow-{row['id']}",
        "order_id": f"d0-shadow-{row['id']}",
        "city": row["city"],
        "market_date": row["market_date"],
        "bucket": row["bucket"],
        "side": row["side"],
        "entry_price": round(entry_price, 3),
        "current_price": round(entry_price, 3),
        "shares": round(shares, 0),
        "cost_basis": round(cost_basis, 2),
        "current_value": round(cost_basis, 2),
        "unrealized_pnl": 0,
        "pct_change": 0,
        "exit_strategy": "running_max",
        "tp_activation": None,
        "tp_pullback": None,
        "tp_take_pct": None,
        "tp_activation_price": None,
        "tp_activated": False,
        "trail_peak": None,
        "tp_trigger": None,
        "partial_pnl": 0,
        "lead": "D-0",
        "entry_strategy": "running_max",
        "signal_source": "running_max",
        "synthetic": True,
        "source_table": "d0_shadow_candidates",
        "paper_status": row.get("paper_status"),
        "candidate_class": row.get("candidate_class"),
        "observed_running_max": row.get("observed_running_max"),
        "observed_max_source": row.get("observed_max_source"),
        "observed_max_age_min": row.get("observed_max_age_min"),
    }
```

- [ ] **Step 4: Append synthetic positions**

In `positions(mode="dry")`, before computing `total_partial_tp`, add:

```python
        d0_shadow_positions = []
        for row in _load_d0_shadow_overlay_candidates(conn, mode=mode):
            position = _d0_shadow_position_row(row)
            if position is not None:
                d0_shadow_positions.append(position)
        open_positions.extend(d0_shadow_positions)
```

Keep `total_unrealized` unchanged because synthetic unresolved paper fills have `0` mark-to-market P&L until a later market mark feature.

- [ ] **Step 5: Run test to verify it passes**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_positions_include_unresolved_d0_running_max_paper_fills -q
```

Expected: PASS.

- [ ] **Step 6: Commit positions overlay**

Run:

```bash
git add dashboard_v2_api.py tests/test_dashboard_dry_budget_origin.py
git commit -m "feat: show d0 running max paper fills as dry positions"
```

---

## Task 4: Test And Implement Trade Book Visibility

**Files:**
- Modify: `tests/test_dashboard_dry_budget_origin.py`
- Modify: `dashboard_v2_api.py`

- [ ] **Step 1: Write the failing trade book overlay test**

Append:

```python
def test_trades_include_d0_running_max_open_settled_and_skipped_rows(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="open",
        bucket="25",
        paper_status="paper_filled",
        settled_status="unresolved",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="settled",
        bucket="24",
        paper_status="paper_filled",
        settled_status="settled",
        entry_price=0.70,
        notional=70.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    class EmptyRedis:
        def hgetall(self, key):
            return {}

        def close(self):
            return None

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("dashboard_v2_api._get_redis", return_value=EmptyRedis()),
    ):
        payload = _run(dashboard_v2_api.trades(mode="dry"))

    shadow_trades = [
        row for row in payload["trades"] if row.get("source_table") == "d0_shadow_candidates"
    ]
    assert {row["status"] for row in shadow_trades} == {"open", "closed", "skipped"}
    skipped = next(row for row in shadow_trades if row["status"] == "skipped")
    closed = next(row for row in shadow_trades if row["status"] == "closed")
    assert skipped["paper_status"] == "no_fill_late_price"
    assert skipped["skip_reason"] == "price_band_99c+"
    assert skipped["cost_basis"] == 0.0
    assert closed["realized_pnl"] == 61.0
    assert payload["summary"]["shadow_candidates"] == 3
    assert payload["summary"]["shadow_paper_fills"] == 2
    assert payload["summary"]["shadow_no_fills"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_trades_include_d0_running_max_open_settled_and_skipped_rows -q
```

Expected: FAIL because `/api/trades` does not append synthetic D0 shadow rows.

- [ ] **Step 3: Add trade row helper**

In `dashboard_v2_api.py`, add:

```python
def _d0_shadow_trade_row(row: dict) -> dict:
    is_fill = row.get("paper_status") == "paper_filled"
    is_settled = row.get("settled_status") == "settled"
    entry_price = _d0_shadow_entry_price(row)
    shares = _safe_float(row.get("paper_fill_shares")) if is_fill else 0.0
    cost_basis = _d0_shadow_notional(row) if is_fill else 0.0
    realized = _safe_float(row.get("net_pnl")) if is_settled else 0.0
    status = "closed" if is_settled else "open" if is_fill else "skipped"
    return {
        "id": f"d0-shadow-{row['id']}",
        "city": row["city"],
        "market_date": row["market_date"],
        "bucket": row["bucket"],
        "side": row["side"],
        "lead": "D-0",
        "source": "running_max",
        "entry_price": round(entry_price, 3),
        "target_price": round(entry_price, 3),
        "simulated_fill": round(entry_price, 4) if is_fill else None,
        "slippage": None,
        "slippage_pct": None,
        "current_price": round(entry_price, 3) if is_fill else None,
        "shares": round(shares, 0),
        "cost_basis": round(cost_basis, 2),
        "edge": 0.0,
        "realized_pnl": round(realized, 2),
        "partial_tp_pnl": 0,
        "unrealized_pnl": 0,
        "total_pnl": round(realized, 2),
        "exit_strategy": "running_max",
        "tp_activated": False,
        "status": status,
        "exit_price": 1.0 if is_settled and row.get("settled_win") else 0.0 if is_settled else None,
        "resolution_source": "wu_daily" if is_settled else None,
        "order_time": row.get("quote_fetch_ts") or row.get("replay_ts"),
        "entry_strategy": "running_max",
        "signal_source": "running_max",
        "synthetic": True,
        "source_table": "d0_shadow_candidates",
        "paper_status": row.get("paper_status"),
        "skip_reason": _d0_shadow_reject_reason(row),
        "candidate_class": row.get("candidate_class"),
        "observed_running_max": row.get("observed_running_max"),
        "observed_max_source": row.get("observed_max_source"),
        "observed_max_age_min": row.get("observed_max_age_min"),
    }
```

- [ ] **Step 4: Append synthetic trades and summary fields**

In `trades(mode="dry")`, after normal `all_trades` rows are built and before the return, add:

```python
        d0_shadow_rows = _load_d0_shadow_overlay_candidates(conn, mode=mode)
        d0_shadow_trades = [_d0_shadow_trade_row(row) for row in d0_shadow_rows]
        all_trades.extend(d0_shadow_trades)
        all_trades.sort(key=lambda item: str(item.get("order_time") or ""), reverse=True)

        shadow_fills = [row for row in d0_shadow_trades if row["paper_status"] == "paper_filled"]
        shadow_no_fills = [row for row in d0_shadow_trades if row["paper_status"] != "paper_filled"]
        total_cost += sum(row["cost_basis"] for row in shadow_fills)
        total_pnl_realized += sum(row["realized_pnl"] for row in shadow_fills)
```

Add these fields to `summary`:

```python
                "shadow_candidates": len(d0_shadow_trades),
                "shadow_paper_fills": len(shadow_fills),
                "shadow_no_fills": len(shadow_no_fills),
```

- [ ] **Step 5: Run test to verify it passes**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_trades_include_d0_running_max_open_settled_and_skipped_rows -q
```

Expected: PASS.

- [ ] **Step 6: Commit trade book overlay**

Run:

```bash
git add dashboard_v2_api.py tests/test_dashboard_dry_budget_origin.py
git commit -m "feat: show d0 running max rows in trade book"
```

---

## Task 5: Add Risk Panel And D0 Shadow KPI Breakdowns

**Files:**
- Modify: `wallet_analytics/d0_shadow_store.py`
- Modify: `dashboard_v2_api.py`
- Modify: `tests/test_d0_shadow_store.py`
- Modify: `tests/test_dashboard_dry_budget_origin.py`
- Modify: `tests/test_story18_diagnostics.py`

- [ ] **Step 1: Write failing store summary test**

In `tests/test_d0_shadow_store.py`, add:

```python
def test_compute_d0_shadow_summary_returns_status_reason_city_and_fill_rate():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-kpi",
        run_ts=datetime.now(timezone.utc).isoformat(),
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=3,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-kpi",
        candidates=[
            _candidate(
                candidate_key="hk-fill",
                city="Hong Kong",
                paper_status="paper_filled",
                paper_fill_reason="crossed_snapshot_ask",
                paper_notional=39.0,
            ),
            _candidate(
                candidate_key="hk-late",
                city="Hong Kong",
                paper_status="no_fill_late_price",
                paper_fill_reason="price_band_99c+",
            ),
            _candidate(
                candidate_key="ny-source",
                city="NYC",
                paper_status="no_fill_source_downgraded",
                paper_fill_reason="source_confidence_downgraded",
            ),
        ],
    )

    summary = compute_d0_shadow_summary(conn, hours=24)

    assert summary["candidate_count"] == 3
    assert summary["paper_filled_count"] == 1
    assert summary["no_fill_count"] == 2
    assert summary["paper_fill_rate"] == 0.3333
    assert summary["status_counts"] == {
        "no_fill_late_price": 1,
        "no_fill_source_downgraded": 1,
        "paper_filled": 1,
    }
    assert summary["reason_counts"] == {
        "crossed_snapshot_ask": 1,
        "price_band_99c+": 1,
        "source_confidence_downgraded": 1,
    }
    assert summary["city_counts"] == {"Hong Kong": 2, "NYC": 1}
```

- [ ] **Step 2: Run store test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_d0_shadow_store.py::test_compute_d0_shadow_summary_returns_status_reason_city_and_fill_rate -q
```

Expected: FAIL because summary breakdown fields do not exist.

- [ ] **Step 3: Extend `compute_d0_shadow_summary`**

In `wallet_analytics/d0_shadow_store.py`, add this helper:

```python
def _counts_by(payload: list[dict[str, Any]], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in payload:
        key = str(row.get(field) or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))
```

Inside `compute_d0_shadow_summary`, add:

```python
    no_fill = [row for row in payload if row["paper_status"] != "paper_filled"]
    fill_rate = round(len(paper_filled) / len(payload), 4) if payload else 0.0
```

Add these fields to the returned dict:

```python
        "no_fill_count": len(no_fill),
        "paper_fill_rate": fill_rate,
        "status_counts": _counts_by(payload, "paper_status"),
        "reason_counts": _counts_by(payload, "paper_fill_reason"),
        "city_counts": _counts_by(payload, "city"),
```

- [ ] **Step 4: Run store test to verify it passes**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_d0_shadow_store.py::test_compute_d0_shadow_summary_returns_status_reason_city_and_fill_rate -q
```

Expected: PASS.

- [ ] **Step 5: Write failing risk KPI test**

Append to `tests/test_dashboard_dry_budget_origin.py`:

```python
def test_risk_exposes_d0_running_max_shadow_kpis_without_deployed_capital(tmp_path):
    import dashboard_v2_api

    db_path = str(tmp_path / "trading.db")
    conn = _connect(db_path)
    _create_dashboard_tables(conn)
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="fill",
        paper_status="paper_filled",
        paper_reason="crossed_snapshot_ask",
        entry_price=0.39,
        notional=39.0,
    )
    _seed_d0_shadow_candidate(
        conn,
        key_suffix="late",
        bucket="22",
        paper_status="no_fill_late_price",
        paper_reason="price_band_99c+",
        entry_price=0.995,
        notional=None,
    )
    conn.close()

    with (
        patch("dashboard_v2_api._get_db", side_effect=lambda: _connect(db_path)),
        patch("v2.bankroll.effective_bankroll", return_value=1000.0),
    ):
        payload = _run(dashboard_v2_api.risk(mode="dry"))

    assert payload["deployed"] == 0.0
    assert payload["d0_shadow_candidates_24h"] == 2
    assert payload["d0_shadow_paper_fills_24h"] == 1
    assert payload["d0_shadow_no_fills_24h"] == 1
    assert payload["d0_shadow_fill_rate_24h"] == 0.5
    assert payload["d0_shadow_reject_reasons_24h"] == [
        {"reason": "crossed_snapshot_ask", "count": 1},
        {"reason": "price_band_99c+", "count": 1},
    ]
```

- [ ] **Step 6: Run risk KPI test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_risk_exposes_d0_running_max_shadow_kpis_without_deployed_capital -q
```

Expected: FAIL because risk payload does not include D0 shadow KPI fields.

- [ ] **Step 7: Add dashboard KPI helper**

In `dashboard_v2_api.py`, add:

```python
def _d0_shadow_dashboard_kpis(conn: sqlite3.Connection, *, mode: str) -> dict:
    defaults = {
        "d0_shadow_candidates_24h": 0,
        "d0_shadow_paper_fills_24h": 0,
        "d0_shadow_no_fills_24h": 0,
        "d0_shadow_fill_rate_24h": 0.0,
        "d0_shadow_source_age_p95_min": None,
        "d0_shadow_stale_source_count": 0,
        "d0_shadow_reject_reasons_24h": [],
        "d0_shadow_city_counts_24h": [],
    }
    if not _d0_shadow_overlay_enabled(mode):
        return defaults
    if not d0_shadow_tables_exist(conn):
        return defaults
    summary = compute_d0_shadow_summary(conn, hours=24)
    return {
        "d0_shadow_candidates_24h": int(summary["candidate_count"]),
        "d0_shadow_paper_fills_24h": int(summary["paper_filled_count"]),
        "d0_shadow_no_fills_24h": int(summary.get("no_fill_count", 0)),
        "d0_shadow_fill_rate_24h": float(summary.get("paper_fill_rate", 0.0)),
        "d0_shadow_source_age_p95_min": summary["source_age_p95_min"],
        "d0_shadow_stale_source_count": int(summary["stale_source_count"]),
        "d0_shadow_reject_reasons_24h": [
            {"reason": reason, "count": count}
            for reason, count in summary.get("reason_counts", {}).items()
        ],
        "d0_shadow_city_counts_24h": [
            {"city": city, "count": count}
            for city, count in summary.get("city_counts", {}).items()
        ],
    }
```

- [ ] **Step 8: Add KPI fields to `/api/risk` and empty monitor payload**

In `risk(mode="dry")`, add to the returned dict:

```python
            **_d0_shadow_dashboard_kpis(conn, mode=mode),
```

In `_empty_d0_shadow_monitor_payload`, extend `summary` with:

```python
            "no_fill_count": 0,
            "paper_fill_rate": 0.0,
            "status_counts": {},
            "reason_counts": {},
            "city_counts": {},
```

- [ ] **Step 9: Run KPI tests**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest \
  tests/test_d0_shadow_store.py::test_compute_d0_shadow_summary_returns_status_reason_city_and_fill_rate \
  tests/test_dashboard_dry_budget_origin.py::test_risk_exposes_d0_running_max_shadow_kpis_without_deployed_capital \
  tests/test_story18_diagnostics.py::test_d0_shadow_monitor_endpoint_returns_summary \
  -q
```

Expected: PASS.

- [ ] **Step 10: Commit KPI helpers**

Run:

```bash
git add wallet_analytics/d0_shadow_store.py dashboard_v2_api.py tests/test_d0_shadow_store.py tests/test_dashboard_dry_budget_origin.py tests/test_story18_diagnostics.py
git commit -m "feat: add d0 running max dashboard kpis"
```

---

## Task 6: Update Static Dashboard Rendering

**Files:**
- Modify: `static/dashboard.html`
- Modify: `tests/test_dashboard_dry_budget_origin.py`

- [ ] **Step 1: Write failing static smoke test**

Append:

```python
def test_dashboard_static_labels_d0_running_max_fills_no_fills_and_kpis():
    html = Path("static/dashboard.html").read_text()

    assert "D-0 Shadow Monitor" in html
    assert "No-Fills" in html
    assert "Fill Rate" in html
    assert "Late Price" in html
    assert "Source Downgrade" in html
    assert "RUNNING MAX" in html
    assert "paper_status" in html
    assert "skip_reason" in html
    assert "d0_shadow_no_fills_24h" in html
```

Add imports at the top if missing:

```python
from pathlib import Path
```

- [ ] **Step 2: Run static test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_dashboard_static_labels_d0_running_max_fills_no_fills_and_kpis -q
```

Expected: FAIL because the new static labels are not present.

- [ ] **Step 3: Add D0 shadow KPI labels to the monitor card**

In `static/dashboard.html`, inside the D0 Shadow Monitor stat grid, add cards:

```html
<div class="bg-dark-900 rounded p-2">
    <div class="text-[10px] text-slate-500 uppercase">No-Fills</div>
    <div id="d0-shadow-no-fills" class="text-slate-100 font-mono text-base">0</div>
</div>
<div class="bg-dark-900 rounded p-2">
    <div class="text-[10px] text-slate-500 uppercase">Fill Rate</div>
    <div id="d0-shadow-fill-rate" class="text-slate-100 font-mono text-base">0%</div>
</div>
<div class="bg-dark-900 rounded p-2">
    <div class="text-[10px] text-slate-500 uppercase">Late Price</div>
    <div id="d0-shadow-late-price" class="text-slate-100 font-mono text-base">0</div>
</div>
<div class="bg-dark-900 rounded p-2">
    <div class="text-[10px] text-slate-500 uppercase">Source Downgrade</div>
    <div id="d0-shadow-source-downgrade" class="text-slate-100 font-mono text-base">0</div>
</div>
```

- [ ] **Step 4: Render D0 KPI values in `loadD0ShadowMonitor`**

Inside `loadD0ShadowMonitor()`, after existing summary assignments, add:

```javascript
            const reasonCounts = summary.reason_counts || {};
            const statusCounts = summary.status_counts || {};
            document.getElementById('d0-shadow-no-fills').textContent = summary.no_fill_count || 0;
            document.getElementById('d0-shadow-fill-rate').textContent = `${Math.round((summary.paper_fill_rate || 0) * 100)}%`;
            document.getElementById('d0-shadow-late-price').textContent = statusCounts.no_fill_late_price || 0;
            document.getElementById('d0-shadow-source-downgrade').textContent = statusCounts.no_fill_source_downgraded || 0;
```

- [ ] **Step 5: Show D0 no-fill reasons in Recent Orders**

In `renderOrders`, add a reason badge for synthetic D0 shadow rejected rows:

```javascript
                const shadowReason = o.synthetic && o.source_table === 'd0_shadow_candidates'
                    ? (o.reject_reason || o.paper_fill_reason || o.paper_status || '')
                    : '';
                const sourceLabel = o.signal_source === 'running_max'
                    ? '<span class="pill pill-xgb">RUNNING MAX</span>'
                    : (o.signal_source || 'ols').toUpperCase();
```

Use `sourceLabel` in the source cell and add `shadowReason` under status:

```javascript
                    <td class="p-2">${sourceLabel}</td>
                    <td class="p-2">
                        <span class="pill ${o.status === 'filled' ? 'pill-open' : 'pill-rejected'}">${(o.status || '').toUpperCase()}</span>
                        ${shadowReason ? `<div class="text-[10px] text-slate-500">${shadowReason}</div>` : ''}
                    </td>
```

- [ ] **Step 6: Render skipped rows in Trade Book**

In `renderTrades`, add:

```javascript
            const isSkipped = t.status === 'skipped';
            const statusClass = isSkipped ? 'pill-rejected' : t.status === 'open' ? 'pill-open' : 'pill-closed';
            const pnlText = isSkipped ? 'SKIP' : fmt(t.total_pnl);
            const skipReason = t.skip_reason ? `<div class="text-[10px] text-slate-500">${t.skip_reason}</div>` : '';
            const sourceLabel = t.source === 'running_max'
                ? '<span class="pill pill-xgb">RUNNING MAX</span>'
                : (t.source || 'ols').toUpperCase();
```

Use `sourceLabel`, `statusClass`, `pnlText`, and `skipReason` in the row template.

- [ ] **Step 7: Render risk-panel D0 shadow KPIs**

In `updateRisk(data)`, add a D0 shadow block:

```javascript
            <div class="pt-2 border-t border-dark-700">
                <div class="flex justify-between text-slate-400">
                    <span>D0 Running Max shadow</span>
                    <span>${data.d0_shadow_candidates_24h || 0} candidates · ${data.d0_shadow_paper_fills_24h || 0} fills · ${data.d0_shadow_no_fills_24h || 0} no-fills</span>
                </div>
                <div class="text-slate-600 text-right">fill rate ${Math.round((data.d0_shadow_fill_rate_24h || 0) * 100)}%</div>
            </div>
```

- [ ] **Step 8: Run static test to verify it passes**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_dashboard_dry_budget_origin.py::test_dashboard_static_labels_d0_running_max_fills_no_fills_and_kpis -q
```

Expected: PASS.

- [ ] **Step 9: Commit static dashboard rendering**

Run:

```bash
git add static/dashboard.html tests/test_dashboard_dry_budget_origin.py
git commit -m "feat: render d0 running max dashboard kpis"
```

---

## Task 7: Add Recurring Analytics Report Command

**Files:**
- Create: `scripts/report_d0_shadow_metrics.py`
- Create: `tests/test_d0_shadow_metrics_report.py`

- [ ] **Step 1: Write failing report test**

Create `tests/test_d0_shadow_metrics_report.py`:

```python
import sqlite3
from pathlib import Path

from scripts import report_d0_shadow_metrics
from wallet_analytics.d0_shadow_store import (
    ensure_d0_shadow_schema,
    record_d0_shadow_run,
    upsert_d0_shadow_candidates,
)


def _candidate(key: str, *, city: str, paper_status: str, reason: str, notional: float | None):
    return {
        "candidate_key": key,
        "replay_ts": "2026-05-11T05:16:23+00:00",
        "city": city,
        "market_date": "2026-05-11",
        "bucket": "25",
        "side": "NO",
        "candidate_class": "d0_dead_bucket_no",
        "strategy_variant": "running_max_only",
        "observed_running_max": 27.0,
        "observed_max_source": "metar",
        "observed_max_age_min": 16.4,
        "remaining_cross_prob": 0.0,
        "entry_price": 0.39,
        "market_yield": 0.61,
        "price_band": "<85c",
        "source_confidence": "ready",
        "wallet_participation": "absent",
        "tail_loss_flag": 0,
        "decision_label": "pre-lock candidate",
        "quote_fetch_ts": "2026-05-11T05:16:23+00:00",
        "paper_status": paper_status,
        "paper_fill_price": 0.39 if paper_status == "paper_filled" else None,
        "paper_fill_shares": 100.0 if paper_status == "paper_filled" else None,
        "paper_notional": notional,
        "paper_fill_reason": reason,
    }


def test_report_d0_shadow_metrics_writes_markdown(tmp_path):
    db_path = tmp_path / "trading.db"
    out_path = tmp_path / "d0-report.md"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_d0_shadow_schema(conn)
    record_d0_shadow_run(
        conn,
        run_id="run-report",
        run_ts="2026-05-11T05:16:23+00:00",
        mode="paper_dry",
        strategy_version="d0_shadow_v1",
        city_count=2,
        candidate_count=2,
    )
    upsert_d0_shadow_candidates(
        conn,
        run_id="run-report",
        candidates=[
            _candidate(
                "hk-fill",
                city="Hong Kong",
                paper_status="paper_filled",
                reason="crossed_snapshot_ask",
                notional=39.0,
            ),
            _candidate(
                "ny-late",
                city="NYC",
                paper_status="no_fill_late_price",
                reason="price_band_99c+",
                notional=None,
            ),
        ],
    )
    conn.close()

    exit_code = report_d0_shadow_metrics.main(
        [
            "--trading-db-path",
            str(db_path),
            "--hours",
            "24",
            "--output",
            str(out_path),
        ]
    )

    assert exit_code == 0
    text = Path(out_path).read_text()
    assert "# D0 Running Max Shadow Metrics" in text
    assert "| Candidates | 2 |" in text
    assert "| Paper fills | 1 |" in text
    assert "| No-fills | 1 |" in text
    assert "price_band_99c+" in text
    assert "Hong Kong" in text
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_d0_shadow_metrics_report.py -q
```

Expected: FAIL with import error for `scripts.report_d0_shadow_metrics`.

- [ ] **Step 3: Create report command**

Create `scripts/report_d0_shadow_metrics.py`:

```python
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from db_router import DB_PATHS
from wallet_analytics.d0_shadow_store import (
    compute_d0_shadow_settled_performance,
    compute_d0_shadow_summary,
    d0_shadow_tables_exist,
)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _table(title: str, rows: list[tuple[str, Any]]) -> str:
    lines = [f"## {title}", "", "| Metric | Value |", "|---|---:|"]
    lines.extend(f"| {name} | {value} |" for name, value in rows)
    return "\n".join(lines)


def _counts_table(title: str, key_name: str, counts: dict[str, int]) -> str:
    lines = [f"## {title}", "", f"| {key_name} | Count |", "|---|---:|"]
    for key, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"| {key} | {count} |")
    return "\n".join(lines)


def build_markdown(summary: dict[str, Any], settled: dict[str, Any], *, hours: int) -> str:
    generated_at = datetime.now(timezone.utc).isoformat()
    sections = [
        "# D0 Running Max Shadow Metrics",
        "",
        f"Generated at: `{generated_at}`",
        f"Lookback: `{hours}h`",
        "",
        _table(
            "Core KPIs",
            [
                ("Candidates", summary["candidate_count"]),
                ("Paper fills", summary["paper_filled_count"]),
                ("No-fills", summary.get("no_fill_count", 0)),
                ("Fill rate", f"{summary.get('paper_fill_rate', 0.0):.2%}"),
                ("Cities", summary["city_count"]),
                ("Source age p95 min", summary["source_age_p95_min"]),
                ("Stale source candidates", summary["stale_source_count"]),
            ],
        ),
        "",
        _table(
            "Settled Performance",
            [
                ("Sample complete", settled["sample_complete"]),
                ("Settled count", settled["settled_count"]),
                ("Active market days", settled["active_market_day_count"]),
                ("PF", settled["pf"]),
                ("Net PnL", settled["net_pnl"]),
                ("Gross profit", settled["gross_profit"]),
                ("Gross loss", settled["gross_loss"]),
            ],
        ),
        "",
        _counts_table("Status Counts", "Status", summary.get("status_counts", {})),
        "",
        _counts_table("Reason Counts", "Reason", summary.get("reason_counts", {})),
        "",
        _counts_table("City Counts", "City", summary.get("city_counts", {})),
        "",
    ]
    return "\n".join(str(section) for section in sections)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report D0 running max shadow metrics.")
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--output", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    trading_db_path = Path(args.trading_db_path)
    with closing(_connect(trading_db_path)) as conn:
        if not d0_shadow_tables_exist(conn):
            summary = {
                "candidate_count": 0,
                "paper_filled_count": 0,
                "no_fill_count": 0,
                "paper_fill_rate": 0.0,
                "city_count": 0,
                "source_age_p95_min": None,
                "stale_source_count": 0,
                "status_counts": {},
                "reason_counts": {},
                "city_counts": {},
            }
            settled = compute_d0_shadow_settled_performance(conn)
        else:
            summary = compute_d0_shadow_summary(conn, hours=args.hours)
            settled = compute_d0_shadow_settled_performance(conn)

    if args.as_json:
        payload = {"hours": args.hours, "summary": summary, "settled": settled}
        text = json.dumps(payload, indent=2, sort_keys=True)
    else:
        text = build_markdown(summary, settled, hours=args.hours)

    if args.output:
        Path(args.output).write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run report test to verify it passes**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_d0_shadow_metrics_report.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit report command**

Run:

```bash
git add scripts/report_d0_shadow_metrics.py tests/test_d0_shadow_metrics_report.py
git commit -m "feat: add d0 running max metrics report"
```

---

## Task 8: Update Recurring Analytics Docs

**Files:**
- Modify: `docs/TODO.md`
- Modify: `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`

- [ ] **Step 1: Update recurring analytics commands in `docs/TODO.md`**

In the D0 recurring analytics table, include this row:

```markdown
| Daily after D0 shadow run | D0 dashboard metrics report | Produce operator-readable D0 running-max evidence and no-fill diagnostics | `uv run python -m scripts.report_d0_shadow_metrics --trading-db-path data/trading.db --hours 24 --output reports/d0_shadow_metrics_$(date +%Y%m%d).md`; review candidates, fills, no-fills, fill rate, source age, settled PF, ROI, active market days, city counts, and reason counts |
```

- [ ] **Step 2: Update the running-max plan status table**

Add this row to `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`:

```markdown
| 2026-05-11 | Planned dashboard tracking for D0 running-max candidates, fills, no-fills, and recurring metrics. | Dashboard visibility must show all D0 shadow decisions, not only paper-filled rows; no OMS dry bridge or live routing is included. |
```

- [ ] **Step 3: Commit docs**

Run:

```bash
git add docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "docs: add d0 running max recurring analytics"
```

---

## Task 9: Regression, Smoke, And E2E Verification

**Files:**
- Verify: all modified files

- [ ] **Step 1: Run focused dashboard and D0 tests**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest \
  tests/test_dashboard_dry_budget_origin.py \
  tests/test_d0_shadow_store.py \
  tests/test_d0_shadow_metrics_report.py \
  tests/test_story18_diagnostics.py::test_d0_shadow_monitor_endpoint_returns_summary \
  tests/test_story18_diagnostics.py::test_d0_shadow_monitor_does_not_create_missing_shadow_tables \
  tests/test_ops_monitor.py::TestCollectMetrics::test_collect_includes_d0_shadow_metrics \
  -q
```

Expected: PASS.

- [ ] **Step 2: Run D0 E2E regression**

Run:

```bash
PYTEST_ADDOPTS=--no-cov pytest tests/test_d0_e2e.py tests/test_d0_shadow_benchmark_cli.py -q
```

Expected: PASS.

- [ ] **Step 3: Run lint**

Run:

```bash
ruff check dashboard_v2_api.py wallet_analytics/d0_shadow_store.py scripts/report_d0_shadow_metrics.py tests/test_dashboard_dry_budget_origin.py tests/test_d0_shadow_metrics_report.py
```

Expected: `All checks passed!`

- [ ] **Step 4: Smoke the real dashboard APIs**

Run:

```bash
python - <<'PY'
import asyncio
import dashboard_v2_api

async def main():
    risk = await dashboard_v2_api.risk(mode="dry")
    orders = await dashboard_v2_api.orders(mode="dry")
    trades = await dashboard_v2_api.trades(mode="dry")
    monitor = await dashboard_v2_api.d0_shadow_monitor(hours=24, limit=25)
    print({
        "risk_d0_shadow_candidates": risk.get("d0_shadow_candidates_24h"),
        "risk_d0_shadow_fills": risk.get("d0_shadow_paper_fills_24h"),
        "orders_shadow_rows": sum(1 for row in orders["orders"] if row.get("source_table") == "d0_shadow_candidates"),
        "trades_shadow_rows": sum(1 for row in trades["trades"] if row.get("source_table") == "d0_shadow_candidates"),
        "monitor_candidates": monitor["summary"]["candidate_count"],
        "monitor_no_fills": monitor["summary"].get("no_fill_count"),
    })

asyncio.run(main())
PY
```

Expected: command exits 0 and prints D0 shadow counts. Counts may be `0` if no current local database rows exist.

- [ ] **Step 5: Run report smoke on real DB**

Run:

```bash
uv run python -m scripts.report_d0_shadow_metrics --trading-db-path data/trading.db --hours 24 --output reports/d0_shadow_metrics_smoke.md
```

Expected: command exits 0 and creates `reports/d0_shadow_metrics_smoke.md`.

- [ ] **Step 6: Confirm no OMS writes were added**

Run:

```bash
rg -n "INSERT INTO v2_orders|INSERT INTO v2_positions|place_order|post_order|CLOB|oms" dashboard_v2_api.py wallet_analytics/d0_shadow_store.py scripts/report_d0_shadow_metrics.py
```

Expected: no new OMS/CLOB write path in the modified files. Existing read-only query strings in `dashboard_v2_api.py` are acceptable.

- [ ] **Step 7: Final commit**

Run:

```bash
git status --short
git add dashboard_v2_api.py wallet_analytics/d0_shadow_store.py static/dashboard.html scripts/report_d0_shadow_metrics.py tests/test_dashboard_dry_budget_origin.py tests/test_d0_shadow_store.py tests/test_d0_shadow_metrics_report.py tests/test_story18_diagnostics.py docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "feat: track d0 running max on dry dashboard"
```

Expected: commit succeeds. If earlier task commits already captured all files, this step may report nothing to commit.

---

## Key Performance Metrics

| Metric | Why | Source |
|---|---|---|
| `d0_shadow_candidates_24h` | Shows whether all-city D0 scan is producing visible decisions | `compute_d0_shadow_summary` |
| `d0_shadow_paper_fills_24h` | Shows simulated trade count | `paper_status = 'paper_filled'` |
| `d0_shadow_no_fills_24h` | Shows skipped/rejected candidate count | `paper_status != 'paper_filled'` |
| `d0_shadow_fill_rate_24h` | Separates broad candidate activity from executable shadow trades | `paper_filled / candidate_count` |
| `status_counts` | Explains no-fill categories such as late price or source downgrade | `paper_status` |
| `reason_counts` | Shows exact reason strings like `price_band_99c+` | `paper_fill_reason` |
| `city_counts` | Confirms this is scanning many cities, not only Hong Kong | `city` |
| `source_age_p95_min` | Detects stale observation risk | `observed_max_age_min` |
| `stale_source_count` | Flags candidates with stale running-max data | source age gate |
| `settled_pf` | Promotion gate for strategy quality | settled paper fills |
| `settled_net_pnl` | Shows dollar P&L of paper fills | settled paper fills |
| `active_market_day_count` | Prevents promotion from a one-day sample | settled candidate market dates |

---

## Self-Review

| Check | Result |
|---|---|
| Spec coverage | Covers dashboard visibility, Recent Orders, Open Positions, Trade Book, risk KPIs, D0 monitor, recurring analytics, and docs |
| Safety boundary | Plan does not add OMS, CLOB, bankroll, Redis hot-path, or live-routing writes |
| Type consistency | Uses existing `d0_shadow_candidates` fields and adds synthetic dashboard fields consistently |
| Test strategy | Adds failing tests before implementation for API overlays, KPI summaries, static rendering, and report command |
| Recurring analytics | Adds a report command plus daily docs command |
| External review | No external AI review path is included |

---

## Execution Handoff

Plan complete. Execute with one of:

1. **Subagent-Driven (recommended)** - dispatch a fresh subagent per task, review between tasks, fast iteration.
2. **Inline Execution** - execute tasks in this session using executing-plans, batch execution with checkpoints.
