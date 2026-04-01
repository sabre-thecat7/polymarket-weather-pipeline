# Phase: AT2 — Auto-Tiering System
Mode: batch
Started: 2026-03-31
Last updated: 2026-03-31

---

## Story 1: Tier Overrides Table + Runtime Read
Status: done

As the signal engine, I want to read city tier from a `tier_overrides` DB table
at runtime so that tier changes take effect without code changes or restarts.

Acceptance criteria:
- [ ] `tier_overrides` table: (city PK, allocation, tier, reason, updated_at)
- [ ] `tier_audit_log` table: (id PK, city, old_tier, new_tier, old_alloc, new_alloc, pf, wr, trades, action, applied_at)
- [ ] `_get_city_tier()` reads tier_overrides first, falls back to config
- [ ] Allocation lookup checks tier_overrides (for budget calculations)
- [ ] Cache per signal cycle (not per signal)
- [ ] If tier_overrides empty/missing, behavior identical to current
- [ ] Error: DB read fails → log WARNING, fall back to config

### Chunks:
- [x] Chunk 1: Create tables in scripts/auto_tier.py (decoupled from OMS) — verified
- [x] Chunk 2: Modify _get_city_tier() + allocation with cached DB lookup — verified
- [x] Chunk 3: Unit test — 3 tests: fallback, DB override, unknown city — verified

---

## Story 2: Auto-Tier Evaluation Script
Status: done

As the operations team, I want a script that evaluates city performance and
applies/suggests tier changes so that capital allocation adapts to data.

Acceptance criteria:
- [ ] `scripts/auto_tier.py` computes 30-day rolling PF, WR, resolved trades
- [ ] Thresholds: T1 (PF≥2.0, WR≥70%, trades≥40), T2 (≥1.5, ≥65%, ≥25), T3 (≥1.0, ≥55%, ≥15), T4 (below)
- [ ] Kill: PF<0.5 AND trades≥20 AND at T4 ≥1 week
- [ ] Emergency demote: PF<0.3 AND trades≥20 → skip to T4
- [ ] Demotions auto-applied + logged to tier_audit_log
- [ ] Promotions: 2 consecutive qualifying weeks → action='suggested'
- [ ] CLI: table, --dry-run, --json
- [ ] Error: DB locked → log ERROR, exit 1

### Chunks:
- [x] Chunk 1: Metric computation (PF, WR, trades) — verified
- [x] Chunk 2: Threshold evaluation + demotion/promotion/kill logic — verified
- [x] Chunk 3: DB writes (tier_overrides upsert + audit log) — verified
- [x] Chunk 4: CLI (table, --dry-run, --json, --seed) — verified with real data
- [x] Chunk 5: 10 unit tests — edge cases, 2-week rule, kill, emergency demote — 16/16 passing

---

## Story 3: Wire into Sunday Trainer Loop
Status: done

As the V2 system, I want auto-tier to run every Sunday after XGB retrain.

Acceptance criteria:
- [ ] evaluate() called in trainer_loop after conformal calibration
- [ ] Sunday gate (reuse _XGB_RETRAIN_DAY)
- [ ] Demotions applied, promotions logged as pending
- [ ] Log: "Auto-tier: N demotions, N suggested, N kills"
- [ ] Non-fatal: exception → log, continue trainer loop

### Chunks:
- [x] Chunk 1: Add evaluate() call + Sunday gate (is_retrain_day) in trainer_loop — verified
- [x] Chunk 2: Non-fatal wrapper with log summary — verified

---

## Previous Phase (archived)

# Phase: Model Improvements (#70, #68, #67, #69a)
Mode: story
Started: 2026-03-27
Last updated: 2026-03-27 (post-merge)

---

## Story 1: #70 Daily XGB Retrain
Status: done

As the model trainer, I want XGB to retrain daily after WU data arrives so that the model adapts to seasonal bias within 24 hours instead of 7 days.

Built and audited 2026-03-27. Daily retrain (`_fit_xgb_daily`) runs Mon-Sat after 08:00 UTC when new WU data exists. Sunday full retrain unchanged. Committed to main.

---

## Story 2: #68 Faster HRRR Reaction
Status: done — built, audited (2 rounds, 8 bugs fixed), merged 2026-03-27

As the V2 execution layer, I want a dedicated HrrrWatcher that detects significant HRRR forecast shifts within 60 seconds so that D-0 US signals fire before the market reprices, and existing positions are re-evaluated when the forecast invalidates them.

### What
A dedicated `HrrrWatcher` asyncio coroutine — separate from the smart poller — that polls HRRR aggressively during expected publication windows, detects forecast shifts ≥1.5°F, publishes a priority `hrrr_update` event, and triggers both new signal generation and existing-position re-evaluation.

### Why
- **D-0 US is our weakest leg**: OLS D-0 ROI -22.1%, XGB D-0 US ROI -15.1%
- **HRRR is the most accurate US D-0 model**: 1.88°F MAE (tied #1 with GFS)
- **73% of HRRR shifts move TOWARD the actual** (+1.65°F avg error improvement) — when HRRR moves, it's corrective
- **Current latency is 6.5 min** (smart poller 5-min cadence + signal engine 300s debounce). Market reprices within minutes of HRRR publication. We lose the edge.
- **95.7% of shifts ≥1.5°F cross a bucket boundary** — almost every significant shift produces a tradeable signal change
- **~2 city-date events per day** — selective, not noisy
- **No INTL equivalent**: HRRR is CONUS-only. International D-0 edge comes from observations (#67), not forecast updates. This is the US-specific lever.

### How

**Architecture — dedicated watcher, not smart poller modification:**
```
HrrrWatcher (new asyncio task, supervised in v2/main.py)
    │
    ├── Sleeps until HH:35 each hour (within active window)
    ├── Polls Open-Meteo HRRR for 11 US cities every 20s until HH:55
    ├── Compares new high_f vs Redis cached `pm:hrrr:{city}:{date}`
    ├── If delta ≥ 1.5°F:
    │     ├── Write new value to Redis
    │     ├── Publish 'hrrr_update' event to event bus
    │     └── Log: city, date, old_val, new_val, delta, bucket_cross
    │
    Signal Engine (existing, receives 'hrrr_update')
    │     ├── 30s debounce (not 300s) for priority events
    │     ├── Re-evaluate ALL buckets for the city-date
    │     ├── Generate new signals if edge threshold met
    │     └── Re-evaluate existing positions (edge flip check)
    │
    └── Regular forecast collector continues as safety net (5-min cadence)
```

**Active window**: 12:00-23:00 UTC (08:00-19:00 ET)
- Captures morning HRRR shifts (highest shift rate: 9.2% during 12-24h before peak)
- Captures midday/afternoon updates (market still pricing morning forecast)
- Skips overnight (00-12 UTC) when shifts are mostly lead transitions

**Polling budget**: 20 min/hour × 3 polls/min × 11 cities = 660 req/hour during window. 11 hours active = 7,260 req/day. 0.15% of Professional monthly limit.

**Position re-evaluation on HRRR shift**: When `hrrr_update` fires, after signal generation:
1. Load open positions for the affected city-date
2. Re-compute model edge using updated forecast
3. If edge has **flipped sign** (was positive → now negative): flag as "HRRR-invalidated"
4. Route invalidated positions to ExitMonitor as re-evaluate event
5. ExitMonitor combines HRRR invalidation + market price movement to decide exit
6. Do NOT auto-close — 27% of HRRR shifts move away from actual. Use as input, not trigger.

### Benefits

| Benefit | Measurement | Expected impact |
|---------|-------------|-----------------|
| Faster D-0 US signals | Signal latency from HRRR shift | 6.5 min → <60s |
| Better D-0 US accuracy | HRRR shifts are 73% corrective | Model predictions improve +1.65°F on shift events |
| Protect open positions | Re-evaluate on forecast shift | Catch positions where edge has flipped before market does |
| Selective, not noisy | ~2 events/day across 11 cities | No over-trading risk |
| Zero INTL impact | US-only, separate code path | No regression risk to INTL performance |

### Acceptance criteria
- [ ] HrrrWatcher runs as supervised asyncio task in v2/main.py (auto-restart on crash)
- [ ] Polls 11 US cities every 20s during HH:35-55 window, 12:00-23:00 UTC
- [ ] Silent outside active window (no API calls)
- [ ] Delta detection: compares new high_f vs Redis cached value
- [ ] Threshold: ≥1.5°F triggers `hrrr_update` event (data-driven: 95.7% bucket crossing rate)
- [ ] Signal engine handles `hrrr_update` with 30s debounce (not 300s)
- [ ] Full bucket re-evaluation on `hrrr_update` (all buckets for city-date, not just crossed bucket)
- [ ] Existing-position re-evaluation: flag positions where edge has flipped sign
- [ ] HRRR-invalidated positions routed to ExitMonitor (not auto-closed)
- [ ] Regular forecast collector unchanged (safety net at 5-min cadence)
- [ ] Graceful fallback: if HrrrWatcher fails, normal collector cycle catches updates
- [ ] Error handling: no silent failures, WARNING log on every skip/failure, try/finally on connections
- [ ] Observability: log detection time, delta, bucket crossing, signal latency, position invalidation count
- [ ] Latency metric: time from HRRR detection to signal generation logged per event

### Data-Driven Decisions

| Decision | Data | Source |
|----------|------|--------|
| Delta threshold ≥1.5°F | 95.7% cross bucket boundary, 4.9% trigger rate (selective) | 12,827 consecutive HRRR pairs analyzed |
| Active window 12-23 UTC | Peak shift rates at 14 UTC (10 ET), 17 UTC (13 ET), 20 UTC (16 ET). Morning window (12-24h lead) has 9.2% shift rate. | Hour-by-hour shift analysis, excluding lead transitions |
| 20s polling interval | HRRR runs hourly, available ~HH:45. 20-min window captures publication with margin. | HRRR publication schedule |
| All 11 US cities | All configured, all trading, all have HRRR in nwp_models | config.py verification |
| Don't auto-close invalidated positions | 73% of shifts are corrective, 27% are not. Auto-close on 27% error rate = too many false exits. | 573 HRRR shifts matched against WU actuals |
| No INTL equivalent | ECMWF/GFS update 1.7x/city-date (vs HRRR ~22x). No mesoscale model for INTL. INTL edge comes from observations (#67). | Model update frequency analysis |
| 30s debounce for priority events | Current 300s debounce loses the speed advantage. 30s prevents duplicate processing while preserving <60s latency. | Latency budget: 20s poll + fingerprint + 30s debounce = ~50s worst case |

### Chunks
- [ ] Chunk 1: `HrrrWatcher` class — time-aware polling loop, Open-Meteo fetch, delta detection, Redis cache
- [ ] Chunk 2: Event bus integration — `hrrr_update` event type, priority flag, payload (city, date, delta, old/new values)
- [ ] Chunk 3: Signal engine priority routing — `hrrr_update` handler, 30s debounce, full bucket re-evaluation
- [ ] Chunk 4: Position re-evaluation — edge flip detection, ExitMonitor integration, HRRR-invalidation flag
- [ ] Chunk 5: Wire into v2/main.py — supervised task, auto-restart, config constants
- [ ] Chunk 6: Observability — latency metrics, shift log, position invalidation log, per-cycle stats
- [ ] Chunk 7: Regression test — verify signal engine still handles `forecast_sync` normally, HrrrWatcher graceful shutdown

### Risks & Mitigations

| Risk | Severity | Mitigation | Status |
|------|----------|------------|--------|
| HRRR shift is wrong (27% move away from actual) | MEDIUM | Don't auto-close positions. Use HRRR invalidation as input to ExitMonitor, not sole trigger. Edge flip + market price movement required for exit. | Mitigated |
| Signal churn from borderline shifts (1.5-1.6°F) | LOW | 95.7% bucket crossing at 1.5°F. Budget caps + OMS dedup constrain over-trading. | Mitigated |
| HrrrWatcher crashes / hangs | LOW | Supervised task with auto-restart (same pattern as ExitMonitor). Regular collector is safety net. | Mitigated |
| Open-Meteo API downtime during HRRR window | LOW | HrrrWatcher retries with backoff within the 20-min window. If entire window fails, normal collector catches next cycle. WARNING log. | Mitigated |
| Race condition: HrrrWatcher + forecast collector write same Redis key | MEDIUM | HrrrWatcher writes to dedicated `pm:hrrr:{city}:{date}` keys (not `pm:forecasts`). Delta computed against own cache. No collision with forecast collector. | Mitigated |
| Position re-evaluation finds false edge flips (market price moved, not model) | MEDIUM | Edge flip check uses the SAME market price as original signal. Only the model prediction changes. If edge sign flips purely from model update, it's a real invalidation. | Mitigated |
| Large HRRR shifts from lead transitions (D-1→D-0) near midnight | LOW | Only active 12-23 UTC. Filter: only trigger if fetch is for a valid_date that's D-0 (today's date in city timezone). | Mitigated |
| ExitMonitor not running (crashed / not wired) | MEDIUM | HRRR invalidation events still logged even if ExitMonitor is down. Lifecycle loop (60s fallback) picks up invalidated positions. | Mitigated |
| Polling 11 cities × 20s = serial latency if sequential | LOW | Fetch all 11 cities in parallel (asyncio.gather). Total fetch time ~2-3s, not 11 × 2s. | Mitigated |
| Spring/fall DST changes shift UTC-to-local mapping | LOW | Active window is UTC-based (12-23 UTC). US peak temp is always within this window regardless of DST. No timezone conversion needed in watcher. | Mitigated |

### Test Evaluation

| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---------------|-----------|------|----------|----------|--------|
| delta_detection() | Hours (wrong threshold = missed signals) | Missed trades | Rarely | UNIT TEST | Silent if threshold wrong |
| position_re_evaluation() | Hours (edge flip miscalculated) | Money (false exit) | Rarely | UNIT TEST | Wrong exit = lost money |
| time_window_logic() | Immediate (polls when shouldn't) | Wasted API calls | Rarely | MANUAL VERIFY | Visible in logs |
| event_bus_publish() | Immediate (signal engine doesn't fire) | No signal | Rarely | MANUAL VERIFY | Log confirms event |
| Redis cache read/write | Immediate (crash) | Visible error | Rarely | No test (log) | Crashes visibly |

E2e tests: pending
Docs updated: no

---

## Story 3: #67 Running Max D-0 Signal Feature
Status: done — built, audited (2 rounds), merged 2026-03-27

As the V2 signal engine, I want D-0 predictions to incorporate the observed running max temperature so that signals use real observations weighted by time-of-day, and existing positions are re-evaluated when the running max changes the bucket probability landscape.

### What

Enhance the existing intraday signal pipeline to blend NWP forecast predictions with METAR running max observations using a time-weighted alpha. The running max narrows the probability distribution: impossible buckets (below running max) get zeroed, the floor bucket (containing running max) gets elevated, and above-floor buckets get reduced — weighted by how close we are to peak temperature time.

This is NOT a new model. It upgrades the existing `narrow_posterior()` infrastructure (already built) from a V1 CLI tool to a fully-integrated V2 signal engine component with:
- Per-city METAR-WU bias correction
- Alpha-gated sizing (bet more when observations are more informative)
- Position re-evaluation when running max invalidates open positions
- Proper event-driven triggers (not 15-min polling)

### Why

**Highest-impact improvement on the roadmap. Applies to ALL 35 cities.**

- **D-0 is our weakest leg**: OLS D-0 ROI -22.1%, D-1 ROI +36.8%. D-0 drags the portfolio.
- **The edge window is real and measured**: Running max converges to within 2°F/1°C of actual by 13:00 local for most cities. After crossover, observations ARE the answer.
- **Market prices stale morning forecasts**: By afternoon, we know the high temp within 1-2°, but the market still prices the 06:00 UTC NWP forecast. The gap is exploitable.
- **D-0 entries before crossover are profitable**: Pre-13:00 local: 111 trades, 64% WR, +$48 P&L, +4.8% ROI. Post-13:00: 21 trades, 38% WR, -$25 P&L, -17% ROI. The edge is in ANTICIPATION, not confirmation — using the running max to narrow the distribution before the market does.
- **US + INTL**: HRRR (#68) only helps 11 US cities. Running max helps all 35 cities. This is the ONLY D-0 lever for 24 international cities.
- **Infrastructure 95% built**: `narrow_posterior()`, `get_decay_alpha()`, `pm:obs:{city}.max_so_far`, station events, intraday signal generation — all exist. The remaining work is bias correction, sizing, and proper wiring.

### How

**Architecture — builds on existing intraday infrastructure:**

```
Station Collector (every 15 min) + Sync Bridge (every 60s)
    │
    ├── Writes pm:obs:{city}.max_so_far to Redis (EXISTING)
    ├── Publishes station_sync event (EXISTING)
    │
    ▼
Signal Engine: _generate_intraday_signals() (EXISTING, enhanced)
    │
    ├── Read max_so_far from Redis (EXISTING)
    ├── Apply per-city METAR-WU bias correction (NEW)
    ├── Compute alpha via get_decay_alpha(hour_local, city) (EXISTING)
    ├── Call narrow_posterior(prior_probs, max_so_far, alpha) (EXISTING)
    ├── Apply alpha-gated sizing multiplier (NEW)
    │     alpha > 0.7 → 1.5x Kelly (high confidence, observations dominate)
    │     alpha 0.3-0.7 → 1.0x Kelly (blended zone)
    │     alpha < 0.3 → 0.5x Kelly (morning, forecast dominates)
    ├── Generate signals with narrowed probs (EXISTING)
    └── Re-evaluate existing positions (NEW)
          ├── Load open D-0 positions for city-date
          ├── Recompute edge with narrowed probs
          ├── If edge flipped sign → flag "obs-invalidated"
          └── Route to ExitMonitor (don't auto-close)
```

**Per-city METAR-WU bias correction** (applied to max_so_far before narrowing):

| City | METAR bias vs WU | Correction |
|------|-----------------|------------|
| NYC | +0.22°F warm | Subtract 0.2°F |
| Chicago | +0.42°F warm | Subtract 0.4°F |
| Dallas | +0.08°F warm | ~0 (negligible) |
| Miami | +0.26°F warm | Subtract 0.3°F |
| Seattle | +0.21°F warm | Subtract 0.2°F |
| London | -0.22°C cool | Add 0.2°C |
| Tokyo | +0.12°C warm | ~0 (negligible) |
| Hong Kong | -0.18°C cool | Add 0.2°C |
| Shanghai | -0.77°C cool | Add 0.8°C |
| Toronto | -0.26°C cool | Add 0.3°C |

Bias correction stored in config (per-city dict), updated monthly from `wu_daily` vs `station_obs_hourly`.

**Running max convergence crossover (data-driven, per-city):**

| City | 50% crossover | 14:00 local match | Peak hour |
|------|--------------|-------------------|-----------|
| NYC | 13:00 | 93% | 15:00 |
| Chicago | 13:00 | 64% | 17:00 |
| Dallas | 14:00 | 64% | 16:00 |
| Miami | 11:00 | 100% | 14:00 |
| Seattle | 13:00 | 86% | 16:00 |
| London | 12:00 | 100% | 14:00 |
| Tokyo | 15:00 | 43% | 16:00 |
| Hong Kong | 11:00 | 71% | 15:00 |
| Shanghai | 10:00 | 79% | 13:00 |
| Toronto | 10:00 | 79% | 16:00 |

**METAR reporting frequency gap:**
- US: 14-15 obs/hour (~4 min resolution). High-frequency.
- INTL: 2.5-2.7 obs/hour (~22 min resolution). Lower but sufficient for hourly alpha updates.

### Benefits

| Benefit | Measurement | Expected impact |
|---------|-------------|-----------------|
| Improve D-0 ROI | Currently -22.1% (OLS) | Positive ROI by narrowing distribution with real observations |
| Narrower prediction intervals | Bucket probs concentrated after crossover | Better edge computation → better sizing |
| Protect open positions | Re-evaluate when running max shifts | Catch positions where bucket becomes impossible |
| Cover all 35 cities | US + INTL, only D-0 improvement for 24 INTL cities | No model left behind |
| Alpha-gated sizing | Bigger bets when observations are strongest | Concentrate capital in high-confidence afternoon window |
| Bias-corrected observations | Per-city METAR-WU correction | Correct for Shanghai -0.77°C systematic bias |

### Acceptance criteria
- [ ] Per-city METAR-WU bias correction applied to max_so_far before narrowing
- [ ] `narrow_posterior()` called with bias-corrected running max on every station event
- [ ] Alpha computed via existing `get_decay_alpha(hour_local, city)` — city-specific peak hours
- [ ] Alpha-gated sizing: alpha > 0.7 → 1.5x, 0.3-0.7 → 1.0x, < 0.3 → 0.5x Kelly
- [ ] Intraday signals only fire when alpha ≥ 0.3 (morning: forecast-only, no observation blend)
- [ ] Full bucket re-evaluation on each station event (all buckets for city-date)
- [ ] Position re-evaluation: flag positions where narrowed edge has flipped sign
- [ ] Obs-invalidated positions routed to ExitMonitor (not auto-closed)
- [ ] D-1 signals completely unchanged (lead_hours >= 12 path untouched)
- [ ] METAR staleness check: skip narrowing if last obs > 30 min old
- [ ] Error handling: no silent failures, WARNING log on every skip/failure, try/finally on connections
- [ ] Observability: log alpha, bias-corrected max, narrowed vs prior probs, sizing multiplier, position invalidations
- [ ] Bias correction config: per-city dict in config, easy to update monthly
- [ ] Dual logging: every intraday signal logs both `narrowed_edge` and `original_edge` (without blend) for A/B comparison
- [ ] Late-day validation: after 7 days, `/edge-analysis` must compare narrowed vs original P&L by local hour (especially post-13:00)
- [ ] Kill switch: if narrowed signals produce worse ROI than original after 7 days, disable alpha-gated sizing via config flag

### Data-Driven Decisions

| Decision | Data | Source |
|----------|------|--------|
| Alpha ≥ 0.3 gate (no blend before ~10:00 local) | Pre-crossover running max is 0-21% within threshold. Blending adds noise, not signal. | Convergence analysis on 10 cities × 14 days |
| Alpha-gated sizing (1.5x at alpha > 0.7) | At 14:00 local: NYC 93%, Miami 100%, London 100% within threshold. High confidence → bigger bets. | Per-city convergence rates |
| Per-city bias correction | Shanghai METAR reads 0.77°C low vs WU. Chicago reads 0.42°F high. Uncorrected bias shifts bucket probabilities. | 30-day METAR max vs WU actual, 12 cities |
| Don't auto-close invalidated positions | Same reasoning as #68: observations aren't 100% (METAR MAE 0.3-1.3° per city). Use as input to ExitMonitor. | METAR-WU MAE per city |
| Entries before 13:00 are profitable, after are not | Pre-13:00: +4.8% ROI (111 trades). Post-13:00: -17% ROI (21 trades). Edge is in anticipation. | V2 D-0 closed positions by local_hour |
| Tokyo needs special handling (crossover 15:00, 43% at 14:00) | Tokyo NWP MAE is low, running max converges late. Alpha gate protects: low alpha → low sizing. | Per-city convergence + NWP accuracy data |
| US METAR ~4 min resolution, INTL ~22 min | US: 14-15 obs/hr. INTL: 2.5 obs/hr. INTL narrowing updates less frequently but alpha adjusts. | 7-day obs frequency analysis |

### Chunks
- [ ] Chunk 1: Per-city METAR-WU bias correction — config dict + `correct_metar_bias(city, max_so_far)` helper in utils.py
- [ ] Chunk 2: Enhance `_generate_intraday_signals()` — wire bias correction + alpha gate (skip when alpha < 0.3)
- [ ] Chunk 3: Alpha-gated sizing multiplier — modify signal size based on alpha band
- [ ] Chunk 4: Position re-evaluation on running_max change — edge flip detection, ExitMonitor integration
- [ ] Chunk 5: Observability — log alpha, bias-corrected max, sizing multiplier, narrowed probs, invalidation count
- [ ] Chunk 6: Unit tests — bias correction, alpha sizing bands, narrowing with bias, edge flip detection
- [ ] Chunk 7: Historical simulation — compare narrowed vs un-narrowed signals on last 14 days resolved positions

### Risks & Mitigations

| Risk | Severity | Mitigation | Status |
|------|----------|------------|--------|
| Observation blend in morning adds noise (alpha low) | MEDIUM | Hard gate: no blend when alpha < 0.3. Morning signals are forecast-only. | Mitigated |
| METAR data gaps (station down >30 min) | MEDIUM | Staleness check: skip narrowing if last obs > 30 min old. Log WARNING. Regular forecast signals continue. | Mitigated |
| METAR-WU systematic bias shifts bucket probs | HIGH | Per-city bias correction. Shanghai -0.77°C uncorrected would shift bucket by 1. Monthly recalibration. | Mitigated |
| Over-trading afternoon (observation updates every 4-22 min) | LOW | OMS dedup prevents re-entry. Budget caps constrain. Alpha-gated sizing concentrates, doesn't multiply. | Mitigated |
| Late-day entries are -EV (post-13:00: -17% ROI without blend) | MEDIUM | Ship enabled from day 1. Log both `narrowed_edge` and `original_edge` on every intraday signal. After 7 days, compare: did narrowed signals outperform original? If narrowed is worse, disable alpha-gated sizing (revert to 1.0x). The -17% is from stale forecasts — blend should improve it. Worst case: ~$25 additional loss over 7 days (same as current D-0 late-day run rate). Budget caps + OMS dedup bound the risk. Add to `/edge-analysis` review checklist. | Needs validation — 7-day review |
| Position re-evaluation false exits | MEDIUM | Don't auto-close. Route to ExitMonitor. Edge flip + market movement required. | Mitigated |
| Bias correction stale (seasonal drift) | LOW | Monthly recalibration from `wu_daily` vs `station_obs_hourly`. Log drift. | Mitigated |
| Tokyo: running max converges late (15:00, 43% at 14:00) | LOW | Alpha gate handles automatically. Low alpha → low sizing → small exposure. Tokyo is an honest "we don't know yet" until late afternoon. | Mitigated (by design) |
| `narrow_posterior()` math error on edge cases (alpha=0, max_so_far=0, empty priors) | HIGH | Unit test at 5+ alpha values × 3 running max scenarios × US + INTL cities. | Mitigated (test) |
| D-1 signals contaminated by observation logic | LOW | Lead-hours check: only narrow when lead_hours < 12. Separate code path. | Mitigated |
| INTL METAR lower frequency (22 min vs 4 min US) | LOW | Alpha naturally adjusts — at 22-min update intervals, alpha only changes ~3x per hour. Not a problem since we're smoothly weighting, not triggering on each update. | Accepted |

### Test Evaluation

| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---------------|-----------|------|----------|----------|--------|
| correct_metar_bias() | Days (wrong bucket probs) | Money (Shanghai -0.77°C = 1 bucket shift) | Monthly | UNIT TEST | Silent wrong bucket |
| alpha_sizing_multiplier() | Days (wrong size) | Money (oversized/undersized) | Rarely | UNIT TEST | Silent sizing error |
| narrow_posterior() + bias | Hours (wrong probs) | Money | Rarely | UNIT TEST | Already tested, add bias cases |
| edge_flip_detection() | Hours (missed invalidation) | Money (hold losing position) | Rarely | UNIT TEST | Silent if missed |
| staleness_check() | Immediate (skips narrowing) | Visible in log | Rarely | MANUAL VERIFY | Log shows skip reason |
| alpha_gate (< 0.3 skip) | Immediate | Visible in log | Rarely | MANUAL VERIFY | Log shows gate |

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
