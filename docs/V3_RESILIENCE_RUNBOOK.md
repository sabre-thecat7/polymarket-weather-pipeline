# V3 Resilience Runbook

> Status: planning contract for V3 recovery automation
> Last updated: 2026-04-28
> Runtime impact: none. This document does not change launchd, OMS, routing, collectors, or live trading.

---

## Decision

The system may auto-start after power returns. It may not auto-submit new live orders until the recovery gate is green.

Safe mode is a valid production state:

```text
collect data + reconcile CLOB + update reports + alert
no new live orders
```

---

## Recovery Flow

```mermaid
flowchart TD
  Power[Power Returns / Mac Boots] --> Launchd[launchd Starts Services]
  Launchd --> Gate[Recovery Gate]
  Gate --> Checks{Critical Checks Green?}
  Checks -- No --> Safe[Safe Mode\nNo New Orders]
  Checks -- Yes --> Live[Resume Live Trading]
  Live --> Monitor[Health / Drift / PF / Risk Monitoring]
  Monitor --> Fail{Critical Failure?}
  Fail -- Yes --> Safe
  Fail -- No --> Live
```

Launchd should supervise V2/V3 services. The watchdog should ask launchd to restart services, not create a separate `subprocess.Popen` production path.

---

## Boot Gate

| Gate | Required Checks | Block New Orders If |
|---|---|---|
| Machine | auto-restart enabled, disk writable, free space healthy, clock synced, network/DNS healthy | disk, time, or network is unhealthy |
| Process | exactly one V2 process, no crash loop, expected commit/version visible | zero/multiple V2 processes or repeated crashes |
| Dashboard/API | core health endpoints reachable | dashboard failure hides live state or blocks operator visibility |
| DB | integrity/schema checks pass, latest backup exists, no half migration, WAL/checkpoint sane | DB integrity, migration, or backup check fails |
| Valkey | reachable, hydrated, required key families present, BBO/freshness keys not stale | required hot state is missing or stale |
| CLOB | REST reachable, websocket fresh, wallet readable, open orders/fills reconciled | CLOB unreachable or reconcile mismatch is unresolved |
| Weather | forecast and obs freshness pass for live cities | model input freshness is unsafe |
| Model | model load succeeds, feature validation has no criticals | required model unavailable or invalid |
| Risk | daily loss cap, exposure cap, bankroll sanity, dedup, kill switch | risk state is missing, breached, or unknown |

---

## Safe Mode

Safe mode permits:

- source collection
- DB writes for incoming facts
- Valkey hydration attempts
- CLOB reconcile
- dashboard/report updates
- alerts
- shadow decisions clearly marked non-live

Safe mode blocks:

- new live order submission
- live order size increases
- canary promotion
- config-driven live scope expansion
- auto-live resume

Manual override should require explicit operator action and should be logged.

---

## CLOB Reconcile

Startup and recovery must reconcile:

| Check | Source Of Truth |
|---|---|
| Wallet balance | CLOB balance API |
| Open orders | CLOB REST |
| Fills/trades | CLOB notifications/trades API |
| Positions | CLOB holdings/trades, then local DB updated from CLOB |
| Stale orders | CLOB open orders plus local intent/event state |

If CLOB and DB disagree, CLOB wins. The local DB records the reconcile event and reason.

---

## Valkey Recovery

Valkey recovery order:

1. Verify Valkey is reachable.
2. Flush only if the recovery procedure explicitly chooses clean hydration.
3. Hydrate models, forecasts, obs, active tokens, risk mirrors, and market projections from durable sources.
4. Wait for fresh websocket BBO for required active tokens.
5. Check source age and key counts.
6. Mark recovery gate green only after required hot state is fresh.

Valkey is recoverable state. If flushing Valkey would lose canonical facts, those facts are in the wrong place.

---

## Incident Classes

| Incident | Default Action |
|---|---|
| Power loss/reboot | Start services, run gate, safe mode until green |
| Duplicate process | Block live, stop duplicate through launchd, reconcile |
| DB integrity failure | Block live, preserve files, restore or recover separately |
| Half migration | Block live, rollback or finish migration in staging-like procedure |
| Valkey stale/missing | Block live, hydrate, verify freshness |
| CLOB REST down | Block new orders, continue collection/reports |
| CLOB websocket stale | Block decisions requiring executable BBO |
| Model load failure | Block affected city/model/sleeve |
| Forecast/obs stale | Block affected city/date/lead decisions |
| Daily loss/exposure breach | Block live orders until operator review |

---

## Recurring Checks

| Cadence | Checks |
|---|---|
| Every minute | heartbeat age, process count, Valkey reachability, BBO freshness |
| Every cycle | forecast/obs age, model availability, CLOB websocket age |
| Every 5 minutes | wallet/open-order/fill reconcile summary |
| Daily | backup exists, restore-drill freshness, drift reports, PF/risk summary |
| After deploy/reboot | full boot gate plus V2/V3 validation |

---

## Acceptance Criteria

- Recovery gate returns `GREEN`, `WARN_SAFE`, or `BLOCK_LIVE`.
- Critical failures block new live orders.
- Duplicate process, stale Valkey, stale BBO, CLOB unreachable, DB mismatch, and model load failure are tested.
- Launchd remains the process supervisor.
- Safe mode is visible in dashboard/report output.
- Operator can see why live is blocked.
