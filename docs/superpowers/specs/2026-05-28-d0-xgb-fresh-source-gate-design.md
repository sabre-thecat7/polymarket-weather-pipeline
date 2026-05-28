# D0 XGB Fresh Source Gate Design

**Date:** 2026-05-28
**Status:** Approved design
**Scope:** Live D0 XGB source/freshness gating, rejection taxonomy, and recurring analytics visibility. D0 XGB remains live.

## Problem

D0 XGB is still in live data collection and should stay online. The current source gate is too loose for D0 running-max trading because the default freshness threshold is 75 minutes, while the best live evidence so far is tied to source age at or below 15 minutes.

The current rejection reason `d0_xgb_running_max_source_stale` is also too broad. It does not clearly distinguish missing source, unknown source, disallowed source, invalid age, or stale age. That makes the dashboard and recurring analytics harder to use.

## Goals

- Keep D0 XGB live.
- Route live D0 XGB only when the running-max observation source is fresh and trusted.
- Allow only the top observed running-max sources for live D0 XGB:
  - `wu_intraday`
  - `iem_asos`
  - `metar`
- Require `observed_max_age_min <= 15.0` for live D0 XGB.
- Keep NWS and Open-Meteo in shadow/analytics, not live D0 XGB routing.
- Add explicit rejection reasons for source and age failures.
- Show accepted fresh-source orders clearly in dashboard and recurring analytics.

## Non-Goals

- Do not disable D0 XGB live.
- Do not change D0 XGB budgets, city lists, TP behavior, wallet-pattern mode, or edge gates in this change.
- Do not force-close existing positions.
- Do not treat WU daily settlement rows as WU intraday observations.
- Do not remove NWS or Open-Meteo from data collection or analytics.

## Approved Approach

Use a strict live source gate while keeping the strategy online.

| Rule | Live Behavior |
|---|---|
| D0 XGB enabled | Remains enabled through `V2_D0_XGB_LIVE_ENABLED` |
| Allowed sources | `wu_intraday`, `iem_asos`, `metar` |
| Freshness | `observed_max_age_min <= 15.0` |
| NWS latest | Shadow/analytics only |
| Open-Meteo proxy | Shadow/analytics only |
| Missing/unknown source | Reject live order |
| Invalid/stale age | Reject live order |

## Rejection Reasons

Replace broad source-stale handling with explicit categories.

| Reason | When |
|---|---|
| `d0_xgb_observed_source_missing` | `observed_max_source` is empty or null |
| `d0_xgb_observed_source_unknown` | Source does not normalize to a known source |
| `d0_xgb_observed_source_disallowed_nws` | Source normalizes to `nws_latest` |
| `d0_xgb_observed_source_disallowed_open_meteo` | Source normalizes to `open_meteo_proxy` |
| `d0_xgb_observed_source_disallowed` | Source is known but not in the live allowlist |
| `d0_xgb_observed_age_invalid` | Age is null, non-numeric, non-finite, or negative |
| `d0_xgb_observed_age_stale_gt_15m` | Age is above the live freshness limit |

Accepted orders should expose `source_age_bucket=fresh_le_15m` in reports where source-age buckets are shown.

## Data Flow

1. D0 running-max collector writes source-tagged observations.
2. Signal generation persists `observed_max_source` and `observed_max_age_min`.
3. OMS live D0 XGB policy normalizes the source.
4. OMS rejects non-allowed or stale source evidence before sizing or placement.
5. Replacement/revalidation logic applies the same live source gate before posting or refreshing orders.
6. Dashboard and recurring reports group accepted and rejected orders by source, age bucket, and reject reason.

## Source Policy

`wu_intraday` is rank 0 only when it is explicitly wired and fresh. If it is absent, the live gate should not infer WU from NWS or WU daily settlement data.

`iem_asos` is the preferred current observed source when WU intraday is unavailable.

`metar` is the second live fallback after IEM/ASOS.

`nws_latest` remains useful for diagnostics but should not route live D0 XGB until clean timestamp-aligned evidence improves.

`open_meteo_proxy` remains useful for model context and international coverage analysis, but it is not an observed resolver-aligned running-max source for live D0 XGB.

## Dashboard And Analytics

Dashboard and reports should make three things visible:

| What | Why |
|---|---|
| Accepted D0 XGB source and age bucket | Confirms live orders are using fresh allowed evidence |
| Rejected D0 XGB source reason | Shows whether trades are skipped because source is missing, unknown, disallowed, invalid, or stale |
| Source-level PF/PnL | Shows whether the stricter gate improves clean live performance |

Recurring analytics should continue to include NWS/Open-Meteo shadow slices so we can revisit the decision later without routing those sources live.

## Testing

Add or update regression tests for:

- `wu_intraday`, `iem_asos`, and `metar` accepted at age `<= 15.0`.
- Allowed sources rejected at age `> 15.0`.
- Missing source rejected as `d0_xgb_observed_source_missing`.
- Unknown source rejected as `d0_xgb_observed_source_unknown`.
- NWS rejected as `d0_xgb_observed_source_disallowed_nws`.
- Open-Meteo rejected as `d0_xgb_observed_source_disallowed_open_meteo`.
- Invalid age rejected as `d0_xgb_observed_age_invalid`.
- Existing D0 XGB live gates still apply: exact `lead_hours == 0`, XGB base variant, edge sign, price tier, city allowlist, and existing edge/tier blocks.
- Replacement/revalidation does not bypass the source/freshness gate.

## Rollout

1. Implement config constants for live allowed sources and max live source age.
2. Update D0 XGB reject-reason logic.
3. Update dashboard/report labels and recurring analytics docs.
4. Run regression tests for D0 XGB policy, source metadata, OMS routing, recurring analytics, and dashboard/report behavior.
5. Run `/health`, `/validate`, and D0 XGB recurring analytics after restart.
6. Watch first live cycle for accepted fresh-source D0 XGB orders or clear source/age rejection reasons.

## Success Criteria

- D0 XGB remains live.
- No live D0 XGB orders route with source `nws_latest`, `open_meteo_proxy`, missing source, or unknown source.
- No live D0 XGB orders route with `observed_max_age_min > 15.0`.
- Rejection reasons clearly distinguish source and age failure modes.
- Dashboard and recurring analytics show fresh accepted orders and skipped stale/disallowed candidates.
- Post-restart health and validate checks do not show new OMS/order-state issues.

## Follow-Up

After at least one clean day of data, review:

- PF/PnL by source for accepted fresh D0 XGB orders.
- Number of skipped candidates by source and age bucket.
- Whether WU intraday is actually appearing as `wu_intraday`.
- Whether IEM/ASOS and METAR fresh-source slices outperform stale/proxy slices.
- Whether any source gate is too strict for specific cities with reliable but slightly delayed observations.
