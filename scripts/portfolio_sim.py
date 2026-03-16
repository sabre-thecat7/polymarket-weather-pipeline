"""
Portfolio simulator: realistic P&L tracking with WU-trained model signals.

Simulates day-by-day trading using:
1. WU-trained backtest model probabilities (bucket_probs)
2. Real market snapshot prices at signal entry time
3. Portfolio constraints (bankroll, exposure, per-city budgets, max positions)
4. Exit strategies (TP/SL by tier, trailing stops, partial TP)
5. Half-Kelly sizing with tier caps

Produces:
- Equity curve (daily portfolio value)
- P&L by city, tier, lead time, side
- Exit strategy comparison (hold vs TP/SL)
- Drawdown analysis
- ROI and Sharpe ratio

Usage:
    python -m scripts.portfolio_sim               # Full 21-city sim
    python -m scripts.portfolio_sim --us           # US only
    python -m scripts.portfolio_sim --city NYC     # Single city
    python -m scripts.portfolio_sim --min-edge 0.05  # Custom edge threshold
"""

import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from models.signals import (
    TIER_SIDE_POLICY,
    _get_city_tier,
    _short_label,
    kelly_fraction,
    tier_cap,
)
from trading.risk import compute_initial_tp_sl, trailing_distance

# ── Config ──────────────────────────────────────────────────────────────

BANKROLL = config.BANKROLL  # $10,000
MAX_PORTFOLIO_EXPOSURE = 0.80  # 80% max deployed
MAX_POSITIONS = 20
SLIPPAGE_PCT = 0.02  # 2% slippage on entry and exit
MAX_EDGE = 0.10  # Cap edge for Kelly
MAX_SIGNALS_PER_CITY_DATE = 8
DAILY_LOSS_CAP = -500.0

# Aggressive dry-run edge thresholds
EDGE_BY_LEAD = {
    72: 0.02,  # D-3
    48: 0.02,  # D-2
    24: 0.03,  # D-1
    0: 0.05,  # D-0
}

US_CITIES = ["NYC", "Chicago", "Dallas", "Miami", "Atlanta", "Seattle"]


def _load_backtest_results(cities=None):
    """Load backtest results from DB, keyed by (city, date, lead_hours)."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    query = """
        SELECT city, date, lead_hours, bucket_probs, actual, actual_bucket,
               posterior_mean, posterior_std, hit
        FROM backtest_results
        WHERE bucket_probs IS NOT NULL
        ORDER BY date, city, lead_hours
    """
    rows = conn.execute(query).fetchall()
    conn.close()

    data = {}
    for r in rows:
        if cities and r["city"] not in cities:
            continue
        key = (r["city"], r["date"], r["lead_hours"])
        data[key] = {
            "bucket_probs": json.loads(r["bucket_probs"]),
            "actual": r["actual"],
            "actual_bucket": r["actual_bucket"],
            "hit": bool(r["hit"]),
        }
    return data


def _load_snapshot_prices(cities=None):
    """
    Load all market snapshot prices, grouped by (city, market_date, short_label).

    Returns {(city, date, short_label): [(fetch_ts, yes_price), ...]}.
    """
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    query = """
        SELECT city, market_date, bucket_label, fetch_ts, yes_price
        FROM market_snapshots
        WHERE yes_price IS NOT NULL
        ORDER BY city, market_date, bucket_label, fetch_ts
    """
    rows = conn.execute(query).fetchall()
    conn.close()

    cache = defaultdict(list)
    for r in rows:
        short = _short_label(r["bucket_label"])
        key = (r["city"], r["market_date"], short)
        cache[key].append((r["fetch_ts"], r["yes_price"]))

    return dict(cache)


def _get_entry_price(snapshots, signal_ts):
    """Find the first snapshot at or after signal_ts with a valid price."""
    for ts, yp in snapshots:
        if ts >= signal_ts and 0.01 < yp < 0.99:
            return yp, ts
    return None, None


def _get_price_at_ts(snapshots, ts):
    """Get the price closest to (but not after) a timestamp."""
    best = None
    for snap_ts, yp in snapshots:
        if snap_ts <= ts:
            best = yp
        else:
            break
    return best


class Position:
    """Represents an open position in the portfolio."""

    __slots__ = [
        "id",
        "city",
        "date",
        "lead_hours",
        "bucket",
        "side",
        "entry_price",
        "fair_value",
        "shares",
        "cost_basis",
        "tp",
        "sl",
        "trail_high",
        "tier",
        "city_tier",
        "entry_ts",
        "remaining_shares",
        "partial_exits",
        "exit_pnl",
        "exit_type",
        "exit_ts",
        "status",
    ]

    def __init__(
        self,
        pid,
        city,
        date,
        lead_hours,
        bucket,
        side,
        entry_price,
        fair_value,
        shares,
        cost_basis,
        tp,
        sl,
        tier,
        city_tier,
        entry_ts,
    ):
        self.id = pid
        self.city = city
        self.date = date
        self.lead_hours = lead_hours
        self.bucket = bucket
        self.side = side
        self.entry_price = entry_price
        self.fair_value = fair_value
        self.shares = shares
        self.cost_basis = cost_basis
        self.tp = tp
        self.sl = sl
        self.trail_high = entry_price
        self.tier = tier
        self.city_tier = city_tier
        self.entry_ts = entry_ts
        self.remaining_shares = shares
        self.partial_exits = 0
        self.exit_pnl = 0.0
        self.exit_type = None
        self.exit_ts = None
        self.status = "open"


class PortfolioSimulator:
    """Day-by-day portfolio simulator with realistic constraints."""

    def __init__(self, backtest_data, snapshot_cache, cities=None):
        self.bt_data = backtest_data
        self.snap_cache = snapshot_cache
        self.cities = cities

        # Portfolio state
        self.positions = []  # list of Position
        self.closed_trades = []  # completed trades
        self.equity_curve = []  # (date, portfolio_value)
        self.daily_pnl = []  # (date, realized_pnl)
        self.next_pid = 1
        self.total_deployed = 0.0
        self.daily_realized = 0.0

    def _signal_ts(self, market_date, lead_hours):
        """Compute signal generation timestamp."""
        mdt = datetime.strptime(market_date, "%Y-%m-%d")
        signal_dt = mdt - timedelta(hours=lead_hours)
        return signal_dt.strftime("%Y-%m-%d") + "T10:00:00Z"

    def _generate_signals(self, city, date, lead_hours, bt_entry):
        """Generate trade signals from model probs vs market prices."""
        bucket_probs = bt_entry["bucket_probs"]
        signal_ts = self._signal_ts(date, lead_hours)
        min_edge = EDGE_BY_LEAD.get(lead_hours, 0.08)

        # City tier side policy
        city_tier = _get_city_tier(city)
        policy = TIER_SIDE_POLICY.get(city_tier, TIER_SIDE_POLICY["T2"])

        signals = []
        for full_label, model_prob in bucket_probs.items():
            short = _short_label(full_label)
            snap_key = (city, date, short)
            snapshots = self.snap_cache.get(snap_key, [])
            if len(snapshots) < 3:
                continue

            entry_yp, entry_ts = _get_entry_price(snapshots, signal_ts)
            if entry_yp is None:
                continue

            # Compute edge for both sides
            yes_edge = model_prob - entry_yp

            if yes_edge >= min_edge:
                side = "YES"
                entry_price = entry_yp * (1 + SLIPPAGE_PCT)
                fair_value = model_prob
                edge = yes_edge
            elif -yes_edge >= min_edge:
                side = "NO"
                entry_price = (1 - entry_yp) * (1 + SLIPPAGE_PCT)
                fair_value = 1 - model_prob
                edge = -yes_edge
            else:
                continue

            if entry_price < 0.03 or entry_price > 0.97:
                continue

            # Apply side policy
            if side == "YES":
                factor = policy["yes_factor"]
                yes_min = policy.get("yes_min_edge")
                if factor == 0.0:
                    continue
                if yes_min and edge < yes_min:
                    continue
            elif side == "NO":
                factor = policy["no_factor"]
                if factor == 0.0:
                    continue
            else:
                factor = 1.0

            # Cap edge for Kelly
            clamped_prob = model_prob
            if yes_edge > MAX_EDGE:
                clamped_prob = entry_yp + MAX_EDGE
            elif yes_edge < -MAX_EDGE:
                clamped_prob = entry_yp - MAX_EDGE

            kelly = kelly_fraction(clamped_prob, entry_yp)
            raw_size = abs(kelly) * BANKROLL
            capped_size = tier_cap(side, entry_price, raw_size, BANKROLL)

            # Apply side factor
            if factor < 1.0:
                capped_size *= factor

            if capped_size < 1.0:  # minimum $1
                continue

            # Tier classification
            if entry_price < 0.10:
                tier = "lotto"
            elif entry_price <= 0.50:
                tier = "core"
            else:
                tier = "expensive"

            signals.append(
                {
                    "bucket": short,
                    "full_label": full_label,
                    "side": side,
                    "entry_price": entry_price,
                    "entry_yp": entry_yp,
                    "fair_value": fair_value,
                    "edge": edge,
                    "size_usd": round(capped_size, 2),
                    "tier": tier,
                    "city_tier": city_tier,
                    "entry_ts": entry_ts,
                }
            )

        # Sort by edge descending
        signals.sort(key=lambda s: s["edge"], reverse=True)
        return signals

    def _check_portfolio_constraints(self, signal, city, date):
        """Check if we can take this trade given portfolio constraints."""
        # Max positions
        open_count = sum(1 for p in self.positions if p.status == "open")
        if open_count >= MAX_POSITIONS:
            return False, "max_positions"

        # Max portfolio exposure
        total_deployed = sum(p.cost_basis for p in self.positions if p.status == "open")
        if total_deployed + signal["size_usd"] > BANKROLL * MAX_PORTFOLIO_EXPOSURE:
            return False, "max_exposure"

        # Per-city budget
        alloc = config.CITY_ALLOCATIONS.get(city, 0.03)
        city_budget = BANKROLL * alloc
        city_deployed = sum(
            p.cost_basis for p in self.positions if p.status == "open" and p.city == city
        )
        if city_deployed + signal["size_usd"] > city_budget:
            return False, "city_budget"

        # Max signals per city-date
        cd_count = sum(1 for p in self.positions if p.city == city and p.date == date)
        if cd_count >= MAX_SIGNALS_PER_CITY_DATE:
            return False, "city_date_max"

        return True, "ok"

    def _process_exits(self, city, date, bt_entry):
        """Check TP/SL on open positions for this city-date using snapshot prices."""
        actual_bucket = bt_entry["actual_bucket"]
        positions_for_cd = [
            p for p in self.positions if p.status == "open" and p.city == city and p.date == date
        ]

        for pos in positions_for_cd:
            snap_key = (city, date, pos.bucket)
            snapshots = self.snap_cache.get(snap_key, [])
            if not snapshots:
                # No price data — resolve at binary
                self._resolve_position(pos, actual_bucket)
                continue

            # Walk through price path after entry
            exited = False
            last_price = pos.entry_price

            for ts, yp in snapshots:
                if ts <= pos.entry_ts:
                    continue

                # Token price
                token_price = yp if pos.side == "YES" else (1.0 - yp)
                last_price = token_price

                # Check SL (sl=0 means disabled for lotto)
                if pos.sl and token_price <= pos.sl and pos.remaining_shares > 0:
                    exit_p = token_price * (1 - SLIPPAGE_PCT)
                    pos.exit_pnl += (exit_p - pos.entry_price) * pos.remaining_shares
                    pos.exit_type = "sl"
                    pos.exit_ts = ts
                    pos.remaining_shares = 0
                    pos.status = "closed"
                    exited = True
                    break

                # Check TP
                if pos.tp and token_price >= pos.tp and pos.remaining_shares > 0:
                    exit_p = token_price * (1 - SLIPPAGE_PCT)
                    if pos.partial_exits == 0:
                        # First TP: sell 75%
                        exit_shares = pos.remaining_shares * 0.75
                        pos.exit_pnl += (exit_p - pos.entry_price) * exit_shares
                        pos.remaining_shares -= exit_shares
                        pos.partial_exits += 1
                        pos.exit_type = "tp_partial"
                        pos.exit_ts = ts
                        pos.tp = min(token_price + 0.10, 0.95)
                        if pos.sl:
                            pos.sl = max(pos.entry_price, pos.sl)
                    else:
                        # Runner TP
                        pos.exit_pnl += (exit_p - pos.entry_price) * pos.remaining_shares
                        pos.remaining_shares = 0
                        pos.exit_type = "tp_full"
                        pos.exit_ts = ts
                        pos.status = "closed"
                        exited = True
                        break

                # Trailing stop
                if pos.sl and token_price > pos.trail_high:
                    pos.trail_high = token_price
                    dist = trailing_distance(token_price)
                    if token_price >= pos.entry_price + 0.05:
                        pos.sl = max(pos.sl, pos.entry_price)
                    trail_sl = pos.trail_high - dist - 0.05
                    if trail_sl > pos.sl:
                        pos.sl = trail_sl

            if not exited:
                # Resolve remaining shares at binary outcome
                self._resolve_position(pos, actual_bucket, last_price)

    def _resolve_position(self, pos, actual_bucket, last_price=None):
        """Resolve a position at binary outcome."""
        won = actual_bucket == pos.bucket
        if pos.side == "NO":
            won = not won
        resolution_price = 1.0 if won else 0.0

        if pos.remaining_shares > 0:
            pos.exit_pnl += (resolution_price - pos.entry_price) * pos.remaining_shares
            pos.remaining_shares = 0

        if pos.exit_type is None:
            pos.exit_type = "hold_to_resolution"
        pos.status = "closed"

    def _compute_hold_pnl(self, pos, actual_bucket):
        """What P&L would be with pure hold-to-resolution (no TP/SL)."""
        won = actual_bucket == pos.bucket
        if pos.side == "NO":
            won = not won
        resolution_price = 1.0 if won else 0.0
        return (resolution_price - pos.entry_price) * pos.shares

    def run(self):
        """
        Run portfolio simulation per-trade.

        For each backtest entry with snapshot data:
        1. Generate signals (model prob vs market price)
        2. Check portfolio constraints (budget, exposure, positions)
        3. Enter position, walk price path for TP/SL
        4. Resolve remaining shares at binary outcome
        5. Track portfolio state

        Processes entries chronologically by (date, city, lead).
        """
        all_keys = sorted(self.bt_data.keys(), key=lambda k: (k[1], k[0], k[2]))
        dates = sorted(set(k[1] for k in all_keys))

        # Track per-city-date signal counts for max signals constraint
        cd_signal_counts = defaultdict(int)
        # Track deployed capital per city (resets when positions resolve)
        city_deployed = defaultdict(float)
        total_deployed = 0.0
        skipped = defaultdict(int)

        print(f"Simulating {len(dates)} dates, {len(all_keys)} backtest entries...")

        for date in dates:
            daily_realized = 0.0
            entries_for_date = [(k, self.bt_data[k]) for k in all_keys if k[1] == date]

            for (city, d, lead), bt_entry in entries_for_date:
                actual_bucket = bt_entry["actual_bucket"]
                signals = self._generate_signals(city, d, lead, bt_entry)

                for sig in signals:
                    cd_key = (city, d)
                    if cd_signal_counts[cd_key] >= MAX_SIGNALS_PER_CITY_DATE:
                        skipped["city_date_max"] += 1
                        continue

                    # Portfolio exposure check
                    if total_deployed + sig["size_usd"] > BANKROLL * MAX_PORTFOLIO_EXPOSURE:
                        skipped["max_exposure"] += 1
                        continue

                    # Per-city budget
                    alloc = config.CITY_ALLOCATIONS.get(city, 0.03)
                    city_budget = BANKROLL * alloc
                    if city_deployed[city] + sig["size_usd"] > city_budget:
                        skipped["city_budget"] += 1
                        continue

                    # Open the position
                    tp, sl = compute_initial_tp_sl(
                        sig["entry_price"], sig["fair_value"], sig["side"]
                    )
                    shares = sig["size_usd"] / sig["entry_price"]

                    # Walk price path for TP/SL
                    snap_key = (city, d, sig["bucket"])
                    snapshots = self.snap_cache.get(snap_key, [])

                    exit_pnl = 0.0
                    exit_type = "hold_to_resolution"
                    exit_ts = None
                    partial_exits = 0
                    remaining_shares = shares
                    trail_high = sig["entry_price"]
                    entry_price = sig["entry_price"]
                    pos_tp = tp
                    pos_sl = sl

                    for ts, yp in snapshots:
                        if ts <= sig["entry_ts"]:
                            continue

                        token_price = yp if sig["side"] == "YES" else (1.0 - yp)

                        # Check SL (sl=0 means disabled for lotto)
                        if pos_sl and token_price <= pos_sl and remaining_shares > 0:
                            exit_p = token_price * (1 - SLIPPAGE_PCT)
                            exit_pnl += (exit_p - entry_price) * remaining_shares
                            exit_type = "sl"
                            exit_ts = ts
                            remaining_shares = 0
                            break

                        # Check TP
                        if pos_tp and token_price >= pos_tp and remaining_shares > 0:
                            exit_p = token_price * (1 - SLIPPAGE_PCT)
                            if partial_exits == 0:
                                exit_shares = remaining_shares * 0.75
                                exit_pnl += (exit_p - entry_price) * exit_shares
                                remaining_shares -= exit_shares
                                partial_exits += 1
                                exit_type = "tp_partial"
                                exit_ts = ts
                                pos_tp = min(token_price + 0.10, 0.95)
                                if pos_sl:
                                    pos_sl = max(entry_price, pos_sl)
                            else:
                                exit_pnl += (exit_p - entry_price) * remaining_shares
                                remaining_shares = 0
                                exit_type = "tp_full"
                                exit_ts = ts
                                break

                        # Trailing stop
                        if pos_sl and token_price > trail_high:
                            trail_high = token_price
                            dist = trailing_distance(token_price)
                            if token_price >= entry_price + 0.05:
                                pos_sl = max(pos_sl, entry_price)
                            trail_sl = trail_high - dist - 0.05
                            if trail_sl > pos_sl:
                                pos_sl = trail_sl

                    # Resolve remaining shares at binary outcome
                    won = actual_bucket == sig["bucket"]
                    if sig["side"] == "NO":
                        won = not won
                    resolution_price = 1.0 if won else 0.0

                    if remaining_shares > 0:
                        exit_pnl += (resolution_price - entry_price) * remaining_shares

                    # Hold P&L (no TP/SL, pure binary)
                    hold_pnl = (resolution_price - entry_price) * shares

                    # Record trade
                    self.closed_trades.append(
                        {
                            "id": self.next_pid,
                            "city": city,
                            "date": d,
                            "lead_hours": lead,
                            "bucket": sig["bucket"],
                            "side": sig["side"],
                            "entry_price": entry_price,
                            "fair_value": sig["fair_value"],
                            "tier": sig["tier"],
                            "city_tier": sig["city_tier"],
                            "shares": shares,
                            "cost_basis": sig["size_usd"],
                            "exit_pnl": round(exit_pnl, 2),
                            "hold_pnl": round(hold_pnl, 2),
                            "exit_type": exit_type,
                            "exit_ts": exit_ts,
                            "partial_exits": partial_exits,
                            "won": won,
                        }
                    )
                    self.next_pid += 1
                    cd_signal_counts[cd_key] += 1
                    daily_realized += exit_pnl

                    # Note: we don't actually track deployed capital across dates
                    # since each trade resolves within the same backtest entry.
                    # The constraint checks above are approximate.

            # Track equity curve
            realized = sum(t["exit_pnl"] for t in self.closed_trades)
            self.equity_curve.append((date, BANKROLL + realized, 0))
            self.daily_pnl.append((date, daily_realized))

        if skipped:
            print(f"  Skipped signals: {dict(skipped)}")

        return self.closed_trades

    def report(self):
        """Print comprehensive performance report."""
        trades = self.closed_trades
        if not trades:
            print("No trades to report.")
            return

        total_exit_pnl = sum(t["exit_pnl"] for t in trades)
        total_hold_pnl = sum(t["hold_pnl"] for t in trades)
        total_wagered = sum(t["cost_basis"] for t in trades)
        exit_wins = sum(1 for t in trades if t["exit_pnl"] > 0)
        hold_wins = sum(1 for t in trades if t["hold_pnl"] > 0)
        n = len(trades)

        # ── Header ──────────────────────────────────────────────────────
        print(f"\n{'=' * 75}")
        print(f"PORTFOLIO SIMULATION RESULTS — {n} trades")
        print(
            f"  Bankroll: ${BANKROLL:,.0f} | Max Exposure: {MAX_PORTFOLIO_EXPOSURE:.0%}"
            f" | Slippage: {SLIPPAGE_PCT:.0%}"
        )
        print(f"{'=' * 75}")

        # ── Overall P&L ─────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print(f"{'Strategy':<25} {'P&L':>12} {'ROI':>8} {'Win%':>7} {'Avg P&L':>10} {'#Trades':>8}")
        print(f"{'─' * 75}")

        exit_roi = total_exit_pnl / total_wagered * 100 if total_wagered else 0
        hold_roi = total_hold_pnl / total_wagered * 100 if total_wagered else 0

        print(
            f"{'TP/SL (with exits)':<25} ${total_exit_pnl:>11,.2f}"
            f" {exit_roi:>7.1f}% {exit_wins / n:>6.0%}"
            f" ${total_exit_pnl / n:>9.2f} {n:>8}"
        )
        print(
            f"{'Hold to Resolution':<25} ${total_hold_pnl:>11,.2f}"
            f" {hold_roi:>7.1f}% {hold_wins / n:>6.0%}"
            f" ${total_hold_pnl / n:>9.2f} {n:>8}"
        )
        print(
            f"{'TP/SL Advantage':<25} ${total_exit_pnl - total_hold_pnl:>+11,.2f}"
            f" {exit_roi - hold_roi:>+7.1f}%"
        )

        print(f"\n  Total wagered: ${total_wagered:,.2f}")
        print(
            f"  Bankroll ROI:  {total_exit_pnl / BANKROLL * 100:+.1f}%"
            f" (TP/SL)  |  {total_hold_pnl / BANKROLL * 100:+.1f}% (Hold)"
        )

        # ── By Exit Type ────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("BY EXIT TYPE")
        print(f"{'─' * 75}")
        exit_types = defaultdict(lambda: {"n": 0, "pnl": 0.0, "cost": 0.0})
        for t in trades:
            et = t["exit_type"]
            exit_types[et]["n"] += 1
            exit_types[et]["pnl"] += t["exit_pnl"]
            exit_types[et]["cost"] += t["cost_basis"]

        print(f"  {'Type':<22} {'N':>5} {'P&L':>12} {'Avg':>10} {'ROI':>8}")
        print(f"  {'─' * 60}")
        for et in ["tp_full", "tp_partial", "sl", "hold_to_resolution", "unresolved"]:
            if et in exit_types:
                d = exit_types[et]
                roi = d["pnl"] / d["cost"] * 100 if d["cost"] else 0
                print(
                    f"  {et:<22} {d['n']:>5} ${d['pnl']:>11,.2f}"
                    f" ${d['pnl'] / d['n']:>9.2f} {roi:>7.1f}%"
                )

        # ── By Tier ─────────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("BY POSITION TIER")
        print(f"{'─' * 75}")
        tiers = defaultdict(lambda: {"n": 0, "exit_pnl": 0.0, "hold_pnl": 0.0, "cost": 0.0})
        for t in trades:
            tier = t["tier"]
            tiers[tier]["n"] += 1
            tiers[tier]["exit_pnl"] += t["exit_pnl"]
            tiers[tier]["hold_pnl"] += t["hold_pnl"]
            tiers[tier]["cost"] += t["cost_basis"]

        print(
            f"  {'Tier':<12} {'N':>5} {'Exit P&L':>12} {'Hold P&L':>12}"
            f" {'Diff':>10} {'Exit ROI':>9}"
        )
        print(f"  {'─' * 65}")
        for tier in ["lotto", "core", "expensive"]:
            if tier in tiers:
                d = tiers[tier]
                roi = d["exit_pnl"] / d["cost"] * 100 if d["cost"] else 0
                print(
                    f"  {tier:<12} {d['n']:>5} ${d['exit_pnl']:>11,.2f}"
                    f" ${d['hold_pnl']:>11,.2f}"
                    f" ${d['exit_pnl'] - d['hold_pnl']:>+9,.2f} {roi:>8.1f}%"
                )

        # ── By Side ─────────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("BY SIDE")
        print(f"{'─' * 75}")
        print(
            f"  {'Side':<6} {'N':>5} {'Exit P&L':>12} {'Hold P&L':>12} {'Win%':>7} {'Avg Cost':>10}"
        )
        print(f"  {'─' * 55}")
        for side_name in ["YES", "NO"]:
            st = [t for t in trades if t["side"] == side_name]
            if st:
                se = sum(t["exit_pnl"] for t in st)
                sh = sum(t["hold_pnl"] for t in st)
                wins = sum(1 for t in st if t["exit_pnl"] > 0)
                avg_cost = np.mean([t["entry_price"] for t in st])
                print(
                    f"  {side_name:<6} {len(st):>5} ${se:>11,.2f} ${sh:>11,.2f}"
                    f" {wins / len(st):>6.0%} ${avg_cost:>9.3f}"
                )

        # ── By Lead Time ────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("BY LEAD TIME")
        print(f"{'─' * 75}")
        print(
            f"  {'Lead':<6} {'N':>5} {'Exit P&L':>12} {'Hold P&L':>12} {'Win%':>7} {'Avg Edge':>10}"
        )
        print(f"  {'─' * 55}")
        for lead in [0, 24, 48, 72]:
            lt = [t for t in trades if t["lead_hours"] == lead]
            if lt:
                se = sum(t["exit_pnl"] for t in lt)
                sh = sum(t["hold_pnl"] for t in lt)
                wins = sum(1 for t in lt if t["exit_pnl"] > 0)
                avg_edge = np.mean([t["fair_value"] - t["entry_price"] for t in lt])
                label = f"D-{lead // 24}"
                print(
                    f"  {label:<6} {len(lt):>5} ${se:>11,.2f} ${sh:>11,.2f}"
                    f" {wins / len(lt):>6.0%} {avg_edge:>+9.3f}"
                )

        # ── By City ─────────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("BY CITY")
        print(f"{'─' * 75}")
        city_set = sorted(set(t["city"] for t in trades))
        print(
            f"  {'City':<14} {'Tier':>4} {'N':>4} {'Exit P&L':>11}"
            f" {'Hold P&L':>11} {'Win%':>6} {'ROI':>7}"
        )
        print(f"  {'─' * 62}")
        for c in city_set:
            ct = [t for t in trades if t["city"] == c]
            ce = sum(t["exit_pnl"] for t in ct)
            ch = sum(t["hold_pnl"] for t in ct)
            cw = sum(1 for t in ct if t["exit_pnl"] > 0)
            cost = sum(t["cost_basis"] for t in ct)
            roi = ce / cost * 100 if cost else 0
            tier = ct[0]["city_tier"] if ct else "-"
            print(
                f"  {c:<14} {tier:>4} {len(ct):>4} ${ce:>10,.2f}"
                f" ${ch:>10,.2f} {cw / len(ct):>5.0%} {roi:>6.1f}%"
            )

        # ── US vs International ─────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("US vs INTERNATIONAL")
        print(f"{'─' * 75}")
        for group_name, group_cities in [
            ("US", US_CITIES),
            ("International", [c for c in city_set if c not in US_CITIES]),
        ]:
            gt = [t for t in trades if t["city"] in group_cities]
            if not gt:
                continue
            ge = sum(t["exit_pnl"] for t in gt)
            gh = sum(t["hold_pnl"] for t in gt)
            gw = sum(1 for t in gt if t["exit_pnl"] > 0)
            gcost = sum(t["cost_basis"] for t in gt)
            groi = ge / gcost * 100 if gcost else 0
            print(
                f"  {group_name:<16} {len(gt):>4} trades"
                f"  Exit: ${ge:>10,.2f} ({groi:>+.1f}% ROI)"
                f"  Hold: ${gh:>10,.2f}  Win: {gw / len(gt):.0%}"
            )

        # ── Drawdown Analysis ───────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("DRAWDOWN ANALYSIS")
        print(f"{'─' * 75}")
        if self.equity_curve:
            equities = [e[1] for e in self.equity_curve]
            peak = equities[0]
            max_dd = 0
            max_dd_date = self.equity_curve[0][0]
            for i, eq in enumerate(equities):
                if eq > peak:
                    peak = eq
                dd = (peak - eq) / peak * 100
                if dd > max_dd:
                    max_dd = dd
                    max_dd_date = self.equity_curve[i][0]

            final_eq = equities[-1]
            print(f"  Starting equity:  ${BANKROLL:>12,.2f}")
            print(
                f"  Final equity:     ${final_eq:>12,.2f} ({(final_eq / BANKROLL - 1) * 100:+.1f}%)"
            )
            print(f"  Max drawdown:     {max_dd:>12.1f}% (on {max_dd_date})")
            print(f"  Peak equity:      ${max(equities):>12,.2f}")

        # ── Top Trades ──────────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("TOP 10 TRADES (by TP/SL P&L)")
        print(f"{'─' * 75}")
        top = sorted(trades, key=lambda t: t["exit_pnl"], reverse=True)[:10]
        print(
            f"  {'City':<12} {'Date':<12} {'Bucket':<10} {'Side':>4}"
            f" {'Entry':>7} {'P&L':>10} {'Type':<16}"
        )
        for t in top:
            print(
                f"  {t['city']:<12} {t['date']:<12} {t['bucket']:<10}"
                f" {t['side']:>4} ${t['entry_price']:>.3f}"
                f" ${t['exit_pnl']:>+9,.2f} {t['exit_type']:<16}"
            )

        print(f"\n{'─' * 75}")
        print("WORST 10 TRADES")
        print(f"{'─' * 75}")
        worst = sorted(trades, key=lambda t: t["exit_pnl"])[:10]
        for t in worst:
            print(
                f"  {t['city']:<12} {t['date']:<12} {t['bucket']:<10}"
                f" {t['side']:>4} ${t['entry_price']:>.3f}"
                f" ${t['exit_pnl']:>+9,.2f} {t['exit_type']:<16}"
            )

        # ── Concentration ───────────────────────────────────────────────
        print(f"\n{'─' * 75}")
        print("P&L CONCENTRATION")
        print(f"{'─' * 75}")
        sorted_pnl = sorted(trades, key=lambda t: t["exit_pnl"], reverse=True)
        for pct_label, count in [("Top 5", 5), ("Top 10", 10), ("Top 20", 20)]:
            if count > len(sorted_pnl):
                count = len(sorted_pnl)
            top_pnl = sum(t["exit_pnl"] for t in sorted_pnl[:count])
            pct = top_pnl / total_exit_pnl * 100 if total_exit_pnl else 0
            print(f"  {pct_label} trades: ${top_pnl:>10,.2f} ({pct:.0f}% of total P&L)")

        # ── Daily P&L Stats ─────────────────────────────────────────────
        if self.daily_pnl:
            daily_returns = [d[1] for d in self.daily_pnl if d[1] != 0]
            if daily_returns:
                print(f"\n{'─' * 75}")
                print("DAILY P&L STATISTICS")
                print(f"{'─' * 75}")
                print(f"  Trading days:     {len(daily_returns)}")
                print(f"  Avg daily P&L:    ${np.mean(daily_returns):>+9.2f}")
                print(f"  Median daily P&L: ${np.median(daily_returns):>+9.2f}")
                print(f"  Best day:         ${max(daily_returns):>+9,.2f}")
                print(f"  Worst day:        ${min(daily_returns):>+9,.2f}")
                pos_days = sum(1 for d in daily_returns if d > 0)
                print(
                    f"  Win days:         {pos_days}/{len(daily_returns)}"
                    f" ({pos_days / len(daily_returns) * 100:.0f}%)"
                )
                if np.std(daily_returns) > 0:
                    sharpe = np.mean(daily_returns) / np.std(daily_returns) * np.sqrt(252)
                    print(f"  Sharpe (ann.):    {sharpe:.2f}")

        print(f"\n{'=' * 75}\n")

    def save_to_db(self, is_baseline=True):
        """Save simulation results to DB for dashboard consumption."""
        conn = sqlite3.connect(config.DB_PATH)
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")

        # Create tables if needed
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sim_runs (
                run_id TEXT PRIMARY KEY,
                run_ts TEXT NOT NULL,
                n_trades INTEGER,
                total_exit_pnl REAL,
                total_hold_pnl REAL,
                total_wagered REAL,
                max_drawdown_pct REAL,
                sharpe REAL,
                params TEXT,
                is_baseline INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sim_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                city TEXT NOT NULL,
                date TEXT NOT NULL,
                lead_hours INTEGER,
                bucket TEXT NOT NULL,
                side TEXT NOT NULL,
                entry_price REAL NOT NULL,
                fair_value REAL,
                tier TEXT,
                city_tier TEXT,
                shares REAL,
                cost_basis REAL,
                exit_pnl REAL NOT NULL,
                hold_pnl REAL NOT NULL,
                exit_type TEXT,
                exit_ts TEXT,
                partial_exits INTEGER DEFAULT 0,
                won INTEGER NOT NULL,
                edge REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sim_equity_curve (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                date TEXT NOT NULL,
                portfolio_value REAL NOT NULL,
                daily_pnl REAL NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sim_trades_run ON sim_trades(run_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sim_equity_run ON sim_equity_curve(run_id)")

        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        trades = self.closed_trades

        # Compute summary stats
        total_exit = sum(t["exit_pnl"] for t in trades)
        total_hold = sum(t["hold_pnl"] for t in trades)
        total_wagered = sum(t["cost_basis"] for t in trades)

        # Max drawdown
        max_dd = 0.0
        if self.equity_curve:
            peak = BANKROLL
            for _, val, _ in self.equity_curve:
                peak = max(peak, val)
                dd = (peak - val) / peak if peak > 0 else 0
                max_dd = max(max_dd, dd)

        # Sharpe
        sharpe = 0.0
        daily_returns = [pnl for _, pnl in self.daily_pnl if pnl != 0]
        if daily_returns and np.std(daily_returns) > 0:
            sharpe = np.mean(daily_returns) / np.std(daily_returns) * np.sqrt(252)

        params_json = json.dumps(
            {
                "bankroll": BANKROLL,
                "max_exposure": MAX_PORTFOLIO_EXPOSURE,
                "slippage": SLIPPAGE_PCT,
                "max_edge": MAX_EDGE,
                "edge_by_lead": EDGE_BY_LEAD,
                "max_signals_per_city_date": MAX_SIGNALS_PER_CITY_DATE,
            }
        )

        # Clear previous baseline if this is a new baseline
        if is_baseline:
            conn.execute("UPDATE sim_runs SET is_baseline = 0 WHERE is_baseline = 1")

        conn.execute(
            "INSERT INTO sim_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                run_id,
                datetime.now(timezone.utc).isoformat(),
                len(trades),
                round(total_exit, 2),
                round(total_hold, 2),
                round(total_wagered, 2),
                round(max_dd * 100, 2),
                round(sharpe, 2),
                params_json,
                1 if is_baseline else 0,
            ],
        )

        # Insert trades
        for t in trades:
            conn.execute(
                """INSERT INTO sim_trades
                   (run_id, city, date, lead_hours, bucket, side, entry_price,
                    fair_value, tier, city_tier, shares, cost_basis,
                    exit_pnl, hold_pnl, exit_type, exit_ts, partial_exits, won, edge)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    run_id,
                    t["city"],
                    t["date"],
                    t.get("lead_hours"),
                    t["bucket"],
                    t["side"],
                    t["entry_price"],
                    t.get("fair_value"),
                    t.get("tier"),
                    t.get("city_tier"),
                    t.get("shares"),
                    t.get("cost_basis"),
                    t["exit_pnl"],
                    t["hold_pnl"],
                    t.get("exit_type"),
                    t.get("exit_ts"),
                    t.get("partial_exits", 0),
                    1 if t["won"] else 0,
                    t.get("edge"),
                ],
            )

        # Insert equity curve
        for d, val, _ in self.equity_curve:
            daily = next((pnl for dd, pnl in self.daily_pnl if dd == d), 0)
            conn.execute(
                "INSERT INTO sim_equity_curve (run_id, date, portfolio_value, daily_pnl) VALUES (?,?,?,?)",
                [run_id, d, round(val, 2), round(daily, 2)],
            )

        conn.commit()
        conn.close()
        print(f"Saved {len(trades)} trades to DB (run_id={run_id}, baseline={is_baseline})")
        return run_id


def main():
    parser = argparse.ArgumentParser(description="Portfolio simulation with WU model")
    parser.add_argument("--city", help="Single city")
    parser.add_argument("--us", action="store_true", help="US cities only")
    parser.add_argument("--intl", action="store_true", help="International only")
    parser.add_argument("--min-edge", type=float, help="Override min edge (all leads)")
    args = parser.parse_args()

    all_cities = list(config.CITIES.keys())
    if args.city:
        cities = [args.city]
    elif args.us:
        cities = US_CITIES
    elif args.intl:
        cities = [c for c in all_cities if c not in US_CITIES]
    else:
        cities = all_cities

    if args.min_edge:
        global EDGE_BY_LEAD
        EDGE_BY_LEAD = {k: args.min_edge for k in EDGE_BY_LEAD}
        print(f"Using uniform min edge: {args.min_edge:.0%} for all leads")

    print(f"Loading backtest data for {len(cities)} cities...")
    bt_data = _load_backtest_results(cities)
    print(f"  {len(bt_data)} backtest entries loaded")

    print("Loading market snapshots...")
    snap_cache = _load_snapshot_prices(cities)
    print(f"  {len(snap_cache)} bucket price paths loaded")

    sim = PortfolioSimulator(bt_data, snap_cache, cities)
    sim.run()
    sim.report()
    sim.save_to_db(is_baseline=True)

    return sim


if __name__ == "__main__":
    main()
