# V3 Model Observatory

> Status: planning contract for a future visual model monitoring dashboard
> Last updated: 2026-04-28
> Scope: model performance, calibration, residuals, feature stability, market edge, and regime analytics
> Runtime impact: none. This document does not change dashboards, model serving, routing, sizing, OMS, Redis/Valkey, DBs, or live trading.

---

## Purpose

The Model Observatory is the visual workbench for model trust.

It should answer:

- Is the champion model still better than baseline models?
- Is it calibrated, or merely accurate on average?
- Where does it fail: city, lead, bucket, hour, month, weather regime, or market condition?
- Does model edge survive against market-implied probabilities?
- Are feature distributions or feature importances drifting?
- Is a challenger improving enough to deserve shadow, canary, or promotion review?

This is not the live trading dashboard. It is an analytical observatory for model quality, strategy evidence, and promotion governance.

---

## Prototype Notes

A local prototype skeleton was reviewed for visual direction. Keep the concepts, not the mock data.

Important ideas:

- Dense dark-mode analytical dashboard.
- City and horizon selectors.
- KPI strip at the top.
- Baseline ladder table.
- Score trend charts.
- Calibration diagnostics.
- Residual diagnostics.
- Feature stability table.
- Per-bucket model-vs-market edge.
- Regime performance table.

The production version must be backed by real V3 evaluation runs, same-key model comparison, and model registry lineage.

---

## Primary Views

### 1. KPI Strip

Top-level current slice summary for selected city, lead, model, and window.

Required metrics:

| Metric | Purpose |
|---|---|
| Champion CRPS | Overall probabilistic forecast quality |
| Brier Skill Score vs market | Whether model probabilities beat market-implied probabilities |
| Champion-vs-baseline gap | Incremental value over the next simpler model |
| ECE | Calibration error |
| 80% / 90% coverage | Interval calibration |
| MAE / bias | Temperature point-error sanity |
| Sharpness / spread-skill ratio | Whether distributions are useful or overconfident |
| Sample size | Prevent pretty charts on garbage sample counts |

Every KPI must expose the selected window and sample count. Thin samples should display `INSUFFICIENT DATA`, not green.

### 2. Baseline Ladder

Show each model rung and whether it beats the previous rung.

Baseline order:

1. Climatology
2. Raw NWP / consensus
3. OLS-MOS / Ridge
4. NGR / EMOS or other statistical distribution repair
5. XGB / CatBoost / LightGBM challenger
6. Ensemble / CDF blend

Required metrics:

- CRPS
- RPS
- Brier
- BSS vs climatology
- BSS vs market
- MAE
- bias
- ECE
- 80% / 90% coverage
- pinball loss by quantile
- sample size

Rule: every challenger must beat the simpler baseline on the same keys before it earns promotion discussion.

### 3. Score Trends

Rolling view over time.

Required charts:

- CRPS by model over 30/60/90 day windows.
- Brier distribution: champion versus best baseline.
- Baseline-gap trend: champion minus incumbent.
- Segment count trend so score changes are not confused with sample mix changes.

Trend views must support city, lead, region, bucket family, side, and model-family filters.

### 4. Calibration Diagnostics

Required charts:

- Reliability diagram.
- PIT histogram.
- Quantile coverage actual versus nominal.
- Q-Q residual plot.
- ECE by city/lead/bucket.
- Calibration before/after repair layer.

Interpretation rules:

| Signal | Meaning |
|---|---|
| Reliability curve off diagonal | Bucket probabilities are miscalibrated |
| PIT U-shape | Distribution is underdispersed / overconfident |
| PIT hump | Distribution is overdispersed / too conservative |
| Coverage below nominal | Intervals are too narrow |
| Fat Q-Q tails | Extreme temperatures under-modeled |

### 5. Residual Analysis

Required charts:

- Residuals versus predicted temperature.
- Bias by hour of day.
- Bias and MAE by month.
- Residual distribution by city and lead.
- Tail error table for largest misses.

Questions this view must answer:

- Is there temperature-dependent bias?
- Are high-temperature days underpredicted?
- Are morning versus afternoon cutoffs causing systematic error?
- Are seasonal transitions weak?
- Are errors concentrated in specific cities?

### 6. Feature Health And Stability

Required tables/charts:

- Current versus prior feature importance.
- Feature importance delta.
- Feature PSI.
- Feature correlation with target.
- Missingness rate.
- Availability lag by source.
- Feature drift by city/lead/regime.

Feature health is a model-trust input, not a trading signal by itself.

### 7. Bucket Edge Analysis

Required columns:

- Bucket label.
- Model probability.
- Market-implied probability.
- Edge.
- Number of trades/signals.
- Realized P&L.
- Expected P&L.
- Fill-adjusted P&L.
- Calibration error for that bucket.

This view exists because a weather model can be better and still lose money at market prices.

### 8. Regime Performance

Required slices:

- Clear/calm.
- Frontal.
- Marine layer.
- Convective.
- Arctic outbreak.
- Heat wave.
- High spread / low liquidity market state.
- Thin data / stale source state.

Required metrics:

- days / keys / trades
- CRPS
- MAE
- BSS vs market
- realized P&L
- calibration error

Negative BSS versus market in a regime means the system should be careful allocating capital there even if model-only scores look decent.

---

## Data Contracts

The observatory must be driven by V3 evaluation and governance artifacts, not live mutable dashboard state.

Required inputs:

| Input | Source |
|---|---|
| Model registry entries | Internal registry |
| MLflow run metadata | MLflow |
| Frozen feature dataset hashes | Training/backtest artifacts |
| Same-key evaluation runs | V3 evaluation ledger |
| Forecast distributions | V3 model outputs |
| Resolved outcomes | WU resolver labels |
| Market surfaces | CLOB BBO/depth snapshots or replay surfaces |
| Decision/payoff records | V3 decision kernel |
| Execution outcomes | V2 OMS/fills initially, V3 execution ledger later |

The dashboard should never compute promotion truth from ad hoc frontend state. It should display persisted evaluation outputs.

---

## Filters

Minimum filters:

- city
- region
- lead/horizon
- market date window
- model family
- model version
- calibration version
- baseline comparison
- bucket
- side
- weather regime
- source freshness status
- live/dry/shadow/canary lane

Default windows:

- 30-day rolling for current performance.
- 60-day trend for score drift.
- full evaluation window for promotion packets.

---

## Governance Rules

The observatory supports promotion review, but it does not promote models by itself.

Promotion remains governed by:

- same-key comparison
- segment-grade sample size
- positive economics
- `PF >= 1.5` where capital is involved
- drift review
- execution feasibility
- risk and recovery gates

UI status colors must not hide sample size or uncertainty. A green chart with six rows is still a bad argument.

---

## Implementation Notes

When we build this:

- Prefer a dense operational UI, not a marketing page.
- Keep charts compact and comparable.
- Use tabs or sections for model-only, calibration, residuals, feature health, market edge, and regime performance.
- Use explicit selected-slice labels on every view.
- Surface `INSUFFICIENT DATA`, stale source, and mismatched-key warnings prominently.
- Keep mock/demo data out of production dashboards.

Candidate stack:

- React + Recharts or Plotly for rich frontend views.
- FastAPI or existing dashboard API for read-only observatory endpoints.
- DuckDB/Parquet for research artifacts.
- Postgres for canonical V3 evaluation records after approval.
- MLflow for run artifacts and plots.

---

## Open Questions

- Should this live inside the existing dashboard or as a separate `/model-observatory` app?
- What is the first supported slice: OLS INTL D-1 only, or all shadow models?
- Do we want daily static report generation before interactive UI?
- Which metrics become operator alerts versus review-only analytics?
- How much historical data should be loaded interactively versus pre-aggregated?
