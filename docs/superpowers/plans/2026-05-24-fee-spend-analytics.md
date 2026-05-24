# Fee Spend Analytics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a recurring fee-spend report that separates actual maker/taker-classified fills from conservative unknown-fill fee estimates.

**Architecture:** Add one read-only analytics script, register it in the recurring analytics catalog, and update operator docs. The report joins local `v2_orders`/`v2_fills`, optionally enriches fills with CLOB trade maker/taker role by `clob_order_id`, and emits markdown or JSON without mutating runtime state.

**Tech Stack:** Python 3.14, SQLite, existing `db_router`, existing `v2.clob_client`, pytest, existing recurring analytics runner.

---

### Task 1: Fee Spend Report Core

**Files:**
- Create: `scripts/report_fee_spend.py`
- Create: `tests/test_fee_spend_report.py`

- [ ] **Step 1: Write failing tests**

Add tests covering:

```python
def test_build_report_classifies_taker_maker_and_unknown(tmp_path):
    # Build in-memory v2_orders/v2_fills.
    # Insert three filled orders:
    # - clob_order_id "taker-1" appears as trade.taker_order_id
    # - clob_order_id "maker-1" appears in trade.maker_orders[].order_id
    # - clob_order_id "unknown-1" is absent from CLOB trades
    # Assert summary fill_count == 3.
    # Assert fee_role_counts include taker=1, maker=1, unknown=1.
    # Assert classified_taker_fee equals shares * 0.05 * price * (1-price) for taker fill only.
    # Assert unknown_conservative_fee equals the same formula for unknown fill only.
```

```python
def test_build_report_handles_clob_unavailable(tmp_path):
    # Insert one local fill.
    # Pass clob_trades=None and clob_error="RuntimeError".
    # Assert the fill is unknown and conservative fee is populated.
```

```python
def test_json_and_markdown_outputs_include_fee_fields(tmp_path):
    # Build one report.
    # Assert JSON contains summary.classified_taker_fee.
    # Assert markdown contains "Classified Taker Fee" and "Unknown Conservative Fee".
```

- [ ] **Step 2: Run tests to verify they fail**

Run:

```bash
uv run pytest tests/test_fee_spend_report.py -q --no-cov
```

Expected: fail because `scripts.report_fee_spend` does not exist.

- [ ] **Step 3: Implement `scripts/report_fee_spend.py`**

Implement these functions:

```python
TAKER_FEE_RATE = 0.05

def estimate_taker_fee(shares: float, price: float) -> float:
    return shares * TAKER_FEE_RATE * price * (1.0 - price)

def classify_trade_roles(trades: list[dict]) -> dict[str, str]:
    # Return {order_id: "taker"|"maker"} from taker_order_id and maker_orders[].order_id.

def build_report_from_conn(conn, *, mode: str, hours: int, clob_trades=None, clob_error=None, now=None) -> dict:
    # Read local fills in the time window, join v2_orders by order_id.
    # Match local order using clob_order_id only; order_hash is not fee-role proof.
    # Compute fee_role, notional, estimated_fee.
    # Return summary, groups, fills, and notes.

def render_markdown(report: dict) -> str:
    # Render summary table and group tables.

def main(argv=None) -> int:
    # Parse --mode, --hours, --format.
    # Open trading DB read-only through db_router/get_conn.
    # Try to fetch CLOB trades, but continue with clob_error if unavailable.
```

- [ ] **Step 4: Run focused tests**

Run:

```bash
uv run pytest tests/test_fee_spend_report.py -q --no-cov
```

Expected: pass.

### Task 2: Recurring Analytics Registration

**Files:**
- Modify: `scripts/recurring_analytics.py`
- Modify: `tests/test_recurring_analytics.py`

- [ ] **Step 1: Write failing recurring analytics test**

Add:

```python
def test_fee_spend_daily_registered_with_json_companion():
    reports = {report.name: report for report in REPORTS}
    report = reports["fee_spend_daily"]
    assert report.cadence == "daily"
    assert report.output_format == "md"
    assert "scripts.report_fee_spend" in " ".join(report.command)
    assert len(report.companion_outputs) == 1
    assert report.companion_outputs[0].name == "fee_spend_daily_json"
    assert report.companion_outputs[0].output_format == "json"
```

- [ ] **Step 2: Run test to verify it fails**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py::test_fee_spend_daily_registered_with_json_companion -q --no-cov
```

Expected: fail because the report is not registered.

- [ ] **Step 3: Register `fee_spend_daily`**

Add a daily `RecurringReport` with markdown output and a JSON companion.

- [ ] **Step 4: Run recurring analytics tests**

Run:

```bash
uv run pytest tests/test_recurring_analytics.py -q --no-cov
```

Expected: pass.

### Task 3: Documentation And Smoke Runs

**Files:**
- Modify: `docs/RECURRING_ANALYTICS.md`
- Modify: `docs/OPS_COMMANDS.md`

- [ ] **Step 1: Update docs**

Add `fee_spend_daily` to:

- recurring analytics canonical table;
- `/edge-analysis` command bundle;
- interpretation rules.

- [ ] **Step 2: Run report smoke checks**

Run:

```bash
uv run python -m scripts.report_fee_spend --mode live --hours 24 --format json
uv run python -m scripts.report_fee_spend --mode live --hours 24 --format md
uv run python -m scripts.run_recurring_analytics --name fee_spend_daily
```

Expected: all commands exit 0 and report either classified fee data or conservative unknown fee estimates.

- [ ] **Step 3: Run focused regression**

Run:

```bash
uv run pytest tests/test_fee_spend_report.py tests/test_recurring_analytics.py -q --no-cov
```

Expected: pass.

### Task 4: Review, Merge, Push, Validate

**Files:**
- No code files unless review finds issues.

- [ ] **Step 1: Request two non-CodeRabbit reviews**

Use subagents to review fee report correctness, DB safety, CLOB role classification, tests, and docs.

- [ ] **Step 2: Fix Critical/Important review findings**

Run the focused tests again after each fix.

- [ ] **Step 3: Commit, merge, and push**

Commit the feature branch, fast-forward `main`, push `origin main`.

- [ ] **Step 4: Validate operations**

Fee spend analytics is read-only and does not require a v2 restart by itself. If the operator explicitly requests a restart as part of deployment hygiene, restart only after merge/push and then run the post-restart checks.

Run:

```bash
uv run python -m scripts.health_check --post-restart
uv run python -m scripts.validate_v2_execution --hours 24
```

Optional operator-requested restart commands:

```bash
launchctl kickstart -k gui/$(id -u)/com.polymarket.v2
pgrep -fl 'v2\.main|scheduler\.py'
```

Expected: health/validate have no unexplained blocker. If restarted by operator request, exactly one `v2.main` process and one scheduler process are running afterward.
