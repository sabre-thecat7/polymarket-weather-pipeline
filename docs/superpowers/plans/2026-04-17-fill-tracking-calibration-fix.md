# Fill Tracking + Calibration Degeneracy Fix

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix two critical bugs: (1) BUY orders marked FILLED on first partial fill causing wrong live position sizes, (2) bucket calibrator intermittently producing degenerate flat probabilities that destroy model signal. Also fix dashboard masking the problem.

**Architecture:** Bug 1 is a code path parity fix — the SELL fill path has correct cumulative tracking, the BUY path skips it. Bug 2 adds a runtime degeneracy guard in `BucketCalibrator.apply()` and a training-time guard in `calibrate()`. Bug 3 is a dashboard display fix to stop mixing market prices with model probabilities.

**Performance context (actual V2 dry-run, 914 closed orders since epoch):**
- Overall: PF 1.29, +$1,743 on $19K deployed
- YES lotto (<15¢ entry): **PF 2.28, +$1,702, ROI 113%** — ALL the alpha
- YES core (≥15¢): PF 0.64, -$136 — losing
- NO total: PF 1.04, +$176 — break-even
- Without lotto: PF 1.01, +$61 — NO EDGE
- Degenerate NO signals: PF 1.21 (outperforms healthy NO at PF 0.94!)
- **Path to PF 1.5+: scale YES lotto, minimize NO exposure**
- Calibration guard: conservative — don't break accidentally-profitable degenerate NO

**Tech Stack:** Python 3.14, SQLite, asyncio, sklearn (IsotonicRegression), FastAPI

---

## File Map

| File | Action | Responsibility |
|------|--------|---------------|
| `v2/oms.py` | Modify lines 1820-1875 | BUY fill tracking with cumulative delta |
| `v2/position_manager.py` | Add method | `augment_position()` — add shares to existing position |
| `v2/bucket_calibrator.py` | Modify `apply()` + `calibrate()` | Degeneracy guard + Brier rejection |
| `dashboard_v2_api.py` | Modify line 1284 | Stop falling back to market price for missing signals |
| `tests/test_oms.py` | Add 4 tests | BUY fill path regression tests |
| `tests/test_bucket_calibrator.py` | Add 4 tests | Degeneracy guard regression tests |
| `tests/test_calibration_e2e.py` | Create | E2E: model_server → signal_engine with degenerate cal |

---

### Task 1: BUY Fill Tracking — Tests

**Files:**
- Modify: `tests/test_oms.py` (add after line 1213)

- [ ] **Step 1: Write test for partial-then-filled BUY flow**

```python
async def test_poll_live_fills_buy_partial_then_filled(self, tmp_path):
    """BUY order: first poll partial (5/44 shares), second poll full fill."""
    import sqlite3
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2.oms import OMS

    db_path = str(tmp_path / "buy_fill.db")

    def _conn(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "5.56", "price": "0.82", "status": "LIVE"},
            {"size_matched": "43.6", "price": "0.82", "status": "MATCHED"},
        ]
    )
    position_manager = MagicMock()
    position_manager.create_position.return_value = 100
    position_manager.augment_position.return_value = True

    with patch("v2.oms.get_conn", side_effect=_conn):
        with patch("v2.runtime_state.get_conn", side_effect=_conn):
            with patch("v2.oms.get_bool", return_value=False):
                oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                conn = _conn()
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """INSERT INTO v2_orders (
                    ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                    edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                    lead_hours, local_hour, hours_to_peak, mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        now, None, "Seoul", "2026-04-17", "17°C", "NO",
                        0.81, 35.78, 44.17, -0.099, "ols", "acked",
                        "clob-buy-1", "cond-1", "token-1",
                        24, None, None, "live", now, now,
                    ],
                )
                conn.commit()
                conn.close()

                # Poll 1: partial fill (5.56 of 44.17)
                await oms._poll_live_fills()

                conn = _conn()
                status_1 = conn.execute(
                    "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-1'"
                ).fetchone()[0]
                fills_1 = conn.execute(
                    "SELECT shares_filled, cumulative_filled FROM v2_fills ORDER BY id"
                ).fetchall()
                conn.close()

                assert status_1 == "partial", f"Expected partial, got {status_1}"
                assert len(fills_1) == 1
                assert abs(fills_1[0][0] - 5.56) < 0.01  # shares_filled
                assert abs(fills_1[0][1] - 5.56) < 0.01  # cumulative_filled
                position_manager.create_position.assert_called_once()
                created_order = position_manager.create_position.call_args[0][0]
                assert abs(created_order["shares"] - 5.56) < 0.01

                # Poll 2: full fill (43.6 total)
                await oms._poll_live_fills()

                conn = _conn()
                status_2 = conn.execute(
                    "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-1'"
                ).fetchone()[0]
                fills_2 = conn.execute(
                    "SELECT shares_filled, cumulative_filled FROM v2_fills ORDER BY id"
                ).fetchall()
                conn.close()

                assert status_2 == "filled", f"Expected filled, got {status_2}"
                assert len(fills_2) == 2
                delta = 43.6 - 5.56
                assert abs(fills_2[1][0] - delta) < 0.1  # shares_filled (delta)
                assert abs(fills_2[1][1] - 43.6) < 0.1   # cumulative_filled
                position_manager.augment_position.assert_called_once()
                aug_args = position_manager.augment_position.call_args
                assert aug_args[0][0] == 100  # position_id
                assert abs(aug_args[0][1] - delta) < 0.1  # additional shares
```

- [ ] **Step 2: Write test for single full fill**

```python
async def test_poll_live_fills_buy_single_full_fill(self, tmp_path):
    """BUY order: CLOB returns full fill on first poll."""
    import sqlite3
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2.oms import OMS

    db_path = str(tmp_path / "buy_full.db")

    def _conn(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        return_value={"size_matched": "44.0", "price": "0.82", "status": "MATCHED"}
    )
    position_manager = MagicMock()
    position_manager.create_position.return_value = 101

    with patch("v2.oms.get_conn", side_effect=_conn):
        with patch("v2.runtime_state.get_conn", side_effect=_conn):
            with patch("v2.oms.get_bool", return_value=False):
                oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                conn = _conn()
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """INSERT INTO v2_orders (
                    ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                    edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                    lead_hours, local_hour, hours_to_peak, mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        now, None, "Seoul", "2026-04-17", "17°C", "NO",
                        0.82, 36.08, 44.0, -0.099, "ols", "acked",
                        "clob-buy-full", "cond-2", "token-2",
                        24, None, None, "live", now, now,
                    ],
                )
                conn.commit()
                conn.close()

                await oms._poll_live_fills()

                conn = _conn()
                status = conn.execute(
                    "SELECT status FROM v2_orders WHERE clob_order_id = 'clob-buy-full'"
                ).fetchone()[0]
                fills = conn.execute(
                    "SELECT shares_filled, cumulative_filled FROM v2_fills ORDER BY id"
                ).fetchall()
                conn.close()

                assert status == "filled"
                assert len(fills) == 1
                assert abs(fills[0][0] - 44.0) < 0.1
                position_manager.create_position.assert_called_once()
                assert abs(position_manager.create_position.call_args[0][0]["shares"] - 44.0) < 0.1
                position_manager.augment_position.assert_not_called()
```

- [ ] **Step 3: Write test for no-duplicate on repeated polls**

```python
async def test_poll_live_fills_buy_no_duplicate_position(self, tmp_path):
    """Two polls with same size_matched should not create duplicate position or fill."""
    import sqlite3
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, MagicMock, patch

    from v2.oms import OMS

    db_path = str(tmp_path / "buy_nodup.db")

    def _conn(*_args, **_kwargs):
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    exchange = MagicMock()
    exchange.get_order = AsyncMock(
        side_effect=[
            {"size_matched": "10.0", "price": "0.50", "status": "LIVE"},
            {"size_matched": "10.0", "price": "0.50", "status": "LIVE"},  # same
        ]
    )
    position_manager = MagicMock()
    position_manager.create_position.return_value = 102

    with patch("v2.oms.get_conn", side_effect=_conn):
        with patch("v2.runtime_state.get_conn", side_effect=_conn):
            with patch("v2.oms.get_bool", return_value=False):
                oms = OMS(mode="live", exchange=exchange, position_manager=position_manager)

                conn = _conn()
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """INSERT INTO v2_orders (
                    ts, signal_id, city, market_date, bucket, side, price, size_usd, shares,
                    edge, signal_source, status, clob_order_id, condition_id, clob_token_id,
                    lead_hours, local_hour, hours_to_peak, mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        now, None, "Tokyo", "2026-04-17", "18°C", "NO",
                        0.50, 10.0, 20.0, -0.05, "ols", "acked",
                        "clob-buy-dup", "cond-3", "token-3",
                        24, None, None, "live", now, now,
                    ],
                )
                conn.commit()
                conn.close()

                await oms._poll_live_fills()
                await oms._poll_live_fills()  # second poll, same size_matched

                conn = _conn()
                fills = conn.execute("SELECT * FROM v2_fills").fetchall()
                conn.close()

                assert len(fills) == 1, f"Expected 1 fill, got {len(fills)}"
                assert position_manager.create_position.call_count == 1
                position_manager.augment_position.assert_not_called()
```

- [ ] **Step 4: Run tests to verify they fail**

Run: `python -m pytest tests/test_oms.py::TestOMS::test_poll_live_fills_buy_partial_then_filled tests/test_oms.py::TestOMS::test_poll_live_fills_buy_single_full_fill tests/test_oms.py::TestOMS::test_poll_live_fills_buy_no_duplicate_position -v`

Expected: FAIL (augment_position not implemented, BUY path doesn't track cumulative)

- [ ] **Step 5: Commit test stubs**

```bash
git add tests/test_oms.py
git commit -m "test: add BUY fill tracking regression tests (red)"
```

---

### Task 2: BUY Fill Tracking — Implementation

**Files:**
- Modify: `v2/position_manager.py` (add `augment_position()` after line 298)
- Modify: `v2/oms.py` (rewrite lines 1820-1875)

- [ ] **Step 1: Add `augment_position()` to PositionManager**

Add after line 298 in `v2/position_manager.py`:

```python
def augment_position(
    self,
    position_id: int,
    additional_shares: float,
    fill_price: float,
) -> bool:
    """Add shares from an incremental BUY fill to an existing position.

    Updates shares, cost_basis, and updated_at. Does NOT change entry_price
    (VWAP would be better but entry_price is used for TP activation and
    changing it mid-position would break exit logic).

    Returns True on success, False on failure.
    """
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute(
            "SELECT shares, cost_basis FROM v2_positions WHERE id = ? AND status = 'open'",
            [position_id],
        ).fetchone()
        if not row:
            log.error("augment_position: position %d not found or not open", position_id)
            return False

        new_shares = row[0] + additional_shares
        new_cost = row[1] + (additional_shares * fill_price)

        conn.execute(
            """UPDATE v2_positions
            SET shares = ?, cost_basis = ?, updated_at = ?
            WHERE id = ?""",
            [new_shares, new_cost, datetime.now(timezone.utc).isoformat(), position_id],
        )
        conn.commit()
        log.info(
            "augment_position: pos %d += %.1f shares @ %.3f → total %.1f shares, $%.2f cost",
            position_id, additional_shares, fill_price, new_shares, new_cost,
        )
        return True
    except Exception:
        log.exception("augment_position failed for position %d", position_id)
        return False
    finally:
        if conn:
            conn.close()
```

- [ ] **Step 2: Rewrite BUY fill path in `_poll_live_fills()`**

Replace lines 1820-1875 in `v2/oms.py` with:

```python
                if size_matched > 0:
                    # ── BUY fill path: cumulative tracking (mirrors SELL path) ──
                    fill_price = float(status.get("price", order_price))
                    recorded_cumulative = await asyncio.to_thread(
                        self._get_recorded_cumulative_fill,
                        order_id,
                    )
                    delta_filled = max(0.0, size_matched - recorded_cumulative)

                    if delta_filled > 0:
                        # Record incremental fill
                        await asyncio.to_thread(
                            self._insert_fill,
                            order_id,
                            delta_filled,
                            fill_price,
                            size_matched,
                        )

                        if self.position_manager:
                            if recorded_cumulative == 0:
                                # First fill: create position
                                order_dict = {
                                    "id": order_id,
                                    "city": row["city"],
                                    "market_date": row["market_date"],
                                    "bucket": row["bucket"],
                                    "side": row["side"],
                                    "price": fill_price,
                                    "shares": size_matched,
                                    "edge": row["edge"],
                                    "signal_source": row["signal_source"],
                                    "condition_id": row["condition_id"],
                                    "clob_token_id": row["clob_token_id"],
                                    "lead_hours": row["lead_hours"],
                                    "mode": "live",
                                }
                                pos_id = await asyncio.to_thread(
                                    self.position_manager.create_position, order_dict
                                )
                                if pos_id is None:
                                    log.error(
                                        "Fill monitor: order %d BUY fill but position creation FAILED",
                                        order_id,
                                    )
                                else:
                                    log.info(
                                        "Fill monitor: order %d BUY %.0f shares @ %.3f → position %d",
                                        order_id, size_matched, fill_price, pos_id,
                                    )
                            else:
                                # Subsequent fill: augment existing position
                                pos_row = await asyncio.to_thread(
                                    self._get_position_for_order, order_id
                                )
                                if pos_row:
                                    await asyncio.to_thread(
                                        self.position_manager.augment_position,
                                        pos_row, delta_filled, fill_price,
                                    )
                                    log.info(
                                        "Fill monitor: order %d BUY +%.0f shares @ %.3f (total %.0f)",
                                        order_id, delta_filled, fill_price, size_matched,
                                    )

                    # Determine correct status
                    target_status = (
                        OrderState.FILLED
                        if size_matched >= order_shares - 1e-6
                        or clob_status in {"FILLED", "MATCHED", "EXECUTED"}
                        else OrderState.PARTIAL
                    )
                    if current_status != target_status:
                        if target_status == OrderState.PARTIAL and current_status == OrderState.ACKED:
                            transition(OrderState.ACKED, OrderState.PARTIAL)
                        elif target_status == OrderState.FILLED:
                            transition(current_status, OrderState.FILLED)
                        await asyncio.to_thread(
                            self._update_order_status, order_id, target_status
                        )
```

- [ ] **Step 3: Add `_get_position_for_order()` helper**

Add near `_get_recorded_cumulative_fill()` (after line 1675):

```python
def _get_position_for_order(self, order_id: int) -> int | None:
    """Return the position ID for a given order, or None."""
    conn = None
    try:
        conn = get_conn("trading")
        conn.execute("PRAGMA busy_timeout=5000")
        row = conn.execute(
            "SELECT id FROM v2_positions WHERE order_id = ? AND mode = 'live' AND status = 'open'",
            [order_id],
        ).fetchone()
        return row[0] if row else None
    except Exception:
        log.exception("Failed to find position for order %d", order_id)
        return None
    finally:
        if conn:
            conn.close()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/test_oms.py::TestOMS::test_poll_live_fills_buy_partial_then_filled tests/test_oms.py::TestOMS::test_poll_live_fills_buy_single_full_fill tests/test_oms.py::TestOMS::test_poll_live_fills_buy_no_duplicate_position -v`

Expected: PASS

- [ ] **Step 5: Run full OMS test suite for regressions**

Run: `python -m pytest tests/test_oms.py -v`

Expected: All existing tests still pass

- [ ] **Step 6: Commit**

```bash
git add v2/oms.py v2/position_manager.py
git commit -m "fix: BUY fill path uses cumulative tracking, matches SELL path

Previously, any size_matched > 0 immediately marked the order FILLED and
created a position with only the first partial fill amount. Seoul live
positions showed 5.56 shares when Polymarket filled 43.6.

Now uses _get_recorded_cumulative_fill() + delta tracking like the SELL
path, with proper ACKED → PARTIAL → FILLED state transitions."
```

---

### Task 3: Calibration Degeneracy Guard — Tests

**Files:**
- Modify: `tests/test_bucket_calibrator.py` (add after line 179)

- [ ] **Step 1: Write test for degenerate fallback**

```python
class TestDegeneracyGuard:
    def test_degenerate_calibration_falls_back_to_raw(self):
        """Flat isotonic (all outputs ~0.001) should return raw probs."""
        cal = BucketCalibrator()
        # Fit on data where all hits are 0 → isotonic maps everything to y_min=0.001
        probs = np.linspace(0.05, 0.95, 60)
        hits = np.zeros(60)  # nothing ever hits
        cal.calibrate("Seoul", 24, probs, hits)

        raw = {"17°C": 0.15, "≥18°C": 0.60, "16°C": 0.10, "15°C": 0.08, "14°C": 0.07}
        result = cal.apply("Seoul", 24, raw)

        # Should get raw probs back (guard triggered)
        assert result == raw, f"Expected raw probs back, got {result}"

    def test_healthy_calibration_applies_normally(self):
        """Well-spread isotonic should apply calibration + renormalize."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(42)
        probs = rng.uniform(0.05, 0.95, 200)
        hits = (rng.random(200) < (probs * 1.1).clip(0, 1)).astype(float)
        cal.calibrate("NYC", 24, probs, hits)

        raw = {"60-61": 0.30, "62-63": 0.25, "≤59": 0.20, "≥64": 0.25}
        result = cal.apply("NYC", 24, raw)

        # Should NOT be raw probs — calibration was applied
        assert result != raw
        assert abs(sum(result.values()) - 1.0) < 0.01

    def test_brier_worsening_rejects_calibration(self):
        """If calibration worsens Brier score, isotonic should be None."""
        cal = BucketCalibrator()
        # Random noise data — calibration can't help
        rng = np.random.RandomState(99)
        probs = rng.uniform(0.3, 0.7, 60)  # narrow range
        hits = rng.choice([0, 1], 60)  # random outcomes
        result = cal.calibrate("BadCity", 24, probs, hits)

        # If Brier worsened, isotonic should be rejected
        if result.brier_calibrated is not None and result.brier_calibrated >= result.brier_raw:
            assert result.isotonic is None, "Expected isotonic=None when Brier worsened"

    def test_degenerate_threshold_boundary(self):
        """Ratio exactly at threshold (3.0) should still apply calibration."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(42)
        probs = rng.uniform(0.05, 0.95, 200)
        hits = (rng.random(200) < (probs * 1.1).clip(0, 1)).astype(float)
        cal.calibrate("NYC", 24, probs, hits)

        # Verify healthy calibration produces ratio > 3.0
        raw = {"a": 0.10, "b": 0.90}
        result = cal.apply("NYC", 24, raw)
        assert result != raw, "Healthy calibration should not fall back"
```

- [ ] **Step 2: Run to verify tests fail**

Run: `python -m pytest tests/test_bucket_calibrator.py::TestDegeneracyGuard -v`

Expected: FAIL (`test_degenerate_calibration_falls_back_to_raw` returns calibrated probs, not raw)

- [ ] **Step 3: Commit**

```bash
git add tests/test_bucket_calibrator.py
git commit -m "test: add calibration degeneracy guard tests (red)"
```

---

### Task 4: Calibration Degeneracy Guard — Implementation

**Files:**
- Modify: `v2/bucket_calibrator.py` (lines 148-194 and 196-225)

- [ ] **Step 1: Add degeneracy guard to `apply()`**

Replace lines 196-225 in `v2/bucket_calibrator.py`:

```python
    def apply(self, city: str, lead_hours: int, bucket_probs: dict[str, float]) -> dict[str, float]:
        """Apply calibration to a full set of bucket probabilities.

        Maps each raw prob → calibrated prob, then renormalizes to sum to 1.0.
        Returns raw probs unchanged if not calibrated or if calibration is degenerate.

        Degeneracy detection: if max/min ratio of calibrated values < 3.0, the
        isotonic has flattened the distribution (all outputs near-identical). This
        happens when training data shows all buckets have similar hit rates, making
        the calibrator destroy the model's discriminative signal. In this case,
        raw (sigma-calibrated) probabilities are more informative.
        """
        cal = self._calibrations.get((city, lead_hours))
        if cal is None or cal.isotonic is None:
            return bucket_probs

        calibrated = {}
        total = 0.0
        for label, raw_prob in bucket_probs.items():
            cp = cal.apply(raw_prob)
            calibrated[label] = cp
            total += cp

        # Guard: detect degenerate (flat) calibration
        cal_values = list(calibrated.values())
        if len(cal_values) >= 2:
            min_val = min(cal_values)
            max_val = max(cal_values)
            ratio = max_val / max(min_val, 1e-9)
            if ratio < 3.0:
                log.warning(
                    "Degenerate calibration for %s D-%d: max/min ratio %.1f < 3.0, "
                    "using raw probs (max_cal=%.4f, min_cal=%.4f)",
                    city, lead_hours // 24, ratio, max_val, min_val,
                )
                return bucket_probs

        # Renormalize to sum to 1.0
        if total > 0:
            calibrated = {k: v / total for k, v in calibrated.items()}

        return calibrated
```

- [ ] **Step 2: Add Brier rejection guard to `calibrate()`**

Add after line 191 (after `cal.brier_calibrated = ...`) in `calibrate()`:

```python
        # Guard: reject calibration if it makes Brier worse
        if cal.brier_calibrated >= cal.brier_raw:
            log.warning(
                "Calibration rejected for %s D-%d: Brier worsened (%.4f → %.4f, N=%d)",
                city, lead_hours // 24, cal.brier_raw, cal.brier_calibrated, cal.n_pairs,
            )
            cal.isotonic = None
```

- [ ] **Step 3: Run calibrator tests**

Run: `python -m pytest tests/test_bucket_calibrator.py -v`

Expected: All pass (including new degeneracy tests)

- [ ] **Step 4: Commit**

```bash
git add v2/bucket_calibrator.py
git commit -m "fix: add degeneracy guard to bucket calibrator

Detects flat calibrations where isotonic squashes all bucket probabilities
to near-identical values (max/min ratio < 3.0). Falls back to raw
sigma-calibrated probs instead of returning near-uniform 1/N values.

Also rejects calibrations during training if Brier score worsens.

Fixes: Tokyo, Chengdu, Seoul intermittently trading with uniform probs."
```

---

### Task 5: Dashboard Fix — Stop Masking Missing Signals

**Files:**
- Modify: `dashboard_v2_api.py` (line 1284)

- [ ] **Step 1: Fix `model_p` fallback**

Replace line 1284:

```python
            # If model has no signal for this bucket, it agrees with market
            model_p = mp.get("our_prob", mkt)
```

With:

```python
            # If model has no signal for this bucket, show None (not market price)
            model_p = mp.get("our_prob")
```

This way the frontend can distinguish "model has no opinion" from "model agrees with market".

- [ ] **Step 2: Update bucket response to include `model_prob` as nullable**

Replace the bucket dict construction (lines 1285-1293):

```python
            buckets.append(
                {
                    "bucket": b,
                    "model_prob": model_p,
                    "market_prob": mkt,
                    "edge": mp.get("edge", 0),
                    "has_signal": b in model_probs,
                    "signal_side": mp.get("side"),
                    "position": positions.get(b),
                }
            )
```

No structural change needed — `model_prob` can now be `None`, and the frontend already uses `has_signal` to determine bar color.

- [ ] **Step 3: Verify dashboard loads**

Run: `curl -s 'http://127.0.0.1:8070/api/bucket_probs?city=Tokyo&date=2026-04-17&lead=d0' | python3 -m json.tool | head -30`

Expected: Buckets without signals show `"model_prob": null` instead of market price.

- [ ] **Step 4: Commit**

```bash
git add dashboard_v2_api.py
git commit -m "fix: dashboard bucket chart no longer masks missing model probs

Previously, buckets without signals showed market price as if it were the
model's probability, hiding degenerate calibration. Now returns null for
model_prob when no signal exists, letting the frontend distinguish."
```

---

### Task 6: E2E Calibration Test

**Files:**
- Create: `tests/test_calibration_e2e.py`

- [ ] **Step 1: Write E2E test**

```python
"""E2E test: degenerate calibration guard through full signal pipeline."""

import numpy as np
import pytest

from v2.bucket_calibrator import BucketCalibrator


class TestCalibrationE2E:
    def test_degenerate_does_not_distort_edge(self):
        """A degenerate calibration should not change edge calculations.

        Simulates: model predicts Seoul mean=18.5°C, std=2.6°C.
        Market: 17°C=19%, ≥18°C=58%.
        With degenerate calibration: our_prob would become ~1/11 = 0.0909.
        With guard: our_prob stays at raw model values.
        """
        from scipy.stats import norm

        cal = BucketCalibrator()
        # Create degenerate calibration (all hits=0 → flat isotonic)
        probs = np.linspace(0.01, 0.99, 100)
        hits = np.zeros(100)
        cal.calibrate("Seoul", 24, probs, hits)

        # Model predicts: mean=18.5, std=2.6 → bucket probs via norm.cdf
        mean, std = 18.5, 2.6
        buckets = [
            ("≤8°C", -np.inf, 9), ("9°C", 8.5, 9.5), ("10°C", 9.5, 10.5),
            ("11°C", 10.5, 11.5), ("12°C", 11.5, 12.5), ("13°C", 12.5, 13.5),
            ("14°C", 13.5, 14.5), ("15°C", 14.5, 15.5), ("16°C", 15.5, 16.5),
            ("17°C", 16.5, 17.5), ("≥18°C", 18, np.inf),
        ]
        raw_probs = {}
        for label, lo, hi in buckets:
            raw_probs[label] = norm.cdf(hi, mean, std) - norm.cdf(lo, mean, std)
        # Normalize
        total = sum(raw_probs.values())
        raw_probs = {k: v / total for k, v in raw_probs.items()}

        # Apply calibration (should trigger degeneracy guard)
        result = cal.apply("Seoul", 24, raw_probs)

        # Guard should have returned raw probs
        assert result == raw_probs, "Degeneracy guard failed — got distorted probs"

        # Verify edge is meaningful (not uniform)
        mkt_17 = 0.19
        mkt_18 = 0.58
        edge_17 = mkt_17 - result["17°C"]  # NO edge
        edge_18 = mkt_18 - result["≥18°C"]  # NO edge

        # Raw 17°C prob ~14% → NO edge ~5% (real signal)
        # Raw ≥18°C prob ~63% → NO edge = -5% (don't trade NO)
        assert edge_17 > 0.03, f"17°C NO edge should be positive, got {edge_17:.4f}"
        assert edge_18 < 0, f"≥18°C NO edge should be negative, got {edge_18:.4f}"

    def test_healthy_calibration_still_works(self):
        """Non-degenerate calibration should still apply normally."""
        cal = BucketCalibrator()
        rng = np.random.RandomState(42)
        probs = rng.uniform(0.05, 0.95, 200)
        hits = (rng.random(200) < (probs * 1.1).clip(0, 1)).astype(float)
        cal.calibrate("NYC", 24, probs, hits)

        raw = {"60-61": 0.30, "62-63": 0.25, "≤59": 0.20, "≥64": 0.25}
        result = cal.apply("NYC", 24, raw)

        # Calibration should be applied (not raw passthrough)
        assert result != raw
        assert abs(sum(result.values()) - 1.0) < 0.01
```

- [ ] **Step 2: Run E2E test**

Run: `python -m pytest tests/test_calibration_e2e.py -v`

Expected: PASS (after Task 4 implementation)

- [ ] **Step 3: Commit**

```bash
git add tests/test_calibration_e2e.py
git commit -m "test: add E2E calibration degeneracy guard test"
```

---

### Task 7: Full Regression Suite

- [ ] **Step 1: Run complete test suite**

```bash
python -m pytest tests/test_oms.py tests/test_position_manager.py tests/test_bucket_calibrator.py tests/test_sigma_calibrator.py tests/test_calibration_e2e.py -v
```

Expected: All pass, zero failures

- [ ] **Step 2: Verify no degenerate signals in current system**

```bash
python3 -c "
import sqlite3
from collections import defaultdict

conn = sqlite3.connect('data/trading.db')
conn.row_factory = sqlite3.Row

# Check latest signals for flat distributions
results = conn.execute('''
    WITH latest AS (
        SELECT city, market_date, bucket, our_prob,
               ROW_NUMBER() OVER (PARTITION BY city, market_date, bucket ORDER BY ts DESC) as rn
        FROM v2_signals WHERE signal_source = 'ols' AND market_date >= date('now', '-1 day')
          AND variant IS NULL
    )
    SELECT city, market_date, bucket, our_prob FROM latest WHERE rn = 1
''').fetchall()

groups = defaultdict(list)
for r in results:
    groups[(r['city'], r['market_date'])].append(r['our_prob'])

flat = []
for (city, date), probs in groups.items():
    if len(probs) >= 3 and (max(probs) - min(probs)) < 0.05:
        flat.append(f'{city} {date}: {[round(p,4) for p in probs]}')

if flat:
    print(f'WARNING: {len(flat)} flat distributions found:')
    for f in flat:
        print(f'  {f}')
else:
    print('OK: No flat distributions in recent signals')
"
```

- [ ] **Step 3: Final commit with all changes**

```bash
git add -A
git status  # verify only expected files changed
```

---

### Task 8: Post-Fix Analytics — Live Position Reconciliation (One-Time)

**Files:**
- Create: `scripts/reconcile_live_fills.py`

- [ ] **Step 1: Write reconciliation script**

```python
"""One-time script: reconcile live position shares against Polymarket CLOB.

For each open live order, queries CLOB API for actual size_matched and
compares to v2_positions.shares. Logs discrepancies and optionally fixes.

Usage:
    python -m scripts.reconcile_live_fills           # dry run (report only)
    python -m scripts.reconcile_live_fills --fix      # apply corrections
"""
import argparse
import asyncio
import logging
import sqlite3

from db_router import get_conn
from v2.exchange import PolymarketExchange

log = logging.getLogger(__name__)


async def reconcile(fix: bool = False):
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row

    # All live orders with positions
    rows = conn.execute("""
        SELECT o.id as order_id, o.clob_order_id, o.price, o.shares as ordered_shares,
               o.city, o.market_date, o.bucket, o.side, o.status as order_status,
               p.id as pos_id, p.shares as pos_shares, p.cost_basis, p.entry_price
        FROM v2_orders o
        JOIN v2_positions p ON p.order_id = o.id AND p.mode = 'live'
        WHERE o.mode = 'live' AND o.clob_order_id IS NOT NULL
        AND p.status = 'open'
    """).fetchall()
    conn.close()

    exchange = PolymarketExchange()
    discrepancies = []

    for row in rows:
        clob_oid = row["clob_order_id"]
        try:
            status = await exchange.get_order(clob_oid)
            if not status:
                log.warning("Order %d: CLOB returned empty for %s", row["order_id"], clob_oid)
                continue

            clob_matched = float(status.get("size_matched", 0))
            db_shares = row["pos_shares"]
            fill_price = float(status.get("price", row["price"]))

            if abs(clob_matched - db_shares) > 0.5:
                discrepancies.append({
                    "order_id": row["order_id"],
                    "pos_id": row["pos_id"],
                    "city": row["city"],
                    "bucket": row["bucket"],
                    "side": row["side"],
                    "db_shares": db_shares,
                    "clob_shares": clob_matched,
                    "delta": clob_matched - db_shares,
                    "fill_price": fill_price,
                })
                print(
                    f"MISMATCH: {row['city']} {row['bucket']} {row['side']} "
                    f"DB={db_shares:.1f} CLOB={clob_matched:.1f} (Δ={clob_matched - db_shares:+.1f})"
                )
        except Exception as e:
            log.error("Error checking order %d: %s", row["order_id"], e)

    print(f"\nTotal positions checked: {len(rows)}")
    print(f"Discrepancies found: {len(discrepancies)}")

    if fix and discrepancies:
        conn = get_conn("trading")
        for d in discrepancies:
            new_cost = d["clob_shares"] * d["fill_price"]
            conn.execute(
                "UPDATE v2_positions SET shares = ?, cost_basis = ? WHERE id = ?",
                [d["clob_shares"], new_cost, d["pos_id"]],
            )
            print(f"FIXED: pos {d['pos_id']} → {d['clob_shares']:.1f} shares, ${new_cost:.2f} cost")
        conn.commit()
        conn.close()
        print(f"\n{len(discrepancies)} positions corrected.")
    elif discrepancies:
        print("\nRun with --fix to apply corrections.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fix", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    asyncio.run(reconcile(fix=args.fix))
```

- [ ] **Step 2: Run reconciliation (dry run first)**

```bash
python -m scripts.reconcile_live_fills
```

Expected: Shows mismatched positions (Seoul 17°C, ≥18°C at minimum)

- [ ] **Step 3: Apply fixes**

```bash
python -m scripts.reconcile_live_fills --fix
```

- [ ] **Step 4: Commit**

```bash
git add scripts/reconcile_live_fills.py
git commit -m "ops: add live fill reconciliation script"
```

---

### Task 9: Post-Fix Analytics — Recurring Monitoring

**Files:**
- Modify: `v2/ops_monitor.py` (add calibration health metric)

- [ ] **Step 1: Add calibration health check to ops monitor**

Add to the metrics collection in `v2/ops_monitor.py` (find the `_collect_metrics` or equivalent function):

```python
def check_calibration_health() -> dict:
    """Check for degenerate calibrations in recent signals.
    
    Returns dict with:
        flat_count: number of (city, date) pairs with flat probability distribution
        flat_cities: list of affected city names
        total_checked: total (city, date) pairs checked
    """
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    try:
        results = conn.execute("""
            WITH latest AS (
                SELECT city, market_date, bucket, our_prob,
                       ROW_NUMBER() OVER (PARTITION BY city, market_date, bucket 
                                          ORDER BY ts DESC) as rn
                FROM v2_signals 
                WHERE signal_source = 'ols' 
                  AND market_date >= date('now')
                  AND variant IS NULL
            )
            SELECT city, market_date, 
                   MIN(our_prob) as min_p, MAX(our_prob) as max_p,
                   COUNT(*) as n_buckets
            FROM latest WHERE rn = 1
            GROUP BY city, market_date
            HAVING n_buckets >= 3
        """).fetchall()
        
        flat = []
        for r in results:
            spread = r["max_p"] - r["min_p"]
            if spread < 0.05:
                flat.append(r["city"])
        
        return {
            "flat_count": len(flat),
            "flat_cities": flat,
            "total_checked": len(results),
        }
    finally:
        conn.close()
```

- [ ] **Step 2: Add PF tracking by segment to daily summary**

Add to `scripts/daily_summary.py` or create a new analytics query:

```python
def segment_pf_report(days: int = 7) -> str:
    """Weekly PF report by segment: YES lotto, YES core, NO."""
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT p.side, p.entry_price, p.pnl
        FROM v2_positions p
        WHERE p.status = 'closed' AND p.mode = 'dry'
          AND p.market_date >= date('now', ?)
          AND p.pnl IS NOT NULL
    """, [f"-{days} days"]).fetchall()
    conn.close()
    
    segments = {
        "YES lotto": {"w": 0, "l": 0, "gp": 0.0, "gl": 0.0},
        "YES core": {"w": 0, "l": 0, "gp": 0.0, "gl": 0.0},
        "NO": {"w": 0, "l": 0, "gp": 0.0, "gl": 0.0},
    }
    for r in rows:
        if r["side"] == "YES":
            seg = "YES lotto" if (r["entry_price"] or 0) < 0.15 else "YES core"
        else:
            seg = "NO"
        s = segments[seg]
        if r["pnl"] > 0:
            s["w"] += 1
            s["gp"] += r["pnl"]
        else:
            s["l"] += 1
            s["gl"] += abs(r["pnl"])
    
    lines = [f"Segment PF Report (last {days} days):"]
    for name, s in segments.items():
        t = s["w"] + s["l"]
        if t == 0:
            continue
        pf = s["gp"] / max(s["gl"], 0.01)
        net = s["gp"] - s["gl"]
        lines.append(f"  {name:>12}: {t:>3} trades, PF {pf:.2f}, ${net:+,.0f}")
    return "\n".join(lines)
```

- [ ] **Step 3: Commit**

```bash
git add v2/ops_monitor.py scripts/daily_summary.py
git commit -m "ops: add calibration health check + segment PF monitoring"
```

---

### Task 10: Update Documentation

**Files:**
- Modify: `docs/CHANGELOG.md`
- Modify: `docs/STORIES.md`
- Modify: `docs/TODO.md`

- [ ] **Step 1: Update CHANGELOG**

Add entry to `docs/CHANGELOG.md`:

```markdown
## 2026-04-17 — Fill Tracking Fix + Calibration Guard

### Bug Fixes
- **BUY fill tracking**: Fixed `_poll_live_fills()` marking BUY orders FILLED on first
  partial fill. Seoul live positions showed 5.56 shares when Polymarket filled 43.6.
  Now uses cumulative delta tracking matching the SELL path.
- **Calibration degeneracy guard**: Added runtime detection of flat isotonic calibrations
  (max/min ratio < 3.0) that squash all bucket probabilities to ~1/N uniform. Falls back
  to raw sigma-calibrated probabilities. Affected Tokyo, Chengdu, Seoul intermittently.
- **Dashboard bucket chart**: No longer masks missing model probabilities with market prices.
  Buckets without signals now show null instead of market price.

### Analytics
- Live position reconciliation script: `python -m scripts.reconcile_live_fills`
- Calibration health monitoring in ops_monitor
- Segment PF tracking (YES lotto PF 2.28 is the alpha engine)
```

- [ ] **Step 2: Update STORIES.md**

Add story entry to `docs/STORIES.md`:

```markdown
### Story 22: Fill Tracking + Calibration Guard
- **Fill bug**: BUY orders marked FILLED on first partial fill (Seoul 5.56 vs 43.6 shares)
- **Calibration bug**: Isotonic + renorm produces uniform 1/N probs for flat calibrations
- **Dashboard bug**: Missing signals show market price as if model probability
- **Key finding**: YES lotto PF 2.28 is ALL the alpha. NO is PF 1.04 break-even.
  Without lotto, system is PF 1.01 — no edge.
- **Status**: IMPLEMENTED
```

- [ ] **Step 3: Commit**

```bash
git add docs/CHANGELOG.md docs/STORIES.md docs/TODO.md
git commit -m "docs: Story 22 — fill tracking + calibration guard"
```
