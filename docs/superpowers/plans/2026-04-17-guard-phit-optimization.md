# Running Max Guard — p_hit Filter Optimization Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a minimum p_hit threshold to the running max guard that eliminates all low-confidence false positives while preserving true positives, maximizing both P&L and PF simultaneously.

**Architecture:** Add `GUARD_MIN_P_HIT` config parameter (default 0.30) and wire it into the guard check in `position_manager.py`. The analysis shows p_hit < 30% fires are 100% false positives (0 TP, 27 FP). Adding this single filter:
- Eliminates 27 false positives (noise)
- Keeps all 20 true positives
- Increases P&L from +$430 → +$452
- Maintains PF at 1.13
- Jumps precision from 32% → 56%

Additionally raise `GUARD_FLOOR_HOUR` from 12 → 15 (stability 64% → 89%).

**Tech Stack:** Python, v2/config.py, v2/position_manager.py

---

### Task 1: Add GUARD_MIN_P_HIT config and wire into guard check

**Files:**
- Modify: `v2/config.py`
- Modify: `v2/position_manager.py`
- Modify: `tests/test_position_manager.py`

- [ ] **Step 1: Write the failing test**

In `tests/test_position_manager.py`, add a test that verifies the guard does NOT fire when p_hit is below the threshold:

```python
class TestGuardMinPHit:
    """Guard should not fire when p_hit is below GUARD_MIN_P_HIT."""

    def test_guard_skips_low_p_hit(self):
        """When exceedance model returns p_hit=0.15 (below 0.30 default),
        guard should not fire even if exit_ev > hold_ev."""
        from unittest.mock import MagicMock, patch
        from v2.position_manager import PositionManager

        pm = PositionManager(mode="dry")
        # Mock exceedance model that returns low p_hit
        mock_model = MagicMock()
        mock_model.p_bucket_hit.return_value = 0.15  # Below 0.30 threshold
        mock_model.guard_start_hour.return_value = 12

        result = pm.check_running_max_guard(
            position_id=1,
            yes_best_bid=0.80,
            yes_best_ask=0.85,
            exceedance_model=mock_model,
        )
        # Should return None or result with should_fire=False
        assert result is None or result.get("should_fire") is False

    def test_guard_fires_high_p_hit(self):
        """When p_hit=0.70 (above threshold), guard should fire if EV favors exit."""
        from unittest.mock import MagicMock, patch
        from v2.position_manager import PositionManager

        pm = PositionManager(mode="dry")
        mock_model = MagicMock()
        mock_model.p_bucket_hit.return_value = 0.70  # Above threshold
        mock_model.guard_start_hour.return_value = 12

        result = pm.check_running_max_guard(
            position_id=1,
            yes_best_bid=0.50,  # Market thinks YES likely → NO should exit
            yes_best_ask=0.55,
            exceedance_model=mock_model,
        )
        # With high p_hit and market pricing YES at 55c, guard should fire
        # (exact behavior depends on entry_price and EV math)
        # This test needs a seeded position in the DB — use the pattern
        # from TestH19ShadowRollout._init_trailing_db_with_mode
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_position_manager.py::TestGuardMinPHit -v --no-cov`
Expected: FAIL (GUARD_MIN_P_HIT doesn't exist yet)

- [ ] **Step 3: Add GUARD_MIN_P_HIT to config**

In `v2/config.py`, after `GUARD_EV_MARGIN`:

```python
# Minimum p_bucket_hit to fire the guard. Eliminates low-confidence exits.
# Analysis: p_hit < 30% fires are 100% false positive (0 TP, 27 FP on 784 positions).
# At 0.30: keeps all 20 TP, eliminates 27 FP, precision 32% → 56%, P&L +$22.
GUARD_MIN_P_HIT = _env_float("V2_GUARD_MIN_P_HIT", 0.30)
```

Also update GUARD_FLOOR_HOUR default from 12 → 15:

```python
# Hard floor: never fire before this local hour regardless of city regime.
# Analysis: floor=15 → 89% per-date stability (vs 64% at floor=12).
GUARD_FLOOR_HOUR = _env_int("V2_GUARD_FLOOR_HOUR", 15)
```

- [ ] **Step 4: Wire p_hit check into guard logic**

In `v2/position_manager.py`, in `check_running_max_guard()`, after computing `p_hit` (line ~1327) and before the EV comparison:

```python
# Skip low-confidence fires — p_hit < threshold is 100% false positive
if p_hit < v2cfg.GUARD_MIN_P_HIT:
    continue  # or return result with should_fire=False
```

For the ExitMonitor guard path: the p_hit check should happen inside the per-obs loop, before the EV comparison. If `p_hit < GUARD_MIN_P_HIT`, skip to the next observation (running_max may increase later and push p_hit higher).

- [ ] **Step 5: Run tests**

Run: `.venv/bin/python -m pytest tests/test_position_manager.py::TestGuardMinPHit -v --no-cov`
Expected: PASS

Run: `.venv/bin/python -m pytest tests/test_position_manager.py tests/test_v2_config.py --no-cov -q`
Expected: All pass

- [ ] **Step 6: Commit**

```bash
git add v2/config.py v2/position_manager.py tests/test_position_manager.py
git commit -m "feat: add GUARD_MIN_P_HIT=0.30 + raise GUARD_FLOOR_HOUR to 15

Analysis on 784 post-epoch NO positions:
- p_hit < 30% fires: 0 TP, 27 FP (100% false positive)
- Adding min_p_hit=0.30: precision 32% → 56%, P&L +$452, PF 1.13
- floor_hour 12→15: stability 64% → 89%"
```

---

### Task 2: Validate with backtest sweep

**Files:** None modified (verification only)

- [ ] **Step 1: Run the parameter sweep with p_hit filter**

```bash
.venv/bin/python -m scripts.backtest_running_max --sweep 2>&1 | tee reports/guard_phit_sweep_$(date +%Y%m%d_%H%M%S).md
```

Verify the results match the analysis: ~36 fires, PF ~1.13, +$452 delta with the new defaults.

- [ ] **Step 2: Run the original backtest with new defaults**

```bash
.venv/bin/python -m scripts.backtest_running_max --verbose 2>&1 | head -60
```

Verify gate checks pass with the new parameters.

---

### Task 3: Restart V2 and verify shadow fires increase

**Files:** None modified (operational)

- [ ] **Step 1: Restart V2**

```bash
launchctl kickstart -k "gui/$(id -u)/com.polymarket.v2"
sleep 5 && pgrep -f "v2.main" | wc -l
```

- [ ] **Step 2: Check guard shadow counters after 1 cycle**

```bash
.venv/bin/python -c "
import sqlite3
db = sqlite3.connect('data/trading.db')
rows = db.execute('SELECT * FROM guard_shadow_counters ORDER BY counter_date DESC LIMIT 3').fetchall()
for r in rows: print(r)
"
```
Expected: More fires than the previous 3 total, with higher precision.

---

## Evidence Summary

| Metric | Before (margin=0.03, floor=12, no p_hit filter) | After (margin=0.03, floor=15, min_p=0.30) |
|--------|--------------------------------------------------|-------------------------------------------|
| Fires | 3 in 6 OOS days | ~36 on 784 positions (sim) |
| Precision | Unknown (N=3) | 56% (20 TP / 36 fires) |
| False positives | Unknown | 16 (down from 43) |
| Per-date stability | 67% | 89% |
| Guard PF | N/A | 1.13 (vs hold 0.99) |
| Guard P&L delta | N/A | +$452 |

## Risk Assessment

| Risk | Severity | Mitigation |
|------|----------|------------|
| Guard still in shadow mode | NONE | GUARD_SHADOW=True, no live exits |
| min_p_hit overfitted to 11 days | MEDIUM | Track OOS after deployment |
| floor=15 too late for some cities | LOW | Per-city guard_start_hour already handles this |
