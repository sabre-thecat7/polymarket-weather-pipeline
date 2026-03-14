"""
Simulate clean per-city budget P&L.

Replays historical dry-run orders with correct per-city budget caps,
showing what the P&L would have been without the exposure bug that
allowed massive over-deployment.

The exposure bug allowed cities to spend far beyond their allocation
(e.g., $3,971 on Chicago when its budget was $480). The fix added
per-city budgets: each city gets `bankroll * city_alloc * MAX_EXPOSURE`.

This script does NOT re-run generate_signals() — that would depend on
current model state and produce different results. Instead, it replays
the actual orders from order_log in chronological order, applying the
per-city budget cap, and resolves against the same actual temperatures.

Usage:
    python -m scripts.simulate_clean_budget
"""

import os
import sqlite3
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from models.signals import MAX_PORTFOLIO_EXPOSURE


def load_resolved_orders(db_path: str) -> list[dict]:
    """Load all resolved dry-run orders, sorted chronologically."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT id, ts, market_date, city, bucket, side, price, size_usd,
               edge, lead_hours, resolved, won, pnl, actual_temp, actual_bucket
        FROM order_log
        WHERE status = 'dry_run' AND resolved = 1
        ORDER BY ts, id
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def compute_pnl(price: float, size_usd: float, won: bool) -> float:
    """Compute P&L for a single order.

    price = token-specific cost (YES price for YES, NO price for NO).
    If won: payout = shares * $1, pnl = payout - size_usd.
    If lost: pnl = -size_usd.
    """
    if price <= 0:
        return -size_usd
    shares = size_usd / price
    if won:
        return shares * 1.0 - size_usd
    else:
        return -size_usd


def simulate_clean_budgets(orders: list[dict], bankroll: float) -> list[dict]:
    """Replay orders with per-city budget caps.

    For each market_date, each city gets a budget of:
        bankroll * CITY_ALLOCATIONS[city] * MAX_PORTFOLIO_EXPOSURE

    Orders are processed chronologically. Within each city+date,
    orders are accepted until the budget is exhausted. If an order
    would exceed the remaining budget, it is scaled down. Orders
    are prioritized by absolute edge (highest first) within each
    autoexec batch (same timestamp).

    Returns a list of simulated orders (subset of input) with
    adjusted sizes and recomputed P&L.
    """
    # Compute per-city budgets
    city_budgets = {}
    for city, alloc in config.CITY_ALLOCATIONS.items():
        city_budgets[city] = bankroll * alloc * MAX_PORTFOLIO_EXPOSURE

    # Track spending per (city, market_date)
    spent = defaultdict(float)  # key: (city, market_date)

    # Group orders by timestamp batches (same ts = same autoexec cycle)
    # Within each batch, sort by absolute edge descending (best signals first)
    batches = defaultdict(list)
    for order in orders:
        batches[order["ts"]].append(order)

    sim_orders = []
    for ts in sorted(batches.keys()):
        batch = batches[ts]
        # Sort by absolute edge descending so the best signals get budget priority
        batch.sort(key=lambda o: abs(o["edge"] or 0), reverse=True)

        for order in batch:
            city = order["city"] or "NYC"
            market_date = order["market_date"]
            key = (city, market_date)

            budget = city_budgets.get(city, bankroll * 0.02 * MAX_PORTFOLIO_EXPOSURE)
            remaining = max(0.0, budget - spent[key])

            if remaining <= 0:
                continue  # City budget exhausted for this date

            original_size = order["size_usd"]
            # Cap the order size to remaining budget
            capped_size = min(original_size, remaining)

            # Skip tiny orders (below $1 minimum)
            if capped_size < 1.0:
                continue

            # P&L: if order is unchanged, use the stored P&L from DB.
            # If scaled, recompute proportionally (pnl scales linearly with size).
            was_capped = capped_size < original_size
            if was_capped:
                # Scale P&L proportionally: if we bet half the size, we get
                # half the payout (or half the loss). This is exact for binary
                # outcomes because shares = size / price, pnl = shares*(1-price)
                # if won, -size if lost.
                scale_factor = capped_size / original_size
                sim_pnl = order["pnl"] * scale_factor
            else:
                # Keep original DB P&L exactly (avoids recomputation artifacts
                # from early orders with unusual resolution logic)
                sim_pnl = order["pnl"]

            sim_order = dict(order)
            sim_order["sim_size_usd"] = round(capped_size, 2)
            sim_order["sim_pnl"] = round(sim_pnl, 2)
            sim_order["original_size_usd"] = original_size
            sim_order["original_pnl"] = order["pnl"]
            sim_order["was_capped"] = was_capped
            sim_orders.append(sim_order)

            spent[key] += capped_size

    return sim_orders


def print_comparison(original_orders: list[dict], sim_orders: list[dict], bankroll: float):
    """Print detailed comparison between buggy and clean P&L."""
    # --- Per-date comparison ---
    dates = sorted(set(o["market_date"] for o in original_orders))

    # Aggregate originals by date
    orig_by_date = defaultdict(lambda: {"n": 0, "wagered": 0.0, "pnl": 0.0, "wins": 0})
    for o in original_orders:
        d = o["market_date"]
        orig_by_date[d]["n"] += 1
        orig_by_date[d]["wagered"] += o["size_usd"]
        orig_by_date[d]["pnl"] += o["pnl"]
        if o["won"]:
            orig_by_date[d]["wins"] += 1

    # Aggregate simulated by date
    sim_by_date = defaultdict(lambda: {"n": 0, "wagered": 0.0, "pnl": 0.0, "wins": 0})
    for o in sim_orders:
        d = o["market_date"]
        sim_by_date[d]["n"] += 1
        sim_by_date[d]["wagered"] += o["sim_size_usd"]
        sim_by_date[d]["pnl"] += o["sim_pnl"]
        if o["won"]:
            sim_by_date[d]["wins"] += 1

    print("=" * 100)
    print("CLEAN BUDGET SIMULATION — What P&L would have been without the exposure bug")
    print("=" * 100)
    print()
    print(f"Bankroll: ${bankroll:,.0f}   MAX_EXPOSURE: {MAX_PORTFOLIO_EXPOSURE:.0%}")
    print()

    # Per-city budget table
    print("Per-city budgets (bankroll x allocation x exposure cap):")
    print(f"  {'City':<15} {'Alloc':>6} {'Budget':>8}")
    print(f"  {'-' * 32}")
    for city in sorted(config.CITY_ALLOCATIONS, key=lambda c: -config.CITY_ALLOCATIONS[c]):
        alloc = config.CITY_ALLOCATIONS[city]
        budget = bankroll * alloc * MAX_PORTFOLIO_EXPOSURE
        print(f"  {city:<15} {alloc:>5.0%} ${budget:>7.0f}")
    print()

    # --- Per-date summary ---
    print("-" * 100)
    print(
        f"{'':>12}  {'--- BUGGY (original) ---':^34}  {'--- CLEAN (budget-capped) ---':^36}  {'Delta':>8}"
    )
    print(
        f"{'Date':<12}  {'#':>4} {'Wagered':>10} {'P&L':>10} {'ROI':>7}  "
        f"{'#':>4} {'Wagered':>10} {'P&L':>10} {'ROI':>7}  {'P&L':>8}"
    )
    print("-" * 100)

    total_orig = {"n": 0, "wagered": 0.0, "pnl": 0.0}
    total_sim = {"n": 0, "wagered": 0.0, "pnl": 0.0}

    for d in dates:
        ob = orig_by_date[d]
        sb = sim_by_date[d]
        o_roi = (ob["pnl"] / ob["wagered"] * 100) if ob["wagered"] > 0 else 0
        s_roi = (sb["pnl"] / sb["wagered"] * 100) if sb["wagered"] > 0 else 0
        delta_pnl = sb["pnl"] - ob["pnl"]

        print(
            f"{d:<12}  "
            f"{ob['n']:>4} ${ob['wagered']:>9,.0f} ${ob['pnl']:>+9,.0f} {o_roi:>+6.0f}%  "
            f"{sb['n']:>4} ${sb['wagered']:>9,.0f} ${sb['pnl']:>+9,.0f} {s_roi:>+6.0f}%  "
            f"${delta_pnl:>+7,.0f}"
        )

        total_orig["n"] += ob["n"]
        total_orig["wagered"] += ob["wagered"]
        total_orig["pnl"] += ob["pnl"]
        total_sim["n"] += sb["n"]
        total_sim["wagered"] += sb["wagered"]
        total_sim["pnl"] += sb["pnl"]

    o_roi_tot = (
        (total_orig["pnl"] / total_orig["wagered"] * 100) if total_orig["wagered"] > 0 else 0
    )
    s_roi_tot = (total_sim["pnl"] / total_sim["wagered"] * 100) if total_sim["wagered"] > 0 else 0
    delta_tot = total_sim["pnl"] - total_orig["pnl"]

    print("-" * 100)
    print(
        f"{'TOTAL':<12}  "
        f"{total_orig['n']:>4} ${total_orig['wagered']:>9,.0f} ${total_orig['pnl']:>+9,.0f} {o_roi_tot:>+6.0f}%  "
        f"{total_sim['n']:>4} ${total_sim['wagered']:>9,.0f} ${total_sim['pnl']:>+9,.0f} {s_roi_tot:>+6.0f}%  "
        f"${delta_tot:>+7,.0f}"
    )
    print()

    # --- Per-city comparison ---
    cities_seen = sorted(set(o["city"] or "NYC" for o in original_orders))

    orig_by_city = defaultdict(lambda: {"n": 0, "wagered": 0.0, "pnl": 0.0, "wins": 0})
    for o in original_orders:
        c = o["city"] or "NYC"
        orig_by_city[c]["n"] += 1
        orig_by_city[c]["wagered"] += o["size_usd"]
        orig_by_city[c]["pnl"] += o["pnl"]
        if o["won"]:
            orig_by_city[c]["wins"] += 1

    sim_by_city = defaultdict(lambda: {"n": 0, "wagered": 0.0, "pnl": 0.0, "wins": 0})
    for o in sim_orders:
        c = o["city"] or "NYC"
        sim_by_city[c]["n"] += 1
        sim_by_city[c]["wagered"] += o["sim_size_usd"]
        sim_by_city[c]["pnl"] += o["sim_pnl"]
        if o["won"]:
            sim_by_city[c]["wins"] += 1

    print("-" * 100)
    print(f"{'':>15}  {'--- BUGGY ---':^30}  {'--- CLEAN ---':^30}  {'Budget':>7} {'Over':>8}")
    print(
        f"{'City':<15}  {'#':>4} {'Wagered':>9} {'P&L':>9} {'ROI':>6}  "
        f"{'#':>4} {'Wagered':>9} {'P&L':>9} {'ROI':>6}  {'Cap':>7} {'Deploy':>8}"
    )
    print("-" * 100)

    for city in sorted(cities_seen, key=lambda c: -orig_by_city[c]["wagered"]):
        ob = orig_by_city[city]
        sb = sim_by_city[city]
        budget = bankroll * config.CITY_ALLOCATIONS.get(city, 0.02) * MAX_PORTFOLIO_EXPOSURE
        o_roi = (ob["pnl"] / ob["wagered"] * 100) if ob["wagered"] > 0 else 0
        s_roi = (sb["pnl"] / sb["wagered"] * 100) if sb["wagered"] > 0 else 0
        # Total budget across all dates = budget * n_dates for this city
        n_dates = len(
            set(o["market_date"] for o in original_orders if (o["city"] or "NYC") == city)
        )
        total_budget = budget * n_dates
        over = max(0, ob["wagered"] - total_budget)

        print(
            f"{city:<15}  "
            f"{ob['n']:>4} ${ob['wagered']:>8,.0f} ${ob['pnl']:>+8,.0f} {o_roi:>+5.0f}%  "
            f"{sb['n']:>4} ${sb['wagered']:>8,.0f} ${sb['pnl']:>+8,.0f} {s_roi:>+5.0f}%  "
            f"${budget:>6,.0f} ${over:>7,.0f}"
        )

    print()

    # --- Per-city-date detail ---
    print("-" * 100)
    print("PER-CITY-DATE DETAIL (showing over-deployment)")
    print("-" * 100)
    print(
        f"{'Date':<12} {'City':<15} {'Budget':>7}  "
        f"{'Buggy$':>8} {'BuggyPnL':>9}  "
        f"{'Clean$':>8} {'CleanPnL':>9}  {'Status'}"
    )
    print("-" * 100)

    # Build per city-date aggregates
    cd_orig = defaultdict(lambda: {"wagered": 0.0, "pnl": 0.0, "n": 0})
    for o in original_orders:
        key = (o["market_date"], o["city"] or "NYC")
        cd_orig[key]["wagered"] += o["size_usd"]
        cd_orig[key]["pnl"] += o["pnl"]
        cd_orig[key]["n"] += 1

    cd_sim = defaultdict(lambda: {"wagered": 0.0, "pnl": 0.0, "n": 0})
    for o in sim_orders:
        key = (o["market_date"], o["city"] or "NYC")
        cd_sim[key]["wagered"] += o["sim_size_usd"]
        cd_sim[key]["pnl"] += o["sim_pnl"]
        cd_sim[key]["n"] += 1

    all_keys = sorted(set(list(cd_orig.keys()) + list(cd_sim.keys())))
    for date, city in all_keys:
        budget = bankroll * config.CITY_ALLOCATIONS.get(city, 0.02) * MAX_PORTFOLIO_EXPOSURE
        ob = cd_orig[(date, city)]
        sb = cd_sim[(date, city)]
        over = ob["wagered"] > budget * 1.01  # 1% tolerance
        status = "OVER-DEPLOYED" if over else "ok"
        if ob["wagered"] > 0 and sb["wagered"] == 0:
            status = "ALL DROPPED"

        print(
            f"{date:<12} {city:<15} ${budget:>6,.0f}  "
            f"${ob['wagered']:>7,.0f} ${ob['pnl']:>+8,.0f}  "
            f"${sb['wagered']:>7,.0f} ${sb['pnl']:>+8,.0f}  "
            f"{status}"
        )

    print()

    # --- Top trades that got dropped or scaled ---
    print("-" * 100)
    print("TOP 15 DROPPED/SCALED ORDERS (by original P&L impact)")
    print("-" * 100)

    # Find orders that were in original but dropped or scaled
    sim_ids = {o["id"] for o in sim_orders}
    dropped = [o for o in original_orders if o["id"] not in sim_ids]
    scaled = [o for o in sim_orders if o["was_capped"]]

    # Combine: dropped orders have full pnl removed, scaled have partial
    impact_orders = []
    for o in dropped:
        impact_orders.append(
            {
                "id": o["id"],
                "date": o["market_date"],
                "city": o["city"] or "NYC",
                "bucket": o["bucket"],
                "side": o["side"],
                "orig_size": o["size_usd"],
                "sim_size": 0.0,
                "orig_pnl": o["pnl"],
                "sim_pnl": 0.0,
                "pnl_delta": -o["pnl"],  # removing this order
                "status": "DROPPED",
                "won": o["won"],
            }
        )
    for o in scaled:
        impact_orders.append(
            {
                "id": o["id"],
                "date": o["market_date"],
                "city": o["city"] or "NYC",
                "bucket": o["bucket"],
                "side": o["side"],
                "orig_size": o["original_size_usd"],
                "sim_size": o["sim_size_usd"],
                "orig_pnl": o["original_pnl"],
                "sim_pnl": o["sim_pnl"],
                "pnl_delta": o["sim_pnl"] - o["original_pnl"],
                "status": "SCALED",
                "won": o["won"],
            }
        )

    # Sort by absolute P&L impact
    impact_orders.sort(key=lambda x: abs(x["orig_pnl"]), reverse=True)

    print(
        f"{'Date':<12} {'City':<12} {'Bucket':<10} {'Side':<4} "
        f"{'Orig$':>8} {'Sim$':>8} {'OrigPnL':>9} {'SimPnL':>9} {'Won':>4} {'Status'}"
    )
    print("-" * 100)
    for o in impact_orders[:15]:
        won_str = "W" if o["won"] else "L"
        print(
            f"{o['date']:<12} {o['city']:<12} {o['bucket']:<10} {o['side']:<4} "
            f"${o['orig_size']:>7,.0f} ${o['sim_size']:>7,.0f} "
            f"${o['orig_pnl']:>+8,.0f} ${o['sim_pnl']:>+8,.0f} "
            f"{won_str:>4} {o['status']}"
        )

    # --- Summary box ---
    print()
    print("=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(
        f"  Buggy:  {total_orig['n']:>4} orders, ${total_orig['wagered']:>10,.0f} wagered, ${total_orig['pnl']:>+10,.0f} P&L ({o_roi_tot:>+.0f}% ROI)"
    )
    print(
        f"  Clean:  {total_sim['n']:>4} orders, ${total_sim['wagered']:>10,.0f} wagered, ${total_sim['pnl']:>+10,.0f} P&L ({s_roi_tot:>+.0f}% ROI)"
    )
    print(
        f"  Delta:  {total_sim['n'] - total_orig['n']:>+4} orders, ${total_sim['wagered'] - total_orig['wagered']:>+10,.0f} wagered, ${delta_tot:>+10,.0f} P&L"
    )
    print()

    n_dropped = len(dropped)
    n_scaled = len(scaled)
    n_kept = len(sim_orders) - n_scaled
    print(f"  Orders kept unchanged: {n_kept}")
    print(f"  Orders scaled down:    {n_scaled}")
    print(f"  Orders dropped:        {n_dropped}")
    print()

    # Win rate comparison
    orig_wins = sum(1 for o in original_orders if o["won"])
    sim_wins = sum(1 for o in sim_orders if o["won"])
    orig_wr = orig_wins / len(original_orders) * 100 if original_orders else 0
    sim_wr = sim_wins / len(sim_orders) * 100 if sim_orders else 0
    print(f"  Buggy win rate: {orig_wins}/{len(original_orders)} ({orig_wr:.0f}%)")
    print(f"  Clean win rate: {sim_wins}/{len(sim_orders)} ({sim_wr:.0f}%)")
    print()

    # Risk assessment
    max_single_orig = max((o["size_usd"] for o in original_orders), default=0)
    max_single_sim = max((o["sim_size_usd"] for o in sim_orders), default=0)
    print(f"  Largest single bet (buggy):  ${max_single_orig:,.0f}")
    print(f"  Largest single bet (clean):  ${max_single_sim:,.0f}")

    # Max city-date exposure
    max_cd_orig = max(cd_orig[k]["wagered"] for k in cd_orig) if cd_orig else 0
    max_cd_sim = max(cd_sim[k]["wagered"] for k in cd_sim) if cd_sim else 0
    max_cd_orig_key = max(cd_orig, key=lambda k: cd_orig[k]["wagered"]) if cd_orig else ("?", "?")
    max_cd_sim_key = max(cd_sim, key=lambda k: cd_sim[k]["wagered"]) if cd_sim else ("?", "?")
    print(
        f"  Max city-date exposure (buggy): ${max_cd_orig:,.0f} ({max_cd_orig_key[1]} {max_cd_orig_key[0]})"
    )
    print(
        f"  Max city-date exposure (clean): ${max_cd_sim:,.0f} ({max_cd_sim_key[1]} {max_cd_sim_key[0]})"
    )
    print()

    # ROI comparison
    print(
        f"  The clean simulation wagered {total_sim['wagered'] / total_orig['wagered'] * 100:.0f}% of buggy wagered amount"
    )
    if delta_tot > 0:
        print(f"  Budget caps would have INCREASED P&L by ${delta_tot:,.0f}")
        print("  (by avoiding large losing bets on low-conviction cities)")
    else:
        print(f"  Budget caps would have DECREASED P&L by ${-delta_tot:,.0f}")
        print("  (mostly by limiting outsized winning bets on lucky outcomes)")
    print()


def simulate_exit_strategies(orders: list[dict], db_path: str):
    """Run TP/SL exit strategy simulation on a set of orders.

    Uses corrected token-specific entry prices (order_log.price is
    YES price for YES, NO price for NO — NOT always YES price).
    """
    from models.signals import _short_label
    from trading.risk import compute_initial_tp_sl, trailing_distance

    SLIPPAGE_PCT = 0.02

    # Load snapshot cache
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    all_snaps = conn.execute("""
        SELECT city, market_date, bucket_label, fetch_ts, yes_price
        FROM market_snapshots ORDER BY fetch_ts
    """).fetchall()
    conn.close()

    snap_cache = {}
    for s in all_snaps:
        short = _short_label(s["bucket_label"])
        key = (s["city"], s["market_date"], short)
        if key not in snap_cache:
            snap_cache[key] = []
        snap_cache[key].append({"fetch_ts": s["fetch_ts"], "price": s["yes_price"]})

    def _sim_exit(order, no_expiry=False):
        # order_log.price is TOKEN-SPECIFIC (correct for both sides)
        entry_raw = order["price"]
        side = order["side"]
        size = order.get("sim_size_usd", order["size_usd"])
        order_ts = order.get("ts", "")

        entry = entry_raw * (1 + SLIPPAGE_PCT)
        entry = min(entry, 0.99)
        if entry < 0.01 or entry > 0.99:
            return None

        slippage_cost = entry - entry_raw
        edge = abs(order.get("edge") or 0.10)
        fair_value = min(entry + edge, 0.95)
        tp, sl = compute_initial_tp_sl(entry, fair_value, side)

        shares = size / entry if entry > 0 else 0
        if shares < 1:
            return None

        order_ts_norm = order_ts.replace(" ", "T") if order_ts else ""
        post_entry = (
            [
                s
                for s in snap_cache.get(
                    (order.get("city", "NYC"), order["market_date"], order["bucket"]), []
                )
                if s["fetch_ts"].replace("Z", "") > order_ts_norm
            ]
            if order_ts_norm
            else snap_cache.get(
                (order.get("city", "NYC"), order["market_date"], order["bucket"]), []
            )
        )
        if len(post_entry) < 3:
            return None

        trail_high = entry
        trail_sl = sl
        exit_type = "hold"
        remaining_shares = shares
        exit_pnl = 0.0
        partial_exits = 0
        last_token_price = entry

        for snap in post_entry:
            bucket_price = snap.get("price")
            if bucket_price is None or bucket_price <= 0 or bucket_price >= 1.0:
                continue
            token_price = (1.0 - bucket_price) if side == "NO" else bucket_price
            last_token_price = token_price

            if sl and token_price <= trail_sl and remaining_shares > 0:
                exit_p = token_price * (1 - SLIPPAGE_PCT)
                exit_pnl += (exit_p - entry) * remaining_shares
                remaining_shares = 0
                exit_type = "sl"
                break

            if token_price >= tp and remaining_shares > 0:
                exit_p = token_price * (1 - SLIPPAGE_PCT)
                if partial_exits == 0:
                    exit_shares = remaining_shares * 0.75
                    exit_pnl += (exit_p - entry) * exit_shares
                    remaining_shares -= exit_shares
                    partial_exits += 1
                    exit_type = "tp_partial"
                    tp = min(token_price + 0.10, 0.95)
                    trail_sl = max(entry, trail_sl) if sl else 0
                else:
                    exit_pnl += (exit_p - entry) * remaining_shares
                    remaining_shares = 0
                    exit_type = "tp_full"
                    break

            if sl and token_price > trail_high:
                trail_high = token_price
                dist = trailing_distance(token_price)
                new_trail = trail_high - dist
                if new_trail > trail_sl:
                    trail_sl = new_trail
                if token_price > entry + 0.05 and trail_sl < entry:
                    trail_sl = entry

        hold_pnl = order.get("sim_pnl", order.get("pnl", 0))
        if remaining_shares > 0:
            if no_expiry:
                exit_p = last_token_price * (1 - SLIPPAGE_PCT)
                exit_pnl += (exit_p - entry) * remaining_shares
            else:
                won = order.get("won", 0)
                resolution_price = 1.0 if won else 0.0
                exit_pnl += (resolution_price - entry) * remaining_shares

        return {
            "exit_pnl": round(exit_pnl, 2),
            "hold_pnl": round(hold_pnl, 2),
            "exit_type": exit_type,
            "slippage": round(slippage_cost * shares, 2),
        }

    # Run simulations
    resolve_results = []
    noexpiry_results = []
    for order in orders:
        r1 = _sim_exit(order, no_expiry=False)
        r2 = _sim_exit(order, no_expiry=True)
        if r1:
            resolve_results.append(r1)
        if r2:
            noexpiry_results.append(r2)

    return resolve_results, noexpiry_results


def print_exit_summary(resolve_results, noexpiry_results, label: str):
    """Print exit strategy P&L summary."""
    if not resolve_results:
        print(f"  {label}: No exit strategy data (no snapshot coverage)")
        return

    hold_pnl = sum(r["hold_pnl"] for r in resolve_results)
    resolve_pnl = sum(r["exit_pnl"] for r in resolve_results)
    noexpiry_pnl = sum(r["exit_pnl"] for r in noexpiry_results) if noexpiry_results else 0
    slippage = sum(r["slippage"] for r in resolve_results)

    n = len(resolve_results)

    # By exit type
    by_type = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for r in resolve_results:
        by_type[r["exit_type"]]["n"] += 1
        by_type[r["exit_type"]]["pnl"] += r["exit_pnl"]

    print(f"\n{'=' * 70}")
    print(f"EXIT STRATEGY — {label} ({n} trades with snapshot coverage)")
    print(f"{'=' * 70}")
    print(f"  {'Hold':25} ${hold_pnl:>+10,.0f}")
    print(f"  {'TP/SL (resolve)':25} ${resolve_pnl:>+10,.0f}")
    print(f"  {'TP/SL (no-expiry)':25} ${noexpiry_pnl:>+10,.0f}")
    print(f"  {'Slippage':25} ${slippage:>10,.0f}")
    print()

    # Best strategy
    strategies = {
        "Hold": hold_pnl,
        "TP/SL (resolve)": resolve_pnl,
        "TP/SL (no-expiry)": noexpiry_pnl,
    }
    best = max(strategies, key=strategies.get)
    print(f"  BEST: {best} (${strategies[best]:+,.0f})")
    print()

    print("  By exit type (resolve):")
    for t in sorted(by_type):
        print(f"    {t:12} {by_type[t]['n']:>4} trades  ${by_type[t]['pnl']:>+10,.0f}")


def main():
    db_path = config.DB_PATH
    bankroll = config.BANKROLL

    print(f"Loading resolved dry-run orders from {db_path}...")
    orders = load_resolved_orders(db_path)
    print(
        f"Found {len(orders)} resolved orders across {len(set(o['market_date'] for o in orders))} dates"
    )
    print()

    print("Simulating with per-city budget caps...")
    sim_orders = simulate_clean_budgets(orders, bankroll)
    print(f"Clean simulation: {len(sim_orders)} orders survive budget caps")
    print()

    print_comparison(orders, sim_orders, bankroll)

    # Exit strategy simulation
    print("\nRunning exit strategy simulations...")

    # Original (buggy) orders
    orig_resolve, orig_noexpiry = simulate_exit_strategies(orders, db_path)
    print_exit_summary(orig_resolve, orig_noexpiry, "Original (buggy)")

    # Clean (budget-capped) orders
    clean_resolve, clean_noexpiry = simulate_exit_strategies(sim_orders, db_path)
    print_exit_summary(clean_resolve, clean_noexpiry, "Clean (budget-capped)")


if __name__ == "__main__":
    main()
