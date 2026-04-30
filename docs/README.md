# Documentation Index

> Last updated: 2026-04-28
> Purpose: declare current documentation ownership and keep stale planning docs from becoming accidental instructions.

---

## Current Source Of Truth

| Need | Use |
|---|---|
| V3 architecture | `docs/ARCHITECTURE_V3.md` |
| V3 refactor sequence and timeline | `docs/REFACTOR_GUIDE.md` |
| V3 Phase 0 developer handoff | `docs/V3_PHASE0_IMPLEMENTATION_PLAN.md` |
| V3 Phase 0 contract freeze | `docs/V3_PHASE0_CONTRACT_FREEZE.md` |
| Current V2 live architecture | `docs/ARCHITECTURE_V2.md` |
| Current PF/model promotion posture | `docs/PF_1_5_MODEL_ONBOARDING.md` |
| Future model observability dashboard | `docs/V3_MODEL_OBSERVATORY.md` |
| Current operational restart checks | `docs/POST_RESTART_RUNBOOK.md` |
| Current implementation log | `docs/STORIES.md` |
| Current short TODO | `docs/TODO.md` |
| Model lineage registry design | `docs/WAVE10_DESIGN.md` |
| XGB recurring analytics | `docs/XGB_RECURRING_ANALYTICS.md` |

---

## V3 Contract Documents

| Contract | Document |
|---|---|
| Architecture | `docs/ARCHITECTURE_V3.md` |
| Phase 0 contract-freeze implementation | `docs/V3_PHASE0_IMPLEMENTATION_PLAN.md` |
| Phase 0 frozen V2 contract | `docs/V3_PHASE0_CONTRACT_FREEZE.md` |
| Hot cache / Valkey | `docs/V3_HOT_CACHE_CONTRACT.md` |
| Postgres approval | `docs/V3_POSTGRES_APPROVAL.md` |
| Resilience / recovery | `docs/V3_RESILIENCE_RUNBOOK.md` |
| Model governance | `docs/V3_MODEL_GOVERNANCE.md` |
| Model observatory dashboard | `docs/V3_MODEL_OBSERVATORY.md` |
| Training and backtesting | `docs/V3_TRAINING_BACKTEST_PLAN.md` |

---

## Archived / Historical Docs

These are preserved for context, not current instructions:

| Historical Area | Archive |
|---|---|
| Old go-live and strategy playbook | `docs/archive/STRATEGY_AND_GO_LIVE_2026-04-19.md` |
| Old Wave 9 DB split design | `docs/archive/WAVE9_DESIGN_2026-04-06.md` |
| Old long TODO / wave backlog | `docs/archive/TODO_LEGACY_2026-04-23.md` |
| Older V1/V2 strategy and findings | `docs/archive/` |
| Superpowers plans/specs | `docs/superpowers/` |

---

## Rules

- Prefer current source-of-truth docs over archived docs.
- If a doc says XGB is primary live routing, treat it as stale unless `PF_1_5_MODEL_ONBOARDING.md` and `ARCHITECTURE_V2.md` agree.
- If a doc says Postgres is not on the roadmap, treat it as V2-era context. V3 target is Postgres after approval gates.
- If a doc says Redis but refers to V3 target design, translate that to Valkey-compatible hot cache.
- Do not use archived docs for live routing, sizing, deployment, or storage changes without re-validating against current docs.
