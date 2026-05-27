# D0 XGB Wallet-Intelligence Strategy Layer Design

**Date:** 2026-05-27
**Status:** Draft for review
**Scope:** D0 highest-temperature strategy selection, analytics, and live-gating design. D1/D2 remain shadow benchmarks only.

## Problem

The current broad D0 XGB running-max sleeve is not yet a proven profitable live strategy. It emits many exact `lead_hours == 0` signals and can place orders, but realized strategy performance is noisy, TP sell behavior only became operationally trustworthy recently, and open MTM can dominate short-window PnL.

Wallet analytics show that strong wallets are not simply picking one bucket from a static model. They appear to exploit timing, bucket shape, market lag, local-day weather state, and near-resolution repricing. We need to learn those strategy patterns and use them as a confirmation layer over D0 XGB, not copy wallet trades.

## Goals

- Make live strategy selection D0-first until D0 is profitable and measurable.
- Use wallet intelligence to infer profitable pattern classes, not to copy wallet orders.
- Keep D0 XGB as the candidate model engine, but route only candidates that match strong learned strategy patterns.
- Keep D1/D2 OLS and XGB as shadow analytics until they demonstrate additive value again.
- Separate clean post-fix performance from pre-fix or transition-period TP pollution.
- Produce recurring analytics that explain whether losses come from model edge, source quality, timing, execution, TP behavior, or concentration.

## Non-Goals

- Do not copy wallet orders one-for-one.
- Do not enable D1/D2 live exposure in this design.
- Do not change OMS, CLOB execution, or risk caps without a separate implementation plan.
- Do not treat Open-Meteo proxy or NWS latest as equal to fresh WU/IEM/METAR running-max evidence.
- Do not judge TP strategy quality using periods where TP sells were not actually posted and visible.

## Live Strategy Posture

| What | Why | How |
|---|---|---|
| Live universe | D0 is the priority | Only exact `lead_hours == 0` candidates can be considered for live routing |
| Model source | XGB remains the D0 candidate generator | XGB supplies probability, edge, side, bucket, city/date, and tier |
| Wallet intelligence | Pattern learning, not copy trading | Derive strategy tags from historical smart-wallet behavior: timing, side, bucket shape, city, price, and exit behavior |
| D1/D2 | Not currently earning live risk | Keep D1/D2 OLS/XGB as shadow reports only |
| TP | Required for D0 profitability review | Track trigger, posted sell, CLOB id, exchange visibility, fill/cancel, and residual exposure |

## Wallet-Intelligence Pattern Layer

The wallet layer should output research and live-gating features, not order instructions.

Candidate pattern features:

- wallet-style local lead-to-peak bucket;
- wallet-style local market time;
- side preference by city and bucket shape;
- same-day running-max state at or near entry;
- price band and bucket tier;
- edge bucket at signal time;
- market lag or repricing gap;
- smart-wallet presence or absence for similar historical setups;
- smart-wallet avoid pattern for setups that looked model-positive but lost historically;
- exit behavior proxy: whether wallet cohorts tend to harvest before settlement or hold to resolve.

Pattern labels should be explicit:

- `wallet_pattern_strong`;
- `wallet_pattern_neutral`;
- `wallet_pattern_avoid`;
- `wallet_pattern_unknown`.

These labels are not wallet-following signals. They are strategy-context tags learned from past wallet behavior.

## D0 XGB Candidate Gate

A candidate can be considered live only if all base gates pass:

| Gate | Live Requirement |
|---|---|
| Lead | `lead_hours == 0` exactly |
| Model | `signal_source == xgb` and current D0 XGB policy slice passes |
| Source | Fresh `wu_intraday`, `iem_asos`, or `metar`; reduced-confidence `nws_latest`; block `open_meteo_proxy` unless separately approved |
| Time | City-local market date and local time must be available; no UTC/local-day ambiguity |
| TP readiness | Fixed-TP monitor must be active, sell proof metrics healthy, and no stale tracked-trigger backlog |
| Exposure | City/date/side concentration must fit the D0 XGB budget and same-key exposure caps |
| Wallet pattern | Candidate must be `wallet_pattern_strong` or pass a measured neutral rule; block `wallet_pattern_avoid` |

Initial conservative live posture:

- NO side can remain live only when wallet-pattern and source gates pass.
- YES side should be stricter because clean fixed-TP YES exits are not yet proven. YES can route only when wallet-pattern is strong, source is fresh, price/tier is in the approved slice, and TP sell proof is green.
- All other D0 XGB candidates continue as shadow-only for comparison.

## Clean Measurement Windows

Performance reports must separate these windows:

| Window | Use |
|---|---|
| Pre-2026-05-25 | Dirty history; exclude from live-strategy PF decisions |
| 2026-05-25 through first proven D0 XGB fixed-TP sell fill | Transition window; review separately |
| From first proven D0 XGB fixed-TP sell fill onward | Clean TP-proven window |
| Post latest restart | Operational sanity window; useful but often too small for PF conclusions |

Reports must show both:

- closed-only PF/PnL;
- closed plus open MTM PF/PnL.

Closed-only answers realized performance. Open MTM answers current risk and dashboard pain.

## Analytics Requirements

Recurring analytics must compare:

- raw D0 XGB live candidates;
- D0 XGB candidates with wallet-pattern confirmation;
- D0 XGB candidates tagged wallet-pattern avoid;
- accepted live orders versus rejected/shadow candidates;
- YES versus NO;
- source: WU intraday, IEM/ASOS, METAR, NWS latest, Open-Meteo proxy;
- price tier and edge bucket;
- local hour and hours-to-peak;
- city/date concentration;
- TP state: no trigger, triggered, sell posted, sell visible, filled, cancelled, residual open.

Minimum daily outputs:

- D0 XGB wallet-pattern PF/PnL by side, city, tier, edge bucket, source, and local time.
- D0 XGB TP clean-window report using the proven-TP cutoff.
- Wallet-pattern shadow comparison: model-only versus wallet-pattern-confirmed versus wallet-pattern-avoid.
- D1/D2 OLS/XGB shadow scoreboard, no live routing.

## Promotion and Kill Rules

Live sizing should not increase until the clean window has enough observations.

Proposed decision rules:

- Keep D0 live limited while clean closed count is small.
- Promote a side/source/tier only after it beats model-only and wallet-pattern-neutral slices on closed PF and open-MTM risk.
- Demote or shadow any side/source/tier where wallet-pattern-avoid outperforms wallet-pattern-strong, because that means the learned pattern is wrong.
- Block any source with repeated source-quality misses against WU settlement.
- Block any TP segment with triggered positions but no visible CLOB sell order.

## Dashboard and Operator Expectations

The dashboard should make the strategy state clear:

- `D0_XGB_WALLET_PATTERN_STRONG`;
- `D0_XGB_WALLET_PATTERN_NEUTRAL`;
- `D0_XGB_WALLET_PATTERN_AVOID`;
- `D0_XGB_MODEL_ONLY_SHADOW`;
- `D0_XGB_FIXED_TP_TRIGGERED`;
- `D0_XGB_FIXED_TP_SELL_POSTED`;
- `D0_XGB_FIXED_TP_FILLED`;
- `D0_XGB_FIXED_TP_CANCELLED_STALE`.

The operator should be able to answer:

- Did this trade pass because of model-only or wallet-pattern confirmation?
- Was the running-max source trusted?
- Was TP expected to harvest it?
- Did the sell order actually post and fill?
- Is loss coming from bad entries, bad source, no TP trigger, stale TP sell, or concentration?

## Testing and Verification

Required implementation tests for a later plan:

- wallet-pattern classifier unit tests;
- D0 XGB gate tests for strong, neutral, avoid, and unknown wallet-pattern labels;
- source gate tests for WU/IEM/METAR/NWS/Open-Meteo;
- clean-window analytics tests;
- TP proof analytics tests;
- dashboard label tests;
- end-to-end dry run proving wallet-pattern-confirmed D0 XGB candidates are routed while model-only and avoid candidates remain shadow.

## Open Questions for Implementation Plan

- Which watched wallets define the initial smart-wallet cohort?
- What minimum historical sample is required before a wallet-pattern tag can be `strong` or `avoid` instead of `unknown`?
- Should neutral wallet-pattern candidates route at reduced size or stay shadow until clean PF improves?
- Should YES stay fully shadow until at least one clean fixed-TP YES sell fills?

## Approval Gate

This spec approves the design direction only. Implementation requires a separate plan before code changes.
