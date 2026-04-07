"""MM Engine schema — 5 tables for market making.

Tables live in trading.db alongside v2_orders/v2_positions.
Called once on startup by mm_engine init or manually via:
    python -c "from v2.mm_schema import init_mm_tables; init_mm_tables()"
"""

import logging

from db_router import get_conn

log = logging.getLogger(__name__)

MM_SCHEMA_SQL = """
-- ── mm_orders: MM quote lifecycle ─────────────────────────────────
-- State machine: quoting → sent → filled → cancelled → resolved
-- One row per quote attempt (bid or ask on a bucket).
CREATE TABLE IF NOT EXISTS mm_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,                -- 'YES' or 'NO' (token side)
    quote_side TEXT NOT NULL,          -- 'bid' or 'ask'
    price REAL NOT NULL,
    size_usd REAL NOT NULL,
    shares REAL,
    fair_value REAL,                   -- model fair value at quote time
    model_edge REAL,                   -- fair_value - mkt_price
    quote_mode TEXT,                   -- 'symmetric', 'lean_mild', 'lean_strong'
    spread_posted REAL,               -- our ask - our bid at quote time
    status TEXT NOT NULL DEFAULT 'quoting',
    clob_order_id TEXT,
    condition_id TEXT,
    clob_token_id TEXT,
    lead_hours INTEGER,
    mode TEXT NOT NULL DEFAULT 'dry',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mm_orders_city_date ON mm_orders(city, market_date);
CREATE INDEX IF NOT EXISTS idx_mm_orders_status ON mm_orders(status);
CREATE INDEX IF NOT EXISTS idx_mm_orders_mode ON mm_orders(mode, status);

-- ── mm_positions: MM inventory tracking ───────────────────────────
-- Created on fill. Resolved at binary outcome or RT match.
-- Reuses dry_resolver.py with table='mm_positions'.
CREATE TABLE IF NOT EXISTS mm_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,                -- 'YES' or 'NO'
    quote_side TEXT NOT NULL,          -- 'bid' or 'ask' (which side of our quote filled)
    entry_price REAL NOT NULL,
    shares REAL NOT NULL,
    cost_basis REAL NOT NULL,
    fair_value_at_fill REAL,          -- model FV when filled
    quote_mode TEXT,                   -- inherited from mm_orders
    status TEXT NOT NULL DEFAULT 'open',
    exit_price REAL,
    exit_ts TEXT,
    exit_type TEXT,                    -- 'rt_match', 'binary_resolution', 'unwind'
    pnl REAL,
    mode TEXT NOT NULL DEFAULT 'dry',
    condition_id TEXT,
    clob_token_id TEXT,
    resolution_source TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mm_pos_status ON mm_positions(status, mode);
CREATE INDEX IF NOT EXISTS idx_mm_pos_city_date ON mm_positions(city, market_date);
CREATE INDEX IF NOT EXISTS idx_mm_pos_bucket ON mm_positions(city, market_date, bucket, side, status);

-- ── mm_fill_log: every fill with full context snapshot ────────────
-- This is the primary data source for analytics engine.
-- One row per fill event (richer than mm_positions).
CREATE TABLE IF NOT EXISTS mm_fill_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    order_id INTEGER NOT NULL,
    position_id INTEGER,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    side TEXT NOT NULL,
    quote_side TEXT NOT NULL,          -- 'bid' or 'ask'
    fill_price REAL NOT NULL,
    fill_size_usd REAL NOT NULL,
    fill_shares REAL NOT NULL,
    -- Model context at fill time
    fair_value REAL,
    model_edge REAL,                   -- fair_value - market_mid
    quote_mode TEXT,                   -- 'symmetric', 'lean_mild', 'lean_strong'
    signal_source TEXT,                -- 'ols', 'xgb', or NULL (no signal)
    calibrated_prob REAL,              -- isotonic-calibrated bucket prob
    -- Market context at fill time
    best_bid REAL,
    best_ask REAL,
    market_mid REAL,
    market_spread REAL,
    -- Adverse selection context
    seconds_since_metar REAL,          -- time since last METAR update for this city
    metar_temp_at_fill REAL,           -- latest METAR temp at fill time
    seconds_since_nwp REAL,            -- time since last NWP revision
    -- Inventory context
    inventory_net_bucket REAL,         -- net $ in this bucket before fill
    inventory_gross_city REAL,         -- gross $ in this city before fill
    inventory_gross_total REAL,        -- gross $ portfolio before fill
    -- Result (filled post-resolution)
    is_rt_matched INTEGER DEFAULT 0,   -- 1 if this fill was part of a round-trip
    rt_partner_id INTEGER,             -- fill_log id of the matching fill
    pnl REAL,                          -- filled after resolution
    mode TEXT NOT NULL DEFAULT 'dry'
);
CREATE INDEX IF NOT EXISTS idx_mm_fill_ts ON mm_fill_log(ts);
CREATE INDEX IF NOT EXISTS idx_mm_fill_city ON mm_fill_log(city, market_date);
CREATE INDEX IF NOT EXISTS idx_mm_fill_mode ON mm_fill_log(mode, ts);

-- ── mm_quote_log: audit trail for quote lifecycle ─────────────────
-- Every post, amend, cancel, pull with reason. Feeds adverse selection analysis.
CREATE TABLE IF NOT EXISTS mm_quote_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    city TEXT NOT NULL,
    market_date TEXT NOT NULL,
    bucket TEXT NOT NULL,
    quote_side TEXT NOT NULL,          -- 'bid' or 'ask'
    action TEXT NOT NULL,              -- 'post', 'amend', 'cancel', 'fill', 'pull'
    reason TEXT,                       -- 'requote_cycle', 'bbo_change', 'metar_alert',
                                      -- 'price_spike', 'circuit_breaker', 'ws_disconnect',
                                      -- 'inventory_limit', 'model_reprice'
    price REAL,
    size_usd REAL,
    fair_value REAL,
    spread_posted REAL,
    inventory_net_bucket REAL,
    clob_order_id TEXT,
    mode TEXT NOT NULL DEFAULT 'dry'
);
CREATE INDEX IF NOT EXISTS idx_mm_qlog_ts ON mm_quote_log(ts);
CREATE INDEX IF NOT EXISTS idx_mm_qlog_action ON mm_quote_log(action, ts);

-- ── mm_pnl_daily: daily P&L rollup ───────────────────────────────
-- Written by analytics.compute_daily_rollup("mm").
CREATE TABLE IF NOT EXISTS mm_pnl_daily (
    date TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'dry',
    -- P&L decomposition
    spread_pnl REAL DEFAULT 0,        -- RT matched pairs only
    inventory_pnl REAL DEFAULT 0,     -- single-side → binary resolution
    rebate_income REAL DEFAULT 0,     -- 25% of taker fees on our fills
    adverse_selection_cost REAL DEFAULT 0,  -- P&L on fills near info events
    net_pnl REAL DEFAULT 0,           -- spread + inventory + rebates (adverse_cost is subset, not subtracted)
    -- Fill metrics
    total_fills INTEGER DEFAULT 0,
    bid_fills INTEGER DEFAULT 0,
    ask_fills INTEGER DEFAULT 0,
    rt_matched INTEGER DEFAULT 0,     -- complete round-trips
    -- Quality metrics
    fill_rate REAL,                   -- fills / quotes_posted
    rt_completion_rate REAL,          -- rt_matched*2 / total_fills
    toxicity_rate REAL,               -- adverse fills / total fills
    avg_spread_captured REAL,         -- avg (ask_fill - bid_fill) on RT pairs
    -- Model metrics
    lean_pnl REAL DEFAULT 0,         -- P&L on leaned fills only
    symmetric_pnl REAL DEFAULT 0,    -- P&L on symmetric fills only
    -- Inventory
    max_inventory_gross REAL,         -- peak gross exposure during day
    avg_inventory_net REAL,           -- average net exposure
    -- Volume
    total_volume REAL DEFAULT 0,
    quotes_posted INTEGER DEFAULT 0,
    quotes_pulled INTEGER DEFAULT 0,
    -- Bankroll
    mm_bankroll_start REAL,
    mm_bankroll_end REAL,
    PRIMARY KEY (date, mode)
);
"""


def init_mm_tables(conn=None) -> int:
    """Create MM tables if they don't exist. Returns number of tables created."""
    close = False
    if conn is None:
        conn = get_conn("trading")
        close = True
    try:
        # Check which tables already exist
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'mm_%'"
            ).fetchall()
        }
        conn.executescript(MM_SCHEMA_SQL)
        conn.commit()
        new = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'mm_%'"
            ).fetchall()
        }
        created = new - existing
        if created:
            log.info("Created MM tables: %s", ", ".join(sorted(created)))
        else:
            log.debug("MM tables already exist")
        return len(created)
    except Exception:
        log.exception("Failed to create MM tables")
        raise
    finally:
        if close:
            conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    n = init_mm_tables()
    print(f"Created {n} MM tables")
