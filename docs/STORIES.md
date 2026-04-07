# Phase: MM Engine v1 — Hybrid Informed Market Making
Mode: tight
Started: 2026-04-07
Last updated: 2026-04-07

Design doc: `docs/MARKET_MAKING_DESIGN.md`
Branch: `feat/mm-engine-v1`

---

## Story 1: MM Infrastructure (Schema + Config + Bankroll)
Status: done

As the MM engine, I want dedicated tables, config, and dynamic bankroll so that MM
operates independently from directional with its own state and capital tracking.

Acceptance criteria:
- [x] `mm_orders` table — state machine (quoting/sent/filled/cancelled/resolved)
- [x] `mm_positions` table — inventory per (city, bucket, side), links to mm_orders
- [x] `mm_quote_log` — audit trail: every post/amend/cancel/pull with reason + context
- [x] `mm_fill_log` — every fill with snapshot (fair_value, model_edge, bbo, metar_age, quote_mode)
- [x] `mm_pnl_daily` — daily rollup (spread_pnl, inventory_pnl, rebates, adverse_cost, fills, RT count)
- [x] `v2/mm_config.py` — all MM constants, inventory limits, spread params, risk thresholds
- [x] `v2/mm_bankroll.py` — effective_mm_bankroll(), compounding, separate from directional, $200 floor
- [x] Error: DB creation failures → ERROR log. Bankroll below floor → WARNING.

### Chunks:
- [x] 1a: Schema — 5 tables (mm_orders, mm_positions, mm_fill_log, mm_quote_log, mm_pnl_daily) + 11 indexes — verified
- [x] 1b: `v2/mm_config.py` — all constants, limits, fee structure, TOD schedule — verified
- [x] 1c: `v2/mm_bankroll.py` — effective_mm_bankroll(), compounding, floor, summary — 6/6 tests pass

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| schema creation | Immediate | Low | No test (manual) | Verified by import |
| mm_config values | Immediate | Low | No test | Constants, visible |
| effective_mm_bankroll() | Days | Money | UNIT TEST | Wrong bankroll = wrong sizing |

---

## Story 2: Analytics Engine (reusable across strategies)
Status: done

As any trading strategy (MM or directional), I want a reusable analytics engine so that
P&L decomposition, adverse selection, and fill quality are computed consistently.

Acceptance criteria:
- [x] `v2/analytics.py` — strategy-agnostic functions, operate on any fills/positions table
- [x] P&L decomposition: spread_pnl (RT), inventory_pnl (binary res), rebates, adverse_selection_cost
- [x] Adverse selection detector: flag fills within N min of info event (METAR, NWP revision)
- [x] Fill quality: fill_rate, rt_completion_rate, toxicity_score, avg_spread_captured
- [x] Model quality: calibration_curve(), lean_vs_symmetric(), edge_vs_outcome()
- [x] Timing: all metrics sliceable by hour (ET + local), city, tier (lotto/core/expensive), quote_mode
- [x] Daily rollup: compute_daily_rollup(strategy, date) → writes to strategy's pnl_daily table
- [x] Reusable: same functions work for MM, directional, or any future strategy
- [x] Error: missing data → partial result + WARNING (never crash analytics on gaps)

### Chunks:
- [x] 2a: `v2/analytics.py` — compute_pnl_decomposition(), detect_adverse_selection(), compute_fill_metrics() — 12 tests pass
- [x] 2b: calibration_curve(), lean_vs_symmetric(), edge_vs_outcome() — 3 tests pass
- [x] 2c: compute_daily_rollup() → writes/upserts to any strategy's pnl_daily — 2 tests pass
- [x] 2d: slice_by() — city/tier/hour/quote_mode dimensions — 3 tests pass

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| compute_pnl_decomposition() | Days | Money | UNIT TEST | Wrong P&L = wrong decisions |
| detect_adverse_selection() | Days | Money | UNIT TEST | Silent if broken = blind to picking |
| compute_fill_metrics() | Days | Medium | UNIT TEST | Fill rate drives go/no-go |
| calibration_curve() | Days | Medium | UNIT TEST | Wrong cal = wrong fair value |
| daily rollup | Hours | Low | No test (log) | Visible in dashboard |

---

## Story 3: MMOrderManager + Inventory
Status: done

As the MM engine, I want a separate order manager with inventory tracking so that
MM orders don't interfere with directional.

Acceptance criteria:
- [x] `v2/mm_oms.py` — MMOrderManager class, shares Exchange + RiskGate
- [x] State machine: quoting → sent → filled → resolved (+ cancelled, pulled)
- [x] Inventory: per-bucket $25 net, per-city $100 gross, portfolio = bankroll
- [x] Dedup: one active quote per (city, bucket, side)
- [x] `post_only=true` on all orders
- [x] On fill → write mm_fill_log with full context snapshot (for analytics)
- [x] Position resolver: reuse `v2/dry_resolver.py` with table param for mm_positions
- [x] Error: inventory breach → pull overweight side + WARNING. Exchange error → ERROR + retry once.

### Chunks:
- [x] 3a: `v2/mm_oms.py` — MMOrderManager, state machine, post_quote(), cancel_quote(), pull_all() — verified
- [x] 3b: InventoryTracker — net_per_bucket(), gross_per_city(), can_quote() with limit enforcement — 8 tests pass
- [x] 3c: on_fill() writes mm_positions + mm_fill_log with full context snapshot — 1 integration test pass
- [x] 3d: dry_resolver.py extended with positions_table/orders_table params — no regression, both paths work

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| inventory limits | Hours | Money | UNIT TEST | Silent breach = uncontrolled exposure |
| can_quote() | Hours | Money | UNIT TEST | Wrong → post when shouldn't |
| fill context snapshot | Days | Medium | UNIT TEST | Missing context = blind analytics |
| state transitions | Immediate | Low | No test (log) | Invalid transitions crash visibly |
| position resolver | Hours | Medium | No test (log) | Reusing proven code |

---

## Story 4: Informed Quote Engine
Status: done

As the MM engine, I want model-informed fair values and quote prices so that quotes
lean toward our prediction (the hybrid edge).

Acceptance criteria:
- [x] `v2/mm_engine.py` — QuoteEngine class
- [x] Reads isotonic-calibrated bucket_probs from ModelServer.predict()
- [x] Fair value = calibrated prob. Fallback: 70% cal + 30% market when isotonic <50 samples
- [x] Quote width: MAX(3c, spread * 0.65)
- [x] Size: quarter-Kelly, capped by inventory limits
- [x] Dir signal on same bucket → lean quotes in signal direction (no duplicate positions)
- [x] Time-of-day: 1x (00-10 local), 1.5x (10-14), 2x (14-17), 1x (17-24 for next day)
- [x] Each quote tagged with mode (symmetric/lean_mild/lean_strong) for analytics
- [x] Error: ModelServer down → market mid + WARNING. No bucket_probs → skip city + WARNING.

### Chunks:
- [x] 4a: `v2/mm_engine.py` — QuoteEngine + compute_fair_value/spread/size — 12 unit tests pass
- [x] 4b: Directional lean — on_directional_signal() shifts quotes, verified bid > neutral — 2 tests pass
- [x] 4c: TOD schedule + quote mode tagging (symmetric/lean_mild/lean_strong) — 4 tests pass

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| compute_fair_value() | Days | Money | UNIT TEST | Wrong FV = adverse selection |
| compute_spread() | Days | Money | UNIT TEST | Too tight = picked off |
| compute_size() | Days | Money | UNIT TEST | Wrong sizing = blow limits |
| time_of_day_multiplier() | Hours | Medium | UNIT TEST | Wrong schedule = exposed at peak |
| directional lean | Hours | Medium | No test (log) | Visible in quote_log mode |

---

## Story 5: Requote Loop + Adverse Selection Defense
Status: done

As the MM engine, I want an async requote loop with event-driven triggers so that
quotes stay fresh and pull on adverse selection events.

Acceptance criteria:
- [x] 30s base requote cycle across all 44 cities x quotable buckets
- [x] Event triggers: BBO >1c → requote, model reprice → requote, METAR alert → pull
- [x] METAR surprise >2F → pull city quotes 10 min
- [x] Price spike >5c/5min → widen 2x for 10 min cooldown
- [x] Daily loss -10% MM bankroll → circuit breaker, pull ALL, log ERROR
- [x] Wire into v2/main.py as peer task alongside signal_engine
- [x] Every pull logged to mm_quote_log with reason (feeds adverse selection analytics)
- [x] Error: WS disconnect → pull ALL + ERROR. Task crash → auto-restart (V2 supervision).

### Chunks:
- [x] 5a: `v2/mm_loop.py` — async MMLoop.run(), 30s cycle, all 44 cities — verified
- [x] 5b: Event listener — subscribes to station/forecast streams via EventBus — verified
- [x] 5c: METAR surprise pull (>2°F), price spike widening (>5c/5min), cooldown timers — 4 tests pass
- [x] 5d: Circuit breaker — daily loss -10% → pull_all — 2 tests pass
- [x] 5e: Wire into v2/main.py — completed as part of Story 6/7 integration

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| circuit_breaker() | Hours | Money | UNIT TEST | Must trigger reliably |
| metar_surprise_check() | Hours | Medium | UNIT TEST | Wrong threshold = false pulls |
| requote loop | Immediate | Low | No test (log) | Crashes visibly, auto-restart |

---

## Story 6: Dry-Run Fill Simulation
Status: done

As the MM engine in dry-run, I want to simulate fills from live BBO data so we can
validate fill rates and P&L before going live.

Acceptance criteria:
- [x] BBO crosses our quote level → simulate fill → create mm_positions entry
- [x] Fill written to mm_fill_log with full context (feeds analytics engine)
- [x] RT matching (FIFO) — both sides fill → book spread P&L
- [x] Single-side fills hold to binary resolution (reuse dry_resolver with mm_positions)
- [x] Rebate estimate per fill
- [x] All 44 cities active from day 1
- [x] EOD: analytics.compute_daily_rollup("mm") → mm_pnl_daily
- [x] Error: no BBO for city → skip + WARNING. Fill sim crash → catch + ERROR + continue.

### Chunks:
- [x] 6a: `v2/mm_dry_sim.py` — on_bbo_update() detects bid/ask crossing — 4 tests pass (bid, ask, no-cross, both)
- [x] 6b: match_round_trips() FIFO pairing + spread P&L + fill_log RT flags — 2 tests pass
- [x] 6c: daily_rollup() → analytics.compute_daily_rollup("mm") → mm_pnl_daily — 1 test pass
- [x] 6d: resolve_positions() delegates to dry_resolver with mm tables — 1 test pass

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| fill detection | Days | Money | UNIT TEST | Wrong fills = wrong everything |
| RT matching FIFO | Days | Money | UNIT TEST | Wrong P&L attribution |
| rebate calculation | Days | Medium | UNIT TEST | Wrong rebate = wrong P&L |
| daily rollup wiring | Immediate | Low | No test (log) | Visible in pnl_daily |

---

## Story 7: MM Dashboard
Status: done

As the operator, I want a separate MM dashboard so I can monitor kill/continue metrics
and make data-driven decisions after 7 days.

Acceptance criteria:
- [x] Separate FastAPI app (port 8071, dark theme)
- [x] Summary: Tier 1 kill metrics table (fill rate, RT%, adverse selection, daily P&L, lean vs symmetric)
- [x] P&L: decomposition chart (spread + inventory + rebates - adverse selection), daily + cumulative
- [x] Fills: by city, tier, hour, quote mode — all via analytics.py (reusable, not inline queries)
- [x] Inventory: current net per city/bucket, limit utilization
- [x] Model quality: calibration curve on MM fills, edge vs outcome
- [x] Error: DB read failure → "data unavailable" in UI + WARNING log.

### Chunks:
- [x] 7a: `mm_dashboard_api.py` — FastAPI + 9 endpoints, all 200 OK — verified
- [x] 7b: Summary page with Tier 1 kill metrics (color-coded pass/warn/kill) + P&L decomposition + bankroll
- [x] 7c: P&L daily table, fills by dimension, inventory grid, model quality (lean vs sym, edge vs outcome)

### Test evaluation:
| Function | Discovery | Cost | Decision | Reason |
|----------|-----------|------|----------|--------|
| API endpoints | Immediate | Low | No test (manual) | Hit endpoint, check JSON |
| HTML rendering | Immediate | Low | No test | Visual inspection |

---

## Build Order

```
Story 1 (Schema + Config + Bankroll)
  │
  ├─► Story 2 (Analytics Engine — reusable)
  │     │
  │     └─► Story 7 (Dashboard — reads analytics)
  │
  └─► Story 3 (MMOrderManager + Inventory)
        │
        └─► Story 4 (Quote Engine)
              │
              └─► Story 5 (Requote Loop + Defense)
                    │
                    └─► Story 6 (Dry-Run — merges both tracks, wires everything)
```

Story 6 is the integration point — it needs both analytics (Story 2) and quoting (Stories 3-5).

---

## 7-Day Validation Gate (post all stories)

| Metric | Target | Kill if |
|--------|--------|---------|
| Fill rate | >0.5% | <0.1% (no counterparties) |
| RT completion | >30% | <10% (one-sided trap) |
| Adverse selection | <25% toxic | >50% (getting picked off) |
| Net daily P&L | >$0 | Negative 5+ days |
| Lean vs symmetric | Lean > symmetric | Lean consistently worse |

Go live ONLY if all targets met. Diagnose using analytics engine otherwise.
