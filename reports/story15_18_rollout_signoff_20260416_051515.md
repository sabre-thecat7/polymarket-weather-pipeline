# Story 15-18 Staged Rollout Sign-off Package

Generated (UTC): 2026-04-16T05:15:15Z
Scope: Story 15 (ridge alpha selection), Story 16 (publish audit), Story 17 (morning carried re-eval), Story 18 (diagnostics and dashboard exposure)

## 1) Completed evidence artifacts on disk

- Story 15 comparison artifact:
  - reports/story15_alpha_comparison_20260415_234702.csv
  - reports/story15_alpha_comparison_20260415_234702.md
- Story 16 trainer dry-run artifact:
  - reports/story16_trainer_dry_run_intl_20260416_012927.csv
  - reports/story16_trainer_dry_run_intl_20260416_012927.md
- Story 17 replay artifact:
  - reports/story17_morning_replay_intl_20260416_024826.csv
  - reports/story17_morning_replay_intl_20260416_024826.md

## 2) Fresh regression verification (this session)

Command:
/Users/sabre/polymarket/.venv/bin/python -m pytest tests/test_v2.py::TestSignalEngine tests/test_ops_monitor.py tests/test_story18_diagnostics.py --override-ini addopts=''

Result:
- 47 passed in 1.27s

Note:
- A single flaky failure was encountered first due a hardcoded stale forecast timestamp in tests/test_v2.py::test_story17_morning_divergence_flags_and_blocks.
- Test stabilization applied: forecast ts now uses datetime.now(timezone.utc).isoformat().
- Regression rerun is fully green after this fix.

## 3) Live runtime and API checks (this session)

Single-instance V2 process:
- launchctl com.polymarket.v2 PID: 20608
- v2.main process count: 1

Dashboard API smoke:
- /api/bucket_probs?city=Taipei&date=2026-04-17&lead=all&mode=dry -> HTTP 200
- /api/ops-metrics?hours=1 -> HTTP 200
- Story 18 keys present in bucket_probs payload:
  - diagnostics
  - blocked_reasons
  - blocked_reasons_24h
- Wallet reconciliation keys present in ops-metrics payload:
  - wallet_usdc
  - deployed_live
  - committed_live
  - wallet_expected_usdc
  - wallet_drift_usdc

Post-restart health gate:
- Command: /Users/sabre/polymarket/.venv/bin/python -m scripts.health_check --post-restart
- Overall: GO
- V2 heartbeat: fresh
- Redis connected
- Collector freshness: healthy
- DB readability/checks: healthy

## 4) Backup checkpoint snapshot

Latest backup artifacts currently listed:
- market_ts_2026-04-15.db.gz
- weather_2026-04-15.db.gz
- trading_2026-04-15.db.gz

Operator note:
- Apr 16 02:00 ET unattended cycle verification should still be checked after that schedule window elapses.

## 5) Rollout sign-off posture

- Story 18 diagnostics/API implementation is complete and live-smoke validated.
- Story 16 publish audit and Story 17 replay validations remain in place and reproducible.
- Story 15 remains in-progress by design for rollout governance: no live rollout without separate validation sign-off.

Recommended status:
- Ready for staged rollout sign-off review packet.
- Do not auto-promote Story 15 outputs to live without explicit sign-off on watchlist cities and thresholds.
