---
name: edge-analysis
description: Backtest edge analysis, P&L calibration, model vs market comparison, V2 Strategy G performance
user-invocable: true
---

Run a comprehensive edge analysis comparing model performance to market and actual P&L.

## Backtest Analysis

1. Run `python -m scripts.agents.edge_analysis` for the automated report
2. Analyze the results:
   - **Model edge**: Is backtest hit rate > 40% overall? Is MAE improving?
   - **Edge calibration**: Does higher model edge correlate with higher win rate?
   - **P&L concentration**: What % of P&L comes from top 5 trades? Is this sustainable?
   - **US vs International**: Compare MAE and hit rates by region
   - **Lead time**: D-0 vs D-1 profitability (D-2 is killed)
3. Run `python -m scripts.backtester --walk-forward` if backtest data is stale (>7 days old)

## V1 Dry-Run Analysis

4. Cross-reference V1 dry-run P&L (order_log WHERE status='dry_run'):
   - For each city: compare backtest hit rate vs actual dry-run win rate
   - Identify cities where backtest predicts edge but dry-run shows losses
   - Flag if P&L is driven by skill vs luck (concentration analysis)

## V2 Strategy G Analysis

5. Analyze V2 execution performance from v2_orders + v2_positions:
   ```sql
   -- V2 P&L by model source (Strategy G routing)
   SELECT o.signal_source, COUNT(*) as n,
          SUM(CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END) as wins,
          ROUND(SUM(p.pnl), 0) as pnl
   FROM v2_positions p
   JOIN v2_orders o ON p.order_id = o.id
   WHERE p.status = 'closed'
   GROUP BY o.signal_source
   ```
6. Strategy G breakdown:
   - **OLS-US**: P&L, win rate, profit factor for US cities
   - **XGB-INTL**: P&L, win rate, profit factor for INTL cities
   - **Shadow comparison**: XGB shadow on US vs OLS shadow on INTL
   - **Is Strategy G outperforming single-model?** Compare vs OLS-everywhere and XGB-everywhere
7. V2 execution quality:
   - **Algo distribution**: % aggressive vs passive vs limit vs iceberg
   - **Latency**: avg/P95 from v2_orders.latency_ms
   - **Risk gate rejections**: count by reason (daily loss, max positions, spread, stale)
   - **Trailing TP activity**: activations, exits, saves vs cost
8. V2 by lead time:
   ```sql
   SELECT CASE WHEN o.lead_hours <= 12 THEN 'D-0' ELSE 'D-1' END as lead,
          COUNT(*) as n, ROUND(SUM(p.pnl), 0) as pnl
   FROM v2_positions p
   JOIN v2_orders o ON p.order_id = o.id
   WHERE p.status = 'closed'
   GROUP BY lead
   ```

## Compounding Analysis

9. If compounding enabled:
   - Track effective_bankroll() over time
   - Compare compound vs fixed P&L trajectory
   - Check if drawdown days shrink the base (hybrid exit should prevent this)

## Entry Timing Analysis

10. Analyze timing edge by hours-to-peak (city local time):
    ```sql
    -- P&L by hours-to-peak bucket
    SELECT CASE
        WHEN hours_to_peak < 0 THEN 'past peak'
        WHEN hours_to_peak < 6 THEN '0-6h (near peak)'
        WHEN hours_to_peak < 12 THEN '6-12h (morning)'
        WHEN hours_to_peak < 18 THEN '12-18h (early)'
        WHEN hours_to_peak < 24 THEN '18-24h (day before)'
        ELSE '24h+ (far out)' END as h2p_bucket,
        COUNT(*) as n, SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END) as wins,
        ROUND(SUM(pnl),0) as pnl, ROUND(AVG(pnl),1) as avg_pnl
    FROM order_log WHERE status='dry_run' AND resolved=1
    AND hours_to_peak IS NOT NULL
    GROUP BY h2p_bucket ORDER BY MIN(hours_to_peak)
    ```
    - Which h2p window has highest ROI per city?
    - Does edge correlate with NWP update cycles (GFS 00/06/12/18Z)?
    - Per-region optimal entry: US overnight (0-4 ET), Europe morning (6-9 local), APAC overnight (0-4 local)
    - Top 20 winners: what h2p did they have? (avg 24.7h = ~1 day ahead)

## Recommendations

11. Produce actionable recommendations:
    - Should any cities be disabled/added? (check new 10 cities collecting data)
    - Should edge thresholds be adjusted? (MIN_EDGE, MAX_EDGE)
    - Should position sizing change? (Kelly fraction, tier caps)
    - Should Strategy G routing be modified? (OLS-US vs XGB-INTL split)
    - Is the system ready for live trading / scaling up?
    - XGB regional split timeline: when to split into XGB-US + XGB-INTL (see MODEL_REFACTOR_PLAN.md)

## Key Data Sources
- V1: `order_log` (status='dry_run'), `backtest_results`
- V2: `v2_orders`, `v2_positions`, `v2_signals`, `v2_fills`
- Models: `calibration_state`, `xgb_calibration_state`
- Dashboard: http://localhost:8070/api/summary, /api/trades, /api/cities
