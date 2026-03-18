"""
Order execution for Polymarket weather markets.

Takes signals from models/signals.py or models/live_tracker.py and
places limit orders via the Polymarket CLOB API.

Requires environment variables:
    POLY_PRIVATE_KEY   — Ethereum private key (hex, with or without 0x)
    POLY_FUNDER        — Address holding USDC (defaults to key's address)

Usage:
    python -m trading.executor                    # Execute today's signals (dry run)
    python -m trading.executor --live             # Execute for real
    python -m trading.executor --tracker --live   # Execute live tracker signals
"""

import logging
import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import config

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import open_db
from models.live_tracker import live_signals
from models.signals import generate_signals
from trading.positions import PositionManager
from trading.risk import RiskLimits, compute_initial_tp_sl

log = logging.getLogger(__name__)

# Minimum edge required to place an order.
MIN_EDGE = 0.03  # 3%

# Minimum size to bother placing.
MIN_SIZE_USD = 1.0

# Slippage tolerance: willing to pay up to 2% above market price for fills.
# GTC limit orders at exact market price get 0% fill rate — this buffer helps.
# 2% needed due to thin liquidity on weather markets.
SLIPPAGE_PCT = 0.02

# Default bankroll for live trading.
DEFAULT_BANKROLL = config.BANKROLL

# Max position size as fraction of bankroll (8%). Aligned with tier_cap max
# (core tier = 8% bankroll). The tier_cap system in signals.py is the
# intended sizing control; this is just a safety ceiling.
MAX_POSITION_PCT = 0.08


CLOB_BASE = "https://clob.polymarket.com"


def _get_clob_live_price(token_id: str, side: str) -> float | None:
    """Fetch real-time price from CLOB /price endpoint (neg-risk aware).

    Returns the best executable price for BUY side, accounting for
    neg-risk cross-matching. Falls back to /midpoint if /price fails.
    """
    from urllib.request import Request, urlopen

    headers = {"User-Agent": "polymarket-trader/1.0"}

    # /price returns the best executable price for the given side
    try:
        url = f"{CLOB_BASE}/price?token_id={token_id}&side=BUY"
        req = Request(url, headers=headers)
        with urlopen(req, timeout=5) as resp:
            import json

            data = json.loads(resp.read())
            price = float(data.get("price", 0))
            if price > 0:
                return price
    except Exception:
        pass

    # Fallback: /midpoint
    try:
        url = f"{CLOB_BASE}/midpoint?token_id={token_id}"
        req = Request(url, headers=headers)
        with urlopen(req, timeout=5) as resp:
            import json

            data = json.loads(resp.read())
            mid = float(data.get("mid", 0))
            if mid > 0:
                return mid
    except Exception:
        pass

    return None


_dotenv_cache: dict | None = None


def _load_env() -> dict:
    """Load key-value pairs from .env file. Returns dict, never touches os.environ."""
    global _dotenv_cache
    if _dotenv_cache is not None:
        return _dotenv_cache

    _dotenv_cache = {}
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return _dotenv_cache

    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("\"'")
            if key:
                _dotenv_cache[key] = value
    return _dotenv_cache


def _get_keychain_secret(service: str, account: str) -> str | None:
    """Read a secret from macOS Keychain. Returns None if not found."""
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def _get_private_key() -> str:
    """Resolve private key from: env var → .env file → macOS Keychain."""
    key = os.environ.get("POLY_PRIVATE_KEY")
    if key:
        return key

    dotenv = _load_env()
    key = dotenv.get("POLY_PRIVATE_KEY")
    if key:
        return key

    # Try macOS Keychain as fallback.
    key = _get_keychain_secret("polymarket", "private_key")
    if key:
        return key

    raise RuntimeError(
        "POLY_PRIVATE_KEY not found. Set it via one of:\n"
        "  1. export POLY_PRIVATE_KEY=0x...           (env var)\n"
        "  2. echo 'POLY_PRIVATE_KEY=0x...' > .env    (dotenv file)\n"
        "  3. security add-generic-password -s polymarket -a private_key -w 0x...  (Keychain)"
    )


def _get_clob_client():
    """Initialize and return the Polymarket CLOB client."""
    from py_clob_client.client import ClobClient

    private_key = _get_private_key()

    dotenv = _load_env()
    funder = os.environ.get("POLY_FUNDER") or dotenv.get("POLY_FUNDER")
    if not funder:
        funder = _get_keychain_secret("polymarket", "funder")
    if not funder:
        raise RuntimeError(
            "POLY_FUNDER not found. Set proxy wallet address via env, .env, or Keychain.\n"
            "  security add-generic-password -s polymarket -a funder -w 0x..."
        )

    client = ClobClient(
        "https://clob.polymarket.com",
        key=private_key,
        chain_id=137,  # Polygon mainnet
        signature_type=2,  # Neg-risk EOA with proxy
        funder=funder,
    )
    client.set_api_creds(client.create_or_derive_api_creds())
    return client


def _log_order(
    target_date,
    bucket,
    side,
    price,
    size,
    order_id,
    status,
    city="NYC",
    edge=None,
    lead_hours=None,
    local_hour=None,
    hours_to_peak=None,
    local_lead=None,
):
    """Log order to database for tracking."""
    with open_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS order_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT DEFAULT (datetime('now')),
                market_date TEXT,
                bucket TEXT,
                side TEXT,
                price REAL,
                size_usd REAL,
                order_id TEXT,
                status TEXT
            )
        """)
        # Ensure all tracking columns exist
        cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
        for col, typ, default in [
            ("city", "TEXT", "'NYC'"),
            ("edge", "REAL", None),
            ("lead_hours", "INTEGER", None),
            ("local_hour", "INTEGER", None),
            ("hours_to_peak", "REAL", None),
            ("local_lead", "INTEGER", None),
        ]:
            if col not in cols:
                stmt = f"ALTER TABLE order_log ADD COLUMN {col} {typ}"
                if default:
                    stmt += f" DEFAULT {default}"
                conn.execute(stmt)

        # Atomic dedup: CREATE UNIQUE INDEX IF NOT EXISTS, then INSERT OR IGNORE
        # for dry_run orders. Prevents race condition where two concurrent runs
        # both SELECT-find-nothing then both INSERT (the old approach).
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_order_dedup "
            "ON order_log(market_date, city, bucket, side, status) "
            "WHERE status = 'dry_run'"
        )

        insert_cols = (
            "market_date, bucket, side, price, size_usd, order_id, status, "
            "city, edge, lead_hours, local_hour, hours_to_peak, local_lead"
        )
        placeholders = "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
        values = [
            target_date,
            bucket,
            side,
            price,
            size,
            order_id,
            status,
            city,
            edge,
            lead_hours,
            local_hour,
            hours_to_peak,
            local_lead,
        ]

        if status == "dry_run":
            cur = conn.execute(
                f"INSERT OR IGNORE INTO order_log ({insert_cols}) VALUES ({placeholders})",
                values,
            )
            conn.commit()
            if cur.rowcount == 0:
                return  # Already logged this signal (dedup)
        else:
            conn.execute(
                f"INSERT INTO order_log ({insert_cols}) VALUES ({placeholders})",
                values,
            )
            conn.commit()


def _log_spread(
    city,
    market_date,
    bucket,
    side,
    token_id,
    best_bid,
    best_ask,
    spread,
    signal_price,
    fill_price=None,
    slippage=None,
    order_id=None,
):
    """Write pre-trade spread to spread_log."""
    try:
        with open_db() as conn:
            conn.execute(
                """INSERT INTO spread_log
                   (city, market_date, bucket, side, token_id,
                    best_bid, best_ask, spread, signal_price,
                    fill_price, slippage, order_id, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    city,
                    market_date,
                    bucket,
                    side,
                    token_id,
                    best_bid,
                    best_ask,
                    spread,
                    signal_price,
                    fill_price,
                    slippage,
                    order_id,
                    "filled" if fill_price is not None else "placed",
                ],
            )
            conn.commit()
    except Exception as e:
        log.warning("Failed to log spread: %s", e)


def check_spread(client, token_id, price, side, label=""):
    """Check bid/ask spread and validate order price against the book.

    Returns (ok: bool, reason: str, book_info: dict).
    If ok=False, the order should not be placed.
    """
    try:
        book = client.get_order_book(token_id)
    except Exception as e:
        return False, f"can't fetch order book: {e}", {}

    bids = book.bids or []
    asks = book.asks or []

    best_bid = float(bids[0].price) if bids else 0
    best_ask = float(asks[0].price) if asks else 1.0
    spread = best_ask - best_bid

    info = {
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread": spread,
        "bid_depth": len(bids),
        "ask_depth": len(asks),
    }

    # Warn on wide spreads (>15 cents)
    if spread > 0.15:
        log.warning(
            "Wide spread on %s: bid=$%.3f ask=$%.3f spread=$%.3f", label, best_bid, best_ask, spread
        )

    # Block if no liquidity at all
    if not bids and not asks:
        return False, "empty order book — no bids or asks", info

    # Both YES and NO orders are BUY orders on Polymarket CLOB.
    # YES: buy YES token at mkt_prob price
    # NO: buy NO token at (1 - mkt_prob) price
    if side.upper() in ("BUY", "YES", "NO"):
        if best_ask > 0 and price > best_ask * 1.05:
            return False, (f"buy price ${price:.3f} > 105% of best ask ${best_ask:.3f}"), info
        # Don't buy into a completely empty book (no exit liquidity)
        if not bids and price > 0.10:
            return (
                False,
                ("no bids on book — no exit liquidity"),
                info,
            )

    # SELL validation — don't sell into thin/empty bid side
    if side.upper() == "SELL":
        if not bids:
            return False, "no bids on book — can't sell", info
        if best_bid <= 0.01:
            return (
                False,
                f"best bid is ${best_bid:.3f} — refusing to sell into penny bids",
                info,
            )
        # Check bid depth — need at least some liquidity
        bid_size = sum(float(b.size) for b in bids[:3]) if bids else 0
        if bid_size < 5:
            return (
                False,
                f"bid depth only {bid_size:.0f} shares in top 3 levels — too thin",
                info,
            )

    return True, "ok", info


def execute_signal(
    client,
    signal,
    target_date,
    dry_run=True,
    position_mgr=None,
    min_edge=None,
    city="NYC",
    lead_hours=None,
    log_spreads=False,
    bankroll=None,
    local_hour=None,
    hours_to_peak=None,
    local_lead=None,
):
    """
    Place a single order based on a signal.

    For YES signals: buy YES tokens at the current market price.
    For NO signals: buy NO tokens at (1 - yes_price).
    Uses limit orders (GTC) at the signal's market price.
    Checks for existing positions to prevent duplicates.
    On fill, creates a position with TP/SL levels.
    """
    from py_clob_client.clob_types import OrderArgs, OrderType, PartialCreateOrderOptions
    from py_clob_client.order_builder.constants import BUY

    side = signal.get("side")
    if side not in ("YES", "NO"):
        return None

    bucket = signal.get("bucket", "")
    size_usd = signal.get("size_usd", 0)
    edge = signal.get("edge", 0)

    # Per-position size cap: no single bet exceeds MAX_POSITION_PCT of bankroll
    effective_bankroll = bankroll or DEFAULT_BANKROLL
    max_position_size = effective_bankroll * MAX_POSITION_PCT
    if size_usd > max_position_size:
        log.info(
            "Position cap: %s %s capped $%.2f → $%.2f (%.0f%% of $%.0f)",
            side,
            bucket,
            size_usd,
            max_position_size,
            MAX_POSITION_PCT * 100,
            effective_bankroll,
        )
        size_usd = max_position_size

    if size_usd < MIN_SIZE_USD:
        print(f"  SKIP {side} {bucket}: size ${size_usd:.2f} below minimum")
        return None

    threshold = min_edge if min_edge is not None else MIN_EDGE
    if abs(edge) < threshold:
        print(f"  SKIP {side} {bucket}: edge {edge:+.1%} below {threshold:.0%} threshold")
        return None

    # Deduplication: check if we already have a position on this bucket.
    pm = position_mgr or PositionManager()
    condition_id = signal.get("condition_id")

    if not dry_run:
        # LIVE: Data API is source of truth — check if position exists on CLOB
        try:
            from trading.data_api import DataAPIClient

            _dedup_api = DataAPIClient()
            if condition_id and _dedup_api.has_position_for_condition(condition_id):
                print(f"  DEDUP {side} {bucket}: position exists on CLOB for {city}")
                return None
        except Exception as e:
            log.warning("Data API dedup failed, falling back to DB: %s", e)
            # Fall through to DB dedup below

    # DB dedup (always for dry-run, fallback for live)
    if pm.has_position(target_date, bucket, side, city=city):
        print(f"  DEDUP {side} {bucket}: position already exists for {city}")
        return None

    # Deduplication: check order_log for active orders on same bucket.
    # Catches cases where position was closed (e.g., market resolved) but
    # we don't want to place a new order on the same resolved market.
    with open_db() as conn:
        existing_order = conn.execute(
            "SELECT id FROM order_log "
            "WHERE market_date = ? AND city = ? AND bucket = ? AND side = ? "
            "AND status IN ('placed', 'partial', 'filled') "
            "LIMIT 1",
            [target_date, city, bucket, side],
        ).fetchone()
    if existing_order:
        print(
            f"  DEDUP {side} {bucket}: active order already exists for {city} (order_log #{existing_order[0]})"
        )
        return None

    # Opposing position check: don't open YES+NO on same bucket (hedge-to-zero).
    if pm.has_opposing_position(target_date, bucket, side, city=city):
        print(f"  HEDGE {side} {bucket}: opposing position exists for {city} — skipping")
        return None

    # Look up token IDs.
    # For signal layer, bucket is a short label. Match against full label.
    mkt_prob = signal.get("mkt_prob", 0)

    # Get token IDs from the condition_id in the signal.
    condition_id = signal.get("condition_id")
    if not condition_id:
        print(f"  SKIP {side} {bucket}: no condition_id")
        return None

    with open_db() as conn:
        row = conn.execute(
            """
            SELECT clob_token_yes, clob_token_no
            FROM market_snapshots
            WHERE condition_id = ?
            AND fetch_ts = (
                SELECT MAX(fetch_ts) FROM market_snapshots
                WHERE condition_id = ?
            )
            LIMIT 1
        """,
            [condition_id, condition_id],
        ).fetchone()

    if not row:
        print(f"  SKIP {side} {bucket}: token IDs not found")
        return None

    token_yes, token_no = row

    # Tick size: hardcoded 0.01 for all Polymarket weather markets.
    # CLOB get_tick_size() returns 0.001 for some markets but the order API
    # rejects it — minimum is 0.01 due to liquidity requirements.
    tick_size = 0.01

    def round_to_tick(p):
        """Round price to nearest valid tick."""
        if tick_size <= 0:
            return round(p, 3)
        return round(round(p / tick_size) * tick_size, 4)

    if side == "YES":
        token_id = token_yes
    else:
        token_id = token_no

    if not token_id:
        print(f"  SKIP {side} {bucket}: no {side} token ID (need collector update)")
        return None

    # ── Fetch live price from CLOB (neg-risk aware) ──
    # Raw order books show penny stubs for neg-risk markets. The CLOB /price
    # and /midpoint endpoints return the real merged price across YES/NO matching.
    book = {}
    if client and not dry_run:
        try:
            live_price = _get_clob_live_price(token_id, side)
            if live_price and live_price > 0:
                base_price = live_price
                print(f"  CLOB price: ${live_price:.3f} (snap=${mkt_prob:.3f})")

                # Re-check edge at live price
                model_prob = signal.get("our_prob", signal.get("model_prob", 0))
                if side == "YES":
                    live_edge = model_prob - live_price
                else:
                    live_edge = (1 - model_prob) - live_price

                _min_edge = (
                    min_edge if min_edge is not None else 0.08
                )  # use per-lead threshold from autoexec
                if live_edge < _min_edge:
                    print(
                        f"  SKIP {side} {bucket}: live edge {live_edge:+.1%} < {_min_edge:.0%} "
                        f"(price moved from ${mkt_prob:.3f} to ${live_price:.3f})"
                    )
                    return None

                edge = live_edge
            else:
                base_price = mkt_prob if side == "YES" else 1.0 - mkt_prob
        except Exception as e:
            log.warning("CLOB price fetch failed for %s %s, using snapshot: %s", side, bucket, e)
            base_price = mkt_prob if side == "YES" else 1.0 - mkt_prob
    else:
        base_price = mkt_prob if side == "YES" else 1.0 - mkt_prob

    # Add slippage tolerance to improve fill rate on GTC limit orders
    price = round_to_tick(base_price * (1 + SLIPPAGE_PCT))
    price = min(price, 0.99)  # Never pay more than $0.99 for a token
    shares = round(size_usd / price, 2) if price > 0 else 0

    MIN_SHARES = 5  # Polymarket minimum order size
    if shares < MIN_SHARES:
        if shares <= 0:
            print(f"  SKIP {side} {bucket}: 0 shares at price {price}")
        else:
            print(f"  SKIP {side} {bucket}: {shares:.1f} shares below minimum {MIN_SHARES}")
        return None

    # Dry-run: check spread for logging (non-blocking)
    if client and dry_run:
        ok, reason, book = check_spread(client, token_id, price, side, bucket)
        spread_status = "ok" if ok else f"would_block: {reason}"
        log.info("Spread check [DRY] %s %s: %s", side, bucket, spread_status)
        if book:
            log.info(
                "  Book: bid=$%.3f ask=$%.3f spread=$%.3f",
                book.get("best_bid", 0),
                book.get("best_ask", 0),
                book.get("spread", 0),
            )

    # Live: log spread if we have book data
    if not dry_run and book and log_spreads:
        _log_spread(
            city,
            target_date,
            bucket,
            side,
            token_id,
            book.get("best_bid", 0),
            book.get("best_ask", 0),
            book.get("spread", 0),
            price,
        )

    print(
        f"  {'[DRY] ' if dry_run else ''}ORDER: {city:<10} {side} {bucket}  "
        f"{shares:.0f} shares @ ${price:.2f}  "
        f"(${size_usd:.2f}, edge={edge:+.1%})"
    )

    if dry_run:
        _log_order(
            target_date,
            bucket,
            side,
            price,
            size_usd,
            "DRY_RUN",
            "dry_run",
            city=city,
            edge=edge,
            lead_hours=lead_hours,
            local_hour=local_hour,
            hours_to_peak=hours_to_peak,
            local_lead=local_lead,
        )
        return {
            "status": "dry_run",
            "side": side,
            "bucket": bucket,
            "shares": shares,
            "price": price,
        }

    # Place the order.
    try:
        order_args = OrderArgs(
            token_id=token_id,
            price=price,
            size=shares,
            side=BUY,
        )
        options = PartialCreateOrderOptions(
            tick_size=str(tick_size),
            neg_risk=True,
        )
        order = client.create_order(order_args, options=options)
        resp = client.post_order(order, OrderType.GTC)
        order_id = resp.get("orderID", resp.get("id", str(resp)))
        print(f"         → Order placed: {order_id}")
        # Update spread_log with order_id
        if log_spreads:
            try:
                with open_db() as sconn:
                    sconn.execute(
                        "UPDATE spread_log SET order_id = ? "
                        "WHERE id = (SELECT id FROM spread_log "
                        "WHERE city = ? AND market_date = ? AND bucket = ? "
                        "AND side = ? AND order_id IS NULL "
                        "ORDER BY id DESC LIMIT 1)",
                        [order_id, city, target_date, bucket, side],
                    )
                    sconn.commit()
            except Exception as e:
                log.warning("Failed to update spread_log order_id: %s", e)
        _log_order(
            target_date,
            bucket,
            side,
            price,
            size_usd,
            order_id,
            "placed",
            city=city,
            edge=edge,
            lead_hours=lead_hours,
            local_hour=local_hour,
            hours_to_peak=hours_to_peak,
            local_lead=local_lead,
        )

        # Create position tracking.
        # our_prob is the YES probability. For NO positions, convert to NO fair value.
        our_prob = signal.get("our_prob", price)
        model_fv = (1.0 - our_prob) if side == "NO" else our_prob
        tp, sl = compute_initial_tp_sl(price, model_fv, side)

        # LIVE: write tp_tracking only (Data API tracks position state)
        # DRY: write positions table (no CLOB, DB is source of truth)
        if not dry_run:
            from trading.data_api import record_tp_tracking

            record_tp_tracking(condition_id, shares, price)
            print("         → TP tracking recorded (Data API tracks position)")
        else:
            try:
                pm.create_position(
                    market_date=target_date,
                    bucket=bucket,
                    condition_id=condition_id,
                    token_id=token_id,
                    side=side,
                    entry_price=price,
                    shares=shares,
                    cost_basis=size_usd,
                    order_id=order_id,
                    model_fair_value=model_fv,
                    city=city,
                    tp_price=tp,
                    sl_price=sl,
                )
                print(f"         → Position: TP=${tp:.3f} SL=${sl:.3f}")
            except sqlite3.IntegrityError:
                # Duplicate position — order was placed but position already
                # exists from a previous cycle. Not an error, just dedup.
                log.info(
                    "Position already exists for %s %s %s %s — skipping",
                    city,
                    side,
                    bucket,
                    target_date,
                )
            except Exception as e:
                log.error("Position creation failed (order already placed!): %s", e)

        return {
            "status": "placed",
            "order_id": order_id,
            "side": side,
            "bucket": bucket,
            "shares": shares,
            "price": price,
        }
    except Exception as e:
        print(f"         → FAILED: {e}")
        _log_order(
            target_date,
            bucket,
            side,
            price,
            size_usd,
            None,
            f"error: {e}",
            city=city,
            edge=edge,
            lead_hours=lead_hours,
            local_hour=local_hour,
            hours_to_peak=hours_to_peak,
            local_lead=local_lead,
        )
        return {"status": "error", "error": str(e)}


def run_model_signals(dry_run=True, target_date=None, lead_hours=0, bankroll=None, city="NYC"):
    """Execute trades based on model signals."""
    bankroll = bankroll or DEFAULT_BANKROLL
    target_date = target_date or datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    pm = PositionManager()

    print(
        f"=== Execute Model Signals: {city} {target_date} D-{lead_hours // 24} "
        f"{'[DRY RUN]' if dry_run else '[LIVE]'} "
        f"(bankroll=${bankroll:.0f}) ===\n"
    )

    result = generate_signals(target_date, lead_hours, city=city, bankroll=bankroll)
    if "error" in result:
        print(f"Error: {result['error']}")
        return

    mi = result["model_info"]
    print(f"Model: {mi['posterior_mean']:.1f} ± {mi['posterior_std']:.1f}°F")
    pf = result["portfolio"]
    print(f"Portfolio: ${pf['deployed']:.0f} deployed, ${pf['remaining']:.0f} remaining\n")

    # Risk limit gate check
    risk = RiskLimits(position_mgr=pm)
    can_trade, reason = risk.can_trade()
    if not can_trade:
        print(f"RISK BLOCKED: {reason}")
        risk.print_status()
        return []
    if not dry_run:
        risk.print_status()
        print()

    client = None
    if not dry_run:
        client = _get_clob_client()

    # Compute validation metrics
    tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
    city_tz = ZoneInfo(tz_name)
    city_now = datetime.now(city_tz)
    local_hour = city_now.hour
    peak_hour = getattr(config, "DEFAULT_PEAK_HOUR_LOCAL", 15)
    mkt_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(hour=peak_hour, tzinfo=city_tz)
    hours_to_peak = round((mkt_dt - city_now).total_seconds() / 3600, 1)
    local_delta = (datetime.strptime(target_date, "%Y-%m-%d").date() - city_now.date()).days
    local_lead = max(0, local_delta * 24)

    orders = []
    for s in result["signals"]:
        if s["side"] in ("YES", "NO"):
            order = execute_signal(
                client,
                s,
                target_date,
                dry_run,
                position_mgr=pm,
                city=city,
                lead_hours=lead_hours,
                local_hour=local_hour,
                hours_to_peak=hours_to_peak,
                local_lead=local_lead,
            )
            if order:
                orders.append(order)

    print(f"\nOrders: {len(orders)} ({'dry run' if dry_run else 'placed'})")
    return orders


def run_tracker_signals(dry_run=True, target_date=None, bankroll=None):
    """Execute trades based on live tracker confirmed outcomes."""
    from models.signals import _is_international

    bankroll = bankroll or DEFAULT_BANKROLL
    target_date = target_date or datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    pm = PositionManager()

    print(f"=== Execute Live Tracker: {target_date} {'[DRY RUN]' if dry_run else '[LIVE]'} ===\n")

    # Risk limit gate check
    risk = RiskLimits(position_mgr=pm)
    can_trade, reason = risk.can_trade()
    if not can_trade:
        print(f"RISK BLOCKED: {reason}")
        risk.print_status()
        return []

    client = None
    if not dry_run:
        client = _get_clob_client()

    orders = []
    # Loop all cities with station observations
    trade_cities = [name for name, cfg in config.CITIES.items() if cfg.get("stations")]

    for city in trade_cities:
        # Compute validation metrics per city
        tz_name = config.CITIES.get(city, {}).get("tz", "America/New_York")
        city_tz = ZoneInfo(tz_name)
        city_now = datetime.now(city_tz)
        local_hour = city_now.hour
        peak_hour = getattr(config, "DEFAULT_PEAK_HOUR_LOCAL", 15)
        mkt_dt = datetime.strptime(target_date, "%Y-%m-%d").replace(hour=peak_hour, tzinfo=city_tz)
        hours_to_peak = round((mkt_dt - city_now).total_seconds() / 3600, 1)
        local_lead = 0  # Always D-0

        # INTL hours-to-peak gate
        is_intl = _is_international(city)
        min_htp = config.INTL_MIN_HOURS_TO_PEAK if is_intl else config.US_MIN_HOURS_TO_PEAK
        if min_htp > 0 and hours_to_peak < min_htp:
            continue

        result = live_signals(target_date, city=city, bankroll=bankroll)
        if "error" in result:
            continue

        if result["actionable"]:
            obs = result["obs"]
            print(f"{city}: max={obs['max_so_far']:.1f}°F, {result['n_actionable']} actionable")

        for s in result["actionable"]:
            order = execute_signal(
                client,
                s,
                target_date,
                dry_run,
                position_mgr=pm,
                city=city,
                lead_hours=0,
                local_hour=local_hour,
                hours_to_peak=hours_to_peak,
                local_lead=local_lead,
            )
            if order:
                orders.append(order)

    if not orders:
        print("No actionable confirmed outcomes across any city.")
    else:
        print(f"\nOrders: {len(orders)} ({'dry run' if dry_run else 'placed'})")
    return orders


def market_order(token_id, amount_usd, side, condition_id=None):
    """Place a market order (FOK) for a given token.

    Args:
        token_id: CLOB token ID
        amount_usd: Dollar amount to trade
        side: "buy" or "sell"
        condition_id: Market condition ID (for tick size lookup)
    """
    from py_clob_client.clob_types import (
        MarketOrderArgs,
        OrderType,
        PartialCreateOrderOptions,
    )
    from py_clob_client.order_builder.constants import BUY, SELL

    client = _get_clob_client()

    clob_side = BUY if side.lower() == "buy" else SELL
    price_side = "buy" if side.lower() == "buy" else "sell"

    price_resp = client.get_price(token_id, price_side)
    if not price_resp or "price" not in price_resp:
        print(f"  BLOCKED: no price returned for {side}")
        return None
    price = float(price_resp["price"])

    # Check bid/ask spread before placing order.
    ok, reason, book = check_spread(client, token_id, price, side, "market_order")
    if not ok:
        print(f"  BLOCKED: {reason}")
        return None
    if book:
        print(
            f"  Book: bid=${book['best_bid']:.3f} ask=${book['best_ask']:.3f} "
            f"spread=${book['spread']:.3f}"
        )

    tick_size = "0.01"
    options = PartialCreateOrderOptions(tick_size=tick_size, neg_risk=True)
    order = client.create_market_order(
        MarketOrderArgs(
            token_id=token_id,
            amount=amount_usd,
            side=clob_side,
            price=price,
            order_type=OrderType.FOK,
        ),
        options=options,
    )
    resp = client.post_order(order, OrderType.FOK)
    order_id = resp.get("orderID", "?")
    status = resp.get("status", "?")
    print(
        f"  Market {side.upper()}: ${amount_usd:.2f} @ {price:.3f}  → {status} ({order_id[:16]}...)"
    )
    return resp


def cancel_all_orders():
    """Cancel all open orders."""
    client = _get_clob_client()
    resp = client.cancel_all()
    canceled = resp.get("canceled", [])
    not_canceled = resp.get("not_canceled", {})
    print(f"Canceled: {len(canceled)} orders")
    if not_canceled:
        print(f"Failed to cancel: {not_canceled}")
    return resp


def show_positions():
    """Show open orders and recent trades."""
    client = _get_clob_client()

    orders = client.get_orders()
    print(f"=== Open Orders: {len(orders)} ===")
    for o in orders:
        print(
            f"  {o.get('side'):>4} {o.get('original_size', '?'):>8} "
            f"@ {o.get('price', '?')}  status={o.get('status')}"
        )

    trades = client.get_trades()
    print(f"\n=== Recent Trades: {len(trades)} ===")
    for t in trades[:10]:
        print(
            f"  {t['side']:>4} {t['size']:>8} @ {t['price']}  "
            f"status={t['status']}  outcome={t.get('outcome', '?')}"
        )


def main():
    args = sys.argv[1:]

    # Direct commands
    if "--cancel-all" in args:
        cancel_all_orders()
        return

    if "--positions" in args:
        pm = PositionManager()
        pm.print_positions()
        print()
        pm.print_pnl()
        return

    if "--monitor" in args:
        from trading.risk import RiskMonitor

        dry_run = "--live" not in args
        monitor = RiskMonitor()
        print(f"=== Risk Monitor {'[DRY RUN]' if dry_run else '[LIVE]'} ===\n")
        monitor.pm.print_positions()
        print()
        monitor.monitor_all(dry_run=dry_run)
        return

    if "--fills" in args:
        from trading.fills import FillTracker

        dry_run = "--live" not in args
        tracker = FillTracker()
        tracker.run_all(dry_run)
        return

    if "--risk" in args:
        risk = RiskLimits()
        risk.print_status()
        return

    if "--old-positions" in args:
        show_positions()
        return

    if "--market-buy" in args or "--market-sell" in args:
        is_sell = "--market-sell" in args
        side = "sell" if is_sell else "buy"

        # Parse: --market-buy <amount> <date> <bucket_pattern>
        # e.g.: --market-buy 5 2026-03-11 56
        flag = "--market-sell" if is_sell else "--market-buy"
        idx = args.index(flag)
        remaining = args[idx + 1 :]
        if len(remaining) < 3:
            print(f"Usage: --{flag} <amount_usd> <date> <bucket_pattern>")
            print(f"  e.g.: python -m trading.executor {flag} 5 2026-03-11 56")
            return

        try:
            amount = float(remaining[0])
        except ValueError:
            print(f"Invalid amount: {remaining[0]}")
            return
        target_date = remaining[1]
        bucket_pat = remaining[2]

        with open_db() as conn:
            row = conn.execute(
                """
                SELECT clob_token_yes, clob_token_no, condition_id, bucket_label
                FROM market_snapshots
                WHERE city = ? AND market_date = ?
                AND bucket_label LIKE ?
                AND fetch_ts = (
                    SELECT MAX(fetch_ts) FROM market_snapshots
                    WHERE market_date = ? AND city = ?
                )
                LIMIT 1
            """,
                ["NYC", target_date, f"%{bucket_pat}%", target_date, "NYC"],
            ).fetchone()

        if not row:
            print(f"No market found for {target_date} bucket matching '{bucket_pat}'")
            return

        token_yes, token_no, condition_id, label = row
        token_id = token_no if side.lower() == "sell" else token_yes
        print(f"Market {side.upper()}: {label} ({target_date})")
        market_order(token_id, amount, side, condition_id)
        return

    # Signal-based execution
    dry_run = "--live" not in args
    use_tracker = "--tracker" in args

    target_date = None
    bankroll = DEFAULT_BANKROLL
    skip_next = False
    for i, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg == "--bankroll" and i + 1 < len(args):
            try:
                bankroll = float(args[i + 1])
            except ValueError:
                print(f"Invalid bankroll: {args[i + 1]}")
                return
            skip_next = True
        elif not arg.startswith("-"):
            target_date = arg

    if use_tracker:
        run_tracker_signals(dry_run=dry_run, target_date=target_date, bankroll=bankroll)
    else:
        run_model_signals(dry_run=dry_run, target_date=target_date, bankroll=bankroll)


if __name__ == "__main__":
    main()
