# Strategy Analysis — 2026-03-20

> Comprehensive OLS vs XGBoost analysis, strategy simulation, and regime detection findings.
> Use this document when building V2 execution layer (Waves 6-8) to inform signal routing, sizing, and risk gates.
>
> **Updated 2026-03-22**: XGB now has 6 resolved dates (was 4). Strategy G confirmed at $90K combined
> (budget-filtered: $71K with compounding). XGBoost NOT yet in V2 ModelServer — blocker for live
> Strategy G routing. Trailing TP analysis in this doc is SUPERSEDED by corrected analysis in
> `WAVE7_DESIGN.md` (timestamp bug discovered 2026-03-21, $154K was phantom profit).

---

## 1. OLS vs XGBoost — Key Findings

### Overall (D-0/D-1, deduped)
| Model | Resolved | Win% | P&L | ROI |
|-------|----------|------|-----|-----|
| OLS (dry) | 571 | 45.2% | +$27,808 | 35.4% |
| XGB (shadow, 4 dates) | 699 | 16.5% | +$11,544 | 15.6% |

### Region is the dominant factor
| Region | OLS P&L / PF | XGB P&L / PF |
|--------|-------------|-------------|
| **US** | +$28,862 / 2.26 | -$8,453 / 0.51 |
| **INTL** | -$1,053 / 0.93 | +$19,997 / 2.22 |

**OLS dominates US. XGB dominates international. Neither works in the other's territory.**

### By tier
| Tier | OLS P&L / PF | XGB P&L / PF |
|------|-------------|-------------|
| Lotto (<10c) | +$8,233 / 1.64 | +$7,411 / 1.65 |
| Core (10-50c) | +$20,522 / 2.21 | -$704 / 0.96 |
| Expensive (>50c) | -$947 / 0.89 | +$4,838 / 3.07 |

### By lead
| Lead | OLS P&L / PF | XGB P&L / PF |
|------|-------------|-------------|
| D-0 | +$8,026 / 1.65 | +$12,971 / 1.75 |
| D-1 | +$23,691 / 2.87 | -$527 / 0.91 |
| D-2 | -$3,951 / 0.71 | -$900 / 0.91 |

**D-2 is -EV for both. Kill it.**

### Signal agreement
- 24% agree, 25% disagree, 51% XGB-only (no OLS match)
- When they agree: -$4,099 (bad)
- When they disagree: XGB +$5,677 (17% win rate)
- Low overlap confirms decorrelation — good for ensemble

---

## 2. Why XGB Fails in US

Three root causes:

1. **YES side broken.** XGB-US YES: 53 trades, 7.5% win, -$4,140. OLS-US YES: 103 trades, 18.4% win, +$21,373.

2. **Higher uncertainty is correctly expressed but punished by narrow buckets.** XGB derives std from quantile spread `(q90-q10)/2.56` — input-dependent, varies per prediction. OLS uses fixed residual std per city. In US with 2°F buckets (~1.1°C), XGB's 2.99°F std smears probability across ~3 buckets. In INTL with 1°C buckets and 0.95°C std, it smears across ~1 bucket. Same model, different bucket resolution.

3. **Cold bias in US.** Chicago -2.56°F, Seattle -2.45°F, Atlanta -2.05°F. Systematically pushes YES signals to lower buckets.

**Paradoxically XGB has lower MAE** (US: 2.33° vs 2.99°, INTL: 1.10° vs 1.45°) but wider std makes bucket-level probability assignments noisier in US.

---

## 3. OLS Expensive is Dead

OLS expensive (D-0/D-1): 225 trades, **PF 0.81**, -$1,049.
- 9/12 losing days, max loss streak of 6
- NO side: 222 trades, 72.1% win, PF 0.81 — high win rate masks -EV ("picking up pennies")
- INTL: PF 0.56, -$1,637. US: PF 1.30, +$588 (marginal)
- Only bright spots: NYC PF 6.39, Seattle PF 2.32
- Frees $23K capital

**Action for V2**: Kill OLS expensive globally. Optionally keep NYC/Seattle only (+$921 for 35 trades). Route INTL expensive to XGB (PF 5.04, 14 trades — monitor).

---

## 4. Strategy Simulation Results

All strategies exclude D-2. Sorted by P&L:

| # | Strategy | P&L | PF | ROI | Max DD |
|---|----------|-----|-----|-----|--------|
| J | OLS-US lotto+core + OLS expensive NYC/SEA + XGB-INTL all | $48,019 | 3.22 | 99.3% | — |
| F | OLS-US + XGB-INTL (all tiers) | $47,686 | 3.05 | 84.6% | $2,100 |
| **G** | **OLS-US lotto+core + XGB-INTL all** | **$47,098** | **3.21** | **106.0%** | **$1,871** |
| E | OLS-US no expensive + XGB-INTL all | $47,098 | 3.21 | 106.0% | — |
| L | OLS-US + XGB-INTL no expensive | $43,058 | 2.95 | 81.8% | — |
| H | Kill expensive everywhere | $42,471 | 3.10 | 104.4% | — |
| I | OLS-US D-1 + XGB-INTL D-0 (best lead each) | $35,685 | 3.53 | 94.7% | — |
| K | No XGB, just kill expensive | $32,766 | 2.69 | 115.5% | — |
| B | Status quo minus D-2 | $31,717 | 2.26 | 61.5% | $3,551 |

### Recommended: Strategy G — "Clean Routing"
**OLS-US lotto+core + XGB-INTL all tiers, D-0/D-1 only**
- Best risk-adjusted: lowest max DD ($1,871), 3/13 losing days, Sharpe 0.67 daily
- Simple rules: region → model, kill OLS expensive, kill D-2
- Fallback: start with K (no XGB) → upgrade to G when XGB hits 5+ resolved dates (~Mar 22)

### Sharpe note
Daily Sharpe 0.67 → annualized 11.9. **Do not trust this number.** Only 11 days of data. Mar 12 alone = 32% of total P&L. Need 100+ days to stabilize. Use PF and max DD as primary metrics at this sample size.

---

## 5. Regime Detection — Data Sources & Findings

### Counterintuitive result: high model disagreement predicts PROFITS, not losses

| Signal | Low | High |
|--------|-----|------|
| NWP model range | <5°F: -$719 | 15°F+: +$16,764 |
| Ensemble spread | <3°F: +$28 | 6-10°F: +$24,023 |
| Forecast drift | <1°F: +$8,487 | 3-5°F: +$9,668 |

**Regime transitions are where the market misprices.** When models disagree, our 10-12 model ensemble finds edge the market misses. The real risk is **sustained multi-day model bias in one direction** (cold snap all models underpredict for 3 days), not single-day disagreement.

### Regime collector should be a sizing/confidence modifier, NOT a trade blocker

### Tier 1 — Already collecting, wire into V2 signal engine
1. **Ensemble spread** (GFS/ECMWF/ICON, collected every 6h, 17K rows)
   - 6-10°F = full size (sweet spot, +$24K)
   - <3°F = reduce size (low edge environment)
   - >15°F = reduce size (unpredictable)
2. **NWP model range** (derivable from `nwp_forecasts`, 256K rows)
   - Gate expensive tier: skip when range >15°F
3. **Forecast drift** D-1→D-0 (derivable from `nwp_forecasts`)
   - When |drift| > 3°F, prefer D-0 over D-1 (models revising fast)
   - Already an XGB feature (`forecast_drift`)

### Tier 2 — Free APIs, build as V2 collectors
4. **NWS alerts** — `api.weather.gov/alerts` (free, no auth, real-time, per-county)
   - Heat advisories, freeze warnings = extreme temp days
   - These are the "steamroller" days for expensive NO trades
   - **V2 action**: Binary flag. If active temp alert → skip expensive tier, widen uncertainty
   - Highest impact, lowest effort regime signal
5. **CPC 6-10 day outlook** — `api.weather.gov/products` (NWS text products)
   - "Above/below/near normal" probability maps
   - 5-7 day early warning of regime shifts
   - **V2 action**: If CPC flips direction for a city, reduce size or widen posterior std

### Tier 3 — Valuable, more integration work
6. **Teleconnection indices** (NAO, AO, PNA, MJO) — weekly CSVs from `ftp.cpc.ncep.noaa.gov`
   - NAO negative → cold US East Coast. NAO flip = multi-day regime shift
   - **V2 action**: Add as XGB feature. Gate US D-1 signals when NAO is transitioning
7. **GFS 30-member ensemble** — Open-Meteo Ensemble API (free)
   - Per-city per-lead spread from 30 individual members
   - Much richer than current 3-model ensemble spread
   - **V2 action**: Replace current ensemble collector, compute per-member percentiles

### Implementation priority for V2
```
Wave 6 (async collectors): Add NWS alerts collector (#4), CPC outlook collector (#5)
Wave 7 (OMS/execution):    Wire ensemble spread into sizing, forecast drift into lead preference
Wave 8 (observability):    Dashboard regime indicators, alert history overlay on P&L chart
Post-launch:               Teleconnection features (#6), GFS ensemble upgrade (#7)
```

---

## 6. V2 Configuration Targets

Based on this analysis, V2 should launch with:

```python
# Signal routing
REGION_ROUTING = True              # OLS for US, XGB for INTL
OLS_MAX_PRICE = 0.50               # Kill OLS expensive (or 1.0 for NYC/Seattle only)
XGB_ENABLED_REGIONS = ["INTL"]     # XGB for international cities
MAX_LEAD_HOURS = 36                # D-0 + D-1 only, no D-2

# Regime-aware sizing
ENSEMBLE_SPREAD_SWEET_SPOT = (6, 10)  # Full size in this range (°F)
ENSEMBLE_SPREAD_REDUCE = 0.5          # 50% size outside sweet spot
FORECAST_DRIFT_D1_GATE = 3.0         # Prefer D-0 when |drift| > 3°F
NWS_ALERT_GATE = True                # Skip expensive when temp alert active

# Risk
EXPENSIVE_TIER_NWP_RANGE_GATE = 15.0  # Skip expensive when model range > 15°F
```

---

## 7. Data Gaps & Next Steps

- **XGB has only 4 resolved dates.** Need 5+ (~Mar 22) before committing to live routing. Re-run this analysis then.
- **Ensemble spread → P&L correlation** is from OLS only. Need to check if XGB-INTL shows same pattern.
- **NWS alerts backtest**: Can we retroactively check if any of our losing days had active NWS temp alerts? Would validate the gate before building the collector.
- **OLS expensive NYC/Seattle**: Small sample (35 trades). Monitor in V2 before hardcoding an exception.
