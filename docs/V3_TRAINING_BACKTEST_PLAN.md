# V3 Training And Backtest Plan

> Status: planning contract for V3 model research and backtesting
> Last updated: 2026-04-28
> Runtime impact: none. This document does not change training jobs, routing, OMS, or live trading.

---

## Decision

The model backtest process is a first-class phase. It must separate:

| Question | System |
|---|---|
| Can the model predict the weather target better? | Model-only backtest |
| Can those probabilities beat market prices? | Market-aware replay |
| Can trades actually fill with acceptable slippage and risk? | Execution-aware evaluation |

If these are mixed together, bad claims will look good. Annoying, but true.

---

## Frozen Feature Datasets

Build immutable feature datasets before training or comparison.

Each dataset must include:

- entity/city id
- market date
- lead/horizon
- decision cutoff timestamp
- resolver and label source
- bucket schema
- feature values
- feature availability flags
- market key and bucket/side keys where applicable
- label value and resolved bucket when available
- dataset hash

Recommended storage:

| Artifact | Storage |
|---|---|
| Feature matrix | Parquet |
| Labels/outcomes | Parquet |
| Market keys and evaluation keys | Parquet |
| Run metadata | Internal registry plus MLflow |
| Ad hoc research scans | DuckDB over Parquet |

Rebuilding an unchanged dataset should produce the same hash.

---

## Walk-Forward Backtest

Primary evidence uses rolling-origin walk-forward evaluation.

Rules:

- Train only on data available before the evaluation date.
- Validate and test on future dates.
- Preserve city/date/lead grouping.
- Do not use random splits as promotion evidence.
- Report by city, region, lead, side, bucket, model family, and regime.
- Keep pre-fix data labeled as pre-fix; do not mix it into live approval without disclosure.

Minimum outputs:

| Output | Purpose |
|---|---|
| Model-only metrics | Weather/probability quality |
| Same-key market metrics | Model vs incumbent and market-implied probabilities |
| Strategy replay metrics | Trade/pass economics |
| Coverage report | Which keys each model can score |
| Leakage report | Confirms cutoff and resolver constraints |

---

## Model-Only Scoring

Model-only scoring answers whether the forecast is good before market prices enter.

Metrics:

- MAE
- RMSE
- bias
- CRPS
- PIT
- Brier
- log loss
- ECE
- calibration curve

Baselines:

1. climatology
2. raw NWP/consensus
3. OLS/Ridge MOS
4. XGB
5. LightGBM
6. CatBoost
7. calibrated ensemble/CDF blend

Raw and calibrated metrics must be reported separately.

---

## Market-Aware Replay

Market-aware replay answers whether the model can make money at executable prices.

Flow:

```mermaid
flowchart LR
  Features[Frozen features] --> Model[Model probabilities]
  Model --> Surface[Historical MarketSurface]
  Surface --> Kernel[MarketDecision]
  Kernel --> Payoff[PayoffVector]
  Payoff --> Eval[Same-key evaluation]
```

Rules:

- Use bid/ask/depth available at decision time.
- Do not use terminal prices as entry prices.
- Use conservative fill assumptions.
- Record pass reasons.
- Compare models on identical market keys.
- Separate model edge from execution quality.

---

## Training Speed Plan

A four-day XGB run is presumed broken until profiled.

Speed work:

| Area | Action |
|---|---|
| Data prep | Cache frozen feature matrices; avoid rebuilding for every trial |
| Storage | Use Parquet plus Polars/DuckDB scans for repeated experiments |
| Splits | Cache walk-forward folds and same-key evaluation keys |
| XGB | Profile data loading, DMatrix construction, feature building, and fitting separately |
| Search | Use early stopping and small Optuna/random-search budgets first |
| Benchmark | Add LightGBM as speed and performance sanity check |
| Scope | Start with representative city/lead slices before full-grid training |
| Hardware | Run long research jobs off the live Mac Mini where practical |

Training reports must include wall time by stage:

- load data
- build features
- build train/validation folds
- train model
- calibrate
- score model-only metrics
- replay market strategy
- write artifacts

---

## Backtest Registry

Every backtest run must be reproducible.

Required metadata:

- run id
- model family and version
- feature spec hash
- dataset hash
- train window
- validation window
- evaluation window
- cutoff policy
- resolver
- bucket schema
- code version
- dependency snapshot where practical
- MLflow run id
- artifact paths
- same-key policy hash
- metrics by slice

Backtest outputs should also produce model observatory-ready aggregates for baseline ladder, score trends, calibration, residuals, feature stability, bucket edge, and regime performance.

Reference: `docs/V3_MODEL_OBSERVATORY.md`.

---

## Acceptance Criteria

- Frozen dataset builder produces stable hashes.
- Walk-forward fixture proves no lookahead.
- Model-only and market-aware metrics are reported separately.
- Same-key comparisons refuse mismatched keys.
- XGB runtime is profiled before long runs are trusted.
- LightGBM exists as a speed benchmark before expensive broad GBM sweeps.
- Backtest artifacts link to MLflow and the internal registry.
