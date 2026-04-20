"""
Trailing TP Activation Sweep — All Segments.

Replays every resolved dry-run position through its actual intraday price path,
testing 12 activation multipliers with fixed 15% pullback and 75% take.
Reports hold P&L vs TP P&L for every segment (side x tier, region x lead, optimal summary).

Price path sources (priority order):
  1. bbo_history: best_bid/best_ask (~9,000 ticks/city/day)
  2. market_snapshots: yes_price fallback (~100-140/day)

Spec: docs/superpowers/specs/2026-04-18-tp-activation-sweep-design.md

Usage:
    python -m scripts.analyze_tp_optimization
    python -m scripts.analyze_tp_optimization --epoch 2026-04-07 --output reports/
"""

import argparse
import logging
import math
from collections import defaultdict
from pathlib import Path

from config import CITIES
from db_router import get_conn

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger(__name__)

DEFAULT_EPOCH = "2026-04-07"
ACTIVATIONS = [1.05, 1.10, 1.15, 1.20, 1.30, 1.50, 1.75, 2.0, 2.5, 3.0, 4.0, 5.0]
PULLBACK = 0.15
TAKE_PCT = 0.75


# ── Segmentation helpers ────────────────────────────────────────────


def get_tier(entry_price: float) -> str:
    if entry_price < 0.10:
        return "lotto <10c"
    if entry_price < 0.50:
        return "core 10-50c"
    if entry_price < 0.70:
        return "mid 50-70c"
    if entry_price < 0.85:
        return "expensive 70-85c"
    return "very_exp 85c+"


def get_edge_bucket(edge: float | None) -> str:
    ae = abs(edge) if edge else 0
    if ae < 0.03:
        return "<3%"
    if ae < 0.05:
        return "3-5%"
    if ae < 0.07:
        return "5-7%"
    if ae < 0.10:
        return "7-10%"
    if ae < 0.15:
        return "10-15%"
    return "15%+"


def is_intl(city: str) -> bool:
    return CITIES.get(city, {}).get("temperature_unit", "fahrenheit") == "celsius"


def get_lead(lead_hours: int | None) -> str:
    return "D-0" if (lead_hours or 24) <= 12 else "D-1"


# ── TP simulation ───────────────────────────────────────────────────


def simulate_tp(
    price_path: list[tuple[str, float, float]],
    entry_price: float,
    side: str,
    activation_mult: float,
    pullback: float = PULLBACK,
    take_pct: float = TAKE_PCT,
    actual_pnl: float = 0.0,
    shares: float = 1.0,
) -> dict:
    """Simulate trailing TP on a price path.

    Args:
        price_path: list of (timestamp, yes_bid, yes_ask) tuples, sorted by time.
                    Snapshots use (ts, mid, mid). Activation tracks mid; exits fill at
                    yes_bid (for YES) or 1 - yes_ask (for NO).
        entry_price: token-specific cost from DB (YES price for YES, NO cost for NO)
        side: 'YES' or 'NO'
        activation_mult: e.g., 1.2, 3.0
        pullback: fraction (0.15 = 15%)
        take_pct: fraction of shares to sell (0.75)
        actual_pnl: the hold-to-binary P&L for comparison
        shares: position size

    Returns:
        dict with: activated, sold, sell_price, tp_pnl, hold_pnl, delta
    """
    # entry_price from DB is TOKEN-SPECIFIC cost:
    #   YES positions: entry_price = YES token price (what we paid)
    #   NO positions: entry_price = NO token cost = 1 - YES price (what we paid)
    # No conversion needed — DB already stores the correct cost basis.
    activation_price = entry_price * activation_mult
    activated = False
    trail_peak = entry_price
    sell_price = None

    for _ts, yes_bid, yes_ask in price_path:
        yes_mid = (yes_bid + yes_ask) / 2
        # Activation / peak tracking uses mid (reflects fair value)
        if side == "YES":
            token_mid = yes_mid
            token_fill = yes_bid  # sell YES → fill at YES bid
        else:
            token_mid = 1.0 - yes_mid  # NO mid
            token_fill = 1.0 - yes_ask  # sell NO → fill at NO bid = 1 - YES ask

        if not activated:
            if token_mid >= activation_price:
                activated = True
                trail_peak = token_mid
        else:
            if token_mid > trail_peak:
                trail_peak = token_mid

            pullback_trigger = trail_peak * (1 - pullback)
            if token_mid <= pullback_trigger:
                sell_price = token_fill  # realistic fill at bid
                break

    if not activated or sell_price is None:
        # No TP exit -- same as hold
        return {
            "activated": activated,
            "sold": False,
            "sell_price": None,
            "tp_pnl": actual_pnl,
            "hold_pnl": actual_pnl,
            "delta": 0.0,
        }

    # TP exit: sell take_pct at sell_price, hold remainder to binary
    sell_shares = shares * take_pct
    hold_shares = shares * (1 - take_pct)

    sell_pnl = (sell_price - entry_price) * sell_shares
    per_share_binary = actual_pnl / shares if shares > 0 else 0
    hold_remainder_pnl = per_share_binary * hold_shares

    tp_pnl = sell_pnl + hold_remainder_pnl

    return {
        "activated": activated,
        "sold": True,
        "sell_price": sell_price,
        "tp_pnl": tp_pnl,
        "hold_pnl": actual_pnl,
        "delta": tp_pnl - actual_pnl,
    }


# ── Price path loading ──────────────────────────────────────────────


def load_bbo_price_path(
    conn_m, city: str, bucket: str, side: str, market_date: str, entry_ts: str = ""
) -> list[tuple[str, float, float]]:
    """Load BBO price path for a position from bbo_history.

    Returns list of (ts, yes_bid, yes_ask) tuples sorted chronologically.
    BBO stores YES-side and NO-side separately; we load YES-side BBO.
    Activation/peak tracking uses mid=(bid+ask)/2; fills use bid (or 1-ask for NO).
    entry_ts anchors the path start so pre-entry ticks are excluded.
    """
    from datetime import date, timedelta

    # Anchor path start to when position was opened (not midnight)
    ts_lo = entry_ts if entry_ts else f"{market_date}T00:00:00"
    year, month, day = int(market_date[:4]), int(market_date[5:7]), int(market_date[8:10])
    next_day = date(year, month, day) + timedelta(days=1)
    ts_hi = f"{next_day.isoformat()}T23:59:59"

    # Try YES-side BBO first
    rows = conn_m.execute(
        """SELECT ts, best_bid, best_ask FROM bbo_history
           WHERE city = ? AND bucket = ? AND side = 'YES'
           AND ts >= ? AND ts <= ?
           ORDER BY ts""",
        (city, bucket, ts_lo, ts_hi),
    ).fetchall()

    # If no YES-side BBO, try NO-side and convert to YES-equivalent bid/ask
    if len(rows) < 5:
        no_rows = conn_m.execute(
            """SELECT ts, best_bid, best_ask FROM bbo_history
               WHERE city = ? AND bucket = ? AND side = 'NO'
               AND ts >= ? AND ts <= ?
               ORDER BY ts""",
            (city, bucket, ts_lo, ts_hi),
        ).fetchall()
        if len(no_rows) > len(rows):
            # YES bid = 1 - NO ask,  YES ask = 1 - NO bid  (spread preserved)
            path = []
            for ts, no_bid, no_ask in no_rows:
                if no_bid is not None and no_ask is not None:
                    path.append((ts, 1.0 - no_ask, 1.0 - no_bid))
                elif no_bid is not None:
                    path.append((ts, 1.0 - no_bid, 1.0 - no_bid))
                elif no_ask is not None:
                    path.append((ts, 1.0 - no_ask, 1.0 - no_ask))
            return path

    # YES-side BBO: return (ts, bid, ask)
    path = []
    for ts, bid, ask in rows:
        if bid is not None and ask is not None:
            path.append((ts, bid, ask))
        elif bid is not None:
            path.append((ts, bid, bid))
        elif ask is not None:
            path.append((ts, ask, ask))

    return path


def load_snapshot_price_path(
    conn_m, city: str, bucket: str, market_date: str
) -> list[tuple[str, float, float]]:
    """Fallback: load price path from market_snapshots.

    Returns list of (ts, yes_bid, yes_ask) tuples. Snapshots have no spread,
    so bid == ask == yes_price (no slippage applied on snapshot-sourced exits).
    """
    rows = conn_m.execute(
        """SELECT fetch_ts, yes_price FROM market_snapshots
           WHERE city = ? AND market_date = ? AND bucket_label LIKE ?
           ORDER BY fetch_ts""",
        (city, market_date, f"%{bucket}%"),
    ).fetchall()

    return [(ts, yp, yp) for ts, yp in rows if yp is not None]


def load_price_path(
    conn_m, city: str, bucket: str, side: str, market_date: str, entry_ts: str = ""
) -> list[tuple[str, float, float]]:
    """Load price path with BBO primary, snapshot fallback."""
    path = load_bbo_price_path(conn_m, city, bucket, side, market_date, entry_ts)
    if len(path) >= 5:
        return path
    # Fallback to snapshots
    snap_path = load_snapshot_price_path(conn_m, city, bucket, market_date)
    if snap_path:
        return snap_path
    return path  # Return whatever BBO we have, even if sparse


# ── Data loading ────────────────────────────────────────────────────


def load_positions(conn_t, epoch: str) -> list[dict]:
    """Load all resolved dry positions post-epoch."""
    rows = conn_t.execute(
        """SELECT p.id, p.city, p.market_date, p.bucket, p.side,
                  p.entry_price, p.pnl, p.shares, p.cost_basis,
                  p.exit_strategy, p.clob_token_id, p.tp_activated,
                  p.trail_peak, p.order_id, p.created_at
           FROM v2_positions p
           WHERE p.mode = 'dry' AND p.status = 'closed' AND p.pnl IS NOT NULL
           AND p.market_date >= ?
           ORDER BY p.market_date""",
        (epoch,),
    ).fetchall()
    log.info("Loaded %d resolved positions (post-%s)", len(rows), epoch)

    positions = []
    for r in rows:
        positions.append(
            {
                "id": r[0],
                "city": r[1],
                "market_date": r[2],
                "bucket": r[3],
                "side": r[4],
                "entry_price": r[5],
                "pnl": r[6],
                "shares": r[7] or 1.0,
                "cost_basis": r[8] or 0.0,
                "exit_strategy": r[9],
                "clob_token_id": r[10],
                "tp_activated": r[11],
                "trail_peak": r[12],
                "order_id": r[13],
                "created_at": r[14] or "",
            }
        )
    return positions


def load_edges(conn_t, order_ids: list[int]) -> dict[int, float]:
    """Load edge values from v2_orders, indexed by order id."""
    if not order_ids:
        return {}
    edges = {}
    # Batch in chunks to avoid huge IN clauses
    chunk_size = 500
    for i in range(0, len(order_ids), chunk_size):
        chunk = order_ids[i : i + chunk_size]
        placeholders = ",".join("?" * len(chunk))
        rows = conn_t.execute(
            f"SELECT id, edge, lead_hours FROM v2_orders WHERE id IN ({placeholders})",
            chunk,
        ).fetchall()
        for oid, edge, lead_h in rows:
            edges[oid] = {"edge": edge, "lead_hours": lead_h}
    return edges


# ── Aggregation helpers ─────────────────────────────────────────────


def compute_pf(results: list[dict]) -> float:
    """Compute profit factor from a list of result dicts with 'pnl' key."""
    gross_win = sum(r["pnl"] for r in results if r["pnl"] > 0)
    gross_loss = abs(sum(r["pnl"] for r in results if r["pnl"] < 0))
    return gross_win / max(gross_loss, 0.01)


def _compute_sharpe(pnl_list: list[float]) -> float:
    """Compute annualized Sharpe ratio from a list of per-trade P&Ls."""
    if len(pnl_list) < 2:
        return 0.0
    mean = sum(pnl_list) / len(pnl_list)
    variance = sum((x - mean) ** 2 for x in pnl_list) / (len(pnl_list) - 1)
    std = math.sqrt(variance) if variance > 0 else 1e-9
    return (mean / std) * math.sqrt(365)


def aggregate_activation(results: list[dict], activation: float) -> dict:
    """Aggregate results for a specific activation across all positions in a segment."""
    tp_key = f"tp_{activation}"
    valid = [r for r in results if tp_key in r]
    if not valid:
        return {
            "activation": activation,
            "n": 0,
            "hold_pnl": 0,
            "tp_pnl": 0,
            "delta": 0,
            "activated": 0,
            "sold": 0,
            "hold_pf": 0,
            "tp_pf": 0,
            "hold_sharpe": 0,
            "tp_sharpe": 0,
        }

    hold_pnl = sum(r["pnl"] for r in valid)
    tp_pnl = sum(r[tp_key]["tp_pnl"] for r in valid)
    activated = sum(1 for r in valid if r[tp_key]["activated"])
    sold = sum(1 for r in valid if r[tp_key]["sold"])

    # Compute PFs
    hold_gw = sum(r["pnl"] for r in valid if r["pnl"] > 0)
    hold_gl = abs(sum(r["pnl"] for r in valid if r["pnl"] < 0))
    hold_pf = hold_gw / max(hold_gl, 0.01)

    tp_gw = sum(r[tp_key]["tp_pnl"] for r in valid if r[tp_key]["tp_pnl"] > 0)
    tp_gl = abs(sum(r[tp_key]["tp_pnl"] for r in valid if r[tp_key]["tp_pnl"] < 0))
    tp_pf = tp_gw / max(tp_gl, 0.01)

    # Compute Sharpe ratios (annualized, per-trade)
    hold_pnls = [r["pnl"] for r in valid]
    tp_pnls = [r[tp_key]["tp_pnl"] for r in valid]
    hold_sharpe = _compute_sharpe(hold_pnls)
    tp_sharpe = _compute_sharpe(tp_pnls)

    return {
        "activation": activation,
        "n": len(valid),
        "hold_pnl": hold_pnl,
        "tp_pnl": tp_pnl,
        "delta": tp_pnl - hold_pnl,
        "activated": activated,
        "sold": sold,
        "hold_pf": hold_pf,
        "tp_pf": tp_pf,
        "hold_sharpe": hold_sharpe,
        "tp_sharpe": tp_sharpe,
    }


def find_optimal(results: list[dict]) -> dict:
    """Find the activation with best delta for a segment."""
    agg = []
    for act in ACTIVATIONS:
        a = aggregate_activation(results, act)
        agg.append(a)
    if not agg or all(a["n"] == 0 for a in agg):
        return {"activation": None, "delta": 0, "agg": agg}

    best = max(agg, key=lambda x: x["delta"])
    return {"activation": best["activation"], "delta": best["delta"], "agg": agg}


# ── Report writers ──────────────────────────────────────────────────


def write_segment_report(segments: dict, output_dir: Path):
    """Write tp_sweep_by_segment.md -- side x tier x activation matrix."""
    path = output_dir / "tp_sweep_by_segment.md"
    lines = ["# TP Activation Sweep by Side x Tier\n"]
    lines.append(f"Pullback: {PULLBACK * 100:.0f}%, Take: {TAKE_PCT * 100:.0f}%\n")

    for seg_key in sorted(segments.keys()):
        results = segments[seg_key]
        n = len(results)
        lines.append(f"\n### {seg_key} (N={n})\n")
        lines.append(
            "| Activation | Hold P&L | TP P&L | Delta | Activated | Sold | Hold PF | TP PF | Hold Sharpe | TP Sharpe |"
        )
        lines.append(
            "|------------|----------|--------|-------|-----------|------|---------|-------|-------------|-----------|"
        )

        opt = find_optimal(results)
        for a in opt["agg"]:
            if a["n"] == 0:
                continue
            marker = " *" if a["activation"] == opt["activation"] and opt["delta"] > 0 else ""
            lines.append(
                f"| {a['activation']:.2f}x | ${a['hold_pnl']:+,.0f} | "
                f"${a['tp_pnl']:+,.0f} | ${a['delta']:+,.0f}{marker} | "
                f"{a['activated']} | {a['sold']} | {a['hold_pf']:.2f} | {a['tp_pf']:.2f} | "
                f"{a['hold_sharpe']:.2f} | {a['tp_sharpe']:.2f} |"
            )

        if opt["activation"] and opt["delta"] > 0:
            lines.append(
                f"\n**Optimal: {opt['activation']:.2f}x (delta: ${opt['delta']:+,.0f})**\n"
            )
        elif opt["activation"]:
            lines.append(
                f"\n**Best: {opt['activation']:.2f}x (delta: ${opt['delta']:+,.0f}) -- TP not beneficial**\n"
            )

    path.write_text("\n".join(lines))
    log.info("Wrote %s", path)


def write_region_lead_report(segments: dict, output_dir: Path):
    """Write tp_sweep_by_region_lead.md -- region x lead x side x activation."""
    path = output_dir / "tp_sweep_by_region_lead.md"
    lines = ["# TP Activation Sweep by Region x Lead x Side\n"]
    lines.append(f"Pullback: {PULLBACK * 100:.0f}%, Take: {TAKE_PCT * 100:.0f}%\n")

    for seg_key in sorted(segments.keys()):
        results = segments[seg_key]
        n = len(results)
        lines.append(f"\n### {seg_key} (N={n})\n")
        lines.append(
            "| Activation | Hold P&L | TP P&L | Delta | Activated | Sold | Hold PF | TP PF | Hold Sharpe | TP Sharpe |"
        )
        lines.append(
            "|------------|----------|--------|-------|-----------|------|---------|-------|-------------|-----------|"
        )

        opt = find_optimal(results)
        for a in opt["agg"]:
            if a["n"] == 0:
                continue
            marker = " *" if a["activation"] == opt["activation"] and opt["delta"] > 0 else ""
            lines.append(
                f"| {a['activation']:.2f}x | ${a['hold_pnl']:+,.0f} | "
                f"${a['tp_pnl']:+,.0f} | ${a['delta']:+,.0f}{marker} | "
                f"{a['activated']} | {a['sold']} | {a['hold_pf']:.2f} | {a['tp_pf']:.2f} | "
                f"{a['hold_sharpe']:.2f} | {a['tp_sharpe']:.2f} |"
            )

        if opt["activation"] and opt["delta"] > 0:
            lines.append(
                f"\n**Optimal: {opt['activation']:.2f}x (delta: ${opt['delta']:+,.0f})**\n"
            )

    path.write_text("\n".join(lines))
    log.info("Wrote %s", path)


def write_optimal_summary(all_segments: dict, output_dir: Path):
    """Write tp_optimal_summary.md -- one row per segment with optimal recommendation."""
    path = output_dir / "tp_optimal_summary.md"
    lines = ["# TP Optimal Activation Summary\n"]
    lines.append(f"Pullback: {PULLBACK * 100:.0f}%, Take: {TAKE_PCT * 100:.0f}%\n")
    lines.append(
        "| Segment | N | Optimal Mult | Hold P&L | TP P&L | Delta | Hold PF | TP PF | Hold Sharpe | TP Sharpe | Recommendation |"
    )
    lines.append(
        "|---------|---|-------------|----------|--------|-------|---------|-------|-------------|-----------|----------------|"
    )

    for seg_key in sorted(all_segments.keys()):
        results = all_segments[seg_key]
        n = len(results)
        opt = find_optimal(results)

        if opt["activation"] is None or n == 0:
            continue

        # Find the agg row for the optimal activation
        best_agg = None
        for a in opt["agg"]:
            if a["activation"] == opt["activation"]:
                best_agg = a
                break

        if best_agg is None:
            continue

        # Recommendation logic
        if n < 20:
            rec = "INSUFFICIENT DATA"
        elif opt["delta"] > 50:
            rec = "ENABLE"
        elif opt["delta"] > 0:
            rec = "MARGINAL"
        else:
            rec = "DISABLE"

        lines.append(
            f"| {seg_key} | {n} | {opt['activation']:.2f}x | "
            f"${best_agg['hold_pnl']:+,.0f} | ${best_agg['tp_pnl']:+,.0f} | "
            f"${opt['delta']:+,.0f} | {best_agg['hold_pf']:.2f} | {best_agg['tp_pf']:.2f} | "
            f"{best_agg['hold_sharpe']:.2f} | {best_agg['tp_sharpe']:.2f} | {rec} |"
        )

    path.write_text("\n".join(lines))
    log.info("Wrote %s", path)


# ── Main ────────────────────────────────────────────────────────────


def main(epoch: str = DEFAULT_EPOCH, output_dir: str = "reports"):
    """Run the TP activation sweep analysis."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    conn_t = get_conn("trading")
    conn_m = get_conn("market")

    # 1. Load positions
    positions = load_positions(conn_t, epoch)
    if not positions:
        log.error("No resolved positions found post-%s", epoch)
        return

    # 2. Load edges from v2_orders
    order_ids = [p["order_id"] for p in positions if p["order_id"]]
    order_info = load_edges(conn_t, order_ids)

    # Attach edge + lead info to positions
    for p in positions:
        oi = order_info.get(p["order_id"], {})
        p["edge"] = oi.get("edge")
        p["lead_hours"] = oi.get("lead_hours")

    # 3. Process each position
    n_with_path = 0
    n_no_path = 0

    for i, p in enumerate(positions):
        if (i + 1) % 100 == 0:
            log.info("  Processing position %d/%d ...", i + 1, len(positions))

        # Load price path anchored to position entry time
        price_path = load_price_path(
            conn_m, p["city"], p["bucket"], p["side"], p["market_date"], p["created_at"]
        )

        if not price_path:
            n_no_path += 1
            # No price data: all activations default to hold
            for act in ACTIVATIONS:
                p[f"tp_{act}"] = {
                    "activated": False,
                    "sold": False,
                    "sell_price": None,
                    "tp_pnl": p["pnl"],
                    "hold_pnl": p["pnl"],
                    "delta": 0.0,
                }
            continue

        n_with_path += 1

        # Simulate all activations
        for act in ACTIVATIONS:
            result = simulate_tp(
                price_path=price_path,
                entry_price=p["entry_price"],
                side=p["side"],
                activation_mult=act,
                pullback=PULLBACK,
                take_pct=TAKE_PCT,
                actual_pnl=p["pnl"],
                shares=p["shares"],
            )
            p[f"tp_{act}"] = result

    log.info(
        "Price paths: %d with data, %d without (%.0f%% coverage)",
        n_with_path,
        n_no_path,
        n_with_path / max(len(positions), 1) * 100,
    )

    # 4. Build segment buckets

    # Segment 1: Side x Tier
    side_tier = defaultdict(list)
    for p in positions:
        tier = get_tier(p["entry_price"])
        key = f"{p['side']} {tier}"
        side_tier[key].append(p)

    # Segment 2: Region x Lead x Side
    region_lead = defaultdict(list)
    for p in positions:
        region = "INTL" if is_intl(p["city"]) else "US"
        lead = get_lead(p["lead_hours"])
        key = f"{region} {lead} {p['side']}"
        region_lead[key].append(p)

    # Segment 3: Side x Edge
    side_edge = defaultdict(list)
    for p in positions:
        eb = get_edge_bucket(p["edge"])
        key = f"{p['side']} edge {eb}"
        side_edge[key].append(p)

    # Segment 4: City (top/bottom for summary)
    by_city = defaultdict(list)
    for p in positions:
        by_city[p["city"]].append(p)

    # Combined segments for optimal summary
    all_segments = {}
    all_segments.update(side_tier)
    all_segments.update(region_lead)
    all_segments.update(side_edge)

    # Also add overall YES and NO
    by_side = defaultdict(list)
    for p in positions:
        by_side[f"ALL {p['side']}"].append(p)
    all_segments.update(by_side)

    # 5. Write reports
    write_segment_report(side_tier, out)
    write_region_lead_report(region_lead, out)
    write_optimal_summary(all_segments, out)

    # 6. Console summary
    print("\n" + "=" * 80)
    print("TP ACTIVATION SWEEP — SUMMARY")
    print("=" * 80)
    print(f"Positions: {len(positions)} resolved (post-{epoch})")
    print(
        f"Price path coverage: {n_with_path}/{len(positions)} ({n_with_path / max(len(positions), 1) * 100:.0f}%)"
    )
    print(f"Activations tested: {len(ACTIVATIONS)}")
    print(f"Pullback: {PULLBACK * 100:.0f}%, Take: {TAKE_PCT * 100:.0f}%")
    print()

    # Per side+tier optimal table
    print(f"{'Segment':<28} {'N':>5} {'Optimal':>8} {'Hold P&L':>10} {'TP P&L':>10} {'Delta':>9}")
    print("-" * 75)

    for seg_key in sorted(side_tier.keys()):
        results = side_tier[seg_key]
        n = len(results)
        opt = find_optimal(results)
        if opt["activation"] is None:
            continue
        best_agg = next((a for a in opt["agg"] if a["activation"] == opt["activation"]), None)
        if best_agg is None:
            continue
        tag = " +" if opt["delta"] > 50 else " -" if opt["delta"] < -50 else " ~"
        print(
            f"{seg_key:<28} {n:>5} {opt['activation']:>6.2f}x "
            f"${best_agg['hold_pnl']:>+9,.0f} ${best_agg['tp_pnl']:>+9,.0f} "
            f"${opt['delta']:>+8,.0f}{tag}"
        )

    # Overall
    print()
    for side_key in sorted(by_side.keys()):
        results = by_side[side_key]
        n = len(results)
        opt = find_optimal(results)
        if opt["activation"] is None:
            continue
        best_agg = next((a for a in opt["agg"] if a["activation"] == opt["activation"]), None)
        if best_agg is None:
            continue
        print(
            f"{side_key:<28} {n:>5} {opt['activation']:>6.2f}x "
            f"${best_agg['hold_pnl']:>+9,.0f} ${best_agg['tp_pnl']:>+9,.0f} "
            f"${opt['delta']:>+8,.0f}"
        )

    # Region x lead
    print()
    print(
        f"{'Region x Lead':<28} {'N':>5} {'Optimal':>8} {'Hold P&L':>10} {'TP P&L':>10} {'Delta':>9}"
    )
    print("-" * 75)

    for seg_key in sorted(region_lead.keys()):
        results = region_lead[seg_key]
        n = len(results)
        opt = find_optimal(results)
        if opt["activation"] is None:
            continue
        best_agg = next((a for a in opt["agg"] if a["activation"] == opt["activation"]), None)
        if best_agg is None:
            continue
        print(
            f"{seg_key:<28} {n:>5} {opt['activation']:>6.2f}x "
            f"${best_agg['hold_pnl']:>+9,.0f} ${best_agg['tp_pnl']:>+9,.0f} "
            f"${opt['delta']:>+8,.0f}"
        )

    # City top/bottom 10
    print()
    print("City Delta (top 10 / bottom 10):")
    city_deltas = []
    for city_name, results in by_city.items():
        opt = find_optimal(results)
        if opt["activation"] is None:
            continue
        best_agg = next((a for a in opt["agg"] if a["activation"] == opt["activation"]), None)
        if best_agg is None:
            continue
        city_deltas.append((city_name, len(results), opt["activation"], opt["delta"]))

    city_deltas.sort(key=lambda x: x[3], reverse=True)
    for rank, (c, n, act, delta) in enumerate(city_deltas[:10], 1):
        print(f"  {rank:>2}. {c:<18} N={n:>3} opt={act:.2f}x delta=${delta:+,.0f}")
    if len(city_deltas) > 10:
        print("  ...")
        for rank, (c, n, act, delta) in enumerate(city_deltas[-5:], len(city_deltas) - 4):
            print(f"  {rank:>2}. {c:<18} N={n:>3} opt={act:.2f}x delta=${delta:+,.0f}")

    print(f"\nReports written to: {out.resolve()}")
    print("  - tp_sweep_by_segment.md")
    print("  - tp_sweep_by_region_lead.md")
    print("  - tp_optimal_summary.md")

    conn_t.close()
    conn_m.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="TP activation sweep analysis — all segments, hold vs TP"
    )
    parser.add_argument(
        "--epoch",
        default=DEFAULT_EPOCH,
        help=f"Start date for positions (default: {DEFAULT_EPOCH})",
    )
    parser.add_argument(
        "--output",
        default="reports",
        help="Output directory for reports (default: reports/)",
    )
    args = parser.parse_args()
    main(epoch=args.epoch, output_dir=args.output)
