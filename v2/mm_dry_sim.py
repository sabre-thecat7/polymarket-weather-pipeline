"""MM Dry-Run Fill Simulator.

Detects when BBO crosses our posted quote price and simulates a fill.
Called from MMLoop on each BBO update (or from BBO logger callback).

Also handles:
  - RT matching (FIFO) for paired bid+ask fills
  - Rebate estimation
  - Daily rollup trigger (EOD)
  - Position resolution via dry_resolver

Usage:
    sim = MMDrySimulator(mm_oms, analytics_conn=None)
    sim.on_bbo_update(city, bucket, best_bid, best_ask, context)
    sim.match_round_trips(city, bucket)  # after each fill
    sim.daily_rollup(date)               # EOD
"""

import logging
import os
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db_router import get_conn

log = logging.getLogger(__name__)


class MMDrySimulator:
    """Simulate fills when BBO crosses our posted quote levels."""

    def __init__(self, mm_oms):
        self.oms = mm_oms
        self._fill_count = 0

    async def on_bbo_update(
        self,
        city: str,
        bucket: str,
        best_bid: float,
        best_ask: float,
        context: dict,
    ) -> list[int]:
        """Check if BBO crosses any active MM quotes for this bucket.

        A bid fill happens when best_ask drops to or below our bid price
        (someone is willing to sell at our buy price).
        An ask fill happens when best_bid rises to or above our ask price
        (someone is willing to buy at our sell price).

        Args:
            context: {fair_value, model_edge, quote_mode, seconds_since_metar,
                     metar_temp, seconds_since_nwp, signal_source, calibrated_prob}

        Returns:
            List of position IDs created from fills.
        """
        position_ids = []

        # Check bid quote: we want to buy YES. Fill if market ask <= our bid.
        bid_key = (city, bucket, "bid")
        bid_order_id = self.oms._active.get(bid_key)
        if bid_order_id:
            our_bid = self._get_order_price(bid_order_id)
            if our_bid and best_ask <= our_bid:
                # Fill at our bid price (maker fill — we get our price)
                fill_ctx = {
                    **context,
                    "best_bid": best_bid,
                    "best_ask": best_ask,
                    "market_mid": (best_bid + best_ask) / 2,
                    "market_spread": best_ask - best_bid,
                }
                pos_id = await self.oms.on_fill(
                    bid_order_id,
                    fill_price=our_bid,
                    fill_shares=self._get_order_shares(bid_order_id),
                    context=fill_ctx,
                )
                if pos_id:
                    position_ids.append(pos_id)
                    self._fill_count += 1
                    log.debug(
                        "MM dry fill BID: %s/%s @%.2f (ask=%.2f crossed)",
                        city,
                        bucket,
                        our_bid,
                        best_ask,
                    )

        # Check ask quote: we want to sell YES. Fill if market bid >= our ask.
        ask_key = (city, bucket, "ask")
        ask_order_id = self.oms._active.get(ask_key)
        if ask_order_id:
            our_ask = self._get_order_price(ask_order_id)
            if our_ask and best_bid >= our_ask:
                fill_ctx = {
                    **context,
                    "best_bid": best_bid,
                    "best_ask": best_ask,
                    "market_mid": (best_bid + best_ask) / 2,
                    "market_spread": best_ask - best_bid,
                }
                pos_id = await self.oms.on_fill(
                    ask_order_id,
                    fill_price=our_ask,
                    fill_shares=self._get_order_shares(ask_order_id),
                    context=fill_ctx,
                )
                if pos_id:
                    position_ids.append(pos_id)
                    self._fill_count += 1
                    log.debug(
                        "MM dry fill ASK: %s/%s @%.2f (bid=%.2f crossed)",
                        city,
                        bucket,
                        our_ask,
                        best_bid,
                    )

        # Try RT matching after any fills
        if position_ids:
            self.match_round_trips(city, bucket)

        return position_ids

    def match_round_trips(self, city: str, bucket: str) -> int:
        """Match open bid+ask positions as round-trips (FIFO).

        When both a bid fill and ask fill exist for the same bucket,
        they cancel out — the spread between them is realized P&L.

        Returns:
            Number of RT pairs matched.
        """
        conn = get_conn("trading")
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=5000")

            # Get open bid fills (we bought YES)
            bids = conn.execute(
                """SELECT id, entry_price, shares, cost_basis FROM mm_positions
                   WHERE city=? AND bucket=? AND quote_side='bid' AND status='open'
                   AND mode=? ORDER BY created_at""",
                [city, bucket, self.oms.mode],
            ).fetchall()

            # Get open ask fills (we sold YES)
            asks = conn.execute(
                """SELECT id, entry_price, shares, cost_basis FROM mm_positions
                   WHERE city=? AND bucket=? AND quote_side='ask' AND status='open'
                   AND mode=? ORDER BY created_at""",
                [city, bucket, self.oms.mode],
            ).fetchall()

            if not bids or not asks:
                return 0

            matched = 0
            now = datetime.now(timezone.utc).isoformat()
            bi, ai = 0, 0

            while bi < len(bids) and ai < len(asks):
                b = bids[bi]
                a = asks[ai]

                # Only match equal share counts (v1: no partial splits)
                if abs(b["shares"] - a["shares"]) > 0.1:
                    # Skip the smaller side, try next
                    if b["shares"] < a["shares"]:
                        bi += 1
                    else:
                        ai += 1
                    continue

                spread_pnl = (a["entry_price"] - b["entry_price"]) * b["shares"]

                # Close both positions
                for pos_id in [b["id"], a["id"]]:
                    conn.execute(
                        """UPDATE mm_positions SET status='closed', exit_type='rt_match',
                           pnl=?, exit_ts=?, updated_at=? WHERE id=?""",
                        [round(spread_pnl / 2, 4), now, now, pos_id],
                    )

                # Update fill_log: mark both as RT matched
                conn.execute(
                    "UPDATE mm_fill_log SET is_rt_matched=1, pnl=? WHERE position_id=?",
                    [round(spread_pnl / 2, 4), b["id"]],
                )
                conn.execute(
                    "UPDATE mm_fill_log SET is_rt_matched=1, rt_partner_id=?, pnl=? WHERE position_id=?",
                    [b["id"], round(spread_pnl / 2, 4), a["id"]],
                )

                matched += 1
                bi += 1
                ai += 1

                log.info(
                    "MM RT match: %s/%s bid@%.2f ask@%.2f spread=$%.2f",
                    city,
                    bucket,
                    b["entry_price"],
                    a["entry_price"],
                    spread_pnl,
                )

            conn.commit()
            return matched

        except Exception:
            log.exception("match_round_trips failed for %s/%s", city, bucket)
            return 0
        finally:
            conn.close()

    def daily_rollup(self, date: str = None) -> dict | None:
        """Trigger daily analytics rollup for MM."""
        from v2.analytics import compute_daily_rollup
        from v2.mm_bankroll import effective_mm_bankroll

        conn = get_conn("trading")
        try:
            bk = effective_mm_bankroll()
            result = compute_daily_rollup(
                conn,
                strategy="mm",
                mode=self.oms.mode,
                date=date,
                bankroll_start=bk,
                bankroll_end=bk,
            )
            return result
        except Exception:
            log.exception("daily_rollup failed")
            return None
        finally:
            conn.close()

    def resolve_positions(self, target_date: str = None) -> dict:
        """Resolve MM positions via dry_resolver (reuses directional logic)."""
        from v2.dry_resolver import resolve_v2_dry_positions

        return resolve_v2_dry_positions(
            target_date=target_date,
            mode=self.oms.mode,
            positions_table="mm_positions",
            orders_table="mm_orders",
        )

    def _get_order_price(self, order_id: int) -> float | None:
        """Get price from mm_orders."""
        conn = None
        try:
            conn = get_conn("trading")
            row = conn.execute("SELECT price FROM mm_orders WHERE id=?", [order_id]).fetchone()
            return row[0] if row else None
        except Exception:
            return None
        finally:
            if conn:
                conn.close()

    def _get_order_shares(self, order_id: int) -> float:
        """Get shares from mm_orders."""
        conn = None
        try:
            conn = get_conn("trading")
            row = conn.execute("SELECT shares FROM mm_orders WHERE id=?", [order_id]).fetchone()
            return row[0] if row else 0.0
        except Exception:
            return 0.0
        finally:
            if conn:
                conn.close()

    @property
    def fill_count(self) -> int:
        return self._fill_count
