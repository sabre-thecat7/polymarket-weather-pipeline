# D-0 Running-Max Nowcast Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the first research-only D-0 running-max / tail-nowcast workflow that scores weather-first candidates, compares them with `wallet_594e` as a benchmark, and reports replayable evidence without touching live routing.

**Architecture:** Add small pure scoring modules under `wallet_analytics/`, then layer read-only SQLite loaders and CLI/report integration on top. The strategy is weather-first: wallet rows are benchmark and timing evidence, not triggers. All runtime writes are limited to explicit report output files under `reports/`.

**Tech Stack:** Python 3, SQLite, pytest, `httpx`, `zoneinfo`, existing `db_router`, existing `config.CITIES`, existing wallet sidecar tables, `station_obs_hourly`, `wu_daily`, and `market_snapshots`.

---

## Scope Check

This plan implements the first testable milestone from `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`.

In scope:

- Same-day WU intraday research probe with sanitized errors.
- Pure D-0 bucket parsing, settlement math, and candidate classification.
- Read-only loaders for running max, WU final labels, market snapshots, and wallet comparison rows.
- Wallet intelligence report enrichment that can include D-0 running-max evidence.
- Weather-first D-0 backtest CLI with `wallet_594e` comparison fields.

Out of scope:

- Live D-0 BUY routing.
- OMS, risk, launchd, Redis, or bankroll changes.
- Learned D-0 calibration models.
- OLS/XGB retraining or weight mutation.
- Full international model-panel forecast integration; this milestone accepts a provided `remaining_cross_prob` value and does not derive it from model panels.

## Stories

| Story | User-Facing Goal | Done When |
|---|---|---|
| D0N-1 WU intraday probe | Know whether WU same-day observations are usable as Tier 1 running max | A quota-safe script returns local-date WU running max, latest observation time, staleness, and sanitized failure mode for <= 5 stations |
| D0N-2 Scoring primitives | Express our D-0 strategy without wallet dependence | Pure tests cover bucket shapes, side logic, settlement P&L, price bands, and candidate classes |
| D0N-3 Read-only replay loaders | Reconstruct evidence available at a timestamp | Tests prove loaders use only observations and market snapshots at or before the replay timestamp |
| D0N-4 Wallet report enrichment | Account for D-0 running max in wallet analytics | Report payload can include a `d0_nowcast_watchlist` section with weather evidence and wallet participation as optional comparison |
| D0N-5 Weather-first backtest CLI | Measure our strategy before any live discussion | CLI writes JSON and Markdown showing PF, ROI, win rate, yield, max loss, source tier, and wallet participation slices |
| D0N-6 Regression, smoke, and E2E proof | Prove the research workflow works end-to-end without DB mutation | Focused regression, CLI smoke, and temp-DB E2E tests pass |
| D0N-7 Live readiness plan | Define how this can later graduate without silently changing live policy | LIVE path has explicit gates, monitors, observability, recurring analytics, and rollback rules |
| D0N-8 Documentation and guardrails | Keep research separate from live trading | Docs and tests state that this workflow is research-only and weather-first |

## Validation Matrix

Every implementation task must preserve the weather-first strategy boundary: wallet rows are benchmark data only, and no task routes live D-0 BUYs.

| Validation Type | Command / Artifact | Pass Condition |
|---|---|---|
| Unit regression | `pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py -v` | Pure scoring, replay loaders, WU probe helpers, and backtest math pass |
| Report regression | `pytest tests/test_wallet_intelligence_report.py -v` | Existing wallet report still works and optional D-0 enrichment is covered |
| E2E regression | `pytest tests/test_d0_e2e.py -v` | Temp wallet DB + weather DB + market DB + WU final label produce report and backtest rows |
| Existing report smoke | `python -m scripts.build_wallet_intelligence_report --lookback-days 7 --no-write` | Existing report renders without D-0 DB arguments |
| D-0 report smoke | `python -m scripts.build_wallet_intelligence_report --lookback-days 7 --include-d0-nowcast --weather-db-path data/weather.db --market-db-path data/market_ts.db --no-write` | D-0 nowcast section renders; no DB mutation |
| D-0 backtest smoke | `python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports` | Markdown and JSON artifacts are written under `reports/`; no DB mutation |
| Live safety smoke | `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation` | Existing live monitor still shows zero accepted/filled D-0 BUYs |

## LIVE Promotion Strategy

This implementation is research-only. A later live canary requires a separate approved implementation plan that touches OMS/risk code explicitly.

| Phase | Routing | Monitor / Observability | Promotion Gate |
|---|---|---|---|
| Research replay | none | Backtest report with PF, ROI, source tier, price band, max loss, and tail-loss clusters | Evidence exists by sleeve and price band |
| Daily shadow report | none | Daily `d0_nowcast_watchlist`, source age, missing obs, missing market, and wallet overlap | 14 stable calendar days with no DB mutation |
| Paper-trade shadow | none | Hypothetical entries with expected yield, source age, final WU outcome, and daily settled replay | 30 resolved candidates or 14 active market days |
| Approval gate | none | Regression, smoke, E2E, weekly analytics, source coverage, and loss review | PF >= 1.5, positive ROI, no single-win dependence, explicit approval |
| Tiny LIVE canary | capped live in future story only | Kill switch, caps, reject reasons, stale-source stops, reconcile, daily canary report | Zero policy violations and clean reconcile before any scaling |

Recurring analytics after implementation:

| Cadence | What | Why |
|---|---|---|
| Daily | D-0 nowcast watchlist and settled replay after WU labels update | Track current candidates and convert resolved candidates into PF/ROI evidence |
| Weekly | Source coverage, pre-lock quality, and wallet benchmark review | Check whether the edge exists before 95c/98c/99c and whether wallet flow adds timing |
| Before any live proposal | LIVE readiness review | Confirm regression, smoke, E2E, shadow duration, resolved sample, stop rules, and explicit approval |

## File Structure

| File | Action | Responsibility |
|---|---|---|
| `wallet_analytics/d0_nowcast.py` | Create | Pure bucket parsing, price bands, settlement math, candidate classification, and candidate scoring dataclasses |
| `wallet_analytics/d0_replay.py` | Create | Read-only SQLite helpers for running max, WU final max, market quotes, and wallet comparison rows |
| `scripts/probe_wu_intraday.py` | Create | Quota-safe WU same-day intraday probe with local-date selection and sanitized failures |
| `scripts/backtest_d0_nowcast.py` | Create | Weather-first D-0 replay CLI and Markdown/JSON report writer |
| `scripts/build_wallet_intelligence_report.py` | Modify | Add optional D-0 nowcast enrichment and render a concise table |
| `tests/test_d0_nowcast.py` | Create | Pure unit tests for D-0 parsing, classification, and settlement math |
| `tests/test_d0_replay.py` | Create | SQLite fixture tests for no-lookahead loaders and quote selection |
| `tests/test_probe_wu_intraday.py` | Create | Mocked WU probe tests for local date, timestamp parsing, and sanitized errors |
| `tests/test_d0_backtest.py` | Create | Backtest aggregation tests using temp SQLite DBs |
| `tests/test_d0_e2e.py` | Create | End-to-end temp-DB test covering wallet rows, weather obs, market quote, WU settlement, report enrichment, and backtest result |
| `tests/test_wallet_intelligence_report.py` | Modify | Tests for optional D-0 nowcast payload and Markdown section |
| `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md` | Modify | Add a status row after implementation completes |
| `docs/TODO.md` | Modify | Add recurring D-0 nowcast analytics cadence after research workflow exists |
| `docs/STORIES.md` | Modify | Add LIVE readiness gates and monitoring plan; no live routing code in this milestone |

---

## Task 1: Pure D-0 Bucket, Price, And Settlement Primitives

**Files:**
- Create: `wallet_analytics/d0_nowcast.py`
- Create: `tests/test_d0_nowcast.py`

- [ ] **Step 1: Write failing tests for bucket parsing, side logic, and P&L**

Add `tests/test_d0_nowcast.py`:

```python
from wallet_analytics.d0_nowcast import (
    classify_candidate,
    contract_wins,
    d0_price_band,
    parse_bucket_bounds,
    settlement_result,
)


def test_parse_threshold_and_range_buckets():
    upper = parse_bucket_bounds(">=66", city="Austin")
    lower = parse_bucket_bounds("<=69", city="NYC")
    exact = parse_bucket_bounds("24C", city="London")
    range_bucket = parse_bucket_bounds("64-65", city="NYC")

    assert upper.shape == "upper_tail_threshold"
    assert upper.lo == 66
    assert upper.hi == float("inf")
    assert lower.shape == "lower_tail_threshold"
    assert lower.lo == float("-inf")
    assert lower.hi == 69
    assert exact.shape == "exact_bucket"
    assert exact.lo == 24
    assert exact.hi == 24
    assert range_bucket.shape == "range_bucket"
    assert range_bucket.lo == 64
    assert range_bucket.hi == 65


def test_contract_wins_respects_side_and_bucket_shape():
    upper = parse_bucket_bounds(">=66", city="Austin")
    dead_range = parse_bucket_bounds("64-65", city="NYC")

    assert contract_wins(67, "YES", upper) is True
    assert contract_wins(64, "YES", upper) is False
    assert contract_wins(66, "NO", dead_range) is True
    assert contract_wins(65, "NO", dead_range) is False


def test_settlement_result_uses_binary_profit_math():
    bucket = parse_bucket_bounds("64-65", city="NYC")

    win = settlement_result(entry_price=0.97, shares=100, side="NO", bounds=bucket, final_max=66)
    loss = settlement_result(entry_price=0.97, shares=100, side="NO", bounds=bucket, final_max=65)

    assert win.win is True
    assert win.gross_profit == 3.0
    assert win.gross_loss == 0.0
    assert win.net_pnl == 3.0
    assert loss.win is False
    assert loss.gross_profit == 0.0
    assert loss.gross_loss == 97.0
    assert loss.net_pnl == -97.0


def test_price_bands_match_d0_replay_cutoffs():
    assert d0_price_band(0.84) == "<85c"
    assert d0_price_band(0.95) == "95-98c"
    assert d0_price_band(0.985) == "98-99c"
    assert d0_price_band(0.995) == "99c+"


def test_classify_candidate_is_weather_first():
    dead = parse_bucket_bounds("64-65", city="NYC")
    upper = parse_bucket_bounds(">=66", city="Austin")

    assert (
        classify_candidate("NO", dead, observed_running_max=66, remaining_cross_prob=0.0)
        == "d0_dead_bucket_no"
    )
    assert (
        classify_candidate("YES", upper, observed_running_max=66, remaining_cross_prob=0.0)
        == "d0_tail_threshold_lock"
    )
    assert (
        classify_candidate("YES", upper, observed_running_max=64, remaining_cross_prob=0.72)
        == "d0_nowcast_tail"
    )
    assert (
        classify_candidate("YES", dead, observed_running_max=65, remaining_cross_prob=0.0)
        == "out_of_scope"
    )
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
pytest tests/test_d0_nowcast.py -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'wallet_analytics.d0_nowcast'`.

- [ ] **Step 3: Implement pure primitives**

Create `wallet_analytics/d0_nowcast.py`:

```python
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class BucketBounds:
    raw: str
    city: str
    shape: str
    lo: float
    hi: float


@dataclass(frozen=True)
class SettlementResult:
    win: bool
    gross_profit: float
    gross_loss: float
    net_pnl: float


def _clean_bucket(bucket: str) -> str:
    return (
        str(bucket or "")
        .strip()
        .replace("≥", ">=")
        .replace("≤", "<=")
        .replace("−", "-")
        .replace("°", "")
    )


def parse_bucket_bounds(bucket: str, city: str) -> BucketBounds:
    text = _clean_bucket(bucket)
    compact = text.replace(" ", "")

    if compact.startswith(">="):
        value = float(re.search(r"-?\d+(?:\.\d+)?", compact).group(0))
        return BucketBounds(raw=bucket, city=city, shape="upper_tail_threshold", lo=value, hi=float("inf"))

    if compact.startswith("<="):
        value = float(re.search(r"-?\d+(?:\.\d+)?", compact).group(0))
        return BucketBounds(raw=bucket, city=city, shape="lower_tail_threshold", lo=float("-inf"), hi=value)

    range_match = re.search(r"(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)", text)
    if range_match:
        lo = float(range_match.group(1))
        hi = float(range_match.group(2))
        return BucketBounds(raw=bucket, city=city, shape="range_bucket", lo=lo, hi=hi)

    exact_match = re.search(r"-?\d+(?:\.\d+)?", text)
    if exact_match:
        value = float(exact_match.group(0))
        return BucketBounds(raw=bucket, city=city, shape="exact_bucket", lo=value, hi=value)

    raise ValueError(f"Cannot parse bucket bounds: {bucket!r}")


def bucket_hit(final_max: float, bounds: BucketBounds) -> bool:
    if bounds.shape == "upper_tail_threshold":
        return final_max >= bounds.lo
    if bounds.shape == "lower_tail_threshold":
        return final_max <= bounds.hi
    return bounds.lo <= final_max <= bounds.hi


def contract_wins(final_max: float, side: str, bounds: BucketBounds) -> bool:
    hit = bucket_hit(final_max, bounds)
    return hit if side.upper() == "YES" else not hit


def settlement_result(
    *, entry_price: float, shares: float, side: str, bounds: BucketBounds, final_max: float
) -> SettlementResult:
    win = contract_wins(final_max, side, bounds)
    if win:
        gross_profit = round(shares * (1.0 - entry_price), 2)
        return SettlementResult(win=True, gross_profit=gross_profit, gross_loss=0.0, net_pnl=gross_profit)
    gross_loss = round(shares * entry_price, 2)
    return SettlementResult(win=False, gross_profit=0.0, gross_loss=gross_loss, net_pnl=-gross_loss)


def d0_price_band(price: float) -> str:
    if price >= 0.99:
        return "99c+"
    if price >= 0.98:
        return "98-99c"
    if price >= 0.95:
        return "95-98c"
    if price >= 0.85:
        return "85-95c"
    return "<85c"


def classify_candidate(
    side: str,
    bounds: BucketBounds,
    *,
    observed_running_max: float,
    remaining_cross_prob: float,
    is_outer_tail: bool = False,
) -> str:
    side = side.upper()
    if bounds.shape in {"exact_bucket", "range_bucket"}:
        if side == "NO" and observed_running_max > bounds.hi:
            return "d0_dead_bucket_no"
        if is_outer_tail and remaining_cross_prob >= 0.65:
            return "d0_nowcast_tail"
        return "out_of_scope"

    if bounds.shape == "upper_tail_threshold":
        if side == "YES" and observed_running_max >= bounds.lo:
            return "d0_tail_threshold_lock"
        if side == "YES" and remaining_cross_prob >= 0.65:
            return "d0_nowcast_tail"
        if side == "NO" and remaining_cross_prob <= 0.05:
            return "d0_tail_threshold_lock"
        return "out_of_scope"

    if bounds.shape == "lower_tail_threshold":
        if side == "NO" and observed_running_max > bounds.hi:
            return "d0_tail_threshold_lock"
        if side == "YES" and remaining_cross_prob <= 0.05:
            return "d0_tail_threshold_lock"
        return "out_of_scope"

    return "out_of_scope"
```

- [ ] **Step 4: Run primitive tests**

Run:

```bash
pytest tests/test_d0_nowcast.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add wallet_analytics/d0_nowcast.py tests/test_d0_nowcast.py
git commit -m "feat: add d0 nowcast scoring primitives"
```

---

## Task 2: Read-Only Replay Loaders

**Files:**
- Create: `wallet_analytics/d0_replay.py`
- Create: `tests/test_d0_replay.py`

- [ ] **Step 1: Write failing no-lookahead loader tests**

Add `tests/test_d0_replay.py`:

```python
import sqlite3

from wallet_analytics.d0_replay import (
    load_market_quote_at,
    load_running_max_at,
    load_wu_final_max,
)


def _weather_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE station_obs_hourly (
            station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT
        );
        CREATE TABLE wu_daily (
            station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT
        );
        """
    )
    conn.executemany(
        "INSERT INTO station_obs_hourly VALUES (?, ?, ?, ?, ?)",
        [
            ("KLGA", "2026-05-02T14:00:00+00:00", 63.0, 17.2, "metar"),
            ("KLGA", "2026-05-02T15:00:00+00:00", 66.0, 18.9, "metar"),
            ("KLGA", "2026-05-02T18:00:00+00:00", 70.0, 21.1, "metar"),
        ],
    )
    conn.execute(
        "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')"
    )
    return conn


def _market_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE market_snapshots (
            fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT,
            yes_price REAL, no_price REAL
        );
        """
    )
    conn.executemany(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("2026-05-02T14:30:00+00:00", "NYC", "2026-05-02", "64-65", 0.40, 0.60),
            ("2026-05-02T15:30:00+00:00", "NYC", "2026-05-02", "64-65", 0.03, 0.97),
            ("2026-05-02T18:30:00+00:00", "NYC", "2026-05-02", "64-65", 0.01, 0.99),
        ],
    )
    return conn


def test_load_running_max_at_uses_only_observations_before_as_of():
    state = load_running_max_at(
        _weather_db(),
        city="NYC",
        market_date="2026-05-02",
        as_of_ts="2026-05-02T15:30:00+00:00",
    )

    assert state.observed_running_max == 66.0
    assert state.latest_obs_utc == "2026-05-02T15:00:00+00:00"
    assert state.observed_max_source == "metar"
    assert state.n_obs == 2


def test_load_market_quote_at_uses_latest_snapshot_before_as_of():
    quote = load_market_quote_at(
        _market_db(),
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        as_of_ts="2026-05-02T16:00:00+00:00",
    )

    assert quote.fetch_ts == "2026-05-02T15:30:00+00:00"
    assert quote.entry_price == 0.97
    assert quote.market_yield == 0.03


def test_load_wu_final_max_reads_finalized_label_only():
    final_max = load_wu_final_max(_weather_db(), city="NYC", market_date="2026-05-02")

    assert final_max == 70.0
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
pytest tests/test_d0_replay.py -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'wallet_analytics.d0_replay'`.

- [ ] **Step 3: Implement read-only replay helpers**

Create `wallet_analytics/d0_replay.py`:

```python
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from config import CITIES


@dataclass(frozen=True)
class ObservedState:
    city: str
    market_date: str
    observed_running_max: float
    observed_max_source: str
    latest_obs_utc: str
    observed_max_age_min: float
    n_obs: int
    unit: str


@dataclass(frozen=True)
class MarketQuote:
    city: str
    market_date: str
    bucket: str
    side: str
    fetch_ts: str
    yes_price: float
    no_price: float
    entry_price: float
    market_yield: float


def connect_readonly_sqlite(path: Path) -> sqlite3.Connection:
    resolved = Path(path).expanduser().resolve(strict=False)
    conn = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def parse_utc(value: str) -> datetime:
    text = str(value).replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _short_bucket(text: str) -> str:
    clean = str(text or "").replace("≥", ">=").replace("≤", "<=").replace("°", "")
    return clean.strip()


def load_running_max_at(
    conn: sqlite3.Connection,
    *,
    city: str,
    market_date: str,
    as_of_ts: str,
) -> ObservedState | None:
    cfg = CITIES[city]
    station = cfg["primary_station"]
    is_c = cfg.get("temperature_unit") == "celsius"
    tz = ZoneInfo(cfg["tz"])
    as_of = parse_utc(as_of_ts)

    rows = conn.execute(
        """
        SELECT obs_time, temp_f, temp_c, source
        FROM station_obs_hourly
        WHERE station = ?
        ORDER BY obs_time
        """,
        (station,),
    ).fetchall()

    values: list[tuple[datetime, float, str]] = []
    for row in rows:
        obs_dt = parse_utc(row["obs_time"])
        if obs_dt > as_of:
            continue
        if obs_dt.astimezone(tz).strftime("%Y-%m-%d") != market_date:
            continue
        temp = row["temp_c"] if is_c and row["temp_c"] is not None else row["temp_f"]
        if temp is None:
            continue
        values.append((obs_dt, float(temp), row["source"] or "unknown"))

    if not values:
        return None

    latest_dt = max(item[0] for item in values)
    latest_source = [item[2] for item in values if item[0] == latest_dt][-1]
    running_max = max(item[1] for item in values)
    age_min = (as_of - latest_dt).total_seconds() / 60.0
    return ObservedState(
        city=city,
        market_date=market_date,
        observed_running_max=running_max,
        observed_max_source=latest_source,
        latest_obs_utc=latest_dt.isoformat(),
        observed_max_age_min=round(age_min, 1),
        n_obs=len(values),
        unit="C" if is_c else "F",
    )


def load_market_quote_at(
    conn: sqlite3.Connection,
    *,
    city: str,
    market_date: str,
    bucket: str,
    side: str,
    as_of_ts: str,
) -> MarketQuote | None:
    target = _short_bucket(bucket)
    rows = conn.execute(
        """
        SELECT fetch_ts, bucket_label, yes_price, no_price
        FROM market_snapshots
        WHERE city = ? AND market_date = ? AND fetch_ts <= ? AND yes_price IS NOT NULL
        ORDER BY fetch_ts DESC
        LIMIT 200
        """,
        (city, market_date, as_of_ts),
    ).fetchall()

    for row in rows:
        if _short_bucket(row["bucket_label"]) != target:
            continue
        yes_price = float(row["yes_price"])
        no_price = float(row["no_price"]) if row["no_price"] is not None else 1.0 - yes_price
        entry_price = yes_price if side.upper() == "YES" else no_price
        return MarketQuote(
            city=city,
            market_date=market_date,
            bucket=bucket,
            side=side.upper(),
            fetch_ts=row["fetch_ts"],
            yes_price=yes_price,
            no_price=no_price,
            entry_price=round(entry_price, 4),
            market_yield=round(1.0 - entry_price, 4),
        )

    return None


def load_wu_final_max(conn: sqlite3.Connection, *, city: str, market_date: str) -> float | None:
    row = conn.execute(
        "SELECT max_temp FROM wu_daily WHERE city = ? AND date = ? AND max_temp IS NOT NULL",
        (city, market_date),
    ).fetchone()
    return float(row["max_temp"]) if row else None
```

- [ ] **Step 4: Run replay loader tests**

Run:

```bash
pytest tests/test_d0_replay.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add wallet_analytics/d0_replay.py tests/test_d0_replay.py
git commit -m "feat: add d0 replay data loaders"
```

---

## Task 3: Candidate Scoring Dataclass And Weather-First Score Function

**Files:**
- Modify: `wallet_analytics/d0_nowcast.py`
- Modify: `tests/test_d0_nowcast.py`

- [ ] **Step 1: Add failing scoring tests**

Append to `tests/test_d0_nowcast.py`:

```python
from wallet_analytics.d0_nowcast import score_candidate


def test_score_candidate_does_not_require_wallet_participation():
    bounds = parse_bucket_bounds("64-65", city="NYC")

    score = score_candidate(
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        bounds=bounds,
        observed_running_max=66,
        observed_max_source="metar",
        observed_max_age_min=20,
        remaining_cross_prob=0.0,
        entry_price=0.97,
        replay_ts="2026-05-02T15:30:00+00:00",
        wallet_participation="absent",
    )

    assert score.candidate_class == "d0_dead_bucket_no"
    assert score.strategy_variant == "running_max_only"
    assert score.price_band == "95-98c"
    assert score.market_yield == 0.03
    assert score.wallet_participation == "absent"
    assert score.decision_label == "late/chase"


def test_score_candidate_flags_stale_observation_and_tail_loss():
    bounds = parse_bucket_bounds(">=66", city="Austin")

    score = score_candidate(
        city="Austin",
        market_date="2026-05-04",
        bucket=">=66",
        side="YES",
        bounds=bounds,
        observed_running_max=64,
        observed_max_source="open_meteo_proxy",
        observed_max_age_min=130,
        remaining_cross_prob=0.72,
        entry_price=0.99,
        replay_ts="2026-05-04T19:30:00+00:00",
        wallet_participation="late_confirmation",
    )

    assert score.candidate_class == "d0_nowcast_tail"
    assert score.source_confidence == "downgraded"
    assert score.tail_loss_flag is True
    assert score.decision_label == "skip"
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
pytest tests/test_d0_nowcast.py::test_score_candidate_does_not_require_wallet_participation tests/test_d0_nowcast.py::test_score_candidate_flags_stale_observation_and_tail_loss -v
```

Expected: FAIL with `ImportError: cannot import name 'score_candidate'`.

- [ ] **Step 3: Add scoring dataclass and function**

Append to `wallet_analytics/d0_nowcast.py`:

```python
@dataclass(frozen=True)
class CandidateScore:
    city: str
    market_date: str
    bucket: str
    side: str
    candidate_class: str
    strategy_variant: str
    replay_ts: str
    observed_running_max: float
    observed_max_source: str
    observed_max_age_min: float
    remaining_cross_prob: float
    entry_price: float
    market_yield: float
    price_band: str
    source_confidence: str
    wallet_participation: str
    tail_loss_flag: bool
    decision_label: str


def _source_confidence(source: str, age_min: float) -> str:
    if source == "open_meteo_proxy":
        return "downgraded"
    if age_min > 75:
        return "downgraded"
    if age_min > 30 and source in {"wu_intraday", "metar", "iem_asos", "nws_latest"}:
        return "watch"
    return "ready"


def _decision_label(candidate_class: str, price_band: str, confidence: str, tail_loss_flag: bool) -> str:
    if candidate_class == "out_of_scope":
        return "skip"
    if confidence == "downgraded":
        return "skip"
    if tail_loss_flag:
        return "skip"
    if price_band in {"98-99c", "99c+", "95-98c"}:
        return "late/chase"
    return "pre-lock candidate"


def score_candidate(
    *,
    city: str,
    market_date: str,
    bucket: str,
    side: str,
    bounds: BucketBounds,
    observed_running_max: float,
    observed_max_source: str,
    observed_max_age_min: float,
    remaining_cross_prob: float,
    entry_price: float,
    replay_ts: str,
    wallet_participation: str = "absent",
    is_outer_tail: bool = False,
) -> CandidateScore:
    candidate_class = classify_candidate(
        side,
        bounds,
        observed_running_max=observed_running_max,
        remaining_cross_prob=remaining_cross_prob,
        is_outer_tail=is_outer_tail,
    )
    price_band = d0_price_band(entry_price)
    confidence = _source_confidence(observed_max_source, observed_max_age_min)
    tail_loss_flag = entry_price >= 0.98 and 0.05 <= remaining_cross_prob <= 0.95
    decision_label = _decision_label(candidate_class, price_band, confidence, tail_loss_flag)
    return CandidateScore(
        city=city,
        market_date=market_date,
        bucket=bucket,
        side=side.upper(),
        candidate_class=candidate_class,
        strategy_variant="running_max_only" if wallet_participation == "absent" else "wallet_plus_running_max",
        replay_ts=replay_ts,
        observed_running_max=observed_running_max,
        observed_max_source=observed_max_source,
        observed_max_age_min=observed_max_age_min,
        remaining_cross_prob=remaining_cross_prob,
        entry_price=round(entry_price, 4),
        market_yield=round(1.0 - entry_price, 4),
        price_band=price_band,
        source_confidence=confidence,
        wallet_participation=wallet_participation,
        tail_loss_flag=tail_loss_flag,
        decision_label=decision_label,
    )
```

- [ ] **Step 4: Run scoring tests**

Run:

```bash
pytest tests/test_d0_nowcast.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add wallet_analytics/d0_nowcast.py tests/test_d0_nowcast.py
git commit -m "feat: score d0 weather-first candidates"
```

---

## Task 4: Quota-Safe Same-Day WU Intraday Probe

**Files:**
- Create: `scripts/probe_wu_intraday.py`
- Create: `tests/test_probe_wu_intraday.py`

- [ ] **Step 1: Write failing probe tests**

Add `tests/test_probe_wu_intraday.py`:

```python
from datetime import datetime, timezone

import httpx

from scripts.probe_wu_intraday import build_wu_request, parse_wu_observations, sanitize_http_error


def test_build_wu_request_uses_city_local_date():
    req = build_wu_request(
        station="KLGA",
        country="US",
        api_key="secret-key",
        units="e",
        local_date="2026-05-08",
    )

    assert req.location == "KLGA:9:US"
    assert req.params["startDate"] == "20260508"
    assert req.params["endDate"] == "20260508"
    assert req.params["apiKey"] == "secret-key"


def test_parse_wu_observations_preserves_latest_time_and_running_max():
    parsed = parse_wu_observations(
        [
            {"valid_time_gmt": 1778220000, "temp": 54},
            {"valid_time_gmt": 1778223600, "temp": 58},
        ],
        as_of=datetime.fromtimestamp(1778225400, timezone.utc),
    )

    assert parsed.n_obs == 2
    assert parsed.running_max == 58
    assert parsed.latest_obs_utc == "2026-05-08T05:40:00+00:00"
    assert parsed.latest_obs_age_min == 30.0


def test_parse_wu_observations_requires_valid_time_gmt():
    parsed = parse_wu_observations([{"temp": 54, "obsTimeUtc": "hidden"}])

    assert parsed.failure_class == "missing_valid_time_gmt"
    assert parsed.sample_keys == ["obsTimeUtc", "temp"]


def test_sanitize_http_error_excludes_url_and_api_key():
    request = httpx.Request("GET", "https://example.test/path?apiKey=secret-key")
    response = httpx.Response(400, request=request)
    exc = httpx.HTTPStatusError("bad url https://example.test/path?apiKey=secret-key", request=request, response=response)

    assert sanitize_http_error("KDAL", exc) == {
        "station": "KDAL",
        "status_code": 400,
        "failure_class": "http_status_error",
    }
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
pytest tests/test_probe_wu_intraday.py -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.probe_wu_intraday'`.

- [ ] **Step 3: Implement probe helpers and CLI**

Create `scripts/probe_wu_intraday.py`:

```python
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

import config


@dataclass(frozen=True)
class WURequest:
    location: str
    params: dict[str, str]


@dataclass(frozen=True)
class ParsedWUObservations:
    n_obs: int
    running_max: float | None
    latest_obs_utc: str | None
    latest_obs_age_min: float | None
    failure_class: str | None = None
    sample_keys: list[str] | None = None


def build_wu_request(
    *, station: str, country: str, api_key: str, units: str, local_date: str
) -> WURequest:
    date_token = local_date.replace("-", "")
    return WURequest(
        location=f"{station}:9:{country}",
        params={
            "apiKey": api_key,
            "units": units,
            "startDate": date_token,
            "endDate": date_token,
        },
    )


def parse_wu_observations(
    observations: list[dict[str, Any]],
    *,
    as_of: datetime | None = None,
) -> ParsedWUObservations:
    if as_of is None:
        as_of = datetime.now(timezone.utc)
    if not observations:
        return ParsedWUObservations(n_obs=0, running_max=None, latest_obs_utc=None, latest_obs_age_min=None)
    if any("valid_time_gmt" not in item for item in observations):
        keys = sorted(str(key) for key in observations[0].keys())
        return ParsedWUObservations(
            n_obs=0,
            running_max=None,
            latest_obs_utc=None,
            latest_obs_age_min=None,
            failure_class="missing_valid_time_gmt",
            sample_keys=keys,
        )
    usable = [
        (datetime.fromtimestamp(float(item["valid_time_gmt"]), timezone.utc), float(item["temp"]))
        for item in observations
        if item.get("temp") is not None
    ]
    if not usable:
        return ParsedWUObservations(n_obs=len(observations), running_max=None, latest_obs_utc=None, latest_obs_age_min=None)
    latest_dt = max(item[0] for item in usable)
    age_min = round((as_of - latest_dt).total_seconds() / 60.0, 1)
    return ParsedWUObservations(
        n_obs=len(observations),
        running_max=max(item[1] for item in usable),
        latest_obs_utc=latest_dt.isoformat(),
        latest_obs_age_min=age_min,
    )


def sanitize_http_error(station: str, exc: Exception) -> dict[str, Any]:
    status_code = None
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        status_code = exc.response.status_code
    return {
        "station": station,
        "status_code": status_code,
        "failure_class": "http_status_error" if status_code else exc.__class__.__name__,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe same-day WU intraday observations.")
    parser.add_argument("--city", action="append", required=True, help="City name from config.CITIES. Repeat up to 5 times.")
    parser.add_argument("--local-date", required=True, help="City-local market date, YYYY-MM-DD.")
    parser.add_argument("--output", default=None, help="Optional JSON output path under reports/.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if len(args.city) > 5:
        raise SystemExit("Probe is quota-safe: pass at most 5 --city values.")
    rows: list[dict[str, Any]] = []
    with httpx.Client(timeout=15) as client:
        for city in args.city:
            cfg = config.CITIES[city]
            station = cfg["primary_station"]
            country = config.WU_COUNTRY_CODES.get(station)
            if not country:
                rows.append({"city": city, "station": station, "wu_status": "no_country_code"})
                continue
            units = "m" if cfg.get("temperature_unit") == "celsius" else "e"
            req = build_wu_request(
                station=station,
                country=country,
                api_key=config.WU_API_KEY,
                units=units,
                local_date=args.local_date,
            )
            url = f"{config.WU_API_BASE}/{req.location}/observations/historical.json"
            try:
                response = client.get(url, params=req.params)
                response.raise_for_status()
                parsed = parse_wu_observations(response.json().get("observations", []))
                rows.append(
                    {
                        "city": city,
                        "station": station,
                        "local_date": args.local_date,
                        "units": units,
                        "wu_status": "ok" if parsed.failure_class is None else parsed.failure_class,
                        "latest_wu_obs": parsed.latest_obs_utc,
                        "wu_n_obs": parsed.n_obs,
                        "wu_running_max": parsed.running_max,
                        "latest_obs_age_min": parsed.latest_obs_age_min,
                        "sample_keys": parsed.sample_keys,
                    }
                )
            except Exception as exc:
                rows.append({"city": city, **sanitize_http_error(station, exc)})

    import json

    text = json.dumps(rows, indent=2, sort_keys=True)
    print(text)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run probe tests**

Run:

```bash
pytest tests/test_probe_wu_intraday.py -v
```

Expected: PASS.

- [ ] **Step 5: Manual quota-safe smoke command**

Run only if `config.WU_API_KEY` is set:

```bash
python -m scripts.probe_wu_intraday --city NYC --city London --city Tokyo --local-date 2026-05-08 --output reports/wu_intraday_probe_20260508.json
```

Expected: JSON rows print to stdout. Any HTTP failure row contains `station`, `status_code`, and `failure_class`, not the request URL or API key.

- [ ] **Step 6: Commit**

```bash
git add scripts/probe_wu_intraday.py tests/test_probe_wu_intraday.py
git commit -m "feat: add safe wu intraday probe"
```

---

## Task 5: Wallet Report D-0 Nowcast Enrichment

**Files:**
- Modify: `scripts/build_wallet_intelligence_report.py`
- Modify: `tests/test_wallet_intelligence_report.py`

- [ ] **Step 1: Add failing report payload test**

Append to `tests/test_wallet_intelligence_report.py`:

```python
def test_report_payload_can_include_d0_nowcast_watchlist(tmp_path):
    wallet_db = tmp_path / "wallet_intel.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="d0-no-weather",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.97,
            notional=970.0,
            lead_label="D-0",
            time="2026-05-02T15:30:00+00:00",
        )
        conn.commit()

    with sqlite3.connect(weather_db) as conn:
        conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)")
        conn.execute("CREATE TABLE wu_daily (station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT)")
        conn.execute("INSERT INTO station_obs_hourly VALUES ('KLGA', '2026-05-02T15:00:00+00:00', 66.0, 18.9, 'metar')")
        conn.execute("INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')")

    with sqlite3.connect(market_db) as conn:
        conn.execute("CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)")
        conn.execute("INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)")

    payload = report.build_report_payload(
        wallet_db,
        lookback_days=7,
        include_d0_nowcast=True,
        weather_db_path=weather_db,
        market_db_path=market_db,
    )

    watch = payload["watchlists"]["d0_nowcast_watchlist"]
    assert watch[0]["city"] == "NYC"
    assert watch[0]["candidate_class"] == "d0_dead_bucket_no"
    assert watch[0]["strategy_variant"] == "wallet_plus_running_max"
    assert watch[0]["wallet_participation"] == "concurrent"
```

- [ ] **Step 2: Run report test to verify failure**

Run:

```bash
pytest tests/test_wallet_intelligence_report.py::test_report_payload_can_include_d0_nowcast_watchlist -v
```

Expected: FAIL with `TypeError: build_report_payload() got an unexpected keyword argument 'include_d0_nowcast'`.

- [ ] **Step 3: Add enrichment helper to report script**

Modify `scripts/build_wallet_intelligence_report.py` imports:

```python
from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate
from wallet_analytics.d0_replay import (
    connect_readonly_sqlite,
    load_market_quote_at,
    load_running_max_at,
)
```

Add this helper near `_consensus_watch`:

```python
def _d0_nowcast_watchlist(
    rows: list[dict[str, Any]],
    *,
    weather_db_path: Path | None,
    market_db_path: Path | None,
) -> list[dict[str, Any]]:
    if weather_db_path is None or market_db_path is None:
        return []

    out: list[dict[str, Any]] = []
    with connect_readonly_sqlite(weather_db_path) as weather_conn, connect_readonly_sqlite(market_db_path) as market_conn:
        for row in rows:
            if row["lead_label"] != "D-0":
                continue
            replay_ts = row.get("time")
            if not replay_ts:
                continue
            try:
                bounds = parse_bucket_bounds(row["bucket"], city=row["city"])
            except ValueError:
                continue
            obs = load_running_max_at(
                weather_conn,
                city=row["city"],
                market_date=row["market_date"],
                as_of_ts=replay_ts,
            )
            quote = load_market_quote_at(
                market_conn,
                city=row["city"],
                market_date=row["market_date"],
                bucket=row["bucket"],
                side=row["side"],
                as_of_ts=replay_ts,
            )
            if obs is None or quote is None:
                continue
            score = score_candidate(
                city=row["city"],
                market_date=row["market_date"],
                bucket=row["bucket"],
                side=row["side"],
                bounds=bounds,
                observed_running_max=obs.observed_running_max,
                observed_max_source=obs.observed_max_source,
                observed_max_age_min=obs.observed_max_age_min,
                remaining_cross_prob=0.0,
                entry_price=quote.entry_price,
                replay_ts=replay_ts,
                wallet_participation="concurrent" if row["wallet_label"] == "wallet_594e" else "other_wallet",
            )
            out.append(score.__dict__ | {"wallet": row["wallet_label"], "notional": round(row["notional"], 2)})
    return sorted(out, key=lambda item: (item["decision_label"] != "pre-lock candidate", -item["notional"]))
```

Change the `build_report_payload` signature:

```python
def build_report_payload(
    db_path: Path = DEFAULT_INTEL_DB_PATH,
    *,
    lookback_days: int = 7,
    as_of: datetime | None = None,
    include_d0_nowcast: bool = False,
    weather_db_path: Path | None = None,
    market_db_path: Path | None = None,
) -> dict[str, Any]:
```

Add this to the `watchlists` dict:

```python
        "d0_nowcast_watchlist": _d0_nowcast_watchlist(
            rows,
            weather_db_path=weather_db_path,
            market_db_path=market_db_path,
        )
        if include_d0_nowcast
        else [],
```

- [ ] **Step 4: Render the D-0 nowcast table**

In `render_markdown`, after `## 594e Threshold Certainty`, add:

```python
    d0_nowcast = watchlists.get("d0_nowcast_watchlist", [])
    lines.extend(["", "## D-0 Running-Max Nowcast", ""])
    _append_table(
        lines,
        ["Candidate", "Class", "Running Max", "Source", "Age", "Price", "Yield", "Wallet", "Action"],
        [
            [
                f"{row['city']} {row['market_date']} {row['bucket']} {row['side']}",
                row["candidate_class"],
                row["observed_running_max"],
                row["observed_max_source"],
                row["observed_max_age_min"],
                row["entry_price"],
                row["market_yield"],
                row["wallet_participation"],
                row["decision_label"],
            ]
            for row in d0_nowcast[:10]
        ]
        or [["none", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a", "n/a"]],
    )
```

Update `parse_args`:

```python
    parser.add_argument("--include-d0-nowcast", action="store_true")
    parser.add_argument("--weather-db-path", default=None)
    parser.add_argument("--market-db-path", default=None)
```

Update `main` payload call:

```python
    payload = build_report_payload(
        Path(args.db_path),
        lookback_days=args.lookback_days,
        include_d0_nowcast=args.include_d0_nowcast,
        weather_db_path=Path(args.weather_db_path) if args.weather_db_path else None,
        market_db_path=Path(args.market_db_path) if args.market_db_path else None,
    )
```

- [ ] **Step 5: Run wallet report tests**

Run:

```bash
pytest tests/test_wallet_intelligence_report.py -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add scripts/build_wallet_intelligence_report.py tests/test_wallet_intelligence_report.py
git commit -m "feat: add d0 nowcast wallet report section"
```

---

## Task 6: Weather-First D-0 Backtest CLI

**Files:**
- Create: `scripts/backtest_d0_nowcast.py`
- Create: `tests/test_d0_backtest.py`

- [ ] **Step 1: Write failing backtest aggregation tests**

Add `tests/test_d0_backtest.py`:

```python
from wallet_analytics.d0_nowcast import parse_bucket_bounds, score_candidate
from scripts.backtest_d0_nowcast import aggregate_results, scored_trade_result


def test_scored_trade_result_resolves_against_wu_final_max():
    bounds = parse_bucket_bounds("64-65", city="NYC")
    score = score_candidate(
        city="NYC",
        market_date="2026-05-02",
        bucket="64-65",
        side="NO",
        bounds=bounds,
        observed_running_max=66,
        observed_max_source="metar",
        observed_max_age_min=20,
        remaining_cross_prob=0.0,
        entry_price=0.97,
        replay_ts="2026-05-02T15:30:00+00:00",
        wallet_participation="absent",
    )

    result = scored_trade_result(score, bounds=bounds, final_max=70, shares=100)

    assert result["win"] is True
    assert result["gross_profit"] == 3.0
    assert result["net_pnl"] == 3.0


def test_aggregate_results_reports_pf_roi_and_slices():
    rows = [
        {"strategy_variant": "running_max_only", "gross_profit": 3.0, "gross_loss": 0.0, "net_pnl": 3.0, "cost": 97.0, "win": True},
        {"strategy_variant": "running_max_only", "gross_profit": 0.0, "gross_loss": 50.0, "net_pnl": -50.0, "cost": 50.0, "win": False},
    ]

    summary = aggregate_results(rows)

    assert summary["overall"]["trades"] == 2
    assert summary["overall"]["pf"] == 0.06
    assert summary["overall"]["roi"] == -0.3197
    assert summary["by_strategy_variant"][0]["strategy_variant"] == "running_max_only"
```

- [ ] **Step 2: Run tests to verify failure**

Run:

```bash
pytest tests/test_d0_backtest.py -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts.backtest_d0_nowcast'`.

- [ ] **Step 3: Implement aggregation and report helpers**

Create `scripts/backtest_d0_nowcast.py`:

```python
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from db_router import DB_PATHS
from wallet_analytics.d0_nowcast import BucketBounds, CandidateScore, parse_bucket_bounds, settlement_result
from wallet_analytics.d0_replay import connect_readonly_sqlite


def scored_trade_result(
    score: CandidateScore,
    *,
    bounds: BucketBounds,
    final_max: float,
    shares: float,
) -> dict[str, Any]:
    settled = settlement_result(
        entry_price=score.entry_price,
        shares=shares,
        side=score.side,
        bounds=bounds,
        final_max=final_max,
    )
    return score.__dict__ | {
        "shares": shares,
        "cost": round(shares * score.entry_price, 2),
        "final_max": final_max,
        "win": settled.win,
        "gross_profit": settled.gross_profit,
        "gross_loss": settled.gross_loss,
        "net_pnl": settled.net_pnl,
    }


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    gross_profit = round(sum(row["gross_profit"] for row in rows), 2)
    gross_loss = round(sum(row["gross_loss"] for row in rows), 2)
    net_pnl = round(sum(row["net_pnl"] for row in rows), 2)
    cost = round(sum(row["cost"] for row in rows), 2)
    return {
        "trades": len(rows),
        "wins": sum(1 for row in rows if row["win"]),
        "pf": round(gross_profit / gross_loss, 4) if gross_loss else None,
        "roi": round(net_pnl / cost, 4) if cost else 0.0,
        "net_pnl": net_pnl,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "avg_yield": round(sum(row["market_yield"] for row in rows) / len(rows), 4) if rows else 0.0,
        "max_loss": max((row["gross_loss"] for row in rows), default=0.0),
    }


def aggregate_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_variant: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_variant[row["strategy_variant"]].append(row)
    return {
        "overall": _summary(rows),
        "by_strategy_variant": [
            {"strategy_variant": key, **_summary(group)}
            for key, group in sorted(by_variant.items())
        ],
    }


def render_markdown(payload: dict[str, Any]) -> str:
    lines = ["# D-0 Running-Max Nowcast Backtest", ""]
    overall = payload["summary"]["overall"]
    lines.append(
        f"Overall: trades={overall['trades']} pf={overall['pf']} roi={overall['roi']} net_pnl={overall['net_pnl']}"
    )
    lines.extend(["", "| Strategy | Trades | PF | ROI | Net P&L | Avg Yield | Max Loss |", "|---|---:|---:|---:|---:|---:|---:|"])
    for row in payload["summary"]["by_strategy_variant"]:
        lines.append(
            f"| {row['strategy_variant']} | {row['trades']} | {row['pf']} | {row['roi']} | {row['net_pnl']} | {row['avg_yield']} | {row['max_loss']} |"
        )
    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backtest research-only D-0 running-max nowcast candidates.")
    parser.add_argument("--wallet-db-path", required=True)
    parser.add_argument("--weather-db-path", default=DB_PATHS["weather"])
    parser.add_argument("--market-db-path", default=DB_PATHS["market"])
    parser.add_argument("--output-dir", default="reports")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    with connect_readonly_sqlite(Path(args.weather_db_path)) as weather_conn:
        weather_conn.execute("SELECT 1").fetchone()
    with connect_readonly_sqlite(Path(args.market_db_path)) as market_conn:
        market_conn.execute("SELECT 1").fetchone()

    payload = {
        "inputs": {
            "wallet_db_path": args.wallet_db_path,
            "weather_db_path": args.weather_db_path,
            "market_db_path": args.market_db_path,
        },
        "results": [],
        "summary": aggregate_results([]),
    }
    json_path = output_dir / "d0_running_max_nowcast_backtest.json"
    md_path = output_dir / "d0_running_max_nowcast_backtest.md"
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    md_path.write_text(render_markdown(payload), encoding="utf-8")
    print(f"Wrote {md_path} and {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

This first CLI task verifies read-only DB access and report writing. Task 7 fills the candidate replay loop.

- [ ] **Step 4: Run aggregation tests**

Run:

```bash
pytest tests/test_d0_backtest.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/backtest_d0_nowcast.py tests/test_d0_backtest.py
git commit -m "feat: add d0 nowcast backtest report writer"
```

---

## Task 7: Backtest Candidate Replay Loop

**Files:**
- Modify: `scripts/backtest_d0_nowcast.py`
- Modify: `tests/test_d0_backtest.py`

- [ ] **Step 1: Add failing replay loop test**

Append to `tests/test_d0_backtest.py`:

```python
import sqlite3

from scripts.backtest_d0_nowcast import run_wallet_benchmark_replay
from wallet_analytics.intelligence import connect_intel_db, init_intel_db
from tests.test_wallet_intelligence_report import _insert_trade


def test_run_wallet_benchmark_replay_scores_weather_evidence(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with connect_intel_db(wallet_db) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="wallet-row",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.97,
            notional=970.0,
            lead_label="D-0",
            time="2026-05-02T15:30:00+00:00",
        )
        conn.commit()

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)")
        conn.execute("CREATE TABLE wu_daily (station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT)")
        conn.execute("INSERT INTO station_obs_hourly VALUES ('KLGA', '2026-05-02T15:00:00+00:00', 66.0, 18.9, 'metar')")
        conn.execute("INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')")

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)")
        conn.execute("INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)")

    rows = run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)

    assert rows[0]["candidate_class"] == "d0_dead_bucket_no"
    assert rows[0]["strategy_variant"] == "wallet_plus_running_max"
    assert rows[0]["win"] is True
    assert rows[0]["gross_profit"] == 30.0
```

- [ ] **Step 2: Run replay loop test to verify failure**

Run:

```bash
pytest tests/test_d0_backtest.py::test_run_wallet_benchmark_replay_scores_weather_evidence -v
```

Expected: FAIL with `ImportError: cannot import name 'run_wallet_benchmark_replay'`.

- [ ] **Step 3: Implement wallet benchmark replay loop**

Add imports to `scripts/backtest_d0_nowcast.py`:

```python
from scripts.build_wallet_intelligence_report import load_trade_rows
from wallet_analytics.d0_nowcast import score_candidate
from wallet_analytics.d0_replay import load_market_quote_at, load_running_max_at, load_wu_final_max
```

Add function:

```python
def run_wallet_benchmark_replay(
    wallet_db_path: Path,
    weather_db_path: Path,
    market_db_path: Path,
    *,
    lookback_days: int,
) -> list[dict[str, Any]]:
    rows, _ = load_trade_rows(Path(wallet_db_path), lookback_days=lookback_days)
    results: list[dict[str, Any]] = []
    with connect_readonly_sqlite(Path(weather_db_path)) as weather_conn, connect_readonly_sqlite(Path(market_db_path)) as market_conn:
        for row in rows:
            if row["wallet_label"] != "wallet_594e" or row["lead_label"] != "D-0":
                continue
            try:
                bounds = parse_bucket_bounds(row["bucket"], city=row["city"])
            except ValueError:
                continue
            obs = load_running_max_at(
                weather_conn,
                city=row["city"],
                market_date=row["market_date"],
                as_of_ts=row["time"],
            )
            quote = load_market_quote_at(
                market_conn,
                city=row["city"],
                market_date=row["market_date"],
                bucket=row["bucket"],
                side=row["side"],
                as_of_ts=row["time"],
            )
            final_max = load_wu_final_max(weather_conn, city=row["city"], market_date=row["market_date"])
            if obs is None or quote is None or final_max is None:
                continue
            score = score_candidate(
                city=row["city"],
                market_date=row["market_date"],
                bucket=row["bucket"],
                side=row["side"],
                bounds=bounds,
                observed_running_max=obs.observed_running_max,
                observed_max_source=obs.observed_max_source,
                observed_max_age_min=obs.observed_max_age_min,
                remaining_cross_prob=0.0,
                entry_price=quote.entry_price,
                replay_ts=row["time"],
                wallet_participation="concurrent",
            )
            shares = row["notional"] / row["price"] if row["price"] else 0.0
            results.append(scored_trade_result(score, bounds=bounds, final_max=final_max, shares=shares))
    return results
```

Update `main` after DB read-only smoke:

```python
    results = run_wallet_benchmark_replay(
        Path(args.wallet_db_path),
        Path(args.weather_db_path),
        Path(args.market_db_path),
        lookback_days=30,
    )
    payload = {
        "inputs": {
            "wallet_db_path": args.wallet_db_path,
            "weather_db_path": args.weather_db_path,
            "market_db_path": args.market_db_path,
        },
        "results": results,
        "summary": aggregate_results(results),
    }
```

- [ ] **Step 4: Run backtest tests**

Run:

```bash
pytest tests/test_d0_backtest.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/backtest_d0_nowcast.py tests/test_d0_backtest.py
git commit -m "feat: replay d0 nowcast wallet benchmark"
```

---

## Task 8: Weather-First Market Candidate Generation

**Files:**
- Modify: `scripts/backtest_d0_nowcast.py`
- Modify: `tests/test_d0_backtest.py`

- [ ] **Step 1: Add failing weather-first generator test**

Append to `tests/test_d0_backtest.py`:

```python
from scripts.backtest_d0_nowcast import generate_weather_first_candidates


def test_generate_weather_first_candidates_does_not_require_wallet(tmp_path):
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"

    with sqlite3.connect(weather_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)")
        conn.execute("CREATE TABLE wu_daily (station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT)")
        conn.execute("INSERT INTO station_obs_hourly VALUES ('KLGA', '2026-05-02T15:00:00+00:00', 66.0, 18.9, 'metar')")
        conn.execute("INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')")

    with sqlite3.connect(market_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)")
        conn.execute("INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)")

    rows = generate_weather_first_candidates(weather_db, market_db, city="NYC", market_date="2026-05-02")

    assert rows[0]["strategy_variant"] == "running_max_only"
    assert rows[0]["wallet_participation"] == "absent"
    assert rows[0]["candidate_class"] == "d0_dead_bucket_no"
```

- [ ] **Step 2: Run weather-first test to verify failure**

Run:

```bash
pytest tests/test_d0_backtest.py::test_generate_weather_first_candidates_does_not_require_wallet -v
```

Expected: FAIL with `ImportError: cannot import name 'generate_weather_first_candidates'`.

- [ ] **Step 3: Implement weather-first generator**

Add to `scripts/backtest_d0_nowcast.py`:

```python
def generate_weather_first_candidates(
    weather_db_path: Path,
    market_db_path: Path,
    *,
    city: str,
    market_date: str,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    with connect_readonly_sqlite(Path(weather_db_path)) as weather_conn, connect_readonly_sqlite(Path(market_db_path)) as market_conn:
        snapshots = market_conn.execute(
            """
            SELECT fetch_ts, bucket_label, yes_price, no_price
            FROM market_snapshots
            WHERE city = ? AND market_date = ? AND yes_price IS NOT NULL
            ORDER BY fetch_ts
            """,
            (city, market_date),
        ).fetchall()
        seen_keys: set[tuple[str, str]] = set()
        for snap in snapshots:
            for side in ("YES", "NO"):
                key = (snap["bucket_label"], side)
                if key in seen_keys:
                    continue
                bounds = parse_bucket_bounds(snap["bucket_label"], city=city)
                obs = load_running_max_at(
                    weather_conn,
                    city=city,
                    market_date=market_date,
                    as_of_ts=snap["fetch_ts"],
                )
                quote = load_market_quote_at(
                    market_conn,
                    city=city,
                    market_date=market_date,
                    bucket=snap["bucket_label"],
                    side=side,
                    as_of_ts=snap["fetch_ts"],
                )
                final_max = load_wu_final_max(weather_conn, city=city, market_date=market_date)
                if obs is None or quote is None or final_max is None:
                    continue
                score = score_candidate(
                    city=city,
                    market_date=market_date,
                    bucket=snap["bucket_label"],
                    side=side,
                    bounds=bounds,
                    observed_running_max=obs.observed_running_max,
                    observed_max_source=obs.observed_max_source,
                    observed_max_age_min=obs.observed_max_age_min,
                    remaining_cross_prob=0.0,
                    entry_price=quote.entry_price,
                    replay_ts=snap["fetch_ts"],
                    wallet_participation="absent",
                )
                if score.candidate_class == "out_of_scope":
                    continue
                seen_keys.add(key)
                candidates.append(scored_trade_result(score, bounds=bounds, final_max=final_max, shares=100.0))
    return candidates
```

- [ ] **Step 4: Run backtest tests**

Run:

```bash
pytest tests/test_d0_backtest.py -v
```

Expected: PASS.

- [ ] **Step 5: Add CLI flags for weather-first sweep**

Update `parse_args`:

```python
    parser.add_argument("--city", default=None)
    parser.add_argument("--market-date", default=None)
    parser.add_argument("--include-weather-first", action="store_true")
```

Update `main` before payload:

```python
    weather_first_results = []
    if args.include_weather_first:
        if not args.city or not args.market_date:
            raise SystemExit("--include-weather-first requires --city and --market-date")
        weather_first_results = generate_weather_first_candidates(
            Path(args.weather_db_path),
            Path(args.market_db_path),
            city=args.city,
            market_date=args.market_date,
        )
    results = weather_first_results + run_wallet_benchmark_replay(
        Path(args.wallet_db_path),
        Path(args.weather_db_path),
        Path(args.market_db_path),
        lookback_days=30,
    )
```

- [ ] **Step 6: Run CLI smoke with temp or real DB paths**

Run with real read-only DB paths only after tests pass:

```bash
python -m scripts.backtest_d0_nowcast \
  --wallet-db-path data/wallet_analytics/wallet_intel.sqlite \
  --include-weather-first \
  --city NYC \
  --market-date 2026-05-02 \
  --output-dir reports
```

Expected: `reports/d0_running_max_nowcast_backtest.md` and `.json` are written. The command must not insert or update any DB row.

- [ ] **Step 7: Commit**

```bash
git add scripts/backtest_d0_nowcast.py tests/test_d0_backtest.py
git commit -m "feat: generate weather-first d0 candidates"
```

---

## Task 9: Documentation, Story Registry, And Final Verification

**Files:**
- Modify: `docs/STORIES.md`
- Modify: `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`

- [ ] **Step 1: Add story summary to `docs/STORIES.md`**

Add this section near the wallet intelligence stories:

```markdown
### D0N: D-0 Running-Max Nowcast Research

Research-only. D-0 BUYs remain blocked. The strategy is weather-first running-max / nowcast selection; `wallet_594e` is used only as external evidence, timing reference, and benchmark.

| Story | Status | Done When |
|---|---|---|
| D0N-1 WU intraday probe | Planned | Same-day WU probe reports local-date observations, staleness, running max, and sanitized failures |
| D0N-2 D-0 scoring primitives | Planned | Bucket parsing, settlement math, price bands, and candidate classification have unit coverage |
| D0N-3 D-0 replay loaders | Planned | Running max, WU final max, and market quote loaders are no-lookahead and read-only |
| D0N-4 Wallet report nowcast section | Planned | Daily wallet report can include D-0 running-max evidence without requiring wallet participation |
| D0N-5 Weather-first backtest | Planned | Backtest CLI reports PF, ROI, yield, max loss, and wallet participation slices |
```

- [ ] **Step 2: Add completion status row to research plan**

Append this row to the Status Table in `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md` after the implementation is complete:

```markdown
| 2026-05-08 | Implementation plan created for D-0 running-max nowcast research milestone. | Build weather-first scoring, replay, and reporting first; defer learned D-0 calibration until enough no-lookahead snapshots exist. |
```

- [ ] **Step 3: Run focused tests**

Run:

```bash
pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py tests/test_wallet_intelligence_report.py -v
```

Expected: PASS.

- [ ] **Step 4: Run report smoke without D-0 enrichment**

Run:

```bash
python -m scripts.build_wallet_intelligence_report --lookback-days 7 --no-write
```

Expected: Existing report renders without requiring weather or market DB paths.

- [ ] **Step 5: Run report smoke with D-0 enrichment**

Run:

```bash
python -m scripts.build_wallet_intelligence_report \
  --lookback-days 7 \
  --include-d0-nowcast \
  --weather-db-path data/weather.db \
  --market-db-path data/market_ts.db \
  --no-write
```

Expected: Report renders a `D-0 Running-Max Nowcast` section. If no rows qualify, it renders a `none` row rather than failing.

- [ ] **Step 6: Check git diff for live-system changes**

Run:

```bash
git diff --stat
git diff -- v2 collectors config.py launchd scripts/sync_wallet_intelligence.py
```

Expected: No live OMS, risk, launchd, Redis, or bankroll changes. `scripts/sync_wallet_intelligence.py` remains unchanged.

- [ ] **Step 7: Commit documentation**

```bash
git add docs/STORIES.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "docs: add d0 nowcast research stories"
```

---

## Task 10: Regression, Smoke, And E2E Test Proof

**Files:**
- Create: `tests/test_d0_e2e.py`
- Modify: `docs/STORIES.md`
- Modify: `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`

- [ ] **Step 1: Add the E2E temp-DB test**

Create `tests/test_d0_e2e.py`:

```python
import sqlite3

from scripts import build_wallet_intelligence_report as report
from scripts.backtest_d0_nowcast import run_wallet_benchmark_replay
from tests.test_wallet_intelligence_report import _insert_trade
from wallet_analytics.intelligence import connect_intel_db, init_intel_db


def _seed_wallet_db(path):
    with connect_intel_db(path) as conn:
        init_intel_db(conn)
        _insert_trade(
            conn,
            uid="e2e-d0-no",
            wallet_label="wallet_594e",
            city="NYC",
            market_date="2026-05-02",
            bucket="64-65",
            side="NO",
            price=0.97,
            notional=970.0,
            lead_label="D-0",
            time="2026-05-02T15:30:00+00:00",
        )
        conn.commit()


def _seed_weather_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE station_obs_hourly (station TEXT, obs_time TEXT, temp_f REAL, temp_c REAL, source TEXT)"
        )
        conn.execute(
            "CREATE TABLE wu_daily (station TEXT, city TEXT, date TEXT, max_temp REAL, units TEXT, n_obs INTEGER, fetched_at TEXT)"
        )
        conn.execute(
            "INSERT INTO station_obs_hourly VALUES ('KLGA', '2026-05-02T15:00:00+00:00', 66.0, 18.9, 'metar')"
        )
        conn.execute(
            "INSERT INTO wu_daily VALUES ('KLGA', 'NYC', '2026-05-02', 70.0, 'e', 24, '2026-05-03T08:00:00+00:00')"
        )


def _seed_market_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE market_snapshots (fetch_ts TEXT, city TEXT, market_date TEXT, bucket_label TEXT, yes_price REAL, no_price REAL)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES ('2026-05-02T15:30:00+00:00', 'NYC', '2026-05-02', '64-65', 0.03, 0.97)"
        )


def test_d0_nowcast_report_and_backtest_e2e(tmp_path):
    wallet_db = tmp_path / "wallet.sqlite"
    weather_db = tmp_path / "weather.sqlite"
    market_db = tmp_path / "market.sqlite"
    _seed_wallet_db(wallet_db)
    _seed_weather_db(weather_db)
    _seed_market_db(market_db)

    payload = report.build_report_payload(
        wallet_db,
        lookback_days=30,
        include_d0_nowcast=True,
        weather_db_path=weather_db,
        market_db_path=market_db,
    )
    rendered = report.render_markdown(payload)
    replay_rows = run_wallet_benchmark_replay(wallet_db, weather_db, market_db, lookback_days=30)

    assert payload["watchlists"]["d0_nowcast_watchlist"][0]["candidate_class"] == "d0_dead_bucket_no"
    assert "D-0 Running-Max Nowcast" in rendered
    assert replay_rows[0]["strategy_variant"] == "wallet_plus_running_max"
    assert replay_rows[0]["win"] is True
```

- [ ] **Step 2: Run E2E test to verify failure or pass**

Run:

```bash
pytest tests/test_d0_e2e.py -v
```

Expected before Tasks 1-8 are complete: FAIL on missing modules or missing report args. Expected after Tasks 1-8: PASS.

- [ ] **Step 3: Add explicit regression command to `docs/STORIES.md`**

Add this validation block under the D0N story section created in Task 9:

````markdown
Regression:

```bash
pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py tests/test_wallet_intelligence_report.py tests/test_d0_e2e.py -v
```

Expected: all D-0 nowcast research tests pass.
````

- [ ] **Step 4: Add smoke commands to `docs/STORIES.md`**

Add this smoke block under the D0N story section:

````markdown
Smoke:

```bash
python -m scripts.build_wallet_intelligence_report --lookback-days 7 --no-write
python -m scripts.build_wallet_intelligence_report --lookback-days 7 --include-d0-nowcast --weather-db-path data/weather.db --market-db-path data/market_ts.db --no-write
python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports
```

Expected: commands exit 0, render report text or write report artifacts, and do not mutate SQLite inputs.
````

- [ ] **Step 5: Add E2E proof row to the research plan**

Append this row to the Status Table in `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md` after E2E passes:

```markdown
| 2026-05-08 | Added regression, smoke, and E2E proof requirements to the D-0 implementation plan. | D-0 nowcast research is not complete until pure tests, report smoke, backtest smoke, and temp-DB E2E all pass. |
```

- [ ] **Step 6: Run the full D-0 regression pack**

Run:

```bash
pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py tests/test_wallet_intelligence_report.py tests/test_d0_e2e.py -v
```

Expected: PASS.

- [ ] **Step 7: Run smoke tests**

Run:

```bash
python -m scripts.build_wallet_intelligence_report --lookback-days 7 --no-write
python -m scripts.build_wallet_intelligence_report --lookback-days 7 --include-d0-nowcast --weather-db-path data/weather.db --market-db-path data/market_ts.db --no-write
python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports
```

Expected: all commands exit 0. The backtest command writes `reports/d0_running_max_nowcast_backtest.md` and `reports/d0_running_max_nowcast_backtest.json`.

- [ ] **Step 8: Commit E2E and validation docs**

```bash
git add tests/test_d0_e2e.py docs/STORIES.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "test: add d0 nowcast e2e validation"
```

---

## Task 11: LIVE Readiness Strategy, Monitoring, Observability, And Recurring Analytics

**Files:**
- Modify: `docs/STORIES.md`
- Modify: `docs/TODO.md`
- Modify: `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`

- [ ] **Step 1: Add the LIVE readiness ladder to `docs/STORIES.md`**

Add this section under the D0N story section:

````markdown
### D0N LIVE Readiness Ladder

D-0 BUYs remain blocked until a separate approved live-routing story changes OMS/risk policy. This research milestone only creates evidence. Promotion must move through these gates:

| Phase | Routing | Required Evidence | Exit Criteria |
|---|---|---|---|
| Research replay | none | No-lookahead backtest with WU final settlement, market snapshots, source tier, and wallet benchmark slices | PF, ROI, max loss, and tail-loss clusters reported by sleeve and price band |
| Daily shadow report | none | Daily `d0_nowcast_watchlist` generated beside wallet intelligence report | 14 calendar days of stable report generation with no DB mutation and no stale-source blind spots |
| Paper-trade shadow | none | Candidate decisions logged with hypothetical entry price, expected yield, source age, and final WU outcome | At least 30 resolved candidates or 14 active market days, whichever is later |
| Capped dry-run approval | none | Explicit go/no-go review with PF >= 1.5, positive ROI, no single-win dependence, and source coverage by city | Written approval to create a separate OMS/risk implementation plan |
| Tiny LIVE canary | capped live, future story only | New live code path, kill switch, caps, reject reasons, and monitor built in a separate approved plan | Zero policy violations, clean reconcile, and daily canary analytics |
````

- [ ] **Step 2: Add LIVE observability requirements to `docs/STORIES.md`**

Add this block below the readiness ladder:

````markdown
Observability required before any future D-0 LIVE canary:

| Metric | Why | Source |
|---|---|---|
| `d0_nowcast_candidates_total` | Confirms the strategy is seeing candidates | Backtest/report output |
| `d0_nowcast_ranked_total` | Shows candidates that passed minimum scoring contract | Report output |
| `d0_nowcast_source_age_p95_min` | Prevents stale observations from driving decisions | Observation state |
| `d0_nowcast_source_tier_counts` | Shows WU/METAR/Open-Meteo mix | Candidate score |
| `d0_nowcast_price_band_counts` | Detects overreliance on 98-99c low-yield entries | Candidate score |
| `d0_nowcast_tail_loss_count` | Tracks late crossing losses | Settled replay |
| `d0_nowcast_pf_by_sleeve` | Measures strategy quality | Settled replay |
| `d0_nowcast_wallet_overlap` | Measures whether wallet flow adds information after weather-first scoring | Wallet sidecar comparison |
| `d0_nowcast_missing_obs_count` | Detects city/date observation coverage gaps | Replay loader skip reasons |
| `d0_nowcast_missing_market_count` | Detects market snapshot coverage gaps | Replay loader skip reasons |

Hard future canary stop rules:

- Stop on any accepted D-0 BUY outside the explicit canary flag and scope.
- Stop on stale source age above the configured threshold for any routed candidate.
- Stop on missing WU settlement mapping for a routed city/date.
- Stop on market snapshot or BBO missing at decision time.
- Stop if daily canary report is missing or fails.
- Stop if realized plus marked tail-loss exceeds the approved canary loss cap.
````

- [ ] **Step 3: Add monitor commands to `docs/STORIES.md`**

Add:

````markdown
Future monitor commands before any canary discussion:

```bash
python -m scripts.build_wallet_intelligence_report --lookback-days 7 --include-d0-nowcast --weather-db-path data/weather.db --market-db-path data/market_ts.db --no-write
python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports
python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation
python -m scripts.validate_v2_execution --hours 24
python -m scripts.reconcile_live --fills
```

Expected: D-0 research commands pass, existing live monitors show zero accepted/filled D-0 BUYs until an explicit future canary story is approved.
````

- [ ] **Step 4: Add recurring analytics cadence to `docs/TODO.md`**

Add this table under `Recurring Wallet Intelligence Analytics`:

````markdown
### D-0 Running-Max Nowcast Recurring Analytics

| Cadence | What | Why | How |
|---|---|---|---|
| Daily while researching | D-0 nowcast watchlist | Confirm candidates, source freshness, and price bands | Run wallet report with `--include-d0-nowcast`; review `d0_nowcast_watchlist` |
| Daily after WU labels update | Settled D-0 replay | Convert unresolved candidates into PF, ROI, and loss clusters | Run `python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports` |
| Weekly | Source coverage review | Decide which cities can use WU/METAR versus proxy-only | Summarize WU/METAR/Open-Meteo source tier counts and missing coverage |
| Weekly | Pre-lock quality review | Check whether edge exists before 95c/98c/99c | Split replay by price band and report ROI/yield |
| Weekly | Wallet benchmark review | Test whether wallet flow adds timing beyond our weather-first rule | Compare `running_max_only` vs `wallet_plus_running_max` |
| Before any live proposal | LIVE readiness review | Prevent premature D-0 routing | Require regression, smoke, E2E, 14-day shadow, resolved sample, stop rules, and explicit approval |
````

- [ ] **Step 5: Add research plan status row**

Append this row to the Status Table in `docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md`:

```markdown
| 2026-05-08 | Added gated LIVE readiness, observability, and recurring analytics requirements. | D-0 nowcast can only move toward LIVE through research replay, daily shadow, paper-trade shadow, explicit approval, and a separate tiny-canary implementation plan. |
```

- [ ] **Step 6: Run docs sanity checks**

Run:

```bash
rg -n "D0N LIVE Readiness Ladder|d0_nowcast_source_age_p95_min|D-0 Running-Max Nowcast Recurring Analytics" docs/STORIES.md docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
```

Expected: each phrase appears in the intended doc.

- [ ] **Step 7: Commit LIVE readiness docs**

```bash
git add docs/STORIES.md docs/TODO.md docs/superpowers/plans/2026-05-08-d0-tail-nowcast-running-max.md
git commit -m "docs: add d0 nowcast live readiness gates"
```

---

## Verification Checklist

- [ ] `pytest tests/test_d0_nowcast.py -v` passes.
- [ ] `pytest tests/test_d0_replay.py -v` passes.
- [ ] `pytest tests/test_probe_wu_intraday.py -v` passes.
- [ ] `pytest tests/test_d0_backtest.py -v` passes.
- [ ] `pytest tests/test_d0_e2e.py -v` passes.
- [ ] `pytest tests/test_wallet_intelligence_report.py -v` passes.
- [ ] Focused regression passes: `pytest tests/test_d0_nowcast.py tests/test_d0_replay.py tests/test_probe_wu_intraday.py tests/test_d0_backtest.py tests/test_wallet_intelligence_report.py tests/test_d0_e2e.py -v`.
- [ ] `python -m scripts.build_wallet_intelligence_report --lookback-days 7 --no-write` works without weather/market DB args.
- [ ] `python -m scripts.build_wallet_intelligence_report --lookback-days 7 --include-d0-nowcast --weather-db-path data/weather.db --market-db-path data/market_ts.db --no-write` renders the D-0 nowcast section.
- [ ] `python -m scripts.backtest_d0_nowcast --wallet-db-path data/wallet_analytics/wallet_intel.sqlite --output-dir reports` writes report artifacts and does not mutate DBs.
- [ ] Existing live safety smoke still passes: `python -m scripts.monitor_d1_d2_no_live --hours 24 --fail-on-violation`.
- [ ] No file under `v2/`, `collectors/`, `launchd`, or live config is changed except through explicit future approval.

## Self-Review Notes

| Check | Result |
|---|---|
| Spec coverage | Covers WU same-day probe, source labels, candidate scoring, no-lookahead replay, PF math, wallet benchmark framing, report output, regression/smoke/E2E proof, and gated LIVE readiness. Learned D-0 calibration is intentionally out of scope. |
| Incomplete-section scan | No incomplete sections, and every implementation task names exact files and tests. |
| Type consistency | `BucketBounds`, `SettlementResult`, `CandidateScore`, `ObservedState`, and `MarketQuote` are defined before later tasks use them. |
| Live boundary | Plan only creates research modules, reports, and tests; it does not alter OMS/risk/execution policy. |
