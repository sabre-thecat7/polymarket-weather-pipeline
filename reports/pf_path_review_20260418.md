# PF Path Review - 2026-04-18

Generated: 2026-04-18
Scope: assess whether the current implementation is on track for PF >= 1.5 and what remains to plausibly reach PF 2.0.

---

## Executive Summary

### Short answer

- The system appears to be on the path to PF >= 1.5.
- The implementation needed to claim PF >= 1.5 is mostly in place, but the result is not yet locked because the Apr 17 changes still need forward validation.
- The implementation needed for PF 2.0 is not complete.
- The next work should prioritize measurement integrity and governance before new strategy complexity.

### Why this is the right framing

There are two different questions:

1. Have the highest-impact PF 1.5 levers already been implemented?
2. Has the system already built the medium-term PF 2.0 path?

The answer to the first is mostly yes. The answer to the second is no.

### Current state from repo docs

- Latest operating note says live sleeve PF is 1.87 and broad dry PF is about 1.50.
- Earlier post-epoch review was weaker, with dry PF 1.40 overall and live PF 1.03.
- The gap between those two snapshots implies that the Apr 17 changes likely helped materially, but those gains still need forward holdout confirmation.

Interpretation:

- PF >= 1.5 is now plausible and may already be achieved in the latest operating slice.
- PF 2.0 is still aspirational and depends on work that is not yet built or not yet validated.

---

## Current PF Thesis

### What is likely carrying the current performance

These levers are already implemented and should be treated as the current PF stack:

1. NO sizing overlay and drawdown-aware risk controls.
2. YES lotto trailing TP live with tracked SELL plumbing.
3. Sigma removed from sizing while retained in probability generation.
4. Constrained model selector and candidate-vs-published trainer-cycle discipline.
5. Better live city selection and concentration in stronger INTL sleeves.
6. Story 23 model-bias serialization fix plus panel-gap safety checks.

### What should not be counted in the active PF stack yet

These are either shadow-only, statistically weak, or blocked:

1. Running max guard as a live exit mechanism.
2. XGB disagree veto as a validated PF contributor.
3. XGB fitted guard feature.
4. Region and segment governance as an automated allocator.
5. Medium-term model-accuracy improvements aimed at PF 2.0.

---

## Assessment Against PF >= 1.5

### Status

Rating: Yellow-Green

- Green on implementation completeness.
- Yellow on forward validation.

### Why implementation is mostly sufficient for 1.5

The repo already marks the following as done:

- P3 sizing overlay.
- P4 drawdown throttle and city concentration cap.
- H19 live lotto TP.
- H20 sigma removal from sizing.
- Story 21 constrained selector.
- Story 23 model-bias Redis fix.
- Live city expansion and reweighting.

That means the system is no longer waiting on a major missing execution or risk-control feature to get to 1.5. The remaining work for 1.5 is mostly evidence collection, monitoring, and selective governance.

### Why 1.5 is not yet fully secured

1. The stronger PF snapshot is very recent and partly post-fix.
2. The live edge is still concentrated in a relatively small set of INTL cities.
3. The model-bias fix and recent routing changes need clean forward data before they should be treated as durable.
4. Some governance gates remain pending on Apr 19 and Apr 22.

Conclusion:

- The system is on the path to PF >= 1.5.
- The main risk now is not missing a new feature. The main risk is overstating PF before the current stack is validated on enough post-fix dates.

---

## Assessment Against PF 2.0

### Status

Rating: Not yet built

### Why PF 2.0 is not just a stronger version of PF 1.5

PF 1.5 is being driven by execution cleanup, risk shaping, and better city selection.

PF 2.0, as described in the strategy docs, depends on a different layer:

1. Better model accuracy.
2. Better regime selection and capital concentration.
3. Cleaner segment governance.
4. Potentially a proven NO exit layer once validated.

### Medium-term PF 2.0 items still missing or incomplete

1. Yesterday-actual persistence feature.
2. Per-city rolling bias correction as a stable operating feature.
3. Better tail modeling or equivalent probability-quality improvements.
4. Conditional sizing tied to model quality or recent MAE.
5. Region scorecard and shadow-governance automation.
6. Auto-tier epoch filter plus persistence.
7. Running max promotion and dedicated guard exit path, if it clears the OOS gate.

Conclusion:

- The current implementation is not enough to claim a built path to PF 2.0.
- The repo has a plausible PF 2.0 direction, but it is still a roadmap, not a shipped stack.

---

## Gap Audit

## A. Shipped and likely high impact

| Item | Status | Likely PF role | Confidence |
|---|---|---:|---:|
| P3 sizing overlay | DONE | Core 1.5 lever | High |
| P4 drawdown throttle + city cap | DONE | Core 1.5 protection | High |
| H19 YES lotto TP live | LIVE | Major contributor | High |
| H2 tracked SELL plumbing | DONE | Enables H19 to be real | High |
| H20 remove sigma from sizing | DONE | Meaningful PF improvement | High |
| Story 21 constrained selector | DONE | Model-quality protection | Medium |
| Story 23 model-bias fix | DONE | Prevents systemic cold-bias drag | Medium |
| Live city expansion and reweighting | DONE | Better sleeve concentration | Medium |

## B. Shipped but validation-bound

| Item | Status | Why not fully banked yet |
|---|---|---|
| Story 23 post-fix uplift | MONITOR | Needs forward holdout dates |
| Latest live PF 1.87 slice | MONITOR | Could be fragile or concentrated |
| INTL-heavy live book | MONITOR | Still dependent on a few strong cities |

## C. Shadow-only or blocked

| Item | Status | Why it is not baseline yet |
|---|---|---|
| Running max guard | SHADOW | Not promoted; no live exit path |
| Dedicated guard exit | BLOCKED | Deferred until OOS gate passes |
| XGB fitted guard feature | BLOCKED | Depends on validated running-max path |
| XGB disagree veto | ACTIVE in runtime but not evidence-grade | Current replay is inconclusive; should not be treated as a trusted PF lever |
| Shadow segment governance | COLLECTING | Needs more dates and formal pass/fail decisions |

## D. Still missing and relevant for PF 2.0

| Item | Status | Importance |
|---|---|---|
| Alpha decay analysis | TODO | Needed because D-1 is the engine |
| Region scorecard | TODO | Needed for systematic capital allocation |
| Auto-tier epoch filter + persistence | TODO | Needed to avoid legacy-contaminated decisions |
| Model-accuracy improvements from Step 5 | TODO | Explicit PF 2.0 path |
| XGB Brier and routing analysis | TODO | Needed before XGB becomes a trusted primary allocator |

---

## Operator Checklist - Apr 19 Review

Goal: determine whether current PF >= 1.5 evidence remains intact and whether the running max guard has earned the next build step.

### Part 1: Measurement integrity must be green first

Before making any PF decision:

1. Confirm Story 23 monitoring is green.
2. Reconcile live fills and fix any missing live position accounting.
3. Verify the TP SELL chain is still working end-to-end.
4. Confirm no panel-gap hard blocks or model-validation failures indicate model-state drift.

If any of the above are red, stop. Do not interpret PF until the data path is trustworthy.

### Part 2: Running max guard review

Question: is the guard real enough to move from shadow evidence into the next implementation stage?

Required pass conditions:

1. Net dollar delta positive.
2. Benefit/cost greater than 2.0.
3. Out-of-sample active-date hit rate at or above 70%.

Decision rules:

- If all three pass: proceed to build the dedicated guard exit path and the next fitted-feature work, but do not auto-flip it live on the same day.
- If one or more fail: keep shadow, inspect misses, and do not count running max in the PF roadmap yet.

### Part 3: XGB NO disagreement guard

Decision: do not treat it as a major Apr 19 go or no-go lever.

Reason:

- Current replay shows only a tiny in-sample effect.
- Trade-level and date-level tests are not significant.
- The more relevant threshold variable is xgb_edge, not raw XGB probability.
- This belongs in a shadow and telemetry refinement lane, not in the main PF 1.5 decision path.

### Apr 19 output you should want

Produce one of these three states:

1. Green: PF stack stable, Story 23 monitoring clean, running max clears OOS build gate.
2. Yellow: PF stack stable, but running max stays shadow and governance remains pending.
3. Red: monitoring or reconcile issues contaminate the evidence; pause new strategy moves.

Recommended expectation:

- Yellow is the most likely honest outcome.

---

## Operator Checklist - Apr 22 Review

Goal: determine whether PF >= 1.5 is sustained enough to scale governance decisions and what should enter the PF 2.0 workstream.

### Required review package

1. Re-run joint replay on the updated post-epoch window.
2. Check whether performance remains positive without over-reliance on a few top contributors.
3. Run alpha decay review for D-1 edge lifecycle.
4. Run region scorecard for region x side.
5. Make segment kill or scale decisions using the documented thresholds.

### Pass criteria for the PF 1.5 claim

All of the following should be directionally true:

1. Broad dry PF remains around or above 1.5.
2. Live PF remains healthy enough that the live sleeve is not contradicting the dry case.
3. The result is less concentrated than the earlier top-city-dependent snapshots.
4. No post-fix monitoring evidence suggests that the PF came from broken accounting or serialization drift.

### What Apr 22 should decide

1. Which region x side segments should be scaled, watched, or killed.
2. Whether the live book should remain current size or expand.
3. Whether the next build wave should stay execution-focused or shift to model-accuracy work.

### Recommended Apr 22 interpretation

- If PF >= 1.5 is sustained and concentration is acceptable: begin PF 2.0 build work.
- If PF is still good but overly concentrated: keep scale stable, prune weak sleeves, and defer broader expansion.
- If PF rolls back materially: halt new strategy features and re-audit the Apr 17 uplift stack.

---

## Recommended Build Order

### Phase 1: Protect the current 1.5

Do these before adding new strategy complexity:

1. Complete Story 23 post-fix monitoring.
2. Reconcile live fills and verify share counts.
3. Verify live TP SELL order to fill to position application chain.
4. Keep XGB disagreement from becoming a core PF dependency.
5. Keep running max in shadow until it clears the documented OOS gate.

Rationale:

- If the measurement path is wrong, every PF conclusion is noisy.

### Phase 2: Governance and pruning

1. Apr 19 running max OOS review.
2. Apr 22 segment kill or scale decisions.
3. Region x side governance.
4. Auto-tier epoch filter and persistence.

Rationale:

- The next real PF gain may come more from stopping weak sleeves than from inventing a new edge feature.

### Phase 3: Build the PF 2.0 layer

1. Yesterday-actual persistence feature.
2. Rolling bias correction with a single shared serialization contract.
3. Conditional sizing tied to recent model quality.
4. Better tail handling if calibration evidence supports it.
5. Running max live exit only if shadow evidence and exit plumbing both clear.

Rationale:

- PF 2.0 is primarily a model-quality and capital-allocation problem, not a missing execution primitive.

---

## What Not To Do Right Now

1. Do not promote the running max guard early just because the backtest was strong.
2. Do not anchor on the current XGB disagreement filter as if it is a proven protection layer.
3. Do not expand the live book further before the Apr 22 governance review.
4. Do not mix legacy and post-epoch evidence when making city or segment decisions.
5. Do not treat the most recent live PF slice as settled truth without post-fix forward days.

---

## Recommended Quant Stance

### For PF >= 1.5

Base case:

- On track.
- Mostly implemented.
- Needs validation and pruning, not a new strategy rewrite.

### For PF 2.0

Base case:

- Not yet built.
- Needs model-accuracy improvements and stronger governance.
- Running max and XGB guards are secondary until proven.

### If forced to choose the next single focus

Choose measurement integrity plus governance over new filters.

That means:

1. Story 23 post-fix monitoring.
2. Live reconcile and TP exit verification.
3. Apr 19 and Apr 22 governance reviews.
4. Then start the PF 2.0 model-quality wave.

---

## Final Conclusion

The system does appear to be on the path to PF >= 1.5, and the implementation needed for that target is largely in place.

However, the system is not yet in a state where PF 2.0 should be described as already implemented. The remaining work for 2.0 is substantive and should be treated as a new build wave centered on model quality, governance, and disciplined capital concentration.

The right near-term goal is not to add more moving parts.

The right near-term goal is to prove that the Apr 17 stack is real, durable, and measurable.