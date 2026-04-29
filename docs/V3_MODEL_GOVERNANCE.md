# V3 Model Governance

> Status: planning contract for V3 model lineage and promotion
> Last updated: 2026-04-28
> Runtime impact: none. This document does not change model serving, routing, sizing, OMS, or live trading.

---

## Decision

Use MLflow if it stays lightweight, but do not outsource market truth to MLflow.

| System | Owns |
|---|---|
| MLflow | experiment params, metrics, artifacts, plots, model files, run comparison |
| Internal registry | market key, resolver, entity profile, bucket schema, cutoff policy, feature spec hash, model version, calibration version, decision policy, payoff vector, evaluation run |
| Runtime serving | current V2 serving tables, Redis/Valkey mirrors, and V3 adapter contracts until deliberately migrated |

MLflow is the lab notebook and artifact shelf. The internal registry is the trading audit ledger.

---

## Promotion Rule

Promote slices, not model families.

No model receives capital because it is XGB, CatBoost, LightGBM, or fashionable. It receives capital only when it beats the incumbent on the same keys and clears economics and risk gates.

Required same-key dimensions:

- market key
- entity/city profile
- market date
- bucket
- side
- lead/horizon
- resolver
- feature cutoff policy
- calibration version
- decision policy

Empty or thin samples must render as `INSUFFICIENT DATA`, not zero, success, or vibes.

---

## Model Ladder

| Model / Source | Role | Promotion Rule |
|---|---|---|
| Climatology | Baseline 0 | Every useful model must beat it |
| NWP raw/consensus | Baseline 1 and agreement gate | Not broad live primary by default |
| OLS/Ridge MOS | Champion baseline and current live anchor | Stays champion until beaten same-key by slice |
| XGB | Existing shadow challenger | Needs lead-aware feature validation and same-key economics |
| LightGBM | Fast tabular challenger | Useful speed benchmark and challenger |
| CatBoost | Categorical/regime challenger | Useful for city/lead/regime interactions |
| Calibrated ensemble/CDF blend | Later candidate | Only after individual models are reproducible |

---

## Drift Taxonomy

| Drift | Question | Examples |
|---|---|---|
| Source drift | Did source data behavior change? | missing NWP model, station outage, WU resolver shift |
| Feature drift | Did feature distributions change? | lead availability, forecast spread, rolling bias regime |
| Prediction drift | Did model output distribution shift? | probability compression, overconfident tails |
| Resolved performance drift | Did actual scoring degrade? | MAE, Brier, CRPS, calibration worsening |
| Baseline-gap drift | Did model advantage versus baseline shrink? | OLS no longer beats NWP or market-implied probabilities |
| Execution drift | Did theoretical edge stop filling or slip badly? | fill rate, slippage, rejects, adverse selection |
| Market drift | Did Polymarket pricing behavior change? | spreads wider, depth thinner, longshot bias changes |
| System drift | Did runtime behavior differ from intended code/config? | stale deployment, duplicate process, stale Valkey |

The future Model Observatory should visualize these drift categories alongside performance metrics so deterioration is visible before it becomes a P&L surprise.

Reference: `docs/V3_MODEL_OBSERVATORY.md`.

Drift should produce warnings, blocks, or review tasks. It should not become decorative telemetry that nobody reads.

---

## Metrics

Report model quality and trading quality separately.

| Family | Metrics |
|---|---|
| Weather accuracy | MAE, RMSE, bias, CRPS, PIT |
| Probability quality | Brier, log loss, ECE, calibration curve |
| Market-relative quality | Brier skill vs market, edge calibration, coverage |
| Trading economics | P&L, PF, ROI, win rate, expectancy, max drawdown |
| Execution quality | fill rate, slippage, rejection rate, adverse selection |
| Governance | sample count, resolved dates, same-key coverage |

---

## Gates

| Gate | Requirement |
|---|---|
| Segment-grade minimum | 6+ resolved dates and 30+ rows before candidate claims |
| Candidate live gate | Positive P&L and `PF >= 1.5` on the target slice |
| Kill/disable gate | 10+ resolved dates and statistical support, normally `p < 0.05` |
| Same-key gate | Identical city/date/bucket/side/lead/market key/resolver |
| Cutoff gate | Features available at or before decision time |
| Resolver gate | WU daily max is label/resolver only, never live feature |
| Baseline gate | Challenger beats simpler baselines before promotion |
| Execution gate | Fill/slippage/reject evidence supports executable edge |

---

## Registry Records

Minimum records:

| Record | Required Fields |
|---|---|
| Market spec | platform, domain, market type, resolver, bucket schema, hash |
| Entity profile | city/entity id, station, timezone, unit, active dates, hash |
| Feature spec | feature list, transforms, model source rules, cutoff policy, hash |
| Training run | model family, train window, code version, data signature, diagnostics |
| Model version | artifact URI/hash, feature spec, entity profile, publish status |
| Calibration version | calibration kind, scope, params hash, train window |
| Evaluation run | same-key policy, score window, resolver, created time |
| Evaluation slice | segment keys, model version, counts, scores, economics |

---

## Acceptance Criteria

- MLflow run ids and artifact URIs can be linked from internal registry rows.
- Same-key evaluator rejects mixed keys unless explicitly marked cross-market.
- Drift reports separate source, feature, prediction, performance, baseline-gap, execution, market, and system drift.
- Promotion reports show `INSUFFICIENT DATA` for thin samples.
- No registry table becomes a live serving source without a separate approval.
