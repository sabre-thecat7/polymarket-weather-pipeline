# Phase: Model Improvements (#70, #68, #67, #69a)
Mode: story
Started: 2026-03-27
Last updated: 2026-03-27

---

## Story 1: #70 Daily XGB Warm-Start Retrain
Status: pending

As the model trainer, I want XGB to retrain daily after WU data arrives so that the model adapts to seasonal bias within 24 hours instead of 7 days.

Acceptance criteria:
- [ ] After WU daily collection (~08:00 UTC), XGB retrains all 3 regions
- [ ] Uses warm_start (adds 50 rounds, preserves existing trees)
- [ ] WU outlier filter runs before retrain
- [ ] Retrain logged with version, N samples, MAE
- [ ] V2 model_server hot-reloads the new model
- [ ] Weekly retrain remains as full retrain (resets to 500 rounds)
- [ ] If retrain fails, existing model continues unchanged

### Chunks:
- [ ] Chunk 1: Add `daily_xgb_retrain()` function in model_trainer.py
- [ ] Chunk 2: Wire into V2 trainer loop (trigger after WU daily ~08:15 UTC)
- [ ] Chunk 3: Observability logging + fail-safe error handling
- [ ] Chunk 4: Regression test + verify model loads after retrain

### Risks & Mitigations:
| Risk | Severity | Mitigation |
|------|----------|------------|
| Catastrophic forgetting (new data overwrites patterns) | MEDIUM | Warm-start preserves existing trees. Full weekly retrain as reset. |
| Bad WU data corrupts model (outlier day) | MEDIUM | WU outlier filter runs before retrain. If filter fails, skip retrain. |
| CQR calibration breaks on daily model changes | LOW | CQR recalibrates in same trainer cycle. If fails, falls back to hand-rolled. |
| Retrain takes too long, blocks trainer loop | LOW | Warm-start <30s. Full retrain <5min. Timeout guard. |

E2e tests: pending
Docs updated: no

---

## Story 2: #68 Faster HRRR Reaction
Status: pending

As the signal engine, I want to detect HRRR forecast updates within 15 seconds so that D-0 US signals fire before the market reprices.

**Post-API key update**: With Professional tier (unlimited calls), the rate limit risk (HIGH) is now LOW. The 20s polling interval and HH:30-55 window are still good practice (smart polling) but no longer constrained by free tier limits. The `pause during main collector cycle` mitigation is less critical but kept for clean architecture.

Acceptance criteria:
- [ ] HRRR polling: 20s interval during HH:30-55 window, silent otherwise
- [ ] Only polls 11 US cities with HRRR coverage
- [ ] Delta threshold: ≥1.5°F shift from previous run (data-driven: 88/8655 = 1% trigger rate)
- [ ] Fast-path: HRRR update → Redis → `hrrr_update` event → signal in <15s
- [ ] Pauses during main forecast collector cycle (good practice, not rate limit driven)
- [ ] Graceful fallback: if fast-path fails, normal collector catches it
- [ ] Logged: detection, delta, trigger/skip, latency

### Chunks:
- [ ] Chunk 1: HRRR watcher class (time-aware polling, delta detection)
- [ ] Chunk 2: Fast-path Redis write + `hrrr_update` event bus trigger
- [ ] Chunk 3: Signal engine `hrrr_update` handler (priority processing)
- [ ] Chunk 4: Collector coordination (pause during main cycle)
- [ ] Chunk 5: Observability + rate limit monitoring
- [ ] Chunk 6: Regression test + latency verification

### Risks & Mitigations:
| Risk | Severity | Mitigation |
|------|----------|------------|
| ~~429 rate limits from stacking with collector~~ | ~~HIGH~~ → **LOW** (API key) | Professional tier unlimited. Still pause during collector for clean architecture. |
| Signal churn from minor HRRR shifts | MEDIUM | Delta ≥1.5°F threshold. 88/8655 = 1% trigger rate (data-validated). |
| Over-trading US cities | LOW | Budget caps + dedup already constrain. HRRR only adds faster trigger. |
| Open-Meteo API downtime during HRRR window | LOW | Graceful fallback to normal collector cycle. Log warning. |
| HRRR publication timing varies (not always HH:45) | MEDIUM | Wide window HH:30-55 (25 min). |

### Data-Driven Decisions:
- Threshold 1.5°F: 88 triggers / 8,655 updates = 1% (selective, not noisy)
- Window HH:30-55: covers Open-Meteo HRRR publication timing with margin
- 20s polling: 33 req/min during window (smart polling, not wasteful)
- US only: HRRR covers 11 cities

E2e tests: pending
Docs updated: no

---

## Story 3: #67 Running Max D-0 Signal Feature
Status: pending — prerequisites must be verified first

As the signal engine, I want D-0 predictions to incorporate the observed running max temperature so that afternoon signals use real observations instead of stale morning forecasts.

**This is the highest-impact model improvement**: D-0 ROI is 1.1% vs D-1 36.8%. The 2.4-hour edge window (where we know the temperature but the market still prices the forecast) is the biggest untapped opportunity.

Acceptance criteria:
- [ ] Prerequisites checklist all verified (see below)
- [ ] Blend function: `weighted_prediction(ols_pred, posterior, alpha)` — alpha-weighted
- [ ] alpha < 0.3 (morning): 90% forecast / 10% observation
- [ ] alpha 0.3-0.7 (midday): 60% forecast / 40% observation
- [ ] alpha > 0.7 (afternoon): 20% forecast / 80% observation
- [ ] `running_max_change` trigger fires every 2 min on METAR update
- [ ] Signal engine re-evaluates D-0 buckets on running_max_change trigger
- [ ] Alpha-gated sizing: alpha > 0.7 → 1.5x Kelly, alpha < 0.3 → 0.5x
- [ ] Edge cases handled: alpha=0, METAR gap >30 min, no observations yet
- [ ] D-1 signals unchanged (running max only applies to D-0)

### Prerequisites (verify before building):
- [ ] live_tracker computes running_max for all 35 cities (not just original 25)
- [ ] METAR data freshness: all 35 stations reporting every 2 min
- [ ] alpha computation correct for international timezones (peak hour varies)
- [ ] Historical simulation: blend on 5 US cities for last 7 days, compare P&L
- [ ] Blend function edge cases defined (alpha=0, METAR gap, running_max=0)
- [ ] Signal engine can accept `running_max_change` trigger type
- [ ] live_tracker output format matches signal engine expectations
- [ ] XGB feature pipeline can accept 36th feature (#69a prep)

### Chunks:
- [ ] Chunk 1: Verify all 8 prerequisites
- [ ] Chunk 2: Build blend function `weighted_prediction(ols_pred, posterior, alpha)`
- [ ] Chunk 3: Add `running_max_change` trigger to signal engine
- [ ] Chunk 4: Wire live_tracker → signal engine for D-0 blend
- [ ] Chunk 5: Alpha-gated sizing multiplier
- [ ] Chunk 6: Edge case handling + observability logging
- [ ] Chunk 7: Regression test + historical simulation comparison

### Risks & Mitigations:
| Risk | Severity | Mitigation |
|------|----------|------------|
| Overfitting to running max when alpha low (morning) | MEDIUM | Alpha gate: only blend when alpha > 0.5. Below that, forecast-only. |
| METAR data gaps (station down, delayed feed) | MEDIUM | Staleness check: skip running max blend if last METAR > 30 min old. |
| Over-trading afternoon churn (2 min signal cycle) | LOW | Signal dedup requires 5% market move. Budget caps constrain. |
| Running max wrong for international cities (peak hour varies) | MEDIUM | alpha computation uses city-specific peak hour from config.CITIES[city]["tz"]. |
| Blend function math error (wrong bucket probabilities) | HIGH | Unit test blend at multiple alpha values. Compare against known posteriors. |
| D-1 signals accidentally affected | LOW | Lead-hour check: blend only when lead_hours < 12. D-1 path unchanged. |

E2e tests: pending
Docs updated: no

---

## Story 4: #69a XGB Running Max Feature
Status: pending — depends on #67

As the XGB model, I want running_max as a training feature so that XGB discovers nonlinear temperature→bucket relationships via tree splits.

**Piggybacks on #67**: Once running max is wired into the signal engine, adding it to XGB is one feature column + retrain.

Acceptance criteria:
- [ ] `running_max` added as 36th XGB feature
- [ ] Training data includes running_max from METAR (historical, aligned to resolution time)
- [ ] Walk-forward validation: compare MAE with vs without running_max
- [ ] Retrain all 3 regions (global, US, INTL)
- [ ] V2 model_server loads new model without errors
- [ ] Feature importance shows running_max contribution

### Chunks:
- [ ] Chunk 1: Add running_max to XGB training data pipeline
- [ ] Chunk 2: Verify no future leakage (only use running_max from BEFORE resolution)
- [ ] Chunk 3: Walk-forward validation (MAE comparison)
- [ ] Chunk 4: Retrain all 3 regions + hot-reload

### Risks & Mitigations:
| Risk | Severity | Mitigation |
|------|----------|------------|
| Future leakage (running_max from after resolution in training) | HIGH | Only use running_max from BEFORE resolution time. Walk-forward validates. |
| Overfit with 36 features on 9K samples | MEDIUM | Monitor walk-forward MAE. Drop feature if MAE worsens. |
| Feature not available for D-1 (no observations yet) | LOW | Feature is NaN for D-1 → XGB handles missing values natively via tree splits. |
| CQR recalibration needed after adding feature | LOW | CQR runs after retrain in trainer loop. |

E2e tests: pending
Docs updated: no

---

## Story 5: Ensemble API — Empirical Bucket Probabilities
Status: backlog — not building now, refine when ready

As the prediction engine, I want empirical bucket probabilities from 122 ensemble members (51 ECMWF + 31 GFS + 40 ICON) so that bucket probability estimates are data-driven instead of parametric assumptions.

**Why this matters**: Currently we compute P(bucket) from a normal distribution centered on OLS/XGB point prediction with fixed residual_std. Ensemble members give us 122 independent temperature predictions → count how many land in each bucket → empirical probability. No distributional assumption needed.

**Benefits both OLS and XGB equally** — replaces the probability calculation, not the model.

### Models to fetch:
| Model | Members | Coverage | Updates |
|-------|---------|----------|---------|
| ifs_025 (ECMWF) | 51 | Global | 4×/day |
| gfs_ensemble_025 (GFS) | 31 | Global | 4×/day |
| icon_seamless_eps (ICON) | 40 | Global | 2×/day |

### Request budget:
- 1,050 requests/day (10 fetches × 105 requests)
- 31,500/month — 0.6% of 5M Professional limit
- Fetch only on model update times, not every poll cycle

### Risks & Mitigations:
| Risk | Severity | Mitigation |
|------|----------|------------|
| 122 members still underdispersive (not enough spread) | LOW | More members > fewer. Compare calibration vs current parametric. |
| Different models have different biases | MEDIUM | Debias each model's members separately before counting. |
| Adds 1,050 req/day to API usage | LOW | 0.6% of monthly budget. Negligible. |
| Ensemble data stale between updates (6-12h) | LOW | Same staleness as current single-model forecasts. Not worse. |

### Chunks (to be refined):
- [ ] Chunk 1: Ensemble collector fetching 3 models × 35 cities (daily variables)
- [ ] Chunk 2: Parse individual member temperatures from API response
- [ ] Chunk 3: Per-member debiasing (apply rolling bias correction per model)
- [ ] Chunk 4: Empirical bucket probability computation (count members per bucket)
- [ ] Chunk 5: Wire into signal engine as alternative to parametric P(bucket)
- [ ] Chunk 6: A/B comparison: empirical vs parametric on resolved positions
- [ ] Chunk 7: If better, replace parametric as primary

E2e tests: pending
Docs updated: no

---

## Post-API Key: New Data Opportunities

With Open-Meteo Professional, we now have access to data that could improve models WITHOUT overfitting risk:

### Safe to Add (improves signal quality, not feature count):

| Data | What It Does | Overfitting Risk | Why Safe |
|------|-------------|-----------------|----------|
| **Ensemble members (51 ECMWF)** | Replace parametric bucket probs with empirical counts | ZERO | Not a feature — replaces the probability calculation method. 15/51 members in bucket → 29% prob. More accurate than normal distribution assumption. |
| **Previous Model Runs** | Compare current vs prior run for delta detection | ZERO | Not a feature — operational tool for #68 HRRR fast detection and #69c forecast stability. |
| **15-minutely HRRR** | Sub-hourly model-predicted temperature at forecast location | LOW | Supplements METAR for #67 running max. Same information, different source. Not a new feature dimension — just fresher data. |

### Avoid Adding (high overfit risk):

| Data | Why Avoid |
|------|-----------|
| Soil moisture, soil temperature | Weak predictor of daily high. Correlated with precipitation we already have. |
| Pressure level data (19 levels) | 19 × 7 variables = 133 new features. Way too many for 9K samples. |
| Cloud cover (low/mid/high) | Correlated with radiation we already collect. Redundant. |
| Visibility, fog | Not relevant to temperature max prediction. |
| Dew point, humidity | Weakly correlated with high temp. Already captured implicitly by NWP models. |

### The Rule: Add data that changes HOW we compute, not WHAT we feed the model.

- Ensemble members → better probability math (not a feature)
- Previous runs → faster detection (not a feature)
- 15-min HRRR → fresher observations (not a new feature)
- Running max → ONE feature that's demonstrably the most informative (#67)

Everything else is noise that increases overfit risk without proportional benefit.
