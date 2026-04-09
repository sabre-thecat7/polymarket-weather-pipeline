"""Reusable analytics engine — strategy-agnostic metrics.

Works with any fills/positions table that follows the standard schema.
Primary consumer: MM engine, but designed for directional and future strategies too.

Usage:
    from v2.analytics import (
        compute_pnl_decomposition,
        compute_fill_metrics,
        detect_adverse_selection,
        compute_model_quality,
        compute_daily_rollup,
        slice_by,
    )

    # From any fills table
    pnl = compute_pnl_decomposition(conn, table="mm_fill_log", mode="dry", date="2026-04-08")
    fills = compute_fill_metrics(conn, fills_table="mm_fill_log", quotes_table="mm_quote_log", mode="dry", date="2026-04-08")
    adv = detect_adverse_selection(conn, table="mm_fill_log", mode="dry", date="2026-04-08")
"""

import logging

from v2 import mm_config as mmcfg

log = logging.getLogger(__name__)


# ── P&L Decomposition ──────────────────────────────────────────────


def compute_pnl_decomposition(
    conn,
    table: str = "mm_fill_log",
    mode: str = "dry",
    date: str | None = None,
) -> dict:
    """Break down P&L into spread (RT), inventory (binary), rebates, adverse selection.

    Args:
        conn: SQLite connection (caller manages lifecycle).
        table: Fills table name. Must have: pnl, is_rt_matched, fill_price,
               fill_size_usd, fill_shares, seconds_since_metar, quote_mode.
        mode: 'dry' or 'live'.
        date: Optional date filter (YYYY-MM-DD). None = all dates.

    Returns:
        {spread_pnl, inventory_pnl, rebate_income, adverse_selection_cost,
         net_pnl, total_fills, rt_matched, lean_pnl, symmetric_pnl}
    """
    where = "WHERE mode = ?"
    params: list = [mode]
    if date:
        where += " AND DATE(ts) = ?"
        params.append(date)

    try:
        rows = conn.execute(
            f"""SELECT pnl, is_rt_matched, fill_price, fill_size_usd, fill_shares,
                       seconds_since_metar, quote_mode
                FROM {table} {where}""",
            params,
        ).fetchall()
    except Exception:
        log.warning("compute_pnl_decomposition: failed to query %s", table)
        return _empty_pnl()

    if not rows:
        return _empty_pnl()

    spread_pnl = 0.0
    inventory_pnl = 0.0
    rebate_income = 0.0
    adverse_cost = 0.0
    lean_pnl = 0.0
    symmetric_pnl = 0.0
    rt_count = 0
    total = len(rows)

    for pnl, is_rt, price, size_usd, shares, metar_s, qmode in rows:
        pnl = pnl or 0.0
        price = price or 0.0
        size_usd = size_usd or 0.0
        shares = shares or 0.0

        # Rebate: 25% of taker fee on each fill
        # Official Polymarket formula: fee = C * feeRate * p * (1-p)
        # Source: docs.polymarket.com/trading/fees
        if price > 0 and price < 1 and shares > 0:
            taker_fee = shares * mmcfg.TAKER_FEE * price * (1 - price)
            rebate_income += taker_fee * mmcfg.TAKER_REBATE_PCT

        # RT vs inventory
        if is_rt:
            spread_pnl += pnl
            rt_count += 1
        else:
            inventory_pnl += pnl

        # Adverse selection: fill near METAR update that lost money
        if metar_s is not None and metar_s < mmcfg.ADVERSE_SELECTION_WINDOW_S and pnl < 0:
            adverse_cost += abs(pnl)

        # Lean vs symmetric
        if qmode and "lean" in str(qmode).lower():
            lean_pnl += pnl
        else:
            symmetric_pnl += pnl

    net = spread_pnl + inventory_pnl + rebate_income

    return {
        "spread_pnl": round(spread_pnl, 2),
        "inventory_pnl": round(inventory_pnl, 2),
        "rebate_income": round(rebate_income, 2),
        "adverse_selection_cost": round(adverse_cost, 2),
        "net_pnl": round(net, 2),
        "total_fills": total,
        "rt_matched": rt_count,
        "lean_pnl": round(lean_pnl, 2),
        "symmetric_pnl": round(symmetric_pnl, 2),
    }


def _empty_pnl() -> dict:
    return {
        "spread_pnl": 0.0,
        "inventory_pnl": 0.0,
        "rebate_income": 0.0,
        "adverse_selection_cost": 0.0,
        "net_pnl": 0.0,
        "total_fills": 0,
        "rt_matched": 0,
        "lean_pnl": 0.0,
        "symmetric_pnl": 0.0,
    }


# ── Fill Metrics ───────────────────────────────────────────────────


def compute_fill_metrics(
    conn,
    fills_table: str = "mm_fill_log",
    quotes_table: str = "mm_quote_log",
    mode: str = "dry",
    date: str | None = None,
) -> dict:
    """Compute fill rate, RT completion, toxicity, avg spread captured.

    Returns:
        {fill_rate, rt_completion_rate, toxicity_rate, avg_spread_captured,
         total_fills, bid_fills, ask_fills, quotes_posted, quotes_pulled}
    """
    where = "WHERE mode = ?"
    params: list = [mode]
    if date:
        where += " AND DATE(ts) = ?"
        params.append(date)

    try:
        # Fill counts
        fill_row = conn.execute(
            f"""SELECT COUNT(*) as total,
                       SUM(CASE WHEN quote_side = 'bid' THEN 1 ELSE 0 END) as bids,
                       SUM(CASE WHEN quote_side = 'ask' THEN 1 ELSE 0 END) as asks,
                       SUM(CASE WHEN is_rt_matched = 1 THEN 1 ELSE 0 END) as rt
                FROM {fills_table} {where}""",
            params,
        ).fetchone()

        total = fill_row[0] or 0
        bids = fill_row[1] or 0
        asks = fill_row[2] or 0
        rt = fill_row[3] or 0

        # Toxicity: fills within adverse selection window that lost money
        toxic_row = conn.execute(
            f"""SELECT COUNT(*) FROM {fills_table}
                {where} AND seconds_since_metar < ? AND pnl IS NOT NULL AND pnl < 0""",
            params + [mmcfg.ADVERSE_SELECTION_WINDOW_S],
        ).fetchone()
        toxic = toxic_row[0] or 0

        # Avg spread captured on RT pairs
        spread_row = conn.execute(
            f"""SELECT AVG(pnl) FROM {fills_table}
                {where} AND is_rt_matched = 1 AND pnl IS NOT NULL""",
            params,
        ).fetchone()
        avg_spread = spread_row[0] or 0.0

        # Quote counts from quote_log
        qwhere = "WHERE mode = ?"
        qparams: list = [mode]
        if date:
            qwhere += " AND DATE(ts) = ?"
            qparams.append(date)

        quote_row = conn.execute(
            f"""SELECT
                    SUM(CASE WHEN action = 'post' THEN 1 ELSE 0 END) as posted,
                    SUM(CASE WHEN action = 'pull' THEN 1 ELSE 0 END) as pulled
                FROM {quotes_table} {qwhere}""",
            qparams,
        ).fetchone()
        posted = (quote_row[0] or 0) if quote_row else 0
        pulled = (quote_row[1] or 0) if quote_row else 0

    except Exception:
        log.warning("compute_fill_metrics: query failed on %s", fills_table)
        return _empty_fills()

    fill_rate = total / posted if posted > 0 else 0.0
    rt_rate = (rt * 2) / total if total > 0 else 0.0  # *2 because each RT has 2 fills
    tox_rate = toxic / total if total > 0 else 0.0

    return {
        "fill_rate": round(fill_rate, 4),
        "rt_completion_rate": round(rt_rate, 4),
        "toxicity_rate": round(tox_rate, 4),
        "avg_spread_captured": round(avg_spread, 4),
        "total_fills": total,
        "bid_fills": bids,
        "ask_fills": asks,
        "quotes_posted": posted,
        "quotes_pulled": pulled,
    }


def _empty_fills() -> dict:
    return {
        "fill_rate": 0.0,
        "rt_completion_rate": 0.0,
        "toxicity_rate": 0.0,
        "avg_spread_captured": 0.0,
        "total_fills": 0,
        "bid_fills": 0,
        "ask_fills": 0,
        "quotes_posted": 0,
        "quotes_pulled": 0,
    }


# ── Adverse Selection Detection ────────────────────────────────────


def detect_adverse_selection(
    conn,
    table: str = "mm_fill_log",
    mode: str = "dry",
    date: str | None = None,
    window_s: int | None = None,
) -> list[dict]:
    """Return fills that occurred near info events (METAR, NWP revision).

    These are the fills most likely to be adversely selected — someone
    traded against us with fresher information.

    Returns:
        List of dicts with fill details + adverse_flag reason.
    """
    if window_s is None:
        window_s = mmcfg.ADVERSE_SELECTION_WINDOW_S

    where = "WHERE mode = ?"
    params: list = [mode]
    if date:
        where += " AND DATE(ts) = ?"
        params.append(date)

    try:
        rows = conn.execute(
            f"""SELECT id, ts, city, bucket, quote_side, fill_price, fill_size_usd,
                       pnl, seconds_since_metar, seconds_since_nwp, fair_value, model_edge
                FROM {table}
                {where} AND (seconds_since_metar < ? OR seconds_since_nwp < ?)
                ORDER BY ts""",
            params + [window_s, window_s],
        ).fetchall()
    except Exception:
        log.warning("detect_adverse_selection: query failed on %s", table)
        return []

    results = []
    for r in rows:
        reason = []
        if r[8] is not None and r[8] < window_s:
            reason.append(f"metar_{r[8]:.0f}s")
        if r[9] is not None and r[9] < window_s:
            reason.append(f"nwp_{r[9]:.0f}s")

        results.append(
            {
                "fill_id": r[0],
                "ts": r[1],
                "city": r[2],
                "bucket": r[3],
                "quote_side": r[4],
                "fill_price": r[5],
                "size_usd": r[6],
                "pnl": r[7],
                "adverse_reason": "+".join(reason),
                "fair_value": r[10],
                "model_edge": r[11],
            }
        )

    return results


# ── Model Quality ──────────────────────────────────────────────────


def calibration_curve(
    conn,
    table: str = "mm_fill_log",
    mode: str = "dry",
    n_bins: int = 10,
) -> list[dict]:
    """Calibration curve: predicted prob vs actual binary outcome on fills.

    Groups fills by calibrated_prob decile. For each bin, compares
    average predicted probability to actual win rate.

    Returns:
        List of {bin_low, bin_high, avg_predicted, actual_win_rate, count}
    """
    try:
        rows = conn.execute(
            f"""SELECT calibrated_prob, pnl
                FROM {table}
                WHERE mode = ? AND calibrated_prob IS NOT NULL AND pnl IS NOT NULL""",
            [mode],
        ).fetchall()
    except Exception:
        log.warning("calibration_curve: query failed on %s", table)
        return []

    if not rows:
        return []

    bins: list[dict] = []
    bin_width = 1.0 / n_bins
    for i in range(n_bins):
        lo = i * bin_width
        hi = (i + 1) * bin_width
        in_bin = [(prob, pnl) for prob, pnl in rows if lo <= prob < hi]
        if not in_bin:
            continue
        avg_pred = sum(p for p, _ in in_bin) / len(in_bin)
        wins = sum(1 for _, pnl in in_bin if pnl > 0)
        bins.append(
            {
                "bin_low": round(lo, 2),
                "bin_high": round(hi, 2),
                "avg_predicted": round(avg_pred, 4),
                "actual_win_rate": round(wins / len(in_bin), 4),
                "count": len(in_bin),
            }
        )
    return bins


def lean_vs_symmetric(
    conn,
    table: str = "mm_fill_log",
    mode: str = "dry",
) -> dict:
    """Compare P&L on leaned fills vs symmetric fills.

    This is the key metric: does model-informed quoting add value over blind MM?

    Returns:
        {lean: {n, pnl, avg_pnl}, symmetric: {n, pnl, avg_pnl}, delta_pnl, lean_better: bool}
    """
    try:
        rows = conn.execute(
            f"""SELECT CASE WHEN quote_mode LIKE '%lean%' THEN 'lean' ELSE 'symmetric' END as grp,
                       COUNT(*) as n,
                       COALESCE(SUM(pnl), 0) as total_pnl,
                       COALESCE(AVG(pnl), 0) as avg_pnl
                FROM {table}
                WHERE mode = ? AND pnl IS NOT NULL
                GROUP BY grp""",
            [mode],
        ).fetchall()
    except Exception:
        log.warning("lean_vs_symmetric: query failed on %s", table)
        return {
            "lean": _empty_side(),
            "symmetric": _empty_side(),
            "delta_pnl": 0,
            "lean_better": False,
        }

    result = {"lean": _empty_side(), "symmetric": _empty_side()}
    for qmode, n, total, avg in rows:
        key = "lean" if "lean" in str(qmode).lower() else "symmetric"
        result[key] = {"n": n, "pnl": round(total, 2), "avg_pnl": round(avg, 4)}

    delta = result["lean"]["pnl"] - result["symmetric"]["pnl"]
    result["delta_pnl"] = round(delta, 2)
    result["lean_better"] = result["lean"]["avg_pnl"] > result["symmetric"]["avg_pnl"]
    return result


def edge_vs_outcome(
    conn,
    table: str = "mm_fill_log",
    mode: str = "dry",
    n_bins: int = 5,
) -> list[dict]:
    """Bin fills by |model_edge| and show avg P&L per bin.

    Answers: do fills with higher model edge produce better P&L?

    Returns:
        List of {edge_bin, avg_edge, avg_pnl, n, total_pnl, win_rate}
    """
    try:
        rows = conn.execute(
            f"""SELECT ABS(model_edge) as abs_edge, pnl
                FROM {table}
                WHERE mode = ? AND model_edge IS NOT NULL AND pnl IS NOT NULL""",
            [mode],
        ).fetchall()
    except Exception:
        log.warning("edge_vs_outcome: query failed on %s", table)
        return []

    if not rows:
        return []

    # Sort and bin by edge magnitude
    rows.sort(key=lambda r: r[0])
    bin_size = max(len(rows) // n_bins, 1)
    bins = []
    for i in range(0, len(rows), bin_size):
        chunk = rows[i : i + bin_size]
        if not chunk:
            continue
        edges = [r[0] for r in chunk]
        pnls = [r[1] for r in chunk]
        wins = sum(1 for p in pnls if p > 0)
        bins.append(
            {
                "edge_bin": f"{min(edges):.1%}-{max(edges):.1%}",
                "avg_edge": round(sum(edges) / len(edges), 4),
                "avg_pnl": round(sum(pnls) / len(pnls), 4),
                "n": len(chunk),
                "total_pnl": round(sum(pnls), 2),
                "win_rate": round(wins / len(chunk), 4),
            }
        )
    return bins


def _empty_side() -> dict:
    return {"n": 0, "pnl": 0.0, "avg_pnl": 0.0}


# ── Slicer ─────────────────────────────────────────────────────────


def slice_by(
    conn,
    table: str = "mm_fill_log",
    mode: str = "dry",
    dimension: str = "city",
    date: str | None = None,
) -> list[dict]:
    """Group fill metrics by a dimension (city, hour, tier, quote_mode).

    Args:
        dimension: 'city', 'hour' (ET), 'local_hour', 'tier' (lotto/core/expensive),
                   'quote_mode', 'quote_side'.

    Returns:
        List of {dimension_value, n, pnl, avg_pnl, win_rate, rt_count}
    """
    col_map = {
        "city": "city",
        "quote_mode": "quote_mode",
        "quote_side": "quote_side",
        "side": "side",
        "hour": "CAST(strftime('%H', ts, '-4 hours') AS INT)",
        "tier": """CASE WHEN fill_price < 0.10 THEN 'lotto'
                        WHEN fill_price < 0.50 THEN 'core'
                        ELSE 'expensive' END""",
    }

    col_expr = col_map.get(dimension)
    if not col_expr:
        log.warning("slice_by: unknown dimension '%s'", dimension)
        return []

    where = "WHERE mode = ?"
    params: list = [mode]
    if date:
        where += " AND DATE(ts) = ?"
        params.append(date)

    try:
        rows = conn.execute(
            f"""SELECT {col_expr} as dim,
                       COUNT(*) as n,
                       COALESCE(SUM(pnl), 0) as total_pnl,
                       COALESCE(AVG(pnl), 0) as avg_pnl,
                       SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins,
                       SUM(CASE WHEN is_rt_matched = 1 THEN 1 ELSE 0 END) as rt
                FROM {table} {where}
                GROUP BY dim
                ORDER BY total_pnl DESC""",
            params,
        ).fetchall()
    except Exception:
        log.warning("slice_by: query failed on %s by %s", table, dimension)
        return []

    return [
        {
            "dimension": dimension,
            "value": r[0],
            "n": r[1],
            "pnl": round(r[2], 2),
            "avg_pnl": round(r[3], 4),
            "win_rate": round(r[4] / r[1], 4) if r[1] > 0 else 0.0,
            "rt_count": r[5],
        }
        for r in rows
    ]


# ── Daily Rollup ───────────────────────────────────────────────────


def compute_daily_rollup(
    conn,
    strategy: str = "mm",
    mode: str = "dry",
    date: str | None = None,
    bankroll_start: float | None = None,
    bankroll_end: float | None = None,
) -> dict | None:
    """Compute and write daily rollup to {strategy}_pnl_daily.

    Aggregates P&L decomposition + fill metrics + model quality for one day.
    Writes (upserts) to the strategy's pnl_daily table.

    Args:
        conn: SQLite connection (caller manages).
        strategy: 'mm' for mm_fill_log → mm_pnl_daily. Extensible to 'directional' etc.
        mode: 'dry' or 'live'.
        date: Date to roll up (YYYY-MM-DD). None = today.
        bankroll_start: Optional bankroll at start of day.
        bankroll_end: Optional bankroll at end of day.

    Returns:
        The rollup dict, or None on failure.
    """
    from datetime import datetime, timezone

    if date is None:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    fills_table = f"{strategy}_fill_log"
    quotes_table = f"{strategy}_quote_log"
    pnl_table = f"{strategy}_pnl_daily"

    try:
        pnl = compute_pnl_decomposition(conn, table=fills_table, mode=mode, date=date)
        fills = compute_fill_metrics(
            conn, fills_table=fills_table, quotes_table=quotes_table, mode=mode, date=date
        )

        # Max/avg inventory from positions (if available)
        pos_table = f"{strategy}_positions"
        try:
            inv_row = conn.execute(
                f"""SELECT MAX(ABS(cost_basis)), AVG(cost_basis)
                    FROM {pos_table} WHERE mode = ? AND DATE(created_at) = ?""",
                [mode, date],
            ).fetchone()
            max_inv = inv_row[0] or 0.0
            avg_inv = inv_row[1] or 0.0
        except Exception:
            max_inv = 0.0
            avg_inv = 0.0

        # Total volume
        try:
            vol_row = conn.execute(
                f"SELECT COALESCE(SUM(fill_size_usd), 0) FROM {fills_table} WHERE mode = ? AND DATE(ts) = ?",
                [mode, date],
            ).fetchone()
            volume = vol_row[0] or 0.0
        except Exception:
            volume = 0.0

        rollup = {
            "date": date,
            "mode": mode,
            **pnl,
            **fills,
            "max_inventory_gross": round(max_inv, 2),
            "avg_inventory_net": round(avg_inv, 2),
            "total_volume": round(volume, 2),
            "mm_bankroll_start": bankroll_start,
            "mm_bankroll_end": bankroll_end,
        }

        # Upsert into pnl_daily
        conn.execute(
            f"""INSERT OR REPLACE INTO {pnl_table}
                (date, mode, spread_pnl, inventory_pnl, rebate_income,
                 adverse_selection_cost, net_pnl, total_fills, bid_fills, ask_fills,
                 rt_matched, fill_rate, rt_completion_rate, toxicity_rate,
                 avg_spread_captured, lean_pnl, symmetric_pnl,
                 max_inventory_gross, avg_inventory_net, total_volume,
                 quotes_posted, quotes_pulled, mm_bankroll_start, mm_bankroll_end)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                date,
                mode,
                pnl["spread_pnl"],
                pnl["inventory_pnl"],
                pnl["rebate_income"],
                pnl["adverse_selection_cost"],
                pnl["net_pnl"],
                pnl["total_fills"],
                fills["bid_fills"],
                fills["ask_fills"],
                pnl["rt_matched"],
                fills["fill_rate"],
                fills["rt_completion_rate"],
                fills["toxicity_rate"],
                fills["avg_spread_captured"],
                pnl["lean_pnl"],
                pnl["symmetric_pnl"],
                max_inv,
                avg_inv,
                volume,
                fills["quotes_posted"],
                fills["quotes_pulled"],
                bankroll_start,
                bankroll_end,
            ],
        )
        conn.commit()
        log.info(
            "Daily rollup %s/%s: net=$%.2f, fills=%d, RT=%d",
            strategy,
            date,
            pnl["net_pnl"],
            pnl["total_fills"],
            pnl["rt_matched"],
        )
        return rollup

    except Exception:
        log.exception("compute_daily_rollup failed for %s/%s", strategy, date)
        return None
