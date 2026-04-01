---
name: project_roadmap
description: Master priority table — what to do next, blockers, key dates. Reference when user asks "what's next" or "what to do".
type: project
---

## Polymarket Weather — Priority Roadmap (updated 2026-03-31)

### Active Priorities

| # | Task | Status | Blocker | Date |
|---|------|--------|---------|------|
| 1 | Gate 1: Validate #67 running max + #68 HRRR | Collecting data | 7+ days post-fix | **Apr 3** |
| 2 | Gate 1: Conformal/CQR shadow analysis (10+ resolved dates) | Collecting data | 5 resolved dates now | **Apr 6** |
| 3 | Gate 2: Post-fix slippage <15%, fill rate >50% | Collecting data | 7 days BBO history | **Apr 6** |
| 4 | Gate 2: Realistic P&L stays positive | +$459 all-time | Monitoring | **Apr 6** |
| 5 | Gate 3: Stale order cleanup on restart | TODO — needs code | None | **Apr 7** |
| 6 | Gate 3: Test redemption pipeline (60 pending) | TODO | None | **Apr 7** |
| 7 | Gate 3: Rebalance CITY_ALLOCATIONS (38 cities → sum 1.00) | TODO | None | **Apr 7** |
| 8 | Decision: Kill London (PF 0.15) + Miami (PF 0.18) | Data supports | Gate 1 review | **Apr 3** |
| 9 | Decision: Kill yes_edge_5_10 (-$157, 11% WR) | Data supports | Gate 1 review | **Apr 3** |
| 10 | BBO spread analysis → MM Wave 1 | BBO collecting since Mar 30 | 7 days data | **Apr 6** |
| 11 | **Phase 2: GO LIVE ($500, 5 cities)** | All gates must pass | Gates 1-3 | **Apr 7** |
| 12 | Moscow: review after 7 resolved dates | T3, collecting | Live data | **Apr 9** |
| 13 | Conformal sizing (Kelly × 1/width) backtest | Need 14+ shadow dates | Data | **Apr 13** |
| 14 | MM Wave 2: dry-run simulated quotes | Need BBO analysis | Apr 6 | **Apr 13** |
| 15 | Kalshi K1: NWS resolution study (1 week) | Not started | Go-live first | **Apr 17** |
| 16 | Kalshi K2: API client + market collector (1 week) | Not started | Parallel K1 | **Apr 17** |
| 17 | New US cities model maturity (AUS/DEN/HOU/LA/SF) | 93-98 samples | Time (need 150+) | **May** |

### Key Dates

- **Apr 3** — Gate 1 review: #67/#68 validation, city kills, edge policy
- **Apr 6** — Gate 2 review: BBO analysis, slippage, conformal/CQR decision
- **Apr 7** — Gate 3 + GO LIVE ($500, 5 cities, 10 days)
- **Apr 9** — Moscow performance review
- **Apr 13** — Conformal sizing backtest, MM Wave 2
- **Apr 17** — Scale decision ($2K, 10 cities) + Kalshi K1/K2 start
- **Apr 27** — MM Wave 4 live ($500 separate bankroll)
- **May** — New US cities reach 150+ samples, Kalshi K3-K5

### Kalshi Integration

| # | Task | Duration | Blocker | Date |
|---|------|----------|---------|------|
| K1 | NWS CLI collector + backfill + divergence study | 1 week | Go-live first | **Apr 17** |
| K2 | Kalshi API client + market collector + bracket mapper | 1 week | Parallel K1 | **Apr 17** |
| K3 | NWS-trained models + walk-forward backtest | 1 week | K1 complete | **Apr 24** |
| K4 | Exchange abstraction + dual dry-run | 1-2 weeks | K2+K3 | **May 1** |
| K5 | Cross-market analysis + Kalshi live ($500) | 2 weeks | K4 | **May 15** |

**Same-station cities (ready with K2):** Miami, Atlanta, Seattle, Dallas, London, Tokyo
**Divergent cities (need K3 NWS models):** NYC, Chicago (6+ weeks)
