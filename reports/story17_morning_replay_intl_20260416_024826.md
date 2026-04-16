# Story 17 Morning Carried Replay

- Timestamp (UTC): 2026-04-16T02:48:26.368657+00:00
- Scope: intl
- Cities evaluated: 33
- Replay pass: 33
- Replay fail: 0
- Elapsed seconds: 0.08

## Replay criteria
- Morning status must be `flagged` with at least one carried position
- Add-block metric must increment (`morning_reval_blocked_adds >= 1`)
- No `story17_replay` signal rows should be logged for blocked combos

## Failed rows
- none
