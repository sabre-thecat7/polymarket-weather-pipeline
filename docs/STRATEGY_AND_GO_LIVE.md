# Strategy & Go-Live Playbook

> Last updated: 2026-04-19

---

## PF 1.5 Plan — 7 Pillars (quant-approved 2026-04-12)

Full plan: `~/.claude/plans/gleaming-hugging-ripple.md`

| Pillar | What | Status | Date |
|---|---|---|---|
| P1 | **Correct NO execution** (running max guard) | SHADOW | Apr 12 |
| P2 | **Preserve YES convexity** (hold to binary) | Live (no change) | — |
| P3 | **NO sizing overlay** (XGB + calibration + drawdown) | **DONE** | Apr 12 |
| P4 | **Portfolio risk control** (drawdown throttle + 25% city cap) | **DONE** | Apr 12 |
| P5 | **Alpha decay** (model D-1 edge lifecycle) | TODO (~Apr 22) | — |
| P6 | **Shadow governance** (all kills need 10+ dates) | COLLECTING | ~Apr 22 |
| P7 | **Joint replay** (bankroll-aware validation) | **DONE** (PF 1.40 boundary) | Apr 12 |

### Running Max Guard (P1 — frozen spec)

- Exceedance model: P(WU_max in bucket | running_max, hour, city)
- Trigger: exit_ev > hold_ev + 0.030 margin
- Scope: NO positions >= 60c entry, after city-specific guard_start_hour (floor 12h)
- Side-aware liquidation: NO = 1 - yes_best_ask (executable, from WebSocket)
- Backtest: +$330 delta, b/c 3.91, 67% active-date stability
- Shadow until OOS clears 70% active-date gate
- Next: Apr 19 (7d shadow data) → OOS validation → if passes, build fitted XGB feature + guard exit

### Sizing Overlay (P3)

- Calibration confidence: isotonic N → 1.0/0.75/0.50
- XGB overlay (NO only): <5% → 1.1x, 5-10% → 0.85x (from current-cycle shadow, not DB)
- Drawdown throttle: 5%→0.8x, 10%→0.5x, 15%→0.25x
- All composited into single multiplier on every signal
- Sigma removed from sizing Apr 17 (H20) — stays in probability generation only.

### Key Data-Driven Findings (Apr 11 analysis)

- XGB <5% on NO = PF 1.78 (263 trades) — the one clear XGB signal
- Agreement/disagreement multiplier REJECTED (both PF 1.18)
- XGB for YES selection REJECTED (all bins profitable, disagree has higher PF)
- Strategy G routing adds nothing (XGB-INTL PF 1.17 ≈ OLS-INTL PF 1.18)
- D-1 is the engine (+$2,762, 97% of P&L). D-0 tactical. D-2 dead.
- US YES -EV at every lead (PF 0.10 D-0, PF 0.88 D-1)
- NO 80-85c worst tier (PF 0.84). NO 60-70c also dead (PF 0.97)
- D-1 NO 8-10% edge is sweet spot (PF 1.42). D-1 NO 10-15% edge LOSING (PF 0.82)
- Joint replay: PF 1.40, without-top-10 -$553 (lotto-dependent until guard validates)

---

## Current Strategy (Strategy J + Hold-to-Binary)

| Component | Setting | Status |
|---|---|---|
| Model | OLS primary (US+INTL). XGB for INTL cities. | Live |
| Sigma calibration | Brier-optimal per (city, lead, source). OLS 57, XGB 28 calibrated (53% of signals use non-default multiplier). | **Live (Apr 8)** |
| Isotonic calibration | OLS=74, XGB=59. Per-side (NO/YES/pooled) enabled. | Live |
| Edge filters | MAX_EDGE=0.15 (sizing), HARD_REJECT=0.50, YES_CAP=0.20 | **Live (Apr 8)** |
| Exit strategy | **YES lotto trailing TP live (3x/15%/75%), NO hold-to-binary** (`TP_EXECUTE_SELLS=true`, Apr 17) | Live |
| TP shadow | ExitMonitor tracks activations/peaks, logs shadow events | Collecting |
| Price resolution | Close winners at >=97% market price | Live |
| SL | **REMOVED** — destroys value on binary markets | Removed |
| CQR | **DROPPED** — zero effect in backtest (2.5% flagged) | Removed |
| D-0 US | **KILLED** (Gate 1, PF 0.48 raw). Shadow collecting. | Shadow |
| D-0 INTL | Noon-gated only | Live |
| D-1 | Primary trading lead | Live |
| D-2 | **Shadow only** (enabled 2026-04-06, PF 1.71 backtest) | Shadow |
| H2P cap | 36h trading, 60h D-2 shadow | Live |
| Budget | 80% portfolio cap, $5K dry / $2.5K live bankroll, compounding | Live |
| DB | 3-tier split: trading.db / weather.db / market_ts.db | Live |
| Parallel dry OMS | Shadow simulation for all 44 cities alongside live 10. Same signal filters, same risk gate. | **Live (Apr 9)** |
| OPS observability | ops_metrics (15min), ops_alerts (threshold alerting), pnl_daily snapshots. macOS + Telegram notifications. | **Live (Apr 9)** |
| Order revalidation | TTL (6h live/12h dry), D-0 3pm cutoff, edge <3% cancel. 15-min cycle. | **Live (Apr 9)** |
| Live cities | Singapore 14%, Jakarta 12%, Taipei 12%, Sao Paulo 11%, Chongqing 10%, Seoul 10%, Chengdu 9%, Shenzhen 8%, Ankara 7%, Istanbul 7% (10 cities, Apr 17) at the $2.5K live bankroll | Verified Apr 17 |

### Live Execution Rules

| Rule | Config |
|------|--------|
| All live orders are limit-only | Maker-first `select_algo()` routing via `PassiveLimit`, `LimitWithEscalation`, or `IcebergOrder`; no taker path |
| YES: accept fills <=15% above signal | Limit price = signal x 1.15 |
| NO: accept fills <=5% above signal | Limit price = signal x 1.05 |
| Trail best_bid, not mid | `trail_peak` source change |
| TP sell via LimitWithEscalation | TP exit routing |
| Log BBO history | WebSocket -> SQLite |

### What Survives Live Slippage

| Segment | Survives? |
|---------|-----------|
| YES lotto (<10c) | YES |
| YES core (10-50c) | Breakeven (need data) |
| NO cheap (<30c) | YES (with TP) |
| NO mid (30-60c) | Thin |
| NO expensive (>60c) | NO |

### D-0 / D-1 Budget Split

| Control | US | INTL |
|---|---|---|
| D-0 budget | 10% (killed) | 20% |
| D-1 budget | 90% | 80% |
| D-0 position cap | 150 | 150 |
| D-1 position cap | 200 | 200 |

D-1 generates 97% of P&L. US D-0 killed (PF 0.48). INTL D-0 noon-gated only.

## Apr 15 Live City / Sizing Review (Story 11)

Evidence window:
- Post-epoch only: `market_date >= 2026-04-07`
- Sources: `trading.db.v2_positions` (resolved dry/live positions) plus `trading.db.pnl_daily`
- Sample used: 555 resolved dry positions across 36 cities, 60 resolved live positions across the current live 10
- `pnl_daily` shows realized post-epoch rows are D-1 only, so this review is not being distorted by D-0 or D-2 noise

### Current live 10 review

| City | Dry trades | Dry PF | Dry P&L | Live trades | Live P&L | Dry side split (YES / NO) | Avg cost basis | Decision |
|---|---:|---:|---:|---:|---:|---|---:|---|
| NYC | 20 | 0.15 | -$171.06 | 7 | -$23.62 | -$103.82 / -$67.24 | $15.05 | Remove from live; NYC = kill-live / shadow-only |
| Dallas | 10 | 0.08 | -$107.84 | 1 | -$18.01 | -$87.41 / -$20.43 | $14.42 | Remove from live; Dallas = T4 / shadow-only |
| Toronto | 17 | 0.38 | -$103.69 | 4 | -$5.20 | -$58.15 / -$45.54 | $23.51 | Remove / defer |
| Istanbul | 32 | 4.90 | +$625.29 | 13 | -$3.23 | +$568.01 / +$57.28 | $18.45 | Keep core |
| Taipei | 26 | 4.79 | +$1,107.84 | 10 | +$11.52 | +$1,106.91 / +$0.93 | $24.30 | Keep core |
| Warsaw | 11 | 1.31 | +$15.37 | 9 | -$4.76 | $0.00 / +$15.37 | $25.86 | Watchlist only |
| Shanghai | 20 | 0.66 | -$50.47 | 4 | -$9.26 | -$50.98 / +$0.51 | $26.27 | Remove / defer |
| Wuhan | 29 | 1.44 | +$110.21 | 5 | +$7.38 | +$113.42 / -$3.21 | $20.32 | Keep standard |
| Hong Kong | 23 | 0.81 | -$33.40 | 6 | +$1.04 | +$8.35 / -$41.75 | $18.34 | Defer / shadow |
| Mexico City | 6 | 0.39 | -$33.70 | 1 | -$0.08 | -$10.45 / -$23.25 | $16.28 | Remove / defer |

Findings:
- The current live 10 dry cohort is still positive at +$1,358.55 with PF 1.84, but Taipei plus Istanbul contribute 128% of that P&L; the other eight current live cities sum to -$374.58.
- The current live 10 actual live cohort is negative at -$44.22 with PF 0.71, so the problem is not just bankroll size. The existing equal-weight city set is still spending live capital on clear laggards.
- The current live 10 dry side mix is extremely asymmetric: YES = +$1,485.88, NO = -$127.33. That points to city selection and side mix as the main issue, not a broad post-epoch collapse.
- P6a regional scoring is still pending, but the city evidence already says the next live book should be INTL-heavy. No US city clears the live bar today.

### Candidate adds from the current dry book

| City | Dry trades | Dry PF | Dry P&L | Dry side split (YES / NO) | Avg cost basis | Decision |
|---|---:|---:|---:|---|---:|---|
| Shenzhen | 26 | 4.20 | +$453.91 | +$457.36 / -$3.45 | $15.67 | Add core |
| Singapore | 22 | 3.15 | +$233.62 | +$159.82 / +$73.80 | $20.52 | Add standard |
| Sao Paulo | 22 | 2.30 | +$96.79 | $0.00 / +$96.79 | $23.08 | Add small |
| Ankara | 21 | 1.78 | +$61.19 | $0.00 / +$61.19 | $24.32 | Add small |
| Seoul | 20 | 1.36 | +$15.43 | $0.00 / +$15.43 | $14.93 | Add small; lowest-confidence slot |

Dallas / NYC posture:
- Dallas: move to T4 / shadow-only for the scale-up window. Post-epoch dry PF is 0.08 on 10 resolved trades and both sides lose.
- NYC: remove from live and treat as kill-from-live / shadow-only until new post-epoch evidence arrives. Post-epoch dry PF is 0.15 on 20 resolved trades and live results are also negative.

Recommended next live set for the bankroll step after backups are fixed:
- Core 15% each: Taipei, Istanbul, Shenzhen
- Standard 12.5% each: Singapore, Wuhan
- Small 10% each: Sao Paulo, Ankara, Seoul
- Watchlist only: Chongqing, Chicago, Warsaw
- Remove / defer from live: NYC, Dallas, Toronto, Shanghai, Hong Kong, Mexico City

Sizing guardrails:
- Retire equal-weight live sizing while post-epoch PF dispersion remains this wide.
- No city above 15% of live bankroll before the Apr 22 review.
- No city with post-epoch dry PF < 1.0 gets live capital in the next set.
- Proposed live 8 dry cohort: 111 trades, +$860.94, PF 2.93, with NO +$243.76 and YES +$617.18. The next step is concentration into current winners, not a bankroll increase on the existing 10-city equal-weight book.

Follow-through status:
- `v2/config.py` now carries this reviewed 8-city weighted default on disk.
- Apr 15 launchd restart rolled the live PID cleanly and activated the reviewed 8-city weighted set at the current $1K bankroll.

## Apr 15 Backup Scope + Restore Drill (Story 12)

### Current verified scope

| Tier | Current size | Freshness need | Current protection | Cadence / retention | Integrity verify | Status |
|---|---:|---|---|---|---|---|
| `trading.db` | 225 MB | Must be freshest | `scripts.db_maintenance --all` now backs it up on disk and the same backup path was verified manually on Apr 15 | Daily 02:00 ET, 3 daily + 2 weekly configured | `PRAGMA integrity_check` on copied DB before gzip | Verified Apr 15 |
| `weather.db` | 7.5 GB | Can tolerate slight staleness | `scripts.db_maintenance --all` now backs it up on disk and the same backup path was verified manually on Apr 15 | Daily 02:00 ET, 3 daily + 2 weekly configured | `PRAGMA integrity_check` on copied DB before gzip | Verified Apr 15 |
| `market_ts.db` | 26 GB | Can lag modestly | `com.polymarket.maintenance` already backs it up and the same code path was re-verified on Apr 15 alongside trading/weather | Daily 02:00 ET, 3 daily + 2 weekly | `PRAGMA integrity_check` before gzip | Verified Apr 15 |

Evidence:
- `com.polymarket.maintenance.plist` runs `scripts.db_maintenance --all` daily at 02:00 ET.
- `scripts/db_maintenance.py` now backs up `trading.db`, `weather.db`, and `market_ts.db`, with retention applied per tier family so trading/weather files are not deleted as date duplicates of market backups.
- `data/backups/` is on the same disk as the live DBs and currently holds one current `market_ts_*.db.gz` plus legacy `weather_trading_*.db.gz` artifacts. Those legacy monolith files are not a split-tier restore standard for `trading.db` or `weather.db`.
- Manual `python -m scripts.db_maintenance --backup` on Apr 15 produced verified `trading_2026-04-15.db.gz`, `weather_2026-04-15.db.gz`, and `market_ts_2026-04-15.db.gz`, and retention deleted one old market-family backup.
- Focused regression for the follow-through code passed: `tests/test_db_maintenance.py tests/test_v2_config.py --override-ini addopts=''` -> 8 passed.

### Restore drill (manual path; tiered backups verified Apr 15)

1. Freeze writers before touching either DB.
  Stop `com.polymarket.maintenance`, stop `com.polymarket.dashboard`, and close any manual `scheduler.py` / `v2_watchdog.py` / notebook sessions that may still have DB handles open.
2. Verify no live writers remain.

```sh
launchctl list | grep com.polymarket
lsof data/trading.db data/weather.db
```

3. If the DB still opens, capture emergency snapshots before any restore attempt.

```sh
ts=$(date +%Y-%m-%d_%H%M%S)
sqlite3 data/trading.db ".backup 'data/backups/trading_manual_${ts}.db'"
sqlite3 data/weather.db ".backup 'data/backups/weather_manual_${ts}.db'"
```

4. Move the suspect files aside instead of overwriting them in place.

```sh
mv data/weather.db "data/weather.db.corrupted.${ts}"
mv data/trading.db "data/trading.db.corrupted.${ts}"
```

5. Restore `weather.db` first, then restore `trading.db` last from the freshest validated snapshot.
  `weather.db` can tolerate modest staleness; `trading.db` cannot, so it should be the freshest file put back before restart.
6. Run integrity and table-presence checks before restarting anything.

```sh
sqlite3 data/weather.db "PRAGMA integrity_check;"
sqlite3 data/trading.db "PRAGMA integrity_check;"
sqlite3 data/trading.db "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('v2_orders','v2_positions','v2_fills','v2_signals','order_log','positions','exits','calibration_state','bucket_calibration_state','xgb_calibration_state','xgb_signal_log','backtest_results','spread_log','live_equity_log','redemption_log','data_quality_log');"
sqlite3 data/weather.db "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('nwp_forecasts','station_daily','station_obs_hourly','wu_daily','nws_daily','ensemble_forecasts','model_calibration');"
python -m scripts.health_check
```

Expected results:
- Both `PRAGMA integrity_check` calls return `ok`
- Trading table count = 16
- Weather table count = 7
- `scripts.health_check` returns GO for the V2 pipeline before services are restarted

7. Rollback notes:
- If either integrity check or table-count check fails, do not restart live services.
- Keep the failed restore copy plus the `.corrupted.*` file for forensics, then revert to the pre-restore manual snapshot.
- If only `weather.db` is damaged, restore `weather.db` alone and leave `trading.db` untouched.

Scale-up implication:
- Story 12 backup readiness is now green for the near-term scale-up gate: Apr 15 restart and verified tiered artifacts cleared the operational prerequisites from Stories 11 and 12.
- Same-disk-only storage remains a HIGH-severity resilience gap and should be addressed separately, but it is no longer the blocking item for the $2.5K gate.

### Trailing TP Coverage Gaps — CONFIRMED, IMPLEMENT 3x

V1 simulation (821 orders, 18 dates): TP 3x = +$74,716 vs Hold = +$19,573. TP 3x has zero downside (only triggers on positions that already ran 3x).

| Metric | HOLD | TP 3x |
|--------|------|-------|
| P&L | +$19,966 | +$77,850 |
| Profit Factor | 1.74 | 8.57 |
| Max Drawdown | $4,486 | $547 |
| Win Rate | 51.8% | 72.1% |
| Without top 5 trades | -$1,501 | +$41,569 |

Implementation status:
1. `yes_edge_5_10` was widened to `yes_edge_5_plus`, now live at 2.0x activation.
2. `yes_lotto_tail` was widened to `yes_lotto`, now live at 3.0x activation.
3. `no_mid` was added for NO 50-70¢ at 1.05x; `no_expensive` is now 70¢+ and remains shadow/live-disabled.
4. Tracked TP sells are INTL-only for `yes_lotto`, `yes_edge_5_plus`, and `no_mid`; US TP remains shadow-only.

### Entry Timing Gates (live)

| Gate | Threshold | Effect |
|---|---|---|
| h2p > 36 | Block | Eliminates -$9.5/trade zone |
| INTL h2p < 6 | Block | Eliminates near-peak INTL |
| Avoid hours ET | 11, 15, 17, 23 | Blocks PF < 1.0 hours |

Sweet spot: 30-36h H2P = +$54.6/trade avg.

---

## Auto-Tier Rules (AT2)

Weekly evaluation (Sunday). 30-day rolling window. Demotions auto-applied; promotions require human confirmation.

### Thresholds

| Tier | Allocation | PF | WR | Resolved Trades |
|------|-----------|-----|-----|-----------------|
| T1 | 8% | >=2.0 | >=70% | >=40 |
| T2 | 5% | >=1.5 | >=65% | >=25 |
| T3 | 3% | >=1.0 | >=55% | >=15 |
| T4 | 2% | <1.0 | -- | <15 or new |
| Kill | 0% | <0.5 | -- | >=20, at T4 for >=1 week |

### Rules
- **Demote**: 1 bad week -> drop one tier. PF <0.3 with 20+ trades -> emergency skip to T4.
- **Promote**: 2 consecutive passing weeks -> suggested (human confirms).
- **Kill**: PF <0.5 after 20+ trades at T4 -> disable trading, keep collecting signals.
- **Reinstate from kill**: 30 days positive shadow signal data (paper PF >=1.0, WR >=55%) -> reinstate at T4.
- **New city**: Starts T4. Needs 30 days data before promotion eligibility.

### Weekly Checklist (every Sunday)
1. Run `python -m scripts.auto_tier --dry-run` -- review suggested changes
2. Confirm or reject pending promotions
3. Verify kills have correct P&L data before accepting
4. Check `tier_audit_log` entries
5. Monitor reinstated cities for 2 weeks after reinstatement

---

## Road to PF 1.50+ (updated 2026-04-10)

**Current reality (1,687 resolved positions):**
- Overall: PF 1.13, +$896
- NO expensive (60-80¢): **PF 0.92, -$218** — below breakeven (need 77.8% WR, have 76.3%)
- NO mid (30-60¢): **PF 1.78, +$314** — real edge, 13pp above breakeven
- YES lotto (<10¢): **PF 1.33, +$697** — real edge, 2.5pp above breakeven
- Top 10 trades = 242% of total P&L. Without top 10: **-$1,276**

**Root cause:** US MAE = 3.2°F (hit correct 2°F bucket 36%). INTL MAE = 1.2°C (hit 1°C bucket 53%).
The model misses the right bucket majority of the time. NO expensive bets on wrong buckets lose big.

**Exit strategy simulation (2,712 positions):** Running max guard is the only strategy
that beats hold (+$1,184 vs +$498). Convergence TP destroys value at every threshold.
Alpha decay is -EV. YES lottos: hold is correct.

### Step 1: Kill -EV Segments (immediate, biggest impact)

Data shows NO 60-80¢ is PF 0.92 (-$226 on 760 trades). Below breakeven WR by 1.4pp.
NO very expensive (>80¢) is PF 1.01 — razor thin. US cities with MAE >3°F are -EV.

| Segment | PF | Action | Expected Impact |
|---------|-----|--------|-----------------|
| NO 60-80¢ | 0.92 | **KILL** — below breakeven | Remove -$226 drag |
| NO >80¢ where city MAE > 1 bucket | 1.01 | **KILL** — no edge | Remove breakeven churn |
| US: Atlanta (4.8°F), LA (7.2°F), Miami (3.7°F) | <1.0 | **KILL** — model can't predict | Remove -EV cities |
| US: Chicago (3.4°F) | ~1.0 | **REDUCE** to NO mid only | Keep where edge exists |

**Keep:** NO mid 30-60¢ (PF 1.78), YES lotto (PF 1.33), YES core 10-50¢ (PF 1.14).

### Step 2: MAE-Gated Entry (per-city quality filter)

Only trade in cities where model accuracy supports the bet:

| Gate | Threshold | Effect |
|------|-----------|--------|
| NO entry | City MAE < 1 bucket width | US: only Dallas (0.5°F). INTL: ~20 cities |
| YES entry | No MAE gate (lotto economics don't require bucket accuracy) | All cities |
| Per-city rolling MAE | Track 7-day rolling, auto-disable if MAE > 1.5 buckets | Dynamic quality filter |

### Step 3: Running Max Position Guard (validated by simulation)

Backtest: +$1,184 vs hold +$498 (2.4x). PF 1.14 vs 1.04. Specifically saves expensive NO:
PF 1.01 → 1.59. Exit when observed temperature approaches bucket boundary.

| Component | Status |
|-----------|--------|
| Detection (HRRR invalidation) | Built — flags positions, doesn't exit |
| Running max from station obs | Built — generates signals, doesn't guard positions |
| Wire detection → ExitMonitor → sell | **TODO** |

### Step 4: XGB Backtest Analysis (COMPLETE — 38/38 cities, 20,783 predictions)

| Analysis | What it tells us | Status |
|----------|-----------------|--------|
| Brier score (raw/sigma/isotonic) | Is XGB calibration working? | TODO |
| XGB vs OLS Brier by city | Which model is better where? | TODO |
| Reliability diagram | Where is probability miscalibrated? | TODO |
| US vs INTL split | XGB US 47% HR = kill. INTL 97% = bucket width? | TODO |
| Per-city MAE from XGB | Does XGB improve accuracy over NWP ensemble? | TODO |
| XGB as NO-expensive filter | Block NO trades where XGB disagrees with OLS? | TODO |

### Step 5: Improve Model Accuracy (medium-term, path to PF 2.0)

US MAE 3.2°F is the core problem. Target: <2°F.

| Improvement | Expected Impact | Effort |
|-------------|----------------|--------|
| Add yesterday's actual temp as feature (persistence) | 0.3-0.5°F MAE reduction | Low |
| Per-city bias correction (7-day rolling residual) | 0.2-0.4°F | Low |
| Diurnal range predictor (marine cities) | LA/SF/Seattle specific | Medium |
| Fat-tailed distribution (t-dist instead of Gaussian) | Better tail bucket probs | Medium |
| Conditional sizing (bet more when recent MAE is low) | Concentrates capital in predictable regimes | Medium |

### Step 6: Scale Proven Segments

Only after Steps 1-3 establish PF >1.3 sustained:

| Segment | Current PF | Action |
|---------|-----------|--------|
| NO mid 30-60¢ | 1.78 | 2x allocation (best risk/reward) |
| YES lotto <10¢ | 1.33 | Keep current (lotto variance acceptable) |
| YES core 10-50¢ | 1.14 | Monitor — scale if PF >1.3 after calibration |

### Decision Rules

- **Kill segment**: PF < 1.0 AND WR below breakeven on 100+ trades
- **Kill city**: MAE > 1.5 bucket widths on 10+ resolved dates
- **Scale segment**: PF > 1.3 AND WR above breakeven by 5+pp on 50+ trades
- **XGB policy**: per Brier analysis — use where XGB Brier < OLS Brier
- **Running max**: build after Steps 1-2 remove -EV drag

### Timeline

| Date | Milestone |
|------|-----------|
| Apr 8 | Sigma + isotonic calibration deployed |
| Apr 9 | Live expanded to 10 cities ($1K), order revalidation, spread gate relaxed |
| **Apr 10** | **XGB backtest COMPLETE (38/38, 81.2% HR). Exit strategy sim done.** |
| Apr 11 | XGB Brier analysis + kill -EV segments (Step 1) |
| Apr 13 | Running max guard build (Step 3) |
| Apr 15 | MAE-gated entry live (Step 2) |
| Apr 22 | 14 days calibrated data → scale proven segments (Step 6) |
| Apr 13 | Original go-live decision date → may extend to Apr 22 if PF < 1.50 |
| Apr 15 | Most cities calibrated (30+ pairs) |
| Apr 22 | 14 days calibrated data → tier kill/scale decisions → target PF 1.50 |

---

## Calibrated Sizing Plan (post-Apr 22)

Once calibration reaches full coverage (~44 cities × 2 leads), edge estimates become
trustworthy and sizing can be made proportional to confidence.

**Calibration architecture (two models, same pipeline):**
Both OLS and XGB produce a Gaussian posterior (μ, σ) → Bayesian conjugate with ERA5 →
sigma-scaled → bucket probs via norm.cdf → isotonic calibration. The only difference is
how the initial (μ, σ) is derived:
- **OLS**: regression coefficients → posterior mean + std directly
- **XGB**: quantile regression → q50 as mean, (q90-q10)/2.56 as std → same Bayesian update
Both use sigma multiplier (Layer 1) + isotonic (Layer 2). Same code path after conversion.

### Phase 1: Full Calibration Coverage (~Apr 22)

**Prerequisite:** Every city×lead pair has sigma multiplier + isotonic mapping (N≥30 samples).

| Change | From | To | Rationale |
|--------|------|----|-----------|
| Kelly fraction | 0.50 (half) | **0.67 (two-thirds)** | Calibrated edge ≈ true edge, less shrinkage needed |
| MIN_EDGE | 3% | **2%** | Calibrated 2% is real signal; uncalibrated 3% might be noise |
| Uncalibrated cities | Same sizing | **Stay at half-Kelly** | Don't upsize what we can't trust |

### Phase 2: Confidence-Weighted Sizing

Replace static tier system with calibration-sample-based sizing multiplier.
Tiers are a blunt proxy for "how much do we trust this city's model."
Calibration sample count is the direct measure.

```python
def calibration_size_mult(city, lead_hours):
    n_sigma = sigma_calibrator.sample_count(city, lead_hours)
    n_iso = isotonic_calibrator.sample_count(city, lead_hours)
    n = min(n_sigma, n_iso)
    if n >= 50: return 1.0    # Full confidence
    if n >= 30: return 0.75   # Moderate confidence
    return 0.50               # Low confidence (half-Kelly)
```

This replaces CITY_ALLOCATIONS tier weighting for sizing. Cities earn their allocation
through calibration quality, not manual tier assignment.

### Phase 3: Dynamic Kelly (Posterior-Width Scaling)

Both OLS and XGB produce a Gaussian posterior (μ, σ) after Bayesian conjugate update
with ERA5. Sigma multiplier directly measures posterior uncertainty per city×lead:
- σ_mult < 0.8 → model is confident → narrow posterior → size up
- σ_mult = 1.0 → default uncertainty
- σ_mult > 1.2 → model is uncertain → wide posterior → size down

```python
def dynamic_kelly(our_prob, mkt_prob, sigma_mult):
    base_kelly = kelly_fraction(our_prob, mkt_prob)
    confidence = min(1.0, 1.0 / max(sigma_mult, 0.5))
    return base_kelly * 0.67 * confidence
```

Same formula for both models — the sigma multiplier is already fitted separately
per (city, lead, source=ols/xgb). OLS has 57 calibrations, XGB has 28.

If isotonic correction moves probability >5% from raw (either model), the correction
itself adds uncertainty — apply a small discount (0.9x).

### What This Looks Like in Practice

```
UNCALIBRATED (current)               FULLY CALIBRATED (target)
Model P(bucket) = 0.35               Model P(bucket) = 0.35
σ mult = 1.0 (default)               σ mult = 0.82 (fitted, confident)
Isotonic = passthrough                Isotonic: 0.35 → 0.41
Edge = 0.35 - 0.30 = 5%              Edge = 0.41 - 0.30 = 11%
Kelly = half(5%) = small              Kelly = 2/3(11%) × 1.22 = larger
Position: $3-5                        Position: $8-12
```

### Decision Gates

- **Move to Phase 1** when ≥80% of city×lead pairs have N≥30 (check Apr 22)
- **Move to Phase 2** when Phase 1 has 7+ days of live data confirming PF ≥ 1.3
- **Move to Phase 3** when Phase 2 has 14+ days confirming Sharpe improvement
- **Abort any phase** if PF drops below 1.0 for 5 consecutive days

---

## NO Grind Exit Strategies (reducing lotto dependency)

Current P&L is 92% concentrated in top 5 lotto trades. The NO grind (76% WR, PF 1.23)
is fragile — one forecast shift wipes 3 winners. Goal: make grind self-sustaining
by managing positions actively instead of holding to binary resolution.

### Problem: Information Asymmetry Decay

```
D-1 evening:  Our edge is real — 10+ NWP models before market prices them in
D-0 morning:  Market catches up (everyone sees new GFS/ECMWF)
D-0 afternoon: HRRR + obs dominate — our D-1 model is STALE
Resolution:    Binary — 33% ROI if right, -100% if wrong on expensive NO
```

We enter with informational edge but HOLD past the point where the edge exists.

### Strategy A: Position Revalidation (forecast-triggered exit)

Extend order revalidation to filled positions. Every signal cycle, for each open
NO position, re-run model with latest forecasts. Exit when model's P(bucket) crosses
the threshold — not when price moves, when our OWN MODEL changes its mind.

**Key insight from review:** the forecast moving TOWARD our bucket doesn't mean exit.
33°C forecast is still a 34°C NO winner. Exit only when model's P(our bucket) > market
implied probability (edge flipped).

**Infrastructure exists:** revalidation loop (15 min) + model_server + Redis forecasts.
Extend from orders to positions.

**Status:** Detection exists (HRRR invalidation flags positions), exit does NOT.
Wire HRRR flag → ExitMonitor → sell.

### Strategy B: Convergence Take-Profit (NO ≥60¢ only)

Capture model-to-market convergence instead of waiting for binary resolution.

```
Entry:  NO at 75¢, model fair = 82¢ → edge = 7¢
TP:     Sell when market reaches 80-82¢ → capture 5-7¢ (6-9% ROI)
vs Hold: +25¢ at 76% WR, -75¢ at 24% WR → same EV but 3x worse Sharpe
```

Lower expected value per trade but much higher Sharpe (lower variance, shallower
drawdowns, compounding works better). Only for expensive NO — lottos must hold.

### Strategy C: Running Max Position Guard

Use intraday station observations as real-time position management:

```
For open NO on bucket [X, X+2]°F:
  If running_max > X - 2°F → reduce 50% (temp approaching)
  If running_max > X       → exit remaining (temp in our bucket)
```

**Infrastructure exists:** station_obs_hourly + running max in Redis.
Currently only generates new signals, does not guard existing positions.

### Strategy D: Alpha Decay Partial Exit

Size down existing positions as alpha decays on known NWP update schedule:

```
D-1 entry (24h+ to peak):    hold 100%
D-0 morning (6-12h to peak): sell 25% of expensive NO
D-0 afternoon (0-6h to peak): sell another 25%
Past peak:                     hold remaining 50% to resolution
```

### Strategy E: Spread Positioning

Buy YES adjacent + NO target simultaneously. Caps downside vs naked NO.
Requires multi-leg order management — highest complexity, build last.

### Priority and Dependencies

```
Strategy A (position reval)  → needs: extend revalidation loop to positions
Strategy B (convergence TP)  → needs: NO-specific TP params in ExitMonitor
Strategy C (running max)     → needs: wire obs → position guard in ExitMonitor
Strategy D (alpha decay)     → needs: time-based partial exit in ExitMonitor
Strategy E (spreads)         → needs: multi-leg order mgmt (new subsystem)
```

All of A-D route through ExitMonitor. Build A first (highest impact, infra exists),
then B (config change), then C+D together.

### Minimum Order Size Fix (immediate)

Spread reduction (0.25x on thin markets) shrinks orders below Polymarket's 5-share
minimum → rejected. Fix: exempt YES lottos (<10¢) from spread reduction (we're
providing liquidity, not crossing), and set $5 floor on all orders.

---

## Pending Strategy Items

### Slippage-Aware Algo Routing

Route by book slippage FIRST, then by execution strategy:
```
slippage <=2%  -> AggressiveTaker    (spread is tight, pay it)
slippage 2-4%  -> LimitWithEscalation (try mid, escalate if needed)
slippage 4-10% -> PassiveLimit        (post at target, wait for fill)
slippage >10%  -> SKIP                (no liquidity, edge is illusory)
```

Status: Collecting data.

### Regional XGB Split

US regional clearly better (+2-11% HR improvement). INTL flat. `train_cities` parameter already added. Wire into weekly retrain: produce XGB-US + XGB-INTL separately.

### Contrarian Conviction Signal

When models disagree (all OLS=YES vs XGB=NO), boost primary model 1.5x. OLS wins 54% of US disagreements (PF 14.61), XGB wins 52% of INTL (PF 7.69). Waiting on regional XGB split.

### Edge Filter Calibration (DEPLOYED 2026-04-08)

Data-driven edge filters based on 1,539 V2 + 1,764 V1 resolved trades:

| Filter | Value | Evidence |
|--------|-------|----------|
| MAX_EDGE (sizing) | 0.15 | PF 1.47 (vs 1.43 at 0.10), 3x P&L. 10-15% is highest-PF bucket. |
| HARD_REJECT_EDGE | 0.50 | 50%+ edge: V1 17% WR, PF 0.11. Model malfunction, not real edge. |
| MAX_EDGE_YES | 0.20 | YES >20%: 82 trades, 17% WR, -$225. Model overconfident on tail buckets. |

NO side has no cap below 50% — high-edge NO signals are noisy but genuinely profitable (correctly identifies overpriced tail events). The 40-50% NO bucket earned +$9.9K in V1 (PF 14.51), though not reproducible at V2 sizing.

### Bucket Probability Calibration (DEPLOYED 2026-04-08)

**What**: Two-layer calibration that fixes bucket probabilities so they match actual bucket hit rates.

**Why**: The OLS and XGB models optimize sigma for temperature RMSE (point estimate accuracy), then convert to bucket probabilities via `norm.cdf`. But we don't get paid for accurate temperature predictions — we get paid for correct bucket bets. The RMSE-calibrated sigma produces 15% systematic NO overconfidence (p<0.0001, n=2,234 V1+V2): model says 95% NO → actual 82% NO. This inflates Kelly sizing 3x on overconfident positions.

**How we arrived here**: Statistical analysis of 2,234 NO + 977 YES combined V1+V2 positions showed every NO confidence bin (60-100%) had actual win rate 11-16% below model prediction. Root cause traced to `norm.cdf(hi, mean, post_std) - norm.cdf(lo, mean, post_std)` in both `bayesian_temp.py:1454` and `xgboost_temp.py:886` — same code path, both models affected.

**Layer 1 — Brier-Optimal Sigma** (`SigmaCalibrator`):
Per-(city, lead, source) multiplier on `post_std` that minimizes Brier score on bucket outcomes.
Applied after Bayesian conjugate update, before `norm.cdf`.

| Finding | Detail |
|---------|--------|
| OLS improvement | 10.9% avg Brier reduction, 24/25 city-leads need correction |
| XGB improvement | 17.0% avg Brier reduction, 17/18 city-leads need correction |
| Not a flat haircut | Some cities need narrower (0.7x: Toronto, Chicago), others wider (2.0x: Taipei, Warsaw) |
| Coverage | 25/44 cities calibrated (need 30 signal-bucket pairs per city-lead; rest auto-populate via 6h trainer) |

**Layer 2 — Per-Bucket Isotonic Regression** (`BucketCalibrator`):
Maps raw bucket probs → calibrated probs via monotonic isotonic regression. Captures residual miscalibration a single multiplier can't fix. Now supports per-side calibration (NO/YES/pooled).

**P&L impact** (historical simulation):
- Overall PF: 1.30 → 1.31 (+0.02). NO PF: 1.20 → 1.26 (+0.06). YES PF: 1.37 → 1.36 (-0.02).
- 74 signals filtered (fake edge from overconfident sigma). Net P&L flat — same money, less risk.
- Real P&L improvement comes from Phase 3 tier decisions (scale grinds, kill dead zones) using calibrated data.

**Monitoring**: Dashboard section "Calibration — Sigma & Tier PF" shows multiplier distribution and tier PF with Wilson 95% CI vs breakeven.

### Conformal / CQR

Shadow mode since 2026-03-24. OLS conformal width predicts WR (tight <1.5 = 81.3% WR vs wide 6+ = 73.2%). CQR medium band (0.5-1.0 adj) = 80.6% WR, +$419 P&L. CQR tight band overconfident (-$71). Conformal useless for lottos. Need 10+ resolved shadow dates (target Apr 6). Promotion steps: trade filter -> Kelly sizing by width -> CQR medium-band filter -> per-city conformal for top cities.

### Seasonal Bias Correction

- **Adaptive bias window (Option A)**: DEPLOYED. 7d/21d adaptive replaces fixed 14d.
- **Equinox feature for XGB (Option B)**: KEPT. Replaces `day_of_year` with hemisphere-aware `days_since_equinox`.
- **Equinox feature for OLS**: DEFERRED. Coefficient ~0 with 100-day single-season data. Revisit June 2026 with 6+ months coverage.

### #67 Running Max + #68 HRRR Watcher

BUILT, COLLECTING DATA. Running max is NOT a signal generator for US (US D-0 killed). Primary role: position management (trailing TP monitors real-time temp). HRRR: zero resolved trades yet, still collecting shadow signals.

---

## Market Making (Dry-Run Active Since 2026-04-07)

Hybrid informed MM -- quote idle buckets for spread capture, lean quotes on edge buckets.
- Architecture: standalone module, no dependency on signal engine or models
- Data: BBO history collecting (2.8M rows, 44 cities), WebSocket feed live
- Revenue: $45-226/day estimated (moderate-aggressive)
- Risk: bounded by binary resolution ($1 max loss per share)
- Phase 1: passive symmetric quotes on idle buckets (no model needed)
- Phase 2: leaned quotes using model fair value (optional model input)
- See: `docs/MARKET_MAKING_DESIGN.md` for full design
- **MM dry-run active**: 44 cities, $2,000 bankroll, separate MMOrderManager + mm_positions table. Results will supplement the Apr 13 go-live decision.

---

## Rejected Strategies

| Strategy | Why Rejected |
|---|---|
| Stop-loss (any %) | 5.5M snapshots: SL 30% = -$23K vs hold +$51K. Binary markets dip through SL before resolving. Deep SL (80%) also failed in practice: 77% of triggers would have been winners. |
| TP on Strategy G trade mix | Hold +$56K vs TP +$51K on lead-filtered Strategy G. TP slightly hurts this specific NO-side grind mix. Trailing TP kept for the 3 low-WR segments. |
| Agreement-as-confidence | PF 1.0 on agreements -- no edge |
| Only trade agreements | P&L drops 90% ($13K -> $1.4K) |
| Skip disagreements | PF drops from 1.80 to 1.07 |
| Kill OLS D-0 (US) | 7-date artifact. 16-date data: PF 3.01, +$11K. Profitable. |

---

## Go-Live Gates

### Current State (updated 2026-04-09)

| Component | Status |
|-----------|--------|
| **LIVE TRADING** | **ACTIVE** — $500, 5 grind cities, 3 open positions |
| Signal quality | PROVEN (2x random, 44 cities, OLS+XGB) |
| Edge filters | DEPLOYED (HARD_REJECT 50%, YES cap 20%, sizing 15%) |
| Sigma calibration | LIVE (29/44 cities, Brier -10.9% OLS, -17.0% XGB) |
| Execution | GTC limit only (AggressiveTaker removed), PassiveLimit 30min timeout |
| Trailing TP | YES lotto TP live (3x/15%/75%), NO hold-to-binary (Apr 17) |
| BBO history | ANALYZED (3M+ rows, avg spread 5.1c) |
| Dry-run P&L | 194 closed, +$863, PF 1.85 (post-epoch Apr 7+) |
| Live fills | 3 positions (Taipei 31°C, Taipei 32°C, Istanbul 8°C) |
| Audit | 5 rounds, 64 findings, ALL fixed, zero deferred |
| Health check | /api/live-health — 21 checks, 6 layers, GO status |
| Redemption | NegRiskAdapter fixed, $736 claimed, auto-redeem tested |
| Reconciliation | Startup CLOB sync + `reconcile_live --fix` script |
| MM | DISABLED (not viable) |
| XGB backtest | 26/38 cities (~Apr 10 finish) |

### Live Grind Cities (selected by NO-side PF ≥ 1.5, n ≥ 20)

| City | Region | NO PF | NO WR | NO n |
|------|--------|-------|-------|------|
| NYC | US | 3.50 | 73% | 59 |
| Dallas | US | 7.07 | 76% | 66 |
| Warsaw | EU | 1.97 | 78% | 54 |
| Taipei | Asia | 1.46 | 82% | 73 |
| Istanbul | ME | 13.84 | 93% | 29 |

Equal-weight 20% allocation. $100/city, $12.50/signal.

### Scaling Roadmap

| Date | Milestone | Bankroll | Cities |
|------|-----------|----------|--------|
| Apr 9 (now) | Live launch, 3 fills confirmed | $500 | 5 grind |
| Apr 13 | 6+ resolved dates, PF check | $500 | 5 |
| Apr 22 | Tier decisions (14d calibrated data) | $2,000 | 10 T1 |
| May | Full scale | $5,000+ | 20+ (exclude losers) |

### Operational Checklist (daily)

1. `curl localhost:8070/api/live-health?mode=live` — all checks GO
2. `python -m scripts.reconcile_live` — positions in sync (run --fix if mismatches)
3. Check dashboard LIVE tab — open positions, P&L, fills
4. After restart: reconcile_live --fix (fills may be lost mid-flight)
5. Monitor logs: `grep "Live order\|ACKED\|FILLED\|fill_monitor" logs/v2_error.log | tail -20`

### Known Limitations

- Fills can be lost during restart if fire-and-forget didn't persist clob_order_id
- Workaround: `reconcile_live --fix` after every restart
- TP sell orders now tracked via H2 (order_action/source_position_id/exit_reason in v2_orders, Apr 17)
- Weather markets are thin — passive limits may not fill (30min timeout then cancel)

**Risk flag**: Expensive NO segment: 78% WR but only 3.2% ROI, PF 1.14. High win rate masks thin edge — fees and slippage could flip this negative live.

### Gate 1: Data Validation -- PASSED (2026-04-01)

Statistically validated. Cuts deployed in code:

| Cut | Trades | P&L Saved | p-value |
|-----|--------|-----------|---------|
| US D-0 (all signals) | 94 | +$154 | 0.017 |
| yes_edge_5_10 | 18 | +$157 | 0.003 |
| London/Miami/LA | 76 | +$314 | <0.0001 |

Watch list (not statistically significant): no_expensive <10% edge (neutral, p=0.978), yes_edge_5_plus (neutral, p=0.944), Europe D-0 (too few trades).

After cuts: 621 trades, PF 2.32, +$1,821. Rest excluding top 10: +$418 (vs -$12 before).

### Gate 2: Execution Quality (April 6)

| # | Check | Pass Criteria |
|---|-------|---------------|
| 12 | Post-fix slippage | Post-fix < 15% avg |
| 13 | YES limit fills | > 50% filling at signal |
| 14 | BBO spread analysis | 7 days data analyzed |
| 15 | Realistic P&L positive | > $0 for 7-day post-fix window |
| 16 | TP exit at bid | TP P&L still positive at actual best_bid |
| 17 | ExitMonitor SPREAD_GUARD | ExitMonitor does >0 checks/day |

Also on April 6: CQR promotion decision, BBO backtest (AdaptiveLimit fill simulation on 7 days data), HRRR validation, no_expensive fee impact.

### Gate 3: Live Infrastructure (April 7)

| # | Check | Pass Criteria |
|---|-------|---------------|
| 18 | Stale order cleanup on restart | Implemented and tested |
| 19 | WebSocket user channel (#36) | Nice-to-have (can poll initially) |
| 14 | Redemption working | 60 pending positions redeemed |
| 15 | CITY_ALLOCATIONS sum = 1.00 | Sum within 0.01 of 1.00 |
| 16 | Live bankroll config | $500 starting, 5 cities set and tested |

---

## Go-Live Checklist

### Phase 2: Live Pilot ($500, 5 Cities, April 7-17)

**Config:**

| Setting | Value |
|---------|-------|
| Bankroll | $500 |
| Cities | NYC, Dallas, Hong Kong, Shanghai, Toronto |
| MAX_EXPOSURE | 80% ($400 deployed) |
| D-0/D-1 split | 30/70 |
| Execution | PassiveLimit all orders (YES 15%, NO 5% tolerance) |
| TP | Trail best_bid, sell via LimitWithEscalation |
| Per-city budget | $80 (20% each, 5-city live allocation) |
| Leads | D-1 only for US (Dallas). D-0+D-1 for INTL. |
| Edge | 10%+ for no_expensive, 3% for others |
| Auto-tier | Active (Sunday evaluation) |
| Dry-run | Continues on all 44 cities in parallel |

**Success Criteria (10 days):**

| Metric | Target | Kill Threshold |
|--------|--------|---------------|
| Fill rate | > 60% of signals fill | < 30% |
| Slippage | < 10% avg | > 20% |
| P&L | Positive (any amount) | < -$100 |
| TP exits | >= 1 successful live TP sell | 0 after 10 days |
| Reconciliation | DB matches Polymarket Data API | > $5 discrepancy |
| No orphan orders | 0 ACKED orders without fills | Any |

**Daily Monitoring:**

| Time | Check |
|------|-------|
| 08:00 ET | WU resolved? Orders for today placing? |
| 12:00 ET | D-0 signals firing? HRRR watcher active? |
| 16:00 ET | TP activations? Running max updating? |
| 20:00 ET | Reconcile: DB positions vs Data API |
| 22:00 ET | D-1 orders for tomorrow placing? Budget check. |

### Lotto YES Fill Strategy (Phase 2)

| Rule | Rationale |
|------|-----------|
| PassiveLimit only | No market-taking on thin books |
| D-0 only | D-0 books have 5-10x more volume than D-1 |
| Volume gate > 5,000 shares | Skip illiquid buckets |
| Spread entry (3-5 small orders) | e.g., 5x50 shares across price levels |
| Accept 30-50% fill rate | Asymmetric payoff covers it |
| Max $5 per lotto order | Risk $5 to win $100 |

### Risk Management

| Risk | Mitigation |
|------|-----------|
| Slippage eats all profit | Limit-first execution (#75) |
| TP sells at bad price | Trail best_bid (#76), sell via limit (#77) |
| Model wrong / losing streak | Daily loss cap (20% of bankroll), per-city caps |
| Exchange down | Positions hold to binary resolution |
| Stale orders on restart | Cancel-all-open on V2 startup |
| Wrong resolution (WU API fails) | Fallback to METAR running max -> market price |
| Bug in live code | 13 audit rounds, 30 bugs fixed |

---

## Dry Run Validation Strategy (Apr 7 → Apr 13)

**Principle**: Validate one variable at a time. Don't mix D-0/D-2 enablement with
isotonic + hold-to-binary validation in the same window.

```
NOW → Apr 13 (go-live decision):
  D-1: TRADE (dry run)    ← validate isotonic + hold-to-binary
  D-0: SHADOW (collect)   ← signals log to v2_signals, no orders
  D-2: SHADOW (collect)   ← signals log to v2_signals, no orders

Apr 13 analysis:
  1. Evaluate D-1 dry run P&L (the clean signal)
     Target: PF > 1.5 sustained across 6+ resolved dates
  2. Simulate D-0 returns from shadow signals + actual WU resolutions
  3. Simulate D-2 returns from shadow signals + actual WU resolutions
  4. Decide: enable D-0/D-2 for live, or keep D-1 only

Post go-live expansion:
  Week 1: D-1 only ($5K, all cities)
  Week 2: Enable INTL D-0 if shadow validates (PF > 1.3)
  Week 3: Enable US D-0 if shadow validates (PF > 1.5)
  Week 4: Enable D-2 if shadow validates (PF > 1.3)
```

**D-0 backtest context** (OLS + Isotonic, Mar 2026+):
- D-0 ALL: 1,288 trades, PF 1.74, +$10,629 — looks strong with isotonic
- D-0 US: PF 1.82, +$3,225 — was PF 0.48 without isotonic (the kill decision)
- D-0 INTL: PF 1.71, +$7,404
- But: backtest ≠ live. Shadow data will confirm if isotonic edge holds in production.

**Why not enable D-0 now?** The dry run validates D-1 isotonic + hold-to-binary. Adding
D-0 mixes two variables. On Apr 13, we need a clean answer: "does isotonic + hold work?"
D-0 shadow data gives us the expansion answer without contaminating the primary validation.

---

## Timeline

### April 6 (Sunday) -- Final Gate + Live Shadow Deploy

1. Auto-tier first live Sunday run (confirm T1/T2 promotions)
2. Review 5 days of post-cut dry-run performance
3. BBO backtest -> run `scripts/backtest_adaptive_limit.py` on 7 days data
4. AdaptiveLimit decision: backtest shows >75% fill rate? -> build
5. Gate 2 decisions: CQR promotion, HRRR validation, no_expensive fee impact
6. DB maintenance: run archive, verify retention, VACUUM
7. Deploy V2 in live mode with `trade_enabled=False` for ALL cities
8. Verify: CLOB auth, wallet signing, WebSocket connection, API keys
9. Monitor for errors overnight -- if clean, proceed to Apr 7

### April 7 (Monday) -- Go Live ($500, 5 Cities)

**Morning (8 AM ET):**
1. Verify live shadow ran clean overnight
2. Flip `trade_enabled=True` for 5 live cities
3. First live signals fire for INTL D-0 (APAC afternoon) + all D-1

### Phase 3: Scale (April 17+)

| Step | Bankroll | Cities |
|------|----------|--------|
| Scale 1 | $2,000 | 10 cities |
| Scale 2 | $5,000 | 20 cities |
| Scale 3 | $10,000 | 44 cities |
| Kalshi | Split across 2 exchanges | Same-station cities only |

### Phase 4: Market Making (Dry-Run Active, Live TBD)

MM dry-run launched 2026-04-07 (44 cities, $2,000 bankroll). Post bid/ask on buckets where model agrees with market (earn spread). Take directional bets where model disagrees (earn edge). Maker rewards from Polymarket. See `docs/MARKET_MAKING_DESIGN.md` for full design.

### Ongoing Cadence

| Cadence | Action |
|---------|--------|
| Weekly (Sunday) | Auto-tier evaluation + confirm promotions |
| Weekly | Review ISSUE_D0_TIMING.md -- running max/HRRR data |
| Apr 13 | CQR promotion, conformal sizing backtest |
| Apr 17 | Scale decision ($2K, 10 cities) + Kalshi K1/K2 |
| Apr 27 | MM Wave 4 live ($500 separate bankroll) |

---

## V2 launchd Deployment Note

The V2 process raises its own FD soft limit to 4096 at startup via
`resource.setrlimit()`. However, if the launchd plist sets an explicit
`SoftResourceLimits` → `NumberOfFiles` below 4096, the hard limit may
also be capped. To be safe, add this to `com.polymarket.v2.plist`:

```xml
<key>SoftResourceLimits</key>
<dict>
    <key>NumberOfFiles</key>
    <integer>4096</integer>
</dict>
```

Without this, the default macOS launchd soft limit is 256, which the
SQLite connection churn can exhaust in ~30 minutes under load.

---

## Kalshi Integration (Parallel Track)

| Item | Status |
|------|--------|
| API research | DONE (961-line design doc) |
| Station divergence study | DONE (NYC/Chicago need separate model) |
| NWS data collection | TODO (30-day lead time) |
| Same-station cities | Ready in 1-2 weeks (Miami, Atlanta, Seattle, Dallas) |
| NYC/Chicago on Kalshi | 6+ weeks (need NWS-trained model) |
| Cross-exchange arb | NOT VIABLE for divergent cities (52% bucket mismatch) |
