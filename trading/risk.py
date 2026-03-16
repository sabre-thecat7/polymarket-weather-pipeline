"""
Risk monitor with trailing TP/SL for Polymarket weather positions.

Monitors open positions, checks current prices against TP/SL levels,
executes partial exits (take profit with runners) and stop losses.

Binary option specifics:
    - Prices bounded [0, 1], converge to 0 or 1 at resolution
    - TP: take 75% when price captures ~60% of edge, keep 25% as runners
    - SL: cut at 50% loss of entry price
    - Trailing: ratchet TP up as price rises, move SL to breakeven once in profit

Usage:
    python -m trading.risk                    # Monitor all open positions
    python -m trading.risk --live             # Monitor and execute exits
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from trading.positions import PositionManager

log = logging.getLogger(__name__)


def compute_initial_tp_sl(
    entry_price: float,
    model_fair_value: float,
    side: str,
) -> tuple[float, float]:
    """
    Compute initial TP and SL for a new position.

    Tier-specific TP/SL based on 454-trade backtest (Hold >> TP/SL for lottos):

    Lotto (<10¢): No TP, no SL. Binary resolution pays 10-22x; TP at 3-4x
        leaves massive upside on the table. SL kills asymmetric winners.
    Core (10-50¢): TP at 60% edge. SL at 30% of entry (widened from 50%
        — backtester showed 215 premature SL exits costing $31K).
    Expensive (>50¢): TP at 60% edge. SL at 50% of entry (tighter — less
        room for binary payoff, protect capital).

    For YES positions: we want price to go UP toward fair value.
    For NO positions: entry_price is already the NO token price,
        so we also want price to go UP.
    """
    # Lotto tier: no TP, no SL — hold to binary resolution
    if entry_price < 0.10:
        return 0.0, 0.0

    if model_fair_value <= entry_price:
        # No positive edge — use conservative defaults
        tp = min(entry_price * 1.5, 0.95)
        sl = max(entry_price * 0.30, 0.01)
        return round(tp, 3), round(sl, 3)

    # TP: capture 60% of the edge
    edge = model_fair_value - entry_price
    tp = min(entry_price + 0.6 * edge, 0.95)

    # SL: tier-dependent
    if entry_price > 0.50:
        # Expensive: tighter SL (50% of entry)
        sl = max(entry_price * 0.50, 0.01)
    else:
        # Core: wider SL (30% of entry) to reduce premature exits
        sl = max(entry_price * 0.30, 0.01)

    return round(tp, 3), round(sl, 3)


def trailing_distance(current_price: float) -> float:
    """
    Trailing stop distance proportional to price level.

    Cheap positions (lotto): tight trail (5¢)
    Mid-range (core): standard trail (10¢)
    Expensive: tighter trail (8¢) to lock near-certain gains
    """
    if current_price < 0.30:
        return 0.05
    elif current_price < 0.70:
        return 0.10
    else:
        return 0.08


class RiskMonitor:
    """
    Monitors open positions and executes TP/SL exits.

    Actions per position check:
        HOLD          — do nothing
        TP_PARTIAL    — sell 75%, keep 25% as runners
        SL            — sell 100%
        TRAIL_UPDATE  — update trail_high and TP/SL levels
        RESOLVED      — market settled, close position
    """

    def __init__(self, position_mgr: Optional[PositionManager] = None):
        self.pm = position_mgr or PositionManager()

    def check_position(self, position: dict, current_price: float) -> dict:
        """
        Evaluate a position against current price.

        Returns dict with:
            action: 'hold' | 'tp_partial' | 'tp_full' | 'sl' | 'trail_update' | 'resolved'
            reason: human-readable explanation
            new_tp: updated TP price (if trail_update)
            new_sl: updated SL price (if trail_update)
        """
        entry = position["entry_price"]
        tp = position["tp_price"]
        sl = position["sl_price"]
        trail_high = position["trail_high"] or entry
        status = position["status"]

        # Check for resolution (price at extremes — matches fills.py threshold)
        if current_price >= 0.95:
            return {
                "action": "resolved",
                "reason": f"price ${current_price:.3f} ≥ $0.95 (resolved)",
            }
        if current_price <= 0.05:
            return {
                "action": "resolved",
                "reason": f"price ${current_price:.3f} ≤ $0.05 (resolved)",
            }

        # Check stop loss
        if sl and current_price <= sl:
            return {"action": "sl", "reason": f"price ${current_price:.3f} ≤ SL ${sl:.3f}"}

        # Check take profit
        if tp and current_price >= tp:
            if status == "partial_exit":
                # Runner hit TP — close fully
                return {
                    "action": "tp_full",
                    "reason": f"runner TP: ${current_price:.3f} ≥ ${tp:.3f}",
                }
            else:
                # First TP — partial exit (75%)
                return {
                    "action": "tp_partial",
                    "reason": f"TP hit: ${current_price:.3f} ≥ ${tp:.3f}",
                }

        # Check for trailing updates
        if current_price > trail_high:
            new_trail_high = current_price
            dist = trailing_distance(current_price)
            new_tp = max(tp or 0, new_trail_high - dist) if status != "partial_exit" else tp

            # Move SL to breakeven once 5¢ in profit
            new_sl = sl
            if current_price >= entry + 0.05:
                new_sl = max(sl or 0, entry)

            # Trailing SL: ratchet up
            trail_sl = new_trail_high - trailing_distance(current_price) - 0.05
            if trail_sl > (sl or 0):
                new_sl = max(new_sl or 0, trail_sl)

            return {
                "action": "trail_update",
                "reason": f"new high ${current_price:.3f} (was ${trail_high:.3f})",
                "new_tp": round(new_tp, 3),
                "new_sl": round(new_sl, 3),
                "new_trail_high": round(new_trail_high, 3),
            }

        return {"action": "hold", "reason": "within bounds"}

    def monitor_all(self, price_fetcher=None, dry_run=True) -> list[dict]:
        """
        Check all open positions and return actions.

        Args:
            price_fetcher: callable(token_id) -> float, returns current price.
                If None, fetches from latest market_snapshots.
            dry_run: if True, don't execute exits.

        Returns list of {position, action, result}.
        """
        positions = self.pm.get_open_positions()
        if not positions:
            print("No open positions to monitor.")
            return []

        results = []
        for pos in positions:
            token_id = pos["token_id"]

            # Get current price
            if price_fetcher:
                try:
                    current_price = price_fetcher(token_id)
                except Exception as e:
                    log.warning("Price fetch failed for #%d: %s", pos["id"], e)
                    continue
            else:
                current_price = self._price_from_snapshots(pos)
                if current_price is None:
                    continue

            # Check position
            check = self.check_position(pos, current_price)
            action = check["action"]

            # Format output
            pnl_pct = (current_price - pos["entry_price"]) / pos["entry_price"] * 100
            prefix = "[DRY] " if dry_run else ""
            print(
                f"  {prefix}#{pos['id']} {pos['side']} {pos['bucket']} "
                f"{pos['market_date']}  "
                f"entry=${pos['entry_price']:.3f} now=${current_price:.3f} "
                f"({pnl_pct:+.0f}%)  → {action}: {check['reason']}"
            )

            if action == "hold":
                results.append({"position": pos, "action": action})
                continue

            if action == "trail_update":
                if not dry_run:
                    self.pm.update_trail(
                        pos["id"],
                        check["new_trail_high"],
                        check["new_tp"],
                        check["new_sl"],
                    )
                results.append({"position": pos, "action": action})
                continue

            if action in ("tp_partial", "tp_full", "sl", "resolved"):
                result = self._execute_exit(pos, action, current_price, dry_run)
                results.append({"position": pos, "action": action, "result": result})

        return results

    def _execute_exit(self, pos: dict, action: str, current_price: float, dry_run: bool) -> dict:
        """Execute an exit action on a position."""
        shares = pos["shares"]
        entry = pos["entry_price"]

        if action == "tp_partial":
            # Sell 75%, keep 25% as runners
            runner_pct = pos.get("runner_pct") or 0.25
            exit_shares = shares * (1 - runner_pct)
            exit_type = "tp"
        elif action == "tp_full":
            exit_shares = shares
            exit_type = "runner_tp"
        elif action == "sl":
            exit_shares = shares
            exit_type = "sl"
        elif action == "resolved":
            exit_shares = shares
            exit_type = "resolved"
        else:
            return {"status": "unknown_action"}

        # P&L: (exit_price - entry_price) * shares
        pnl = (current_price - entry) * exit_shares

        if dry_run:
            print(
                f"         [DRY] Would {exit_type}: {exit_shares:.0f} shares "
                f"@ ${current_price:.3f}  pnl=${pnl:+.2f}"
            )
            return {"status": "dry_run", "pnl": pnl}

        # Place market sell order
        order_id = None
        try:
            from trading.executor import market_order

            sell_usd = exit_shares * current_price
            resp = market_order(
                pos["token_id"],
                sell_usd,
                "sell",
                condition_id=pos["condition_id"],
            )
            if resp:
                order_id = resp.get("orderID", resp.get("id"))
        except Exception as e:
            log.error("Exit order failed for #%d: %s", pos["id"], e)
            return {"status": "exit_failed", "error": str(e)}

        # Record exit
        self.pm.record_exit(
            pos["id"],
            exit_type,
            current_price,
            exit_shares,
            pnl,
            order_id,
        )

        # For partial TP, update runner SL to breakeven
        if action == "tp_partial":
            self.pm.update_trail(
                pos["id"],
                pos["trail_high"] or current_price,
                tp_price=current_price + 0.10,  # runner TP: current + 10¢
                sl_price=entry,  # runner SL: breakeven
            )

        return {"status": "exited", "pnl": pnl, "order_id": order_id}

    def _price_from_snapshots(self, pos: dict) -> Optional[float]:
        """Get latest price from market_snapshots as fallback."""
        import sqlite3

        conn = sqlite3.connect(self.pm.db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            row = conn.execute(
                """
                SELECT yes_price FROM market_snapshots
                WHERE condition_id = ?
                ORDER BY fetch_ts DESC LIMIT 1
            """,
                [pos["condition_id"]],
            ).fetchone()

            if not row:
                return None

            yes_price = row[0]
            # If we hold YES tokens, current price is yes_price
            # If we hold NO tokens, current price is 1 - yes_price
            if pos["side"] == "YES":
                return yes_price
            else:
                return 1.0 - yes_price if yes_price is not None else None
        finally:
            conn.close()

    def print_summary(self):
        """Print positions + P&L summary."""
        self.pm.print_positions()
        print()
        self.pm.print_pnl()


# ----------------------------------------------------------------------
# Risk Limits (Phase 4)
# ----------------------------------------------------------------------


class RiskLimits:
    """
    Pre-trade risk checks. Call can_trade() before placing any order.

    Limits:
        - Max daily realized loss (stop trading for the day)
        - Max open positions (prevent overconcentration)
        - Cooldown after consecutive stop losses
        - Max deployed capital (portfolio-level)
    """

    # Configurable limits
    MAX_DAILY_LOSS = -500.0  # Stop trading after -$500 realized loss in a day
    MAX_OPEN_POSITIONS = 20  # Max concurrent open positions
    CONSECUTIVE_SL_LIMIT = 3  # Pause after 3 consecutive SL exits
    COOLDOWN_HOURS = 1  # Hours to pause after hitting SL limit

    def __init__(
        self,
        position_mgr: Optional[PositionManager] = None,
        db_path: Optional[str] = None,
        daily_loss_cap: Optional[float] = None,
    ):
        self.pm = position_mgr or PositionManager(db_path)
        self.db_path = self.pm.db_path
        self._daily_loss_cap = daily_loss_cap if daily_loss_cap is not None else self.MAX_DAILY_LOSS

    def can_trade(self) -> tuple[bool, str]:
        """
        Master gate check. Returns (allowed, reason).
        Call this before placing any new order.
        """
        # Check 1: Daily loss limit
        ok, reason = self.check_daily_loss()
        if not ok:
            return False, reason

        # Check 2: Max open positions
        ok, reason = self.check_max_positions()
        if not ok:
            return False, reason

        # Check 3: Consecutive SL cooldown
        ok, reason = self.check_cooldown()
        if not ok:
            return False, reason

        return True, "ok"

    def check_daily_loss(self) -> tuple[bool, str]:
        """Check if today's realized losses exceed the daily limit."""
        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(pnl), 0), COUNT(*)
                FROM exits
                WHERE date(ts) = ? AND pnl < 0
            """,
                [today],
            ).fetchone()

            daily_loss = float(row[0])
            n_losses = row[1]

            if daily_loss < self._daily_loss_cap:
                return False, (
                    f"daily loss ${daily_loss:.2f} exceeds limit "
                    f"${self._daily_loss_cap:.2f} ({n_losses} losing trades)"
                )
            return True, "ok"
        finally:
            conn.close()

    def check_max_positions(self) -> tuple[bool, str]:
        """Check if we have too many open positions."""
        positions = self.pm.get_open_positions()
        n_open = len(positions)
        if n_open >= self.MAX_OPEN_POSITIONS:
            return False, (f"{n_open} open positions ≥ limit {self.MAX_OPEN_POSITIONS}")
        return True, "ok"

    def check_cooldown(self) -> tuple[bool, str]:
        """Check for consecutive stop losses triggering a cooldown."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            # Get the last N exits ordered by time
            rows = conn.execute(
                """
                SELECT exit_type, ts FROM exits
                ORDER BY ts DESC
                LIMIT ?
            """,
                [self.CONSECUTIVE_SL_LIMIT],
            ).fetchall()

            if len(rows) < self.CONSECUTIVE_SL_LIMIT:
                return True, "ok"

            # Check if all recent exits are stop losses
            all_sl = all(r[0] == "sl" for r in rows)
            if not all_sl:
                return True, "ok"

            # Check if cooldown period has elapsed since last SL
            last_sl_ts = rows[0][1]
            if last_sl_ts:
                from datetime import timedelta

                try:
                    last_sl = datetime.strptime(last_sl_ts, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    last_sl = datetime.fromisoformat(last_sl_ts.replace("Z", "+00:00"))
                # Ensure UTC-aware for correct cooldown comparison
                if last_sl.tzinfo is None:
                    from datetime import timezone

                    last_sl = last_sl.replace(tzinfo=timezone.utc)

                from datetime import timezone

                cooldown_end = last_sl + timedelta(hours=self.COOLDOWN_HOURS)
                now = datetime.now(timezone.utc)
                if now < cooldown_end:
                    remaining = (cooldown_end - now).total_seconds() / 60
                    return False, (
                        f"{self.CONSECUTIVE_SL_LIMIT} consecutive SLs — "
                        f"cooldown {remaining:.0f} min remaining"
                    )

            return True, "ok"
        finally:
            conn.close()

    def check_city_budget(self, city: str, order_size: float = 0.0) -> tuple[bool, str]:
        """Check if a city has budget remaining based on CITY_ALLOCATIONS.

        Uses config.CITY_ALLOCATIONS (walk-forward derived) to set per-city
        max exposure as a fraction of BANKROLL.
        """
        from config import BANKROLL, CITY_ALLOCATIONS

        alloc = CITY_ALLOCATIONS.get(city, 0.03)  # default 3% for unknown cities
        city_budget = BANKROLL * alloc

        positions = self.pm.get_open_positions()
        city_exposure = sum(p.get("cost_basis", 0) for p in positions if p.get("city") == city)

        if city_exposure + order_size > city_budget:
            return False, (
                f"{city} exposure ${city_exposure + order_size:.2f} "
                f"exceeds budget ${city_budget:.2f} ({alloc:.0%} of bankroll)"
            )
        return True, "ok"

    def correlation_discount(self, city: str, market_date: str) -> float:
        """
        Compute sizing discount for correlated positions.

        Multiple positions on the same city-date are correlated — if the
        model is wrong about the temperature, all lose. Discount factor:
            1 / (1 + 0.15 × n_correlated)

        Returns a multiplier in (0, 1] to apply to position size.
        """
        CORRELATION_DECAY = 0.15
        positions = self.pm.get_open_positions()
        n_correlated = sum(
            1 for p in positions if p.get("city") == city and p.get("market_date") == market_date
        )
        if n_correlated == 0:
            return 1.0
        discount = 1.0 / (1.0 + CORRELATION_DECAY * n_correlated)
        return round(discount, 3)

    def get_daily_stats(self) -> dict:
        """Get today's trading statistics."""
        today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(pnl), 0) as total_pnl,
                    COALESCE(SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END), 0) as wins,
                    COALESCE(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END), 0) as losses,
                    COUNT(*) as n_exits,
                    SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as n_wins,
                    SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END) as n_losses
                FROM exits
                WHERE date(ts) = ?
            """,
                [today],
            ).fetchone()

            positions = self.pm.get_open_positions()

            return {
                "date": today,
                "realized_pnl": round(float(row[0]), 2),
                "wins": round(float(row[1]), 2),
                "losses": round(float(row[2]), 2),
                "n_exits": row[3] or 0,
                "n_wins": row[4] or 0,
                "n_losses": row[5] or 0,
                "n_open": len(positions),
                "deployed": round(sum(p["cost_basis"] for p in positions), 2),
                "daily_loss_remaining": round(
                    abs(self._daily_loss_cap) - abs(float(row[2] or 0)), 2
                ),
            }
        finally:
            conn.close()

    def print_status(self):
        """Print risk status summary."""
        can, reason = self.can_trade()
        stats = self.get_daily_stats()

        status = "CLEAR" if can else f"BLOCKED: {reason}"
        print(f"Risk Status: {status}")
        print(f"  Open positions: {stats['n_open']}/{self.MAX_OPEN_POSITIONS}")
        print(f"  Deployed: ${stats['deployed']:.2f}")
        print(
            f"  Today's P&L: ${stats['realized_pnl']:+.2f} "
            f"({stats['n_wins']}W / {stats['n_losses']}L)"
        )
        print(f"  Daily loss budget: ${stats['daily_loss_remaining']:.2f} remaining")


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------


def main():
    dry_run = "--live" not in sys.argv

    print(f"=== Risk Monitor {'[DRY RUN]' if dry_run else '[LIVE]'} ===\n")

    monitor = RiskMonitor()

    # Show current positions
    monitor.pm.print_positions()
    print()

    # Check all positions
    def price_from_clob(token_id):
        """Fetch live price from CLOB API."""
        from trading.executor import _get_clob_client

        client = _get_clob_client()
        resp = client.get_price(token_id, "sell")
        return float(resp["price"])

    # Use CLOB prices if live, snapshots if dry run
    fetcher = None if dry_run else price_from_clob
    results = monitor.monitor_all(price_fetcher=fetcher, dry_run=dry_run)

    print(f"\nChecked {len(results)} positions")
    print()
    monitor.pm.print_pnl()


if __name__ == "__main__":
    main()
