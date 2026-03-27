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
- `yes_lotto` (YES, <10¢ any bucket) → trail 8x activation, 15% pullback, sell 75%
- `yes_edge_5_plus` (YES, edge ≥5%) → trail 3x activation
- `no_core` (NO, 10-50¢) → trail 1.5x activation
- `no_expensive` (NO, ≥50¢) → trail 1.2x activation + deep SL at 80% loss
- Hold → everything else (very few positions now)
- Legacy: `yes_edge_5_10`, `yes_lotto_tail` (old names, same TP params)

**Deep SL (NO expensive only)**: 80% loss from entry closes position. V1 sim: +$482 vs hold.
Only kills 3% of winners. Monitor: false positive rate, recovered positions.

Compare all 4 scenarios: hold flat, hybrid flat, hold compound, hybrid compound.
Also track: TP activation rate, SL trigger rate, partial exit P&L, early-kill analysis.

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

## Shadow Model Comparison & Verification

13. **Compare shadow vs primary predictions on resolved dates**:
    ```sql
    -- Shadow vs primary bucket_probs for resolved positions (hit rate comparison)
    SELECT s.city, s.target_date, s.signal_source, s.variant,
           s.bucket, s.our_prob, s.mkt_prob, s.edge,
           CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END as won
    FROM v2_signals s
    JOIN v2_positions p ON p.city = s.city AND p.market_date = s.target_date AND p.bucket = s.bucket
    WHERE p.status = 'closed' AND p.mode = 'dry'
    ORDER BY s.target_date, s.city
    ```

14. **OLS conformal vs base OLS**:
    - Query `v2_signals` where `variant = 'ols_conformal'` — compare conformal_bucket_probs vs base_bucket_probs
    - Check coverage: do 80% prediction intervals contain actual temp? (calibration target = 80%)
    - Per-city conformal width: narrow = well-calibrated, wide = uncertain
    - Run: `python -c "from v2.model_server import ModelServer; ms = ModelServer(); ms.load_all_from_sqlite(); [print(f'{c}: width={w.quantiles}') for c, w in ms._conformal_ols.items() if w.is_calibrated]"`

15. **XGB CQR vs base XGB**:
    - Query `v2_signals` where `variant = 'xgb_cqr'` — compare CQR-adjusted intervals vs raw q10/q90
    - CQR adjusts quantile widths based on calibration residuals (via MAPIE conformalize())
    - Check: is CQR coverage closer to target than raw XGB quantiles?
    - Compare XGB shadow P&L vs OLS primary on same city/date/bucket — reveals decorrelation value

16. **Shadow disagreement analysis**:
    - Find cases where shadow and primary disagree on side (YES vs NO for same bucket)
    - Check: when they disagree, who is right more often?
    - This reveals if the shadow model has independent signal value or just noise
    - Run: query v2_signals for same (city, date, bucket) with different signal_source, compare edge signs

17. **Shadow model registry health**:
    - Verify all shadow variants are running: `grep "shadow" logs/v2_error.log | tail -5`
    - Check for feature mismatch errors: `grep "Feature shape mismatch" logs/v2_error.log`
    - Confirm conformal wrappers calibrated: `grep "Conformal OLS calibrated" logs/v2_error.log | wc -l` (should be 25+ cities)
    - Confirm CQR calibrated: `grep "CQR calibration" logs/v2_error.log | tail -3`

18. **Segment all findings by lead + tier + region**:
    - Every actionable finding (conformal gate, edge calibration, XGB disagreement) must be
      broken down by: D-0 vs D-1, US vs INTL, lotto (<10¢) vs core (10-50¢) vs expensive (>50¢)
    - A filter that helps D-1 INTL may hurt D-0 US. Aggregated numbers hide this.
    - Example: conformal gate may block good D-0 lottos (where uncertainty is inherently high)
      while correctly blocking bad D-1 core trades. Need the segmented data to know.
    - Minimum data requirement: 7+ resolved dates with shadow coverage before recommending
      production changes. Use `/edge-analysis` review date in strategy_next.md.

## V2 Execution Quality

19. From v2_orders + v2_positions (if V2 has resolved trades):
    - Strategy G P&L by source
    - Algo distribution (aggressive/passive/limit/iceberg)
    - Latency: avg/P95 from v2_orders.latency_ms
    - Risk gate rejections by reason
    - Trailing TP: activations, exits, saves vs cost
    - Compounding: effective_bankroll() trajectory

## #67 Running Max Validation (post-build)

20. **Narrowed vs original signal comparison** (requires #67 built and 7+ days of data):
    ```sql
    -- Compare narrowed_edge vs original_edge on intraday signals
    SELECT local_hour,
        COUNT(*) as signals,
        ROUND(AVG(CASE WHEN narrowed_edge IS NOT NULL THEN narrowed_edge ELSE edge END), 4) as avg_narrowed_edge,
        ROUND(AVG(edge), 4) as avg_original_edge,
        SUM(CASE WHEN p.pnl > 0 THEN 1 ELSE 0 END) as wins,
        ROUND(SUM(COALESCE(p.pnl, 0)), 2) as total_pnl
    FROM v2_signals s
    LEFT JOIN v2_positions p ON p.city = s.city AND p.market_date = s.market_date AND p.bucket = s.bucket
    WHERE s.trigger_event LIKE '%station%' AND s.lead_hours <= 12
    AND p.status = 'closed'
    GROUP BY local_hour ORDER BY local_hour
    ```

21. **Late-day validation (the key question)**:
    - Compare post-13:00 local P&L with narrowing vs without
    - Current baseline: -17% ROI post-13:00 (21 trades)
    - If narrowed signals improve: keep alpha-gated sizing
    - If narrowed is WORSE: disable alpha-gated sizing (revert to 1.0x), investigate
    - Check per-city: Shanghai (crossover 10:00), Tokyo (crossover 15:00) behave differently

22. **Alpha-gated sizing impact**:
    - Break down intraday signals by alpha band (< 0.3, 0.3-0.7, > 0.7)
    - P&L and ROI per band — does sizing multiplier improve Sharpe?
    - Position count per band — is the high-alpha window generating signals?

23. **METAR-WU bias correction validation**:
    - Track pre-correction vs post-correction running max per city
    - Compare bucket match rate: does bias correction improve the % of time running max
      lands in the correct WU-actual bucket?
    - Shanghai (-0.77°C) is the critical test — 1 bucket shift if uncorrected

## #68 HRRR Watcher Validation (post-build)

24. **HRRR detection latency**:
    - Time from HRRR publication (fetch_ts) to signal generation (v2_signals.ts)
    - Target: <60s. Compare to pre-#68 baseline (6.5 min median)

25. **HRRR-triggered signal quality**:
    - P&L on signals with `trigger_event = 'hrrr_update'` vs `forecast_sync`
    - Are HRRR-triggered signals finding edge the regular cycle misses?
    - Break down by delta magnitude (1.5-2°F, 2-3°F, 3°F+)

26. **Position invalidation effectiveness**:
    - How many HRRR-invalidated positions were flagged?
    - Of those flagged: how many were eventually losers? (validation of 73% correctness)
    - Did ExitMonitor act on the invalidation? If so, P&L saved.

## Recommendations

27. Produce actionable recommendations:
    - Cities to disable/add (check 10 new cities collecting data)
    - Edge thresholds (MIN_EDGE, MAX_EDGE)
    - Timing optimization (per-city h2p entry windows)
    - Strategy G routing changes (kill XGB-INTL D-0?)
    - Position sizing (Kelly fraction, tier caps)
    - #67 narrowed vs original: keep or disable alpha-gated sizing?
    - #68 HRRR watcher: is the latency improvement producing better P&L?
    - Ready for live / scale up?

## Key Data Sources
- V1: `order_log` (status='dry_run', has local_hour/hours_to_peak/local_lead)
- V2: `v2_orders`, `v2_positions`, `v2_signals`, `v2_fills`
- XGB shadow: `xgb_signal_log` (RAW — must budget-filter before analysis)
- Models: `calibration_state`, `xgb_calibration_state`
- Dashboard: http://localhost:8070/api/summary, /api/trades, /api/cities
- Bankroll: $1K (config.BANKROLL), V2_COMPOUNDING=True
