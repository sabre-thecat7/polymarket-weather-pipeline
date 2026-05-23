---
name: edge-analysis
description: Backtest edge analysis, P&L calibration, model vs market comparison, D0 XGB live review, shadow filter review, TP optimization
user-invocable: true
---

Run a comprehensive edge analysis. This skill produces the definitive assessment of
whether the system has real edge, where it comes from, and how to optimize it.

Canonical operator reference: `docs/OPS_COMMANDS.md`. Prefer the commands there when
this skill conflicts with older inline notes.

## CRITICAL RULES

**Clean slate epoch**: Dashboard and bankroll use `DRY_EPOCH_DATE = '2026-04-07'`.
Only analyze positions with `market_date >= '2026-04-07'` for current performance.
Positions before epoch are `mode='legacy'` — reference only.

**Data reliability gate**: ALWAYS check resolved date count before drawing conclusions.
```
MINIMUM DATA REQUIREMENTS:
  - Per-segment conclusions (tier, lead, side): 6+ resolved dates, 30+ closed positions
  - Per-city conclusions: 10+ resolved dates, 20+ closed positions
  - Kill/disable decisions: 10+ resolved dates AND p < 0.05 stat test
  - Go-live gate: 6+ resolved dates, PF > 1.5 sustained
```
If data is insufficient, report "INSUFFICIENT DATA — N resolved dates, need M" and DO NOT
make recommendations. Premature conclusions on 2-3 days of data are worse than no conclusion.

When running analysis, ALWAYS split and report:
1. **Post-epoch only** (`market_date >= '2026-04-07'`): This is the ONLY reliable data for current V2 performance.
2. **Pre-epoch reference** (`market_date < '2026-04-07'`): Different config (mixed OLS+XGB, different
   edge thresholds). Label clearly as "LEGACY — different strategy config, reference only."
3. **Report resolved date count** prominently at the top of every analysis section.

**Current V2 posture**:
- D0 XGB running-max is live for exact `lead_hours == 0` and must be reviewed through `scripts.report_d0_xgb_running_max_metrics`.
- D1 YES lotto is shadow-only; live BUYs are paused by `V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED=False`.
- May 20 includes rollout and 5-share min-floor residue. Prefer May 21 or May 22 before drawing clean D0 XGB PF conclusions.
- OLS and XGB both require sliced review by lead, side, tier, edge bucket, city, and source quality.
- **Current TP posture**:
  - Live tracked TP sells are enabled only for INTL YES `yes_lotto` (4x / 15% / 75%) and `yes_edge_5_plus` (2x / 15% / 75%)
  - NO trailing TP is disabled across all segments
  - US TP remains shadow-only
  - Live TP arming / exits are ExitMonitor-only on executable prices; the live batch fallback is disabled
  - Runtime TP audit path is `v2_tp_events` plus `python -m scripts.audit_yes_tp_sells --mode live`
- SL disabled (validated — destroys value on binary markets)
- CQR dropped (zero effect in backtest)
- Non-approved live D0 routing remains blocked outside the approved D0 XGB running-max sleeve.
- MM engine dry-run active (separate bankroll, configured city set)

**Bankroll**: $5,000 (config.BANKROLL), V2_COMPOUNDING=True

**Isotonic calibration**: Live for all 38 cities (fixed PK bug 2026-04-06).
- DB table: `bucket_calibration_state` with PK `(city, lead_hours, signal_source)`
- OLS: 73 calibrations (all 38 cities × D-0/D-1). Backtest: +35% P&L ($22.7K→$30.6K)
- XGB: 53 calibrations. Separate calibrator, separate DB rows.
- Top improvers: Toronto +$7.1K, Chicago +$1.1K, Munich +$1.1K, Dallas +$867
- Cities hurt (overcorrection): Seattle -$1.3K, Paris -$1.2K — net positive overall
- CQR: zero effect in backtest (2.5% flagged), NOT recommended for production

**Backtest data sources**:
- OLS results: `backtest_results` table (14,630 predictions, 38 cities)
- XGB results: `xgb_backtest_results` table (separate — NEVER use `save_results()` for XGB)
- Market entry prices: earliest tradeable snapshot from `market_snapshots` (NOT terminal/resolved prices)
- Isotonic simulation: `scripts/backtest_analysis.py` — walk-forward per (city, lead)

**CQR**: DEPRECATED. Zero effect in backtest (only 2.5% flagged). Not recommended for production.
Legacy shadow data may still exist in v2_signals where `variant = 'xgb_cqr'`.

**Edge reality**:
- YES has real edge: 21% WR vs 9% random (2.3x)
- NO has negative edge: 76% WR vs 91% random
- Edge sweet spot: 7-15% (PF 2.0-2.66). 15%+ loses.

## Strategy J Expected PF Scenarios

This PF scenario table is legacy planning context. Do not use it for current TP routing or runtime TP audit decisions without recomputing it from the current Apr 20 posture and current reports.

Do not track this table on current `/edge-analysis` runs unless the operator explicitly asks for archived Strategy J context.

```
┌──────────────────────────────┬──────┬──────────┬─────────────────────┐
│ Scenario                     │   PF │ P&L est  │ Status              │
├──────────────────────────────┼──────┼──────────┼─────────────────────┤
│ A) Current (as-is)           │ 1.47 │  +$343   │ BASELINE            │
│ B) With 3x lotto TP         │ 2.36 │  +$983   │ ACTIVE (deployed)   │
│ C) B + kill 70-85c NO       │ 2.88 │  +$978   │ SHADOW (p=0.053)    │
│ D) C + XGB confirm NO       │ ~3.0 │  ~+$1K   │ SHADOW (p=0.266)    │
│ E) D + CQR gate NO          │ ~3.5 │  ~+$1K   │ SHADOW (p=0.114)    │
│ F) E + kill edge >15%       │ ~3.5 │  ~+$1K   │ SHADOW (p=0.686)    │
└──────────────────────────────┴──────┴──────────┴─────────────────────┘
```

## Shadow Filter Review (every run)

Query `SHADOW_FILTER` from v2_error.log and compare against resolved P&L:

```sql
-- Count shadow filter tags in signals
SELECT
    CASE WHEN s.ts LIKE '%SHADOW_FILTER%' THEN 'would_block' ELSE 'passed' END,
    COUNT(*), SUM(p.pnl)
FROM v2_positions p
JOIN v2_signals s ON s.city = p.city AND s.market_date = p.market_date AND s.bucket = p.bucket
WHERE p.status = 'closed' AND p.mode = 'dry' AND p.market_date >= '2026-04-06'
```

For each shadow filter, run the stat test:
```python
from scipy.stats import mannwhitneyu, ttest_ind

# NO 70-85c: compare P&L of 70-85c vs rest of NO
# XGB confirm: compare P&L when XGB agrees vs disagrees
# CQR caution: compare P&L when CQR < 0.5 vs >= 0.5
# Edge >15%: compare P&L of >15% vs 7-15%

# Kill threshold: p < 0.05 (two-tailed)
# Monitor threshold: p < 0.10 (directional)
```

**Current review gate**: use `docs/OPS_COMMANDS.md` and the current recurring analytics reports.
Do not use old calendar gates without recomputing the window and live configuration.

## Trailing TP Analysis

Separate runtime execution integrity from TP economics.

For runtime integrity, on every run verify:

```bash
python -m scripts.audit_yes_tp_sells --mode live
```

- Suspicious output should be empty.
- This audit uses `v2_tp_events` and flags live YES sells below activation unless a recorded prior peak supports a valid pullback exit.
- When investigating a specific live sell, inspect the ledger directly:
  `python -c "from db_router import get_conn; conn=get_conn('trading'); [print(r) for r in conn.execute('SELECT ts, event_type, trigger_source, city, market_date, bucket, current_price, activation_price, peak_price, order_id FROM v2_tp_events ORDER BY id DESC LIMIT 20').fetchall()]"`

For TP economics, verify:

```
TP activated:     should be 100% WR, positive P&L
TP not activated: expected ~48% WR, negative P&L
```

**Key metric**: TP saves = (TP P&L) - (hold P&L for same positions)

Current live execution segments to analyze separately:
- INTL `yes_lotto` live at 4x / 15% / 75%
- INTL `yes_edge_5_plus` live at 2x / 15% / 75%
- NO TP disabled; evaluate NO only in sweep / counterfactual analysis, not as active live TP routing
- US TP shadow-only; keep US TP in research / governance analysis, not live-chain validation

When reporting TP execution quality, include:
- Count of live `activation`, `peak`, and `exit_order` rows from `v2_tp_events`
- Count of suspicious live YES sells from `scripts.audit_yes_tp_sells`
- Filled vs unfilled live TP SELL orders from `v2_orders` / `v2_fills`

## Core Analysis (run every time)

## Current Live D0 XGB Review

Run these before making D0 XGB conclusions:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
uv run python -m scripts.validate_v2_execution --hours 24
```

Use `scripts.agents.edge_analysis --json` as broad historical context only unless it has
been updated to use current D0 XGB live tables.

### 1. Post-Seasonal Performance
```sql
SELECT side, COUNT(*), SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END),
       SUM(pnl), SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END),
       ABS(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END))
FROM v2_positions WHERE status='closed' AND mode='dry' AND market_date >= '2026-04-06'
GROUP BY side
```

### 2. Breakdowns (all required)
- By side (YES/NO)
- By region (US/INTL)
- By region x side (US YES, US NO, INTL YES, INTL NO)
- By lead (D-0/D-1)
- By tier (lotto <10c, core 10-50c, mid 50-70c, expensive 70-85c, very_exp 85c+)
- By edge bucket (<3%, 3-5%, 5-7%, 7-10%, 10-15%, 15%+)
- By exit strategy
- By city (top/bottom 10)

### 3. KPIs (all required per segment)
- N, WR, P&L, PF, Sharpe, Sortino, Brier, ROI, MAE, MaxDD, Expectancy, Concentration

### 4. Edge Calibration
For each side, check: does higher edge = higher WR?
```
YES 7-10%:  target WR ~25-30%
YES 10-15%: target WR ~25-30%
YES 15%+:   should be WORSE (overconfident)

NO 7-10%:   target WR ~85%
NO 10-15%:  should be near random (~91%)
NO 15%+:    should be WORSE than random
```

### 5. Model Comparison (4 variants)
- OLS Raw (actual trades)
- OLS + Isotonic (calibrated, simulated)
- XGB + Isotonic (if XGB was primary, simulated)
- XGB + Isotonic + CQR (with sizing, simulated)

Run `python scripts/xgb_ab_comparison.py` for formatted output.

### 6. CQR Band Analysis
```sql
SELECT
    CASE WHEN c.cqr_adjustment < 0.5 THEN 'caution' ELSE 'go' END as band,
    p.side, COUNT(*), SUM(p.pnl)
FROM v2_positions p
JOIN v2_signals c ON c.city = p.city AND c.market_date = p.market_date
    AND c.bucket = p.bucket AND c.variant = 'xgb_cqr'
WHERE p.status = 'closed' AND p.mode = 'dry' AND p.market_date >= '2026-04-06'
GROUP BY band, p.side
```

Key: Caution NO should be losing. Go NO should be winning. Caution YES should be BEST.

### 7. Isotonic Impact
Compare raw vs calibrated probabilities by side and region.
Isotonic should help INTL NO and hurt YES (removes lotto winners).

## V2 Execution Quality

From v2_orders + v2_positions (market_date >= '2026-04-06'):
- Strategy G P&L by source (OLS primary, XGB shadow)
- Trailing TP: activations, exits, saves vs cost
- Shadow filter hit counts (from SHADOW_FILTER logs)
- Compounding: effective_bankroll() trajectory
- Latency: avg/P95 from v2_orders.latency_ms

## Recommendations

Produce actionable recommendations:
- Update current PF/action tables with actual data
- Shadow filter promotion/demotion decisions
- Cities to disable/add
- TP activation rate validation (3x lotto target >90%)
- Edge threshold adjustments
- Ready for live / scale up? (target: PF > 1.5 sustained 2 weeks)

## Key Data Sources (split DB)

Data lives in 3 tier DBs. Use `from db_router import get_conn` instead of `sqlite3.connect(config.DB_PATH)`.

- **trading.db** (`get_conn('trading')`): `v2_orders`, `v2_positions`, `v2_signals`, `v2_fills`, `calibration_state`, `xgb_calibration_state`, `bucket_calibration_state`, `backtest_results`, `xgb_backtest_results`
- **market_ts.db** (`get_conn('market')`): `market_snapshots`, `bbo_history` (entry price lookups, price path analysis)
- **weather.db** (`get_conn('weather')`): `nwp_forecasts`, `wu_daily`, `station_obs_hourly` (resolution, model evaluation)
- Cross-tier JOINs work automatically via ATTACH (e.g., `get_conn('trading')` can still `SELECT ... FROM market_snapshots`).
- Dashboard: http://localhost:8070/api/summary, /api/trades, /api/cities
- Shadow filters: `grep SHADOW_FILTER logs/v2_error.log`
- Scripts: `python scripts/xgb_ab_comparison.py`
- Bankroll: $5K (config.BANKROLL), V2_COMPOUNDING=True
- DRY_EPOCH_DATE: '2026-04-07' (clean slate)
