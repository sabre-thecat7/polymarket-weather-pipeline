# Current TODO

> Last updated: 2026-04-30
> Scope: current operating queue only. Historical wave backlog was moved to `docs/archive/TODO_LEGACY_2026-04-23.md`.
> Runtime impact: none.

---

## Source Of Truth

| Area | Current Document |
|---|---|
| V3 architecture | `docs/ARCHITECTURE_V3.md` |
| V3 implementation phases | `docs/REFACTOR_GUIDE.md` |
| Current V2 live architecture | `docs/ARCHITECTURE_V2.md` |
| Current PF/model promotion plan | `docs/PF_1_5_MODEL_ONBOARDING.md` |
| NO-only live roster + D-1 routing rebalance | `docs/STORIES.md` |
| Restart / post-reset operations | `docs/POST_RESTART_RUNBOOK.md` |
| V3 resilience | `docs/V3_RESILIENCE_RUNBOOK.md` |
| V3 Valkey hot cache | `docs/V3_HOT_CACHE_CONTRACT.md` |
| V3 Postgres approval | `docs/V3_POSTGRES_APPROVAL.md` |
| V3 model governance | `docs/V3_MODEL_GOVERNANCE.md` |
| V3 model observatory dashboard | `docs/V3_MODEL_OBSERVATORY.md` |
| V3 training/backtest | `docs/V3_TRAINING_BACKTEST_PLAN.md` |
| V3 Phase 0 implementation plan | `docs/V3_PHASE0_IMPLEMENTATION_PLAN.md` |
| V3 Phase 0 contract freeze | `docs/V3_PHASE0_CONTRACT_FREEZE.md` |
| V3 Phase 1 implementation plan | `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md` |
| Wallet intelligence sidecar | `docs/STORIES.md` Story WI-1 and `scripts/sync_wallet_intelligence.py` |
| Active implementation log | `docs/STORIES.md` |

---

## Immediate Queue Before V3 Implementation

| Priority | Item | Done When | Status |
|---|---|---|---|
| 1 | Finish NO-only live roster + D-1 routing rollout validation | Story NR-6 validators, exact-policy replay, frozen-live observation, capped-live reconcile, and 3-day watch are complete | Restart complete; first-cycle policy watch passed with 0 accepted/filled YES, non-D1, or NO `70-85c` live BUYs. Capped-XGB runtime observation and 3-day watch remain active. |
| 2 | Set probation readiness env during rollout | `V2_LIVE_PROBATION_READY_CITIES` is explicitly set for Lagos, Guangzhou, and Kuala Lumpur only after the rollout checklist accepts them | Readiness checker passes for all three cities; env gate remains fail-closed by default |
| 3 | Run capped-live NO-only rollout and 3-day watch | Zero accepted/filled YES BUYs, zero accepted/filled D-0 BUYs, zero accepted/filled live NO `70-85c` BUYs, capped XGB D-1 NO accepted/rejected counts visible, clean CLOB/DB reconcile, and daily live PF/reject telemetry reported | Active in Story NR-6; first-cycle watch passed, XGB live count was 0, continue daily monitoring. |
| 4 | Patch stale Strategy G / XGB-primary language in `ARCHITECTURE_V2.md` | V2 doc no longer contradicts OLS live anchor and XGB shadow-only posture | Done |
| 5 | Add `docs/README.md` source-of-truth index | New contributors know which docs are current vs archived | Done |
| 6 | Run a docs link/stale-term sanity pass | Active docs do not point to moved strategy/Wave 9 files except as archive references | Done |
| 7 | Finish CLOB V2 cutover sign-off | Focused tests, V2 validators, post-restart health, manual BUY/cancel proof, scoped BUY proof, tracked SELL proof, and monitoring/runbook updates are complete | Done; monitor in `docs/STORIES.md` |
| 8 | Freeze V2 contract for V3 Phase 0 | Live product, data sources, DBs, Redis keys, OMS boundaries, and evidence artifacts are listed | Done; freeze doc and snapshot committed: `reports/v3_contract_snapshot_20260430_055713.json`. |
| 9 | Start V3 Phase 1 | `weather_quant/` package skeleton, core types, ids, time/temp utilities, and no-side-effect import smoke | Stories planned in `docs/STORIES.md`; implementation plan ready in `docs/superpowers/plans/2026-04-30-v3-phase1-skeleton-core-types.md`. |

---

## Operating Watch List

| Cadence | Check | Source |
|---|---|---|
| Each signal cycle during first day after NO-only restart | Confirm 0 accepted/filled YES BUYs, 0 accepted/filled D-0 BUYs, 0 accepted/filled live NO `70-85c` BUYs, 0 duplicate active same-key BUYs, and capped-XGB counts visible | `docs/STORIES.md` Story NR-6 and `scripts.validate_v2_execution` |
| Daily | V2 health, post-reset gate after any restart, collector freshness, CLOB reconcile | `docs/POST_RESTART_RUNBOOK.md` |
| Daily for 3 days after CLOB V2 cutover | Live BUY/SELL reconcile, wallet drift, Story 23 validation, TP SELL chain, signal postability | `docs/STORIES.md` and `docs/POST_RESTART_RUNBOOK.md` |
| Daily | Live PF, dry/live gap, reject reasons, TP chain, XGB capped-live counts, XGB shadow coverage | `scripts.validate_v2_execution`, dashboard ops panels |
| Weekly | Same-key OLS/XGB recurring artifact | `docs/XGB_RECURRING_ANALYTICS.md` |
| Weekly | PF >= 1.5 model/sleeve governance | `docs/PF_1_5_MODEL_ONBOARDING.md` |
| Before V3 live canary | Recovery gate, Valkey contract, Postgres approval, shadow evidence | `docs/ARCHITECTURE_V3.md` and V3 contract docs |

---

## Historical Backlog

The old 2,000-line TODO mixed completed waves, stale go-live plans, old Strategy G assumptions, and active watch items. It is preserved at:

- `docs/archive/TODO_LEGACY_2026-04-23.md`

Use it for archaeology only. Do not treat it as current routing, sizing, storage, or model-governance truth.
