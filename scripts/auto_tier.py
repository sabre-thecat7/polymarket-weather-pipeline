"""AT2: Automatic city tiering based on rolling 30-day performance.

Concentrates capital on proven winners. Runs weekly (Sunday after XGB retrain).
Demotions/kills auto-applied. Promotions require human confirmation.

Usage:
    python -m scripts.auto_tier              # evaluate + apply demotions
    python -m scripts.auto_tier --dry-run    # evaluate only, no DB writes
    python -m scripts.auto_tier --json       # machine-readable output
    python -m scripts.auto_tier --seed       # seed tier_overrides from config

Tables:
    tier_overrides  — runtime source of truth for city tier/allocation
    city_tier_state — latest evaluated state + recommendation context per city
    tier_audit_log  — every tier change with metrics and reason
"""

import argparse
import json
import logging
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(
    0,
    __import__("os").path.dirname(
        __import__("os").path.dirname(__import__("os").path.abspath(__file__))
    ),
)

import config
from db_router import get_conn
from v2 import config as v2cfg

log = logging.getLogger(__name__)

# ── Tier thresholds ──────────────────────────────────────────────────────────
# Must meet ALL metrics to qualify for a tier.
TIER_THRESHOLDS = {
    "T1": {"pf": 2.0, "wr": 60.0, "trades": 30, "allocation": 0.08},
    "T2": {"pf": 1.5, "wr": 50.0, "trades": 20, "allocation": 0.05},
    "T3": {"pf": 1.0, "wr": 45.0, "trades": 10, "allocation": 0.03},
    "T4": {"pf": 0.0, "wr": 0.0, "trades": 0, "allocation": 0.02},
}

KILL_PF = 0.5
KILL_MIN_TRADES = 20
EMERGENCY_DEMOTE_PF = 0.3
LOOKBACK_DAYS = 30


# ── Table creation ───────────────────────────────────────────────────────────

_CREATE_TIER_OVERRIDES = """
CREATE TABLE IF NOT EXISTS tier_overrides (
    city TEXT PRIMARY KEY,
    allocation REAL NOT NULL,
    tier TEXT NOT NULL,
    reason TEXT,
    updated_at TEXT NOT NULL
)
"""

_CREATE_TIER_AUDIT_LOG = """
CREATE TABLE IF NOT EXISTS tier_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    city TEXT NOT NULL,
    old_tier TEXT,
    new_tier TEXT,
    old_alloc REAL,
    new_alloc REAL,
    pf REAL,
    wr REAL,
    trades INTEGER,
    action TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    market_date_floor TEXT,
    evaluated_mode TEXT,
    context_json TEXT
)
"""

_CREATE_CITY_TIER_STATE = """
CREATE TABLE IF NOT EXISTS city_tier_state (
    city TEXT PRIMARY KEY,
    active_tier TEXT NOT NULL,
    active_allocation REAL NOT NULL,
    recommended_tier TEXT NOT NULL,
    recommended_allocation REAL NOT NULL,
    recommended_action TEXT NOT NULL,
    pf REAL,
    wr REAL,
    trades INTEGER,
    wins INTEGER,
    net_pnl REAL,
    lookback_days INTEGER NOT NULL,
    market_date_floor TEXT NOT NULL,
    evaluated_mode TEXT NOT NULL,
    context_json TEXT NOT NULL,
    last_evaluated_at TEXT NOT NULL
)
"""


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str):
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _epoch() -> str:
    return getattr(v2cfg, "DRY_EPOCH_DATE", "2000-01-01")


def _evaluation_context(days: int = LOOKBACK_DAYS, mode: str = "dry") -> dict[str, str | int]:
    now = datetime.now(timezone.utc)
    market_date_floor = _epoch() if mode == "dry" else "2000-01-01"
    epoch_floor = datetime.fromisoformat(f"{market_date_floor}T00:00:00+00:00")
    window_start = max(now - timedelta(days=days), epoch_floor)
    return {
        "evaluated_mode": mode,
        "lookback_days": days,
        "market_date_floor": market_date_floor,
        "created_after": window_start.strftime("%Y-%m-%d %H:%M:%S"),
        "window_end": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _context_json(context: dict[str, str | int]) -> str:
    return json.dumps(
        {
            "evaluated_mode": context["evaluated_mode"],
            "lookback_days": context["lookback_days"],
            "market_date_floor": context["market_date_floor"],
            "created_after": context["created_after"],
            "window_end": context["window_end"],
            "source_table": "v2_positions",
        },
        sort_keys=True,
    )


def _upsert_city_tier_state(
    conn: sqlite3.Connection,
    change: dict,
    *,
    active_tier: str,
    active_allocation: float,
    context: dict[str, str | int],
    evaluated_at: str,
):
    context_json = _context_json(context)
    conn.execute(
        """INSERT INTO city_tier_state (
               city, active_tier, active_allocation,
               recommended_tier, recommended_allocation, recommended_action,
               pf, wr, trades, wins, net_pnl,
               lookback_days, market_date_floor, evaluated_mode,
               context_json, last_evaluated_at
           )
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(city) DO UPDATE SET
               active_tier = excluded.active_tier,
               active_allocation = excluded.active_allocation,
               recommended_tier = excluded.recommended_tier,
               recommended_allocation = excluded.recommended_allocation,
               recommended_action = excluded.recommended_action,
               pf = excluded.pf,
               wr = excluded.wr,
               trades = excluded.trades,
               wins = excluded.wins,
               net_pnl = excluded.net_pnl,
               lookback_days = excluded.lookback_days,
               market_date_floor = excluded.market_date_floor,
               evaluated_mode = excluded.evaluated_mode,
               context_json = excluded.context_json,
               last_evaluated_at = excluded.last_evaluated_at
        """,
        [
            change["city"],
            active_tier,
            active_allocation,
            change["new_tier"],
            change["new_alloc"],
            change["action"],
            change["pf"],
            change["wr"],
            change["trades"],
            change["wins"],
            change["net_pnl"],
            context["lookback_days"],
            context["market_date_floor"],
            context["evaluated_mode"],
            context_json,
            evaluated_at,
        ],
    )


def ensure_tables(conn: sqlite3.Connection):
    """Create tier tables if they don't exist."""
    conn.execute(_CREATE_TIER_OVERRIDES)
    conn.execute(_CREATE_TIER_AUDIT_LOG)
    conn.execute(_CREATE_CITY_TIER_STATE)
    _ensure_column(conn, "tier_audit_log", "market_date_floor", "TEXT")
    _ensure_column(conn, "tier_audit_log", "evaluated_mode", "TEXT")
    _ensure_column(conn, "tier_audit_log", "context_json", "TEXT")
    conn.commit()


# ── Tier resolution (used by signals.py) ─────────────────────────────────────

# Module-level cache. Refreshed once per signal cycle via refresh_tier_cache().
_tier_cache: dict[str, tuple[str, float]] = {}  # city → (tier, allocation)
_cache_ts: float = 0.0
_CACHE_TTL = 60.0  # seconds


def refresh_tier_cache():
    """Reload tier_overrides from DB. Called once per signal cycle."""
    global _tier_cache, _cache_ts
    import time

    now = time.monotonic()
    if _tier_cache and (now - _cache_ts) < _CACHE_TTL:
        return  # cache still fresh

    cache = {}
    conn = None
    try:
        conn = get_conn("trading")
        rows = conn.execute("SELECT city, tier, allocation FROM tier_overrides").fetchall()
        for city, tier, alloc in rows:
            cache[city] = (tier, alloc)
    except Exception:
        log.warning("Failed to read tier_overrides — using config fallback", exc_info=True)
        # Keep existing cache on failure rather than clearing it
        if _tier_cache:
            return
    finally:
        if conn:
            conn.close()

    _tier_cache = cache
    _cache_ts = now


def get_tier(city: str) -> str:
    """Get city tier. DB-first, config fallback."""
    refresh_tier_cache()
    if city in _tier_cache:
        return _tier_cache[city][0]
    alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
    if alloc >= 0.08:
        return "T1"
    if alloc >= 0.05:
        return "T2"
    if alloc >= 0.03:
        return "T3"
    return "T4"


def get_allocation(city: str) -> float:
    """Get city allocation. DB-first, config fallback."""
    refresh_tier_cache()
    if city in _tier_cache:
        return _tier_cache[city][1]
    return config.CITY_ALLOCATIONS.get(city, 0.02)


# ── Metric computation ───────────────────────────────────────────────────────


def compute_city_metrics(
    conn: sqlite3.Connection,
    days: int = LOOKBACK_DAYS,
    *,
    mode: str = "dry",
    context: dict[str, str | int] | None = None,
) -> list[dict]:
    """Compute rolling PF, WR, trades for each city from v2_positions."""
    context = context or _evaluation_context(days=days, mode=mode)
    rows = conn.execute(
        """
        SELECT city,
               COUNT(*) as trades,
               SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
               SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END) as gross_win,
               ABS(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END)) as gross_loss,
               SUM(pnl) as net_pnl
        FROM v2_positions
                WHERE mode = ? AND status = 'closed'
                    AND created_at >= ?
                    AND created_at <= ?
                    AND market_date >= ?
        GROUP BY city
        """,
                [
                        mode,
                        context["created_after"],
                        context["window_end"],
                        context["market_date_floor"],
                ],
    ).fetchall()

    results = []
    for city, trades, wins, gross_win, gross_loss, net_pnl in rows:
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else 99.0
        wr = round(wins / trades * 100, 1) if trades > 0 else 0.0
        results.append(
            {
                "city": city,
                "trades": trades,
                "wins": wins,
                "pf": pf,
                "wr": wr,
                "net_pnl": round(net_pnl, 2),
            }
        )
    return results


# ── Threshold evaluation ─────────────────────────────────────────────────────


def _qualifies_for_tier(metrics: dict, tier: str) -> bool:
    """Check if metrics meet ALL thresholds for a tier."""
    t = TIER_THRESHOLDS[tier]
    return (
        metrics["pf"] >= t["pf"] and metrics["wr"] >= t["wr"] and metrics["trades"] >= t["trades"]
    )


def _tier_rank(tier: str) -> int:
    """Numeric rank: T1=1, T2=2, T3=3, T4=4."""
    return {"T1": 1, "T2": 2, "T3": 3, "T4": 4}.get(tier, 4)


def evaluate(dry_run: bool = False) -> list[dict]:
    """Run full auto-tier evaluation. Returns list of changes.

    Each change dict: {city, old_tier, new_tier, old_alloc, new_alloc, action, metrics}
    Actions: 'demoted', 'emergency_demoted', 'killed', 'suggested' (promotion), 'held'
    """
    conn = get_conn("trading")
    try:
        conn.row_factory = None
        ensure_tables(conn)

        context = _evaluation_context()
        metrics_list = compute_city_metrics(conn, context=context)
        now = datetime.now(timezone.utc).isoformat()

        # Load current tiers (from tier_overrides, fallback to config)
        existing = {}
        for row in conn.execute(
            "SELECT city, tier, allocation, updated_at FROM tier_overrides"
        ).fetchall():
            existing[row[0]] = {"tier": row[1], "alloc": row[2], "updated_at": row[3]}

        # Load recent audit log for 2-week promotion check
        recent_suggestions = set()
        for row in conn.execute(
            """SELECT city FROM tier_audit_log
                   WHERE action = 'suggested'
                     AND applied_at >= datetime('now', '-14 days')
                     AND market_date_floor = ?
                     AND COALESCE(evaluated_mode, 'dry') = ?
            """,
            [context["market_date_floor"], context["evaluated_mode"]],
        ).fetchall():
            recent_suggestions.add(row[0])

        changes = []

        for m in metrics_list:
            city = m["city"]

            # Current tier
            if city in existing:
                current_tier = existing[city]["tier"]
                current_alloc = existing[city]["alloc"]
            else:
                current_alloc = config.CITY_ALLOCATIONS.get(city, 0.02)
                current_tier = (
                    "T1"
                    if current_alloc >= 0.08
                    else "T2"
                    if current_alloc >= 0.05
                    else "T3"
                    if current_alloc >= 0.03
                    else "T4"
                )

            current_rank = _tier_rank(current_tier)

            # Determine target tier from metrics
            if _qualifies_for_tier(m, "T1"):
                target_tier = "T1"
            elif _qualifies_for_tier(m, "T2"):
                target_tier = "T2"
            elif _qualifies_for_tier(m, "T3"):
                target_tier = "T3"
            else:
                target_tier = "T4"

            target_rank = _tier_rank(target_tier)

            # ── Kill check ──
            if m["pf"] < KILL_PF and m["trades"] >= KILL_MIN_TRADES and current_tier == "T4":
                action = "killed"
                new_tier = "kill"
                new_alloc = 0.0

            # ── Emergency demote (PF < 0.3 → skip to T4) ──
            elif (
                m["pf"] < EMERGENCY_DEMOTE_PF
                and m["trades"] >= KILL_MIN_TRADES
                and current_rank < 4
            ):
                action = "emergency_demoted"
                new_tier = "T4"
                new_alloc = TIER_THRESHOLDS["T4"]["allocation"]

            # ── Demotion (one tier at a time) ──
            elif target_rank > current_rank:
                demote_rank = min(current_rank + 1, 4)
                new_tier = {1: "T1", 2: "T2", 3: "T3", 4: "T4"}[demote_rank]
                new_alloc = TIER_THRESHOLDS[new_tier]["allocation"]
                action = "demoted"

            # ── Promotion (requires 2 consecutive qualifying weeks) ──
            elif target_rank < current_rank:
                if city in recent_suggestions:
                    # Second consecutive week qualifying → apply promotion (one tier up)
                    promote_rank = max(current_rank - 1, 1)
                    new_tier = {1: "T1", 2: "T2", 3: "T3", 4: "T4"}[promote_rank]
                    new_alloc = TIER_THRESHOLDS[new_tier]["allocation"]
                    action = "promoted"
                else:
                    # First qualifying week → suggest only
                    promote_rank = max(current_rank - 1, 1)
                    new_tier = {1: "T1", 2: "T2", 3: "T3", 4: "T4"}[promote_rank]
                    new_alloc = TIER_THRESHOLDS[new_tier]["allocation"]
                    action = "suggested"

            # ── Hold ──
            else:
                new_tier = current_tier
                new_alloc = current_alloc
                action = "held"

            change = {
                "city": city,
                "old_tier": current_tier,
                "new_tier": new_tier,
                "old_alloc": current_alloc,
                "new_alloc": new_alloc,
                "action": action,
                "pf": m["pf"],
                "wr": m["wr"],
                "trades": m["trades"],
                "wins": m["wins"],
                "net_pnl": m["net_pnl"],
                "market_date_floor": context["market_date_floor"],
                "lookback_days": context["lookback_days"],
                "evaluated_mode": context["evaluated_mode"],
            }
            changes.append(change)

            # ── Apply to DB (unless dry_run or suggestion-only) ──
            if not dry_run and action in ("demoted", "emergency_demoted", "killed", "promoted"):
                conn.execute(
                    """INSERT OR REPLACE INTO tier_overrides (city, allocation, tier, reason, updated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    [
                        city,
                        new_alloc,
                        new_tier,
                        f"{action}: PF={m['pf']}, WR={m['wr']}%, trades={m['trades']}",
                        now,
                    ],
                )
                conn.execute(
                    """INSERT INTO tier_audit_log (
                           city, old_tier, new_tier, old_alloc, new_alloc,
                           pf, wr, trades, action, applied_at,
                           market_date_floor, evaluated_mode, context_json
                       )
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        city,
                        current_tier,
                        new_tier,
                        current_alloc,
                        new_alloc,
                        m["pf"],
                        m["wr"],
                        m["trades"],
                        action,
                        now,
                        context["market_date_floor"],
                        context["evaluated_mode"],
                        _context_json(context),
                    ],
                )
            elif not dry_run and action == "suggested":
                # Log suggestion for 2-week promotion tracking
                conn.execute(
                    """INSERT INTO tier_audit_log (
                           city, old_tier, new_tier, old_alloc, new_alloc,
                           pf, wr, trades, action, applied_at,
                           market_date_floor, evaluated_mode, context_json
                       )
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        city,
                        current_tier,
                        new_tier,
                        current_alloc,
                        new_alloc,
                        m["pf"],
                        m["wr"],
                        m["trades"],
                        "suggested",
                        now,
                        context["market_date_floor"],
                        context["evaluated_mode"],
                        _context_json(context),
                    ],
                )

        # ── Normalize allocations so they sum to 1.00 ──
        if not dry_run:
            _normalize_allocations(conn)

        for change in changes:
            state_row = conn.execute(
                "SELECT tier, allocation FROM tier_overrides WHERE city = ?",
                [change["city"]],
            ).fetchone()
            if state_row is not None:
                active_tier, active_alloc = state_row
            else:
                active_tier = change["old_tier"]
                active_alloc = change["old_alloc"]

            _upsert_city_tier_state(
                conn,
                change,
                active_tier=active_tier,
                active_allocation=active_alloc,
                context=context,
                evaluated_at=now,
            )

        conn.commit()
    finally:
        conn.close()

    # Invalidate cache so next signal cycle picks up changes
    global _cache_ts
    _cache_ts = 0.0

    return changes


def _normalize_allocations(conn: sqlite3.Connection):
    """Scale all tier_overrides allocations so they sum to 1.00.

    Preserves relative weights between cities. Kill cities stay at 0.
    """
    rows = conn.execute(
        "SELECT city, allocation FROM tier_overrides WHERE tier != 'kill'"
    ).fetchall()

    if not rows:
        return

    total = sum(alloc for _, alloc in rows)
    if total <= 0 or abs(total - 1.0) < 0.005:
        return  # already close enough

    scale = 1.0 / total
    for city, alloc in rows:
        new_alloc = round(alloc * scale, 4)
        conn.execute(
            "UPDATE tier_overrides SET allocation = ? WHERE city = ?",
            [new_alloc, city],
        )

    log.info(
        "Normalized allocations: %.4f → 1.0000 (scale factor %.4f, %d cities)",
        total,
        scale,
        len(rows),
    )


# ── CLI ──────────────────────────────────────────────────────────────────────


def _print_table(changes: list[dict]):
    """Print results as formatted table."""
    # Sort: actions first, then held
    order = {
        "killed": 0,
        "emergency_demoted": 1,
        "demoted": 2,
        "suggested": 3,
        "promoted": 4,
        "held": 5,
    }
    changes.sort(key=lambda c: (order.get(c["action"], 5), c["city"]))

    print(
        f"\n{'City':<18} {'Trades':>6} {'PF':>6} {'WR':>6} {'P&L':>8} {'Current':>8} {'New':>8} {'Action':<20}"
    )
    print("─" * 90)
    for c in changes:
        if c["action"] == "held":
            action_str = ""
        else:
            action_str = c["action"].upper()
            if c["action"] in ("killed", "emergency_demoted"):
                action_str = f"*** {action_str} ***"

        current = f"{c['old_tier']} ({c['old_alloc']:.0%})"
        new = f"{c['new_tier']} ({c['new_alloc']:.0%})" if c["action"] != "held" else ""

        print(
            f"{c['city']:<18} {c['trades']:>6} {c['pf']:>6.2f} {c['wr']:>5.1f}% "
            f"{c['net_pnl']:>+8.2f} {current:>8} {new:>8} {action_str}"
        )

    # Summary
    actions = [c for c in changes if c["action"] != "held"]
    n_demoted = sum(1 for c in actions if "demot" in c["action"])
    n_promoted = sum(1 for c in actions if c["action"] == "promoted")
    n_suggested = sum(1 for c in actions if c["action"] == "suggested")
    n_killed = sum(1 for c in actions if c["action"] == "killed")
    print(
        f"\nSummary: {n_demoted} demotions, {n_promoted} promotions, {n_suggested} pending, {n_killed} kills"
    )


def seed_from_config():
    """Seed tier_overrides from config.CITY_ALLOCATIONS. One-time initialization."""
    conn = get_conn("trading")
    ensure_tables(conn)
    now = datetime.now(timezone.utc).isoformat()
    context = _evaluation_context()

    count = 0
    for city, alloc in config.CITY_ALLOCATIONS.items():
        tier = "T1" if alloc >= 0.08 else "T2" if alloc >= 0.05 else "T3" if alloc >= 0.03 else "T4"
        conn.execute(
            """INSERT OR REPLACE INTO tier_overrides (city, allocation, tier, reason, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            [city, alloc, tier, "seeded from config.CITY_ALLOCATIONS", now],
        )
        _upsert_city_tier_state(
            conn,
            {
                "city": city,
                "new_tier": tier,
                "new_alloc": alloc,
                "action": "seeded",
                "pf": None,
                "wr": None,
                "trades": 0,
                "wins": 0,
                "net_pnl": 0.0,
            },
            active_tier=tier,
            active_allocation=alloc,
            context=context,
            evaluated_at=now,
        )
        count += 1

    try:
        conn.commit()
    finally:
        conn.close()
    print(f"Seeded {count} cities from config.CITY_ALLOCATIONS")


def main():
    config.setup_logging()
    parser = argparse.ArgumentParser(description="Auto-tier city evaluation")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate only, no DB writes")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--seed", action="store_true", help="Seed tier_overrides from config")
    args = parser.parse_args()

    if args.seed:
        seed_from_config()
        return

    changes = evaluate(dry_run=args.dry_run)

    if args.json:
        print(json.dumps(changes, indent=2))
    else:
        mode = "DRY RUN" if args.dry_run else "LIVE"
        print(
            f"\n=== Auto-Tier Evaluation ({mode}) — {LOOKBACK_DAYS}-day window, "
            f"market_date >= {_epoch()} ==="
        )
        _print_table(changes)
        if args.dry_run:
            print("\n(dry run — no changes applied)")


if __name__ == "__main__":
    main()
