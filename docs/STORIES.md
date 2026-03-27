# Phase: #70 Daily XGB Retrain + #68 Faster HRRR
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

Acceptance criteria:
- [ ] HRRR polling: 20s interval during HH:30-55 window, silent otherwise
- [ ] Only polls 11 US cities with HRRR coverage
- [ ] Delta threshold: ≥1.5°F shift from previous run (data-driven: 88/8655 = 1% trigger rate)
- [ ] Fast-path: HRRR update → Redis → `hrrr_update` event → signal in <15s
- [ ] Pauses during main forecast collector cycle (avoid stacking 429s)
- [ ] Rate limit safe: 33 req/min max during window, 0 outside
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
| 429 rate limits from stacking with collector | HIGH | Pause HRRR poll during main collector cycle. 20s interval (not 10s). |
| Signal churn from minor HRRR shifts | MEDIUM | Delta ≥1.5°F threshold. 88/8655 = 1% trigger rate (data-validated). |
| Over-trading US cities | LOW | Budget caps + dedup already constrain. HRRR only adds faster trigger. |
| Open-Meteo API downtime during HRRR window | LOW | Graceful fallback to normal collector cycle. Log warning. |
| HRRR publication timing varies (not always HH:45) | MEDIUM | Wide window HH:30-55 (25 min). May miss very early/late publications. |

### Data-Driven Decisions:
- Threshold 1.5°F: 88 triggers / 8,655 updates = 1% (selective, not noisy)
- Window HH:30-55: covers Open-Meteo HRRR publication timing with margin
- 20s polling: 33 req/min = sustainable alongside main collector
- US only: HRRR covers 11 cities (NYC, Chicago, Dallas, Miami, Atlanta, Seattle, Austin, Denver, Houston, LA, SF)

E2e tests: pending
Docs updated: no
