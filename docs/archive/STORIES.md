# Phase: Seasonal Bias Correction (Option A + B Combined)
Mode: tight
Started: 2026-03-25
Last updated: 2026-03-25

Reference: docs/STRATEGY_NEXT.md "Pending: Seasonal Bias Correction"

---

## Story 1: Validation Baseline
Status: done

Baseline captured: 6,513 rows across 35 cities, Dec 14 - Mar 24.
Saved to `data/bias_baseline.csv`.

### Chunks:
- [x] Chunk 1: Baseline capture script — `scripts/bias_baseline.py`

---

## Story 2: Option B — Equinox Feature (Predictive)
Status: done (partially reverted)

**Key finding:** OLS equinox feature tested and REVERTED. With only 100 days
of single-season data (Dec→Mar), the equinox coefficient was ≈0 (-0.002) and
the extra regression parameter increased MAE by +0.25 to +1.03 across cities.
March bias was completely unchanged (Δ ≈ 0.00). OLS needs multi-season data
to learn the seasonal ramp.

XGB integration KEPT — `day_of_year` replaced with hemisphere-aware
`days_since_equinox`. XGB handles low-importance features gracefully via
tree splits (ignores if not useful).

### Chunks:
- [x] Chunk 1: Hemisphere config + `days_since_equinox()` + 13 unit tests — KEPT
- [x] Chunk 2: OLS integration — REVERTED (MAE regression, coef ≈ 0)
- [x] Chunk 3: XGB integration — KEPT (replaces day_of_year, 34 features)
- [x] Chunk 4: Validation — Showed Option B alone ineffective for OLS

### Files kept:
- `config.py`: HEMISPHERE + CITY_HEMISPHERE (35 cities mapped)
- `models/seasonal.py`: `days_since_equinox()` pure function
- `tests/test_seasonal.py`: 13 unit tests
- `models/xgboost_temp.py`: `day_of_year` → `days_since_equinox` in feature vector

### Revisit when:
- 6+ months of historical data available (spans multiple seasons)
- Or NWP forecast data extended back further (currently Jan 2025+)

---

## Story 3: Option A — Adaptive Bias Window (Reactive)
Status: done

**Result:** Adaptive window (7d/21d with drift detection) replaces fixed 14d window.
Buenos Aires MAE improved -0.05, Munich -0.03. Other cities neutral (±0.02).
March bias improvements small but directional. Architecture ready for bigger
seasonal transitions in Apr/May.

### Chunks:
- [x] Chunk 1: Adaptive window logic in `_compute_rolling_bias()` + 7 unit tests
- [x] Chunk 2: Validation — walk-forward comparison vs baseline (5 cities)

### Files changed:
- `models/bayesian_temp.py`: `_compute_rolling_bias()` rewritten (7d/21d adaptive)
- `tests/test_adaptive_bias.py`: 7 unit tests

---

## Story 4: Combined Validation + Deploy
Status: done (scope reduced)

Original plan was 4-way comparison (baseline/A/B/A+B). Since Option B was
reverted for OLS, this reduces to: baseline vs Option A (adaptive window).
Option A is deployed — it's the new default in `_compute_rolling_bias()`.

XGB equinox feature is live but needs retraining to take effect (weekly
Sunday retrain will pick it up).

### Next steps (not in this phase):
- Monitor adaptive window behavior through April (does it detect spring warming?)
- Revisit OLS equinox when multi-season data available
- Retrain XGB to incorporate new equinox feature
