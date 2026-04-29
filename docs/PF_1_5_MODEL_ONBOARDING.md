# PF 1.5 Model Onboarding Source Of Truth

> Last updated: 2026-04-27
> Scope: Polymarket weather highest-temperature strategy, current live product, model onboarding, and promotion gates.
> Runtime impact: none. This document is a plan and governance reference, not a routing, sizing, OMS, or publish-state change.

---

## Goal

Reach and sustain `PF >= 1.5` without expanding into noisy trades.

The working principle is simple: keep the live book narrow, add new exposure only through proven agreement gates, and make every new model beat OLS on the same market keys before it receives capital.

V3 model governance keeps this PF posture, but makes model proof more formal: frozen feature datasets, walk-forward backtests, MLflow experiment artifacts, an internal market lineage registry, and market-aware replay through payoff vectors. See `docs/V3_MODEL_GOVERNANCE.md` and `docs/V3_TRAINING_BACKTEST_PLAN.md`.

---

## Current Product

| Area | Current Posture |
|---|---|
| Live core | OLS INTL D-1 |
| Live sleeves | Selected INTL sleeves only |
| Current model anchor | OLS with sigma and isotonic probability calibration |
| XGB | Shadow / targeted D-1 guard evidence only |
| CatBoost | Not implemented yet; future shadow challenger |
| LightGBM | Not implemented yet; future shadow challenger |
| NWP | Confirmation and gate evidence, not broad live primary |
| D-2 | Research / candidate sleeve, not broad live expansion |
| US directional routing | Excluded from live until governance clears it |

---

## Current Evidence Read

| Finding | Action |
|---|---|
| OLS INTL D-1 remains the production anchor | Keep live and do not replace broadly |
| D-2 OLS/NWP agreement passes current candidate gates | Prepare capped canary sleeve |
| NWP-only NO is positive but thinner | Keep as secondary/watchlist candidate |
| Broad NWP does not clear the economics gate | Do not promote |
| D-0 and D-1 standalone NWP are weak | Do not promote |
| YES-only NWP is negative | Exclude |
| OLS/NWP conflicts are negative | Pass/no-trade |
| XGB same-key D-1 additive evidence has been weak | Keep shadow and monitor |
| Live YES has been the active risk area | Keep daily watch before sizing expansion |

Latest report-only candidate evidence: `reports/baseline_v2_gate_review_20260427_224520.md`.

---

## Promotion Gates

Use these gates before any model, sleeve, roster, sizing, or routing change.

| Gate | Requirement |
|---|---|
| Segment-grade minimum | 6+ resolved dates and 30+ rows |
| Candidate live gate | Positive P&L and `PF >= 1.5` on the target slice |
| Kill/disable gate | 10+ resolved dates and statistical support, normally `p < 0.05` |
| Same-key model comparison | Compare only identical city/date/bucket/side/lead keys |
| Post-epoch proof | Final decision evidence should use `market_date >= 2026-04-07` |
| Pre-fix data | Allowed for training and candidate discovery, not alone for live approval |
| Resolver | WU daily max is the label/resolver only, not a live feature |
| Forecast cutoff | Models may use only forecasts available at or before signal time |

---

## Path To PF >= 1.5

| Priority | Action | Why |
|---|---|---|
| 1 | Keep OLS INTL D-1 as the live anchor | Known product and execution path |
| 2 | Add D-2 OLS/NWP agreement as a capped canary | Best current new sleeve evidence |
| 3 | Add cross-sleeve dedup and exposure caps | Prevent D-2 and D-1 from doubling the same risk blindly |
| 4 | Keep conflict rows pass/no-trade | Current conflict evidence is negative |
| 5 | Keep NWP-only NO shadow/watchlist | Positive but below stronger live confidence |
| 6 | Watch or reduce weak live YES exposure | Live YES has been the main drag in recent reads |
| 7 | Keep broad NWP, standalone D-0/D-1 NWP, and YES-only NWP excluded | Current evidence is weak or negative |
| 8 | Onboard GBMs as shadow challengers | Needed for model selection, not immediate live routing |

---

## Model Onboarding Plan

Onboard models through shadow and same-key evidence first. Do not let new models route live capital directly.

| Step | Deliverable | Notes |
|---|---|---|
| 1 | Shadow model registry | Track `ols`, `xgb`, `catboost`, `lightgbm`, `nwp_raw`, and `nwp_calibrated` separately |
| 2 | Shared feature spec | Start CatBoost and LightGBM from the existing XGB feature set for fair comparison |
| 3 | Shadow prediction table | Store model, version, city, market date, lead, bucket, side, probability, edge, and cutoff timestamp |
| 4 | Same-key evaluator | Compare each challenger to OLS on identical market keys |
| 5 | Agreement tags | Emit `ols_model_agree`, `model_only`, `model_conflict`, and `ols_nwp_agree` |
| 6 | Daily/weekly report | Report PF, P&L, WR, Brier, coverage, and calibration by slice |
| 7 | Promotion review | Promote only repeated winning slices, not model families wholesale |

---

## Feature Starting Point For GBMs

Use the current XGB feature family as the first shared feature spec.

| Group | Features |
|---|---|
| NWP forecasts | ARPEGE, CMA GRAPES, ECMWF, GEM, GraphCast, GFS, ICON, JMA, UKMO; US also HRRR and NBM |
| Ensemble stats | Mean, standard deviation, range, count |
| Lead | Lead hours and lead days |
| City and season | City id, month, days since equinox, seasonal sine/cosine |
| Weather aux | Wind max, precipitation sum, shortwave radiation, sunshine, precip hours, gust, ET0, wind direction |
| Regime/memory | Yesterday actual, forecast drift, rolling bias, max absolute rolling bias, bias drift |

Initial model roles:

| Model | First Role |
|---|---|
| OLS | Champion and live anchor |
| XGB | Existing shadow challenger and targeted guard evidence |
| CatBoost | Shadow challenger for categorical/city/lead interactions |
| LightGBM | Shadow challenger and fast tabular benchmark |
| NWP raw/calibrated | Confirmation and reliability gate |

---

## D-2 Canary Design

The D-2 sleeve may run alongside OLS D-1 only as a separate canary sleeve.

| Control | Rule |
|---|---|
| Scope | INTL only at first |
| Gate | OLS D-2 and NWP D-2 agree on the same bucket/side |
| Sizing | Small fixed canary cap, below normal D-1 sizing |
| Daily cap | Separate canary daily spend cap |
| Dedup key | City + market date + bucket + side |
| If D-2 entered and D-1 later agrees | D-1 may add only if total exposure remains under cap |
| If D-2 entered and D-1 later conflicts | Do not add; flag for review |
| If D-1 already exists and D-2 fires later | Skip D-2 |
| Rollback | One config flag disables new D-2 entries |

---

## What Not To Do

| Do Not | Reason |
|---|---|
| Replace OLS broadly with a GBM | Current evidence does not justify broad replacement |
| Promote model-only GBM signals directly | High overfit and execution-risk potential |
| Use pre-fix data alone for go-live | It mixes old strategy/runtime regimes |
| Use WU as a live feature | WU is the resolver/label source |
| Trade OLS/NWP conflicts | Current evidence says conflict rows lose |
| Re-enable US directional routing from this workstream | US remains excluded pending separate governance |
| Reengineer the execution layer | Needed work is a sleeve/gating layer above OMS, plus caps and dedup |

---

## Action Queue

| Order | Work Item | Done When |
|---|---|---|
| 1 | Create explicit live sleeve manifest | Current OLS INTL D-1 and live sleeves are declared in one place |
| 2 | Add shadow registry entries for XGB, CatBoost, LightGBM, raw NWP, calibrated NWP | All challengers have stable model/source ids |
| 3 | Add CatBoost and LightGBM shadow training/inference | Predictions are generated without live routing |
| 4 | Persist shadow predictions and agreement tags | Same-key comparison can be rerun without guesswork |
| 5 | Build challenger comparison report | OLS vs each model is reported by lead, side, city, tier, and agreement type |
| 6 | Prepare D-2 OLS/NWP canary config | Caps, dedup, tags, and rollback are explicit |
| 7 | Validate execution and live integrity | `validate_v2_execution`, live reconcile, post-restart gate, and TP audit pass |
| 8 | Review promotion gates | Only slices with repeated PF >= 1.5 evidence move from shadow to canary/live |

---

## Recurring Review Cadence

| Cadence | Review |
|---|---|
| Daily | Execution health, live integrity, live YES risk, XGB/shadow coverage |
| Weekly | WU baseline_v2 gate review, XGB all-lead artifact, lineage evaluation ledger |
| Monthly | Challenger trend rollup across artifacts |
| Event-driven | Full post-restart validation after any service reset |

Primary recurring checks are tracked in `docs/TODO.md` under Operating Watch List.

---

## Source Artifacts

| Artifact | Use |
|---|---|
| `docs/ARCHITECTURE_V2.md` | Current live architecture and execution boundaries |
| `docs/TODO.md` | Current short TODO, operational cadence, and live watch list |
| `docs/STORIES.md` | Phase/story status and recent implementation notes |
| `docs/WAVE10_DESIGN.md` | Model lineage and same-key evaluation design |
| `docs/XGB_RECURRING_ANALYTICS.md` | XGB recurring governance loop |
| `reports/baseline_v2_gate_review_20260427_224520.md` | Latest D-2 OLS/NWP and NWP-only NO candidate gate review |
| `reports/xgb_ols_post_epoch_20260423_043217.md` | Latest XGB-vs-OLS all-lead artifact |

---

## Decision Summary

The fastest credible path to `PF >= 1.5` is:

1. Keep OLS INTL D-1 stable.
2. Add D-2 OLS/NWP agreement as a capped canary.
3. Reduce or cap weak live YES exposure only after the daily evidence matures.
4. Onboard XGB, CatBoost, and LightGBM as shadow challengers.
5. Promote only same-key agreement slices that repeatedly beat OLS and clear the PF gate.
