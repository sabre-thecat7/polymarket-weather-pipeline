"""Run a policy matrix on resolved V2 dry-run positions.

Combines the existing hold/running-max replay with trade filters so we can score
candidate policies such as:
  - D-1 only
  - D-1 + NO edge floor
  - D-1 + NO running max guard
  - D-1 + drop NO 60-85c
  - Regional subsets

This script intentionally reuses scripts.sim_exit_strategies so the exit logic and
price-path replay stay identical to the validated single-strategy simulations.
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass

from db_router import get_conn
from scripts.sim_exit_strategies import load_positions, run_simulation

DRY_EPOCH_DATE = "2026-04-07"

log = logging.getLogger(__name__)


def load_v1_positions() -> list[dict]:
    """Normalize legacy V1 dry-run orders into the V2 position replay shape."""
    conn = get_conn("trading")
    try:
        rows = conn.execute(
            """
            SELECT id, ts, market_date, city, bucket, side, price, size_usd,
                   pnl, edge, lead_hours, local_hour, hours_to_peak
            FROM order_log
            WHERE status = 'dry_run' AND resolved = 1
            ORDER BY ts, id
            """
        ).fetchall()

        positions = []
        for row in rows:
            price = row[6] or 0.0
            size_usd = row[7] or 0.0
            if price <= 0 or size_usd <= 0:
                continue

            positions.append(
                {
                    "id": f"v1_{row[0]}",
                    "city": row[3] or "NYC",
                    "market_date": row[2],
                    "bucket": row[4],
                    "side": row[5],
                    "entry_price": price,
                    "cost_basis": size_usd,
                    "shares": size_usd / price if price > 0 else 0.0,
                    "pnl": row[8],
                    "created_at": row[1],
                    "exit_price": None,
                    "exit_ts": None,
                    "exit_strategy": "hold",
                    "clob_token_id": None,
                    "lead_hours": row[10] or 0,
                    "edge": row[9],
                    "signal_source": "v1",
                    "local_hour": row[11],
                    "hours_to_peak": row[12],
                    "source": "v1",
                }
            )

        return positions
    finally:
        conn.close()


def load_v2_positions() -> list[dict]:
    """Load normalized V2 dry positions and tag them with a source."""
    positions = load_positions()
    for pos in positions:
        pos["id"] = f"v2_{pos['id']}"
        pos["source"] = "v2"
    return positions


def _lead_label(pos: dict) -> str:
    lead = pos.get("lead_hours") or 0
    if lead < 12:
        return "D-0"
    if lead < 36:
        return "D-1"
    return "D-2"


def _region_label(pos: dict) -> str:
    return (
        "US"
        if pos.get("city")
        in {
            "NYC",
            "Chicago",
            "Dallas",
            "Miami",
            "Atlanta",
            "Seattle",
            "Toronto",
            "Austin",
            "Denver",
            "Houston",
            "Los Angeles",
            "San Francisco",
        }
        else "INTL"
    )


def _segment_label(pos: dict) -> str:
    entry = pos.get("entry_price") or 0.0
    side = pos.get("side")

    if side == "YES":
        if entry < 0.10:
            return "YES_lotto"
        if entry < 0.50:
            return "YES_core"
        return "YES_exp"

    if entry < 0.30:
        return "NO_cheap"
    if entry < 0.60:
        return "NO_mid"
    if entry < 0.85:
        return "NO_expensive"
    return "NO_very_exp"


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    leads: tuple[str, ...] | None = None
    regions: tuple[str, ...] | None = None
    min_no_edge: float | None = None
    min_yes_edge: float | None = None
    allowed_no_segments: tuple[str, ...] | None = None
    allowed_yes_segments: tuple[str, ...] | None = None
    sources: tuple[str, ...] | None = None
    no_exit: str = "hold"
    yes_exit: str = "hold"


def _default_scenarios() -> list[Scenario]:
    return [
        Scenario(
            "all_hold",
            "All leads, hold to binary",
        ),
        Scenario(
            "all_no_runmax",
            "All leads, running max for NO, hold YES",
            no_exit="running_max",
        ),
        Scenario(
            "d0_no_runmax",
            "D-0 only, running max for NO",
            leads=("D-0",),
            no_exit="running_max",
        ),
        Scenario(
            "d1_hold",
            "D-1 only, hold to binary",
            leads=("D-1",),
        ),
        Scenario(
            "d1_no_runmax",
            "D-1 only, running max for NO",
            leads=("D-1",),
            no_exit="running_max",
        ),
        Scenario(
            "d1_no_ge7_runmax",
            "D-1, NO edge >= 7%, running max for NO",
            leads=("D-1",),
            min_no_edge=0.07,
            no_exit="running_max",
        ),
        Scenario(
            "d1_no_ge10_runmax",
            "D-1, NO edge >= 10%, running max for NO",
            leads=("D-1",),
            min_no_edge=0.10,
            no_exit="running_max",
        ),
        Scenario(
            "d1_drop_no_60_85",
            "D-1, drop NO 60-85c, running max for NO",
            leads=("D-1",),
            allowed_no_segments=("NO_cheap", "NO_mid", "NO_very_exp"),
            no_exit="running_max",
        ),
        Scenario(
            "d1_no_ge7_drop_60_85",
            "D-1, NO edge >= 7%, drop NO 60-85c, running max for NO",
            leads=("D-1",),
            min_no_edge=0.07,
            allowed_no_segments=("NO_cheap", "NO_mid", "NO_very_exp"),
            no_exit="running_max",
        ),
        Scenario(
            "d1_intl_no_runmax",
            "D-1 INTL only, running max for NO",
            leads=("D-1",),
            regions=("INTL",),
            no_exit="running_max",
        ),
        Scenario(
            "d1_intl_no_ge7_runmax",
            "D-1 INTL, NO edge >= 7%, running max for NO",
            leads=("D-1",),
            regions=("INTL",),
            min_no_edge=0.07,
            no_exit="running_max",
        ),
        Scenario(
            "d1_intl_no_ge7_drop_60_85",
            "D-1 INTL, NO edge >= 7%, drop NO 60-85c, running max for NO",
            leads=("D-1",),
            regions=("INTL",),
            min_no_edge=0.07,
            allowed_no_segments=("NO_cheap", "NO_mid", "NO_very_exp"),
            no_exit="running_max",
        ),
        Scenario(
            "d2_hold",
            "D-2 only, hold to binary",
            leads=("D-2",),
        ),
    ]


def _allowed(pos: dict, scenario: Scenario) -> bool:
    lead = _lead_label(pos)
    region = _region_label(pos)
    segment = _segment_label(pos)
    edge = abs(pos.get("edge") or 0.0)
    side = pos.get("side")
    source = pos.get("source", "v2")

    if scenario.leads and lead not in scenario.leads:
        return False
    if scenario.regions and region not in scenario.regions:
        return False
    if scenario.sources and source not in scenario.sources:
        return False

    if side == "NO":
        if scenario.min_no_edge is not None and edge < scenario.min_no_edge:
            return False
        if scenario.allowed_no_segments and segment not in scenario.allowed_no_segments:
            return False
    elif side == "YES":
        if scenario.min_yes_edge is not None and edge < scenario.min_yes_edge:
            return False
        if scenario.allowed_yes_segments and segment not in scenario.allowed_yes_segments:
            return False

    return True


def _pick_result(
    pos: dict, hold_by_id: dict[int, dict], runmax_by_id: dict[int, dict], scenario: Scenario
) -> dict | None:
    if not _allowed(pos, scenario):
        return None

    pos_id = pos["id"]
    side = pos.get("side")
    strategy_name = scenario.no_exit if side == "NO" else scenario.yes_exit
    base = runmax_by_id[pos_id] if strategy_name == "running_max" else hold_by_id[pos_id]
    enriched = dict(base)
    enriched["market_date"] = pos["market_date"]
    enriched["segment"] = _segment_label(pos)
    enriched["raw_edge"] = abs(pos.get("edge") or 0.0)
    enriched["lead"] = _lead_label(pos)
    enriched["region"] = _region_label(pos)
    enriched["source"] = pos.get("source", "v2")
    return enriched


def _scenario_stats(trades: list[dict]) -> dict | None:
    if not trades:
        return None

    pnls = [t["pnl"] for t in trades if t.get("pnl") is not None]
    if not pnls:
        return None

    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    total_pnl = sum(pnls)
    n = len(pnls)
    wins = sum(1 for p in pnls if p > 0)
    dates = len({t["market_date"] for t in trades})
    pf = (gross_profit / gross_loss) if gross_loss else float("inf")

    return {
        "n": n,
        "dates": dates,
        "wr": wins / n * 100 if n else 0.0,
        "pnl": total_pnl,
        "pf": pf,
        "avg": total_pnl / n if n else 0.0,
        "avg_edge": sum(t["raw_edge"] for t in trades) / len(trades),
        "v1_n": sum(1 for t in trades if t.get("source") == "v1"),
        "v2_n": sum(1 for t in trades if t.get("source") == "v2"),
        "note": "OK" if dates >= 6 and n >= 30 else f"INSUFFICIENT({dates}d/{n}t)",
    }


def run_policy_matrix(
    positions: list[dict], scenarios: list[Scenario]
) -> list[tuple[Scenario, dict]]:
    replay = run_simulation(positions, strategies=["hold", "C"], verbose=False)
    hold_by_id = {r["pos_id"]: r for r in replay["hold"]}
    runmax_by_id = {r["pos_id"]: r for r in replay["running_max"]}

    output = []
    for scenario in scenarios:
        trades = []
        for pos in positions:
            pos_id = pos["id"]
            if pos_id not in hold_by_id:
                continue
            if scenario.no_exit == "running_max" and pos_id not in runmax_by_id:
                continue
            chosen = _pick_result(pos, hold_by_id, runmax_by_id, scenario)
            if chosen is not None:
                trades.append(chosen)
        stats = _scenario_stats(trades)
        if stats is not None:
            output.append((scenario, stats))
    return output


def _print_results(title: str, rows: list[tuple[Scenario, dict]]):
    print(f"\n{'=' * 128}")
    print(title)
    print(f"{'=' * 128}")
    header = f"{'Scenario':<28} {'N':>6} {'V1':>5} {'V2':>5} {'Dates':>6} {'WR':>7} {'PnL':>12} {'PF':>7} {'Avg':>8} {'Edge':>8} {'Status':>18}"
    print(header)
    print("-" * len(header))
    for scenario, stats in rows:
        pf_s = f"{stats['pf']:.2f}" if stats["pf"] < 99 else "inf"
        print(
            f"{scenario.name:<28} {stats['n']:>6d} {stats['v1_n']:>5d} {stats['v2_n']:>5d} {stats['dates']:>6d} "
            f"{stats['wr']:>6.1f}% ${stats['pnl']:>11.2f} {pf_s:>7} "
            f"${stats['avg']:>7.2f} {stats['avg_edge'] * 100:>7.1f}% {stats['note']:>18}"
        )

    print("\nDescriptions:")
    for scenario, _ in rows:
        print(f"  {scenario.name:<28} {scenario.description}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    parser = argparse.ArgumentParser(
        description="Run a combined policy matrix on V2 dry-run positions"
    )
    parser.add_argument(
        "--source",
        choices=["v1", "v2", "both"],
        default="v2",
        help="Which historical source set to simulate",
    )
    parser.add_argument(
        "--post-epoch-only", action="store_true", help="Use market_date >= 2026-04-07 only"
    )
    args = parser.parse_args()

    print("Loading resolved dry positions...")
    positions = []
    if args.source in {"v1", "both"}:
        positions.extend(load_v1_positions())
    if args.source in {"v2", "both"}:
        positions.extend(load_v2_positions())

    if args.post_epoch_only:
        positions = [p for p in positions if p.get("market_date", "") >= DRY_EPOCH_DATE]
        print(
            f"  Filtered to {len(positions)} post-epoch positions (market_date >= {DRY_EPOCH_DATE})"
        )
    else:
        print(f"  Loaded {len(positions)} positions for source={args.source}")

    if not positions:
        print("No positions available for simulation.")
        return

    rows = run_policy_matrix(positions, _default_scenarios())

    reference = [
        r
        for r in rows
        if r[0].name
        in {"all_hold", "all_no_runmax", "d0_no_runmax", "d1_hold", "d1_no_runmax", "d2_hold"}
    ]
    candidates = [
        r
        for r in rows
        if r[0].name
        not in {"all_hold", "all_no_runmax", "d0_no_runmax", "d1_hold", "d1_no_runmax", "d2_hold"}
    ]
    candidates.sort(key=lambda item: (item[1]["pf"], item[1]["pnl"]), reverse=True)

    _print_results("REFERENCE SCENARIOS", reference)
    _print_results("CANDIDATE POLICY SCENARIOS", candidates)


if __name__ == "__main__":
    main()
