# Trailing TP Activation Sweep — All Segments

**Date**: 2026-04-18
**Status**: Approved
**Scope**: Sweep TP activation multipliers across all segments (side, tier, edge, region, lead, city) to find optimal per-segment thresholds. Always show hold vs TP comparison.

## Background

Current TP thresholds are one-size-fits-few: YES lotto 3x, YES edge 3x, NO expensive 1.2x, NO core 1.5x. The `yes_edge_5_plus` simulation showed +$204 delta at 3x activation. We need to find optimal activation for EVERY segment, including NO positions which can also benefit from trailing exits on binary markets.

## Price Path Replay

For each resolved position (dry, post-epoch):
1. **BBO primary**: `bbo_history` by `(city, bucket, side)` — ~9,000 ticks/city/day
2. **Market snapshots fallback**: `market_snapshots` by `(city, market_date, bucket_label LIKE)` — ~100-140/day
3. Price normalization: YES uses `yes_price`, NO uses `1 - yes_price` (NO token cost)

For each position × each activation multiplier:
1. Walk price path chronologically
2. Compute token price: YES side = yes_price, NO side = 1 - yes_price
3. When token price reaches `entry_cost × activation_mult` → TP activates, start trailing
4. Track trail_peak (highest token price after activation)
5. When token price drops to `trail_peak × (1 - 0.15)` → sell 75% at that price
6. Remaining 25% holds to binary resolution
7. Compute both hold P&L and TP P&L

## Activation Grid

12 multipliers: `1.05, 1.10, 1.15, 1.20, 1.30, 1.50, 1.75, 2.0, 2.5, 3.0, 4.0, 5.0`

Fixed: pullback = 15%, take = 75%, holdback = 25% to binary.

## Segmentation

Every activation tested on every segment:

| Dimension | Buckets |
|-----------|---------|
| Side | YES, NO |
| Tier (entry price) | lotto <10¢, core 10-50¢, mid 50-70¢, expensive 70-85¢, very_exp 85¢+ |
| Edge | <3%, 3-5%, 5-7%, 7-10%, 10-15%, 15%+ |
| Region | US, INTL |
| Lead | D-0, D-1 |
| City | All (top/bottom 10 report) |

## Output Per Cell

For each segment × activation:
- N positions
- Activations (how many positions triggered)
- Hold P&L (baseline — no TP)
- TP P&L (with trailing exit)
- Delta (TP - Hold)
- Hold PF vs TP PF
- Wins where TP helped (losers saved)
- Wins where TP hurt (gains forfeited)

## Reports

Script: `scripts/analyze_tp_optimization.py`

1. **`tp_sweep_by_segment.md`** — Side × tier × activation matrix. Each cell shows hold P&L, TP P&L, delta. Highlights optimal activation per segment.
2. **`tp_sweep_by_region_lead.md`** — Region × lead × side × activation. Shows hold vs TP for each combo.
3. **`tp_optimal_summary.md`** — One row per segment with: optimal activation multiplier, hold P&L, TP P&L at optimal, delta, recommendation (enable/disable/shadow).

## Success Criteria

1. Find optimal activation per segment with at least 20 positions in that segment
2. Show hold vs TP side-by-side for every segment
3. Identify which NO segments benefit from TP (expected: expensive NO with small gains)
4. Identify which YES segments should NOT use TP (expected: expensive YES near 50¢)
5. Produce a concrete config recommendation table
