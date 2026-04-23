# Apr 22 Governance Package

Generated: 2026-04-21T21:19:39.353818+00:00
Epoch: 2026-04-07

## Artifact Index

- P6a scorecard markdown: `reports/p6a_region_lead_side_scorecard_20260421.md`
- P6a scorecard CSV: `reports/p6a_region_lead_side_scorecard_20260421.csv`
- Shadow filter markdown: `reports/shadow_filter_review_20260421_211916.md`
- Shadow filter CSV: `reports/shadow_filter_review_20260421_211916.csv`
- Lead-horizon context: `reports/lead_horizon_review_20260418.md`
- PF path context: `reports/pf_path_review_20260418.md`

## Joint Replay

- Overall PF: `1.16`
- Overall P&L: `+2662.62`
- Without top 10: `-1360.46`
- Positive dates: `16/29`
- Joint replay status: `NEEDS_WORK`
- Post-epoch slice: `1234` positions, `+2031.45`, `7/15` dates positive

## Alpha Decay

- D-1 positions replayed: `1325`
- Recommendation: `KEEP_HOLD_BASELINE`
- Hold vs alpha-decay delta: hold `+1902.98` / PF `1.18`, alpha `-262.50` / PF `0.96`, delta `-2165.48`
- INTL YES lotto delta: `-1235.64` vs hold baseline
- D-1 NO expensive delta: `-824.33` vs hold baseline

## Lead Horizon

- INTL D-1 remains baseline-positive: flat PnL +42.50, PF 1.22, WR 63.1%.
- US D-1 remains the weak live-relevant lead: flat PnL -3.68, PF 0.93, WR 56.7%.
- US D-1 NO is still the primary suppression candidate: 220 signals across 14 dates, gate `NEGATIVE / CI OVERLAPS`.
- INTL D-2 NO is still strongest in shadow, but remains research-only: flat PnL +116.94, PF 1.88.

## Shadow Filters

- `no_70_85c` -> `KEEP_SHADOW` (blocked PF `1.11`, passed PF `1.00`, p=`0.0367`)
- `edge_15pct` -> `DROP` (blocked PF `1.01`, passed PF `1.44`, p=`0.9998`)
- `cqr_caution` -> `INSUFFICIENT_DATA` (blocked PF `n/a`, passed PF `n/a`, p=`n/a`)
- `xgb_disagree` -> `PROMOTE` (blocked PF `1.01`, passed PF `1.11`, p=`0.0034`)

## Segment Kill/Scale

| Segment | Action | Gate | Flat PnL | PF | Signals | Dates | Dry Execution PnL | Dry Execution PF |
|---|---|---|---:|---:|---:|---:|---:|---:|
| INTL D-0 YES | SCALE_DOWN_OR_MONITOR | NEGATIVE / CI OVERLAPS | -4.06 | 0.89 | 354 | 14 | n/a | n/a |
| INTL D-2 YES | SCALE_DOWN_OR_MONITOR | NEGATIVE / CI OVERLAPS | -6.57 | 0.73 | 340 | 13 | n/a | n/a |
| US D-1 NO | SCALE_DOWN_OR_MONITOR | NEGATIVE / CI OVERLAPS | -3.71 | 0.92 | 220 | 14 | -277.10 | 0.84 |
| INTL D-0 NO | SCALE_CANDIDATE | PROMOTE CANDIDATE | +44.54 | 1.34 | 962 | 14 | n/a | n/a |
| INTL D-1 NO | SCALE_CANDIDATE | PROMOTE CANDIDATE | +42.05 | 1.24 | 1024 | 14 | +652.64 | 1.09 |
| INTL D-2 NO | SHADOW_PROMOTE_ONLY | PROMOTE CANDIDATE | +116.94 | 1.88 | 1220 | 13 | n/a | n/a |
| US D-2 NO | SHADOW_PROMOTE_ONLY | PROMOTE CANDIDATE | +14.89 | 1.89 | 146 | 13 | n/a | n/a |

## Governance Call

- Joint replay still fails at least one core replay gate; treat scale-up as deferred until concentration risk improves.
- Alpha decay is not a promotion candidate unless the hold-vs-decay delta turns positive on fresh D-1 data.
- Use the P6a kill/scale rows to govern region x lead x side sleeves; do not widen live routing from shadow-only D-2 evidence.
- Use the refreshed shadow filter artifact, not the Apr 20 checklist values, for filter governance.
