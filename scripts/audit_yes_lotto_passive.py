"""Daily audit script for YES lotto passive-limit posting.

Reports routing health, empty_book regression check, fill rate, per-city
distribution, adverse selection, cap-fire events, and 7-day P&L vs baseline.

Spec: docs/superpowers/specs/2026-04-27-yes-lotto-passive-limits-design.md

Usage:
    uv run python -m scripts.audit_yes_lotto_passive
    uv run python -m scripts.audit_yes_lotto_passive --json   # machine-readable

Exit code:
    0 — routing audit clean
    1 — routing regression detected (empty_book rejects on YES lotto)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from db_router import get_conn
from v2.exit_monitor import LAST_RT_TS_REDIS_KEY


def routing_audit(hours: int = 24) -> dict:
    """Routing audit: count empty_book rejects on YES lotto in lookback window.

    The bug Task 6 fixes was YES lotto signals routing to LimitWithEscalation
    which rejected on empty L2 book. Any such row in the lookback window is a
    routing regression.
    """
    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND reject_reason LIKE '%empty_book%' "
            f"AND created_at > datetime('now', '-{hours} hours')"
        ).fetchone()
        regressions = int(row[0]) if row else 0
        return {"empty_book_regressions": regressions, "ok": regressions == 0}
    finally:
        if conn:
            conn.close()


def count_empty_book_rejects_today() -> int:
    """Count YES lotto orders rejected with empty_book today (live mode)."""
    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT COUNT(*) FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND status='rejected' AND reject_reason LIKE '%empty_book%' "
            "AND DATE(created_at) = DATE('now')"
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        if conn:
            conn.close()


def per_city_distribution() -> dict:
    """Open + filled counts per city for YES lotto live."""
    conn = None
    try:
        conn = get_conn("trading")
        out = {}
        rows = conn.execute(
            "SELECT city, "
            "  SUM(CASE WHEN status IN ('new', 'sent', 'acked', 'partial') THEN 1 ELSE 0 END) AS open_n, "
            "  SUM(CASE WHEN status='filled' THEN 1 ELSE 0 END) AS filled_n "
            "FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "GROUP BY city"
        ).fetchall()
        for city, open_n, filled_n in rows:
            out[city] = {"open": int(open_n or 0), "filled": int(filled_n or 0)}
        return out
    finally:
        if conn:
            conn.close()


def cap_fire_events(hours: int = 24) -> list:
    """List of cap-fire reject events in the last `hours`."""
    conn = None
    try:
        conn = get_conn("trading")
        rows = conn.execute(
            "SELECT city, created_at FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            "AND reject_reason='algo_skip: yes_lotto_per_city_cap' "
            f"AND created_at > datetime('now', '-{hours} hours') "
            "ORDER BY created_at DESC"
        ).fetchall()
        return [{"city": r[0], "ts": r[1]} for r in rows]
    finally:
        if conn:
            conn.close()


def pnl_7d() -> float:
    """Rolling 7-day P&L from closed YES lotto live positions."""
    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) FROM v2_positions "
            "WHERE mode='live' AND side='YES' AND entry_price>0 AND entry_price<0.10 "
            "AND status='closed' "
            "AND exit_ts > datetime('now', '-7 days')"
        ).fetchone()
        return float(row[0]) if row else 0.0
    finally:
        if conn:
            conn.close()


def fill_rate(hours: int = 24) -> dict:
    """Filled / attempted for YES lotto live in the last `hours`.

    Attempted = orders with terminal or active state (not just rejected by gate).
    Specifically: status in ('new','sent','acked','partial','filled','cancelled').
    """
    conn = None
    try:
        conn = get_conn("trading")
        row = conn.execute(
            "SELECT "
            "  SUM(CASE WHEN status IN ('new','sent','acked','partial','filled','cancelled') THEN 1 ELSE 0 END) AS attempted, "
            "  SUM(CASE WHEN status='filled' THEN 1 ELSE 0 END) AS filled "
            "FROM v2_orders "
            "WHERE mode='live' AND side='YES' AND price>0 AND price<0.10 "
            f"AND created_at > datetime('now', '-{hours} hours')"
        ).fetchone()
        attempted = int(row[0] or 0) if row else 0
        filled = int(row[1] or 0) if row else 0
        pct = (filled / attempted * 100) if attempted else 0.0
        return {"attempted": attempted, "filled": filled, "pct": pct}
    finally:
        if conn:
            conn.close()


def adverse_selection_check(hours: int = 168) -> dict:
    """For matched signal_id dry+live YES lotto fills, compare entry prices.

    Returns {n_matched, median_delta_cents}. Positive delta = live worse than dry.
    """
    conn = None
    try:
        conn = get_conn("trading")
        rows = conn.execute(
            "SELECT d.price AS dry_px, l.price AS live_px "
            "FROM v2_orders d JOIN v2_orders l ON d.signal_id = l.signal_id "
            "WHERE d.mode='dry' AND l.mode='live' "
            "AND d.side='YES' AND l.side='YES' "
            "AND d.price>0 AND d.price<0.10 "
            "AND d.status='filled' AND l.status='filled' "
            f"AND l.created_at > datetime('now', '-{hours} hours')"
        ).fetchall()
        if not rows:
            return {"n_matched": 0, "median_delta_cents": 0.0}
        deltas = sorted((float(lp) - float(dp)) * 100 for dp, lp in rows)
        median = deltas[len(deltas) // 2]
        return {"n_matched": len(rows), "median_delta_cents": median}
    finally:
        if conn:
            conn.close()


def fallback_path_stats() -> dict:
    """Snapshot-fallback activation + peak counts for last 24h and 7d."""
    conn = None
    try:
        conn = get_conn("trading")
        out = {}
        for window, hours in (("24h", 24), ("7d", 168)):
            for evt in ("activation", "peak"):
                try:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM v2_tp_events "
                        "WHERE trigger_source='snapshot_fallback' AND event_type=? "
                        f"AND ts > datetime('now', '-{hours} hours')",
                        (evt,),
                    ).fetchone()
                    out[f"{evt}s_{window}"] = int(row[0]) if row else 0
                except Exception:
                    out[f"{evt}s_{window}"] = 0
        return out
    finally:
        if conn is not None:
            conn.close()


def stale_token_snapshot() -> dict:
    """Current stale-token state from Redis pm:exit:last_rt_ts hash.

    Returns {stale_count, max_age_min, by_city: list of (city, age_min)}.
    Gracefully returns zeros if Redis is unavailable.
    """
    try:
        import time as _time

        import redis

        r = redis.Redis(host="localhost", port=6379, db=0, decode_responses=True)
        last_rt = r.hgetall(LAST_RT_TS_REDIS_KEY)
        if not last_rt:
            return {"stale_count": 0, "max_age_min": 0, "by_city": []}
        now_mono = _time.monotonic()
        stale = []
        for token, ts_str in last_rt.items():
            try:
                age_s = now_mono - float(ts_str)
                if age_s > 600:
                    stale.append((token, int(age_s / 60)))
            except (ValueError, TypeError):
                continue
        return {
            "stale_count": len(stale),
            "max_age_min": max((m for _, m in stale), default=0),
            "by_city": sorted(stale, key=lambda x: -x[1])[:10],
        }
    except Exception:
        return {"stale_count": 0, "max_age_min": 0, "by_city": []}


def build_report() -> dict:
    """Assemble all 9 audit sections."""
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "section_1_routing": routing_audit(),
        "section_2_empty_book_today": count_empty_book_rejects_today(),
        "section_3_per_city_distribution": per_city_distribution(),
        "section_4_fill_rate_24h": fill_rate(),
        "section_5_adverse_selection_7d": adverse_selection_check(),
        "section_6_cap_fire_events_24h": cap_fire_events(),
        "section_7_pnl_7d": pnl_7d(),
        "section_8_fallback_path": fallback_path_stats(),
        "section_9_stale_token_snapshot": stale_token_snapshot(),
    }


def render_markdown(report: dict) -> str:
    """Render report as markdown."""
    lines = [
        f"# YES Lotto Passive-Limit Daily Audit — {report['as_of']}",
        "",
        "## 1. Routing audit",
        f"- empty_book regressions (last 24h): {report['section_1_routing']['empty_book_regressions']}",
        f"- OK: {report['section_1_routing']['ok']}",
        "",
        f"## 2. Empty-book rejects today (YES lotto): {report['section_2_empty_book_today']}",
        "Baseline (Apr 26 pre-deploy): ~22/day. Expected post-deploy: < 5.",
        "",
        "## 3. Per-city distribution",
    ]
    for city, d in sorted(report["section_3_per_city_distribution"].items()):
        lines.append(f"- {city}: open={d['open']}, filled={d['filled']}")
    lines += [
        "",
        f"## 4. Fill rate (24h): {report['section_4_fill_rate_24h']['filled']} / "
        f"{report['section_4_fill_rate_24h']['attempted']} = "
        f"{report['section_4_fill_rate_24h']['pct']:.1f}%",
        "",
        f"## 5. Adverse selection (7d): n_matched="
        f"{report['section_5_adverse_selection_7d']['n_matched']}, "
        f"median delta={report['section_5_adverse_selection_7d']['median_delta_cents']:.2f}¢",
        "",
        f"## 6. Cap-fire events (24h): {len(report['section_6_cap_fire_events_24h'])}",
    ]
    for ev in report["section_6_cap_fire_events_24h"][:10]:
        lines.append(f"- {ev['ts']} {ev['city']}")
    lines += [
        "",
        f"## 7. 7-day P&L: ${report['section_7_pnl_7d']:.2f}",
        "Alert threshold: < -$100",
        "",
        "## 8. Fallback path stats",
        f"- snapshot_fallback activations (24h): {report['section_8_fallback_path']['activations_24h']}",
        f"- snapshot_fallback peaks (24h): {report['section_8_fallback_path']['peaks_24h']}",
        f"- snapshot_fallback activations (7d): {report['section_8_fallback_path']['activations_7d']}",
        "Healthy: realtime activations >> fallback activations (most fires from primary path).",
        "",
        "## 9. Stale token snapshot",
        f"- stale count: {report['section_9_stale_token_snapshot']['stale_count']}",
        f"- max age: {report['section_9_stale_token_snapshot']['max_age_min']} min",
    ]
    if report["section_9_stale_token_snapshot"]["by_city"]:
        lines.append("- top stale tokens:")
        for tok, age in report["section_9_stale_token_snapshot"]["by_city"]:
            lines.append(f"    - {tok[:24]}... {age}min")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit JSON")
    args = parser.parse_args()

    report = build_report()

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(render_markdown(report))

    # Exit non-zero if routing regression detected (for cron alerting)
    if not report["section_1_routing"]["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
