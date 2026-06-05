---
name: polymarket-ops
description: Use when the user asks /health, /validate, /edge-analysis, /post-reset, /new-market, live trading status, D0 XGB status, recurring analytics, Polymarket ops review, or weather-market onboarding.
---

# Polymarket Ops

Use this skill for operator workflows in `/Users/sabre/polymarket`.

Primary reference: `docs/OPS_COMMANDS.md`.

## Command Map

| User intent | Run first | Purpose |
|---|---|---|
| `/health` | `uv run python -m scripts.health_check --post-restart` | Process, collector, Redis, DB, and API health |
| `/validate` | `uv run python -m scripts.validate_v2_execution --hours 24` | Execution lifecycle, dry/live gap, XGB coverage, rejects |
| `/edge-analysis` | `uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h` | Current live D0 XGB performance plus D1 YES shadow analytics |
| `/post-reset` | `uv run python -m scripts.post_restart_recover` | Recovery after restart, reboot, DB maintenance, or process reset |
| `/new-market` | Read `.claude/skills/new-market/SKILL.md`, then run `uv run python -m scripts.agents.research_city --city "<CityName>" --lat <LAT> --lon <LON>` after coordinates are known | City source mapping before config/backfill |

## Required Summary Format

For analytical and ops summaries, use:

| What | Why | How |
|---|---|---|

## Current Posture

- D0 XGB running-max is live for exact `lead_hours = 0`.
- D0 XGB uses full base sizing by bypassing only the global drawdown throttle; router haircuts, budgets, duplicate gates, and CLOB checks still apply.
- D0 XGB live observed-source policy: WU/IEM remain `<=15m`, METAR is live-eligible through `<=20m`, and NWS/Open-Meteo/unknown sources are blocked from live BUYs.
- D1 YES lotto is shadow-only; live BUYs are paused by `V2_D1_YES_LOTTO_LIVE_ORDER_ENABLED=False`.
- Use `strategy_performance_daily` as the compact daily PnL/PF scoreboard for XGB D0 fixed TP, OLS D1, and OLS D2.
- D0 XGB live performance should be reviewed from May 21 or May 22 onward for cleaner analytics because May 20 includes rollout/fix residue.
- For D0 XGB minimum-size checks, use the `shares` and `posted_shares` columns. `size_usd / signal price` can look under 5 after posted-price rounding.
- Treat Open-Meteo observed running max as shadow/proxy analytics only unless a separate plan re-enables it.

## /health

Run:

```bash
uv run python -m scripts.health_check --post-restart
pgrep -fl 'v2\.main|scheduler\.py'
launchctl list | rg 'com\.polymarket\.weather|com\.polymarket\.v2'
```

## /validate

Run:

```bash
uv run python -m scripts.validate_v2_execution --hours 24
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

## /edge-analysis

Run:

```bash
uv run python -m scripts.run_recurring_analytics --name d0_xgb_live_24h
uv run python -m scripts.run_recurring_analytics --name strategy_performance_daily
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_shadow_24h
uv run python -m scripts.run_recurring_analytics --name xgb_ols_weekly
uv run python -m scripts.report_d0_xgb_running_max_metrics --mode live --hours 24 --json
```

Optional D1 YES live audit only:

```bash
uv run python -m scripts.run_recurring_analytics --name d1_yes_lotto_live_24h
```

Use `uv run python -m scripts.agents.edge_analysis --json` only as broad legacy context unless it is later updated to use the current D0 XGB live tables directly.

## /post-reset

Run:

```bash
uv run python -m scripts.post_restart_recover
uv run python -m scripts.post_restart_gate --json
```

If there are fill warnings, inspect before fixing:

```bash
uv run python -m scripts.reconcile_live --fills
uv run python -m scripts.reconcile_live --api-check
```

Run `--fix-fills` or `--fix-api` only after reviewing the exact discrepancy.

## /new-market

Use `.claude/skills/new-market/SKILL.md` and `docs/OPS_COMMANDS.md` as the detailed checklist.

Minimum gates:

- Confirm Polymarket market slug, city, unit, local date, and resolver source.
- Verify WU daily and WU intraday station/country mapping.
- Verify METAR/IEM station coverage for D0 running max.
- Label Open-Meteo as proxy if it is the only observation source.
- Backfill NWP, ERA5, atmospheric features, and WU daily labels.
- Run readiness and edge analysis before live allocation.
