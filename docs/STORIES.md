# Phase: Strategy J Implementation
Mode: story
Started: 2026-04-06
Last updated: 2026-04-06

---

## Story 1: Lotto TP 3x
Status: done

As the position manager, I want lotto TP activation at 3x so that 96% of lotto positions lock in profit from intraday bounces.

Acceptance criteria:
- [x] EXIT_RULES yes_lotto activation: 8.0 → 3.0
- [x] EXIT_RULES yes_lotto_tail activation: 8.0 → 3.0
- [x] Test updated

### Chunks:
- [x] Config change + test fix — verified (213 tests passing)

E2e tests: passing
Docs updated: yes (CHANGELOG.md)

---

## Story 2: Shadow Filters (log-only)
Status: done

As the signal engine, I want to log what Strategy J filters WOULD block without actually blocking, so that we can collect 2 weeks of data for statistical tests.

Acceptance criteria:
- [x] NO 70-85c dead zone logged as SHADOW_FILTER
- [x] XGB confirmation for NO logged
- [x] CQR caution for NO logged
- [x] Edge >15% logged
- [x] No trades actually blocked
- [x] Each filter logs INFO with city, bucket, side, entry, edge, tags

### Chunks:
- [x] Shadow filter block in signal_engine.py after side determination — verified

Note: Filters are NOT blocking trades. Review Apr 20 with stat tests.
Confirmed working: Chicago xgb_disagree, NYC edge_15pct, NYC no_70_85c logged on first cycle.

E2e tests: manual verify (logs confirm)
Docs updated: yes

---

## Story 3: Infrastructure Safety
Status: done

As the V2 system, I want PID lockfile and WAL checkpoint.

Acceptance criteria:
- [x] PID lockfile at /tmp/polymarket_v2.lock
- [x] Stale lockfile detection (checks if old PID alive)
- [x] WAL checkpoint PASSIVE every 6h in trainer loop
- [x] PRAGMA journal_size_limit=1GB

### Chunks:
- [x] PID lockfile in v2/main.py — verified (1 process running)
- [x] WAL checkpoint + journal_size_limit in model_trainer.py — verified

E2e tests: manual verify (1 V2 process, WAL clean)
Docs updated: yes

---

## Story 4: Merge + Clean Restart
Status: done

Acceptance criteria:
- [x] All tests pass (213/213)
- [x] Branch merged to main (5 commits)
- [x] V2 restarted with 1 process
- [x] XGB models loaded (US 36 features, INTL 34 features)
- [x] Shadow filters logging
- [x] No feature mismatch errors
- [x] Stale global XGB model (37 features) deleted

### Chunks:
- [x] Regression test — 213 passed
- [x] Merge feat/xgb-calibration-fix → main
- [x] Delete stale global XGB (id=1)
- [x] Restart V2 — verified healthy

E2e tests: passing (health check)
Docs updated: yes

---

## Previous Phase (archived)
See XGB Calibration Fix commits (same branch):
- XGB dead features removed (is_celsius, HRRR/NBM INTL)
- Isotonic calibration extended to XGB
- O(n²) rolling bias → bisect fix
- Dashboard date filter
- A/B comparison + edge analysis
