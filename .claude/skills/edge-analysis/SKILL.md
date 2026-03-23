---
name: edge-analysis
description: Backtest edge analysis, P&L calibration, model vs market comparison, V2 Strategy G performance, entry timing optimization
user-invocable: true
---

Run a comprehensive edge analysis. This skill produces the definitive assessment of
whether the system has real edge, where it comes from, and how to optimize it.

## CRITICAL RULES

**Signal filtering**: XGB signals from `xgb_signal_log` are RAW (no filters applied).
When analyzing XGB, ALWAYS apply budget filters (top 8 per city-date by |edge|, per-city
budget caps, min edge 3%) or the numbers will be misleading. Raw XGB core showed -$4,837
but filtered core is +$15,787. The filters ARE the edge for XGB.

**Timezone**: `local_hour` and `hours_to_peak` in order_log/v2_signals are in CITY LOCAL
TIME, not ET. Shanghai hour 0 = midnight Shanghai (noon ET yesterday). Always analyze
timing relative to city's peak (3pm local), not ET.

**Strategy G routing**: OLS for US cities (NYC, Chicago, Dallas, Miami, Atlanta, Seattle),
XGB for all other cities. Always break down by source — combined numbers hide model-specific
patterns.

**Exit strategies**: When simulating, apply hybrid exit rules:
- `yes_edge_5_10` (YES, edge 5-10%) → trail 3x activation, 15% pullback, sell 75%
- `yes_lotto_tail` (YES, lotto, tail bucket ≤/≥) → trail 8x
- `no_core` (NO, core 10-50¢) → trail 1.5x
- Everything else → hold to binary resolution

Compare all 4 scenarios: hold flat, hybrid flat, hold compound, hybrid compound.

## Backtest Analysis

1. Run `python -m scripts.agents.edge_analysis` for the automated report
2. Analyze: hit rate, MAE, edge calibration, P&L concentration, US vs INTL, D-0 vs D-1
3. Run `python -m scripts.backtester --walk-forward` if stale (>7 days)

## Strategy G Analysis (filtered signals)

4. **OLS-US** (from `order_log` — already filtered by V1):
   - P&L by tier (lotto/core/expensive), by side (YES/NO), by lead (D-0/D-1)
   - Filter: `city IN US_CITIES AND lead_hours < 48 AND price <= 0.50 AND ABS(edge) >= 0.03`

5. **XGB-INTL** (from `xgb_signal_log` — MUST budget-filter):
   - Group by (city, market_date), sort by |edge| DESC, take top 8 per group
   - Apply per-city budget: `CITY_ALLOCATIONS[city] × bankroll`
   - Apply per-signal tier cap: T1 25%, T2 30%, T3 35%, T4 50%
   - Then analyze P&L by tier, side, lead
   - Compare raw vs filtered to show filter effectiveness

6. **Combined Strategy G**: merge filtered OLS-US + filtered XGB-INTL
   - Total P&L, win rate, profit factor, Sharpe, max drawdown
   - Compare vs OLS-everywhere and XGB-everywhere

7. **Concentration analysis**:
   - Top 5/10 trades as % of total P&L
   - P&L without top 5 — still profitable?
   - Statistical significance: YES win rate vs random (z-test against 9% null for 11 buckets)

## Exit Strategy Comparison

8. Simulate all 4 scenarios on common resolved dates:
   - Hold (flat bankroll) — baseline
   - Hybrid (flat) — selective trailing TP on 3 segments
   - Hold (compounding) — reinvest profits
   - Hybrid (compounding) — full strategy
   - Report: P&L, ROI, WR, PF, Sharpe, max DD per scenario
   - Breakdown by tier + exit segment for each scenario

## Entry Timing Analysis (city local time)

9. **Hours-to-peak analysis** — the key timing metric:
   ```sql
   -- P&L by h2p bucket (CITY LOCAL TIME, not ET)
   SELECT city,
       CASE WHEN hours_to_peak < 0 THEN 'past peak'
            WHEN hours_to_peak < 6 THEN '0-6h (near peak)'
            WHEN hours_to_peak < 12 THEN '6-12h (morning)'
            WHEN hours_to_peak < 18 THEN '12-18h (early)'
            WHEN hours_to_peak < 24 THEN '18-24h (day before)'
            ELSE '24h+ (far out)' END as h2p_bucket,
       COUNT(*) as n, ROUND(SUM(pnl),0) as pnl, ROUND(AVG(pnl),1) as avg_pnl
   FROM order_log WHERE status='dry_run' AND resolved=1
   AND hours_to_peak IS NOT NULL
   GROUP BY city, h2p_bucket ORDER BY city, MIN(hours_to_peak)
   ```

10. **Per-city optimal entry window**:
    - For each city: which h2p bucket has highest avg P&L?
    - Group cities by region and look for patterns:
      - US cities: optimal h2p window
      - Europe: optimal h2p window
      - APAC: optimal h2p window
      - Americas (LATAM): optimal h2p window
    - Correlate with NWP update cycles (GFS 00/06/12/18Z + ~4h processing)

11. **Top 20 winners timing**:
    - List top 20 trades by P&L with: city, h2p, local_hour, lead, timezone
    - What h2p window produces the biggest wins?
    - Is there a "golden hour" per region?

12. **D-0 vs D-1 by region** (at equal sizing for fair comparison):
    - US D-0 vs US D-1: ROI, expectancy
    - INTL D-0 vs INTL D-1: ROI, expectancy
    - Should we kill XGB-INTL D-0? (was -1.4% ROI in last analysis)

## V2 Execution Quality

13. From v2_orders + v2_positions (if V2 has resolved trades):
    - Strategy G P&L by source
    - Algo distribution (aggressive/passive/limit/iceberg)
    - Latency: avg/P95 from v2_orders.latency_ms
    - Risk gate rejections by reason
    - Trailing TP: activations, exits, saves vs cost
    - Compounding: effective_bankroll() trajectory

## Recommendations

14. Produce actionable recommendations:
    - Cities to disable/add (check 10 new cities collecting data)
    - Edge thresholds (MIN_EDGE, MAX_EDGE)
    - Timing optimization (per-city h2p entry windows)
    - Strategy G routing changes (kill XGB-INTL D-0?)
    - Position sizing (Kelly fraction, tier caps)
    - Ready for live / scale up?

## Key Data Sources
- V1: `order_log` (status='dry_run', has local_hour/hours_to_peak/local_lead)
- V2: `v2_orders`, `v2_positions`, `v2_signals`, `v2_fills`
- XGB shadow: `xgb_signal_log` (RAW — must budget-filter before analysis)
- Models: `calibration_state`, `xgb_calibration_state`
- Dashboard: http://localhost:8070/api/summary, /api/trades, /api/cities
- Bankroll: $1K (config.BANKROLL), V2_COMPOUNDING=True
