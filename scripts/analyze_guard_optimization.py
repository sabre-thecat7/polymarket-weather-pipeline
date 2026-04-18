"""
Guard Parameter Optimization + XGB Comparison Analysis.

Spec: docs/superpowers/specs/2026-04-18-guard-optimization-xgb-comparison-design.md

Three analyses:
  1. Walk-forward parameter sweep (train dates 1-8, test dates 9-12)
  2. XGB vs OLS segmented shadow comparison
  3. Composite guard α blend (exceedance + XGB)

Usage:
    python -m scripts.analyze_guard_optimization
    python -m scripts.analyze_guard_optimization --epoch 2026-04-07 --output reports/
"""

import argparse
import logging
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from config import CITIES
from db_router import get_conn
from scripts.backtest_running_max import (
    _compute_evs,
    _get_bbo_at_hour,
    _get_snapshot_at_hour,
    parse_bucket_bounds,
)
from v2.running_max_model import ExceedanceModel

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger(__name__)

DEFAULT_EPOCH = "2026-04-07"


def load_positions(epoch: str, conn_t):
    """Load resolved NO positions (dry, post-epoch) with date index."""
    rows = conn_t.execute(
        """SELECT p.id, p.city, p.market_date, p.bucket, p.side,
                  p.entry_price, p.pnl, p.exit_strategy, p.shares, p.cost_basis
           FROM v2_positions p
           WHERE p.status='closed' AND p.mode='dry' AND p.side='NO'
           AND p.pnl IS NOT NULL AND p.market_date >= ?
           ORDER BY p.market_date""",
        (epoch,),
    ).fetchall()
    log.info("Loaded %d resolved NO positions (post-%s)", len(rows), epoch)
    return rows


def get_sorted_dates(positions) -> list[str]:
    """Extract sorted unique market_dates from position rows."""
    return sorted({r[2] for r in positions})


def split_walk_forward(positions, dates, train_count=8):
    """Split positions into train and test blocks by date."""
    train_dates = set(dates[:train_count])
    test_dates = set(dates[train_count:])
    train = [p for p in positions if p[2] in train_dates]
    test = [p for p in positions if p[2] in test_dates]
    return train, test, sorted(train_dates), sorted(test_dates)


def load_xgb_signals(epoch: str, conn_t) -> dict:
    """Load XGB D-1 shadow signals indexed by (city, market_date, bucket).

    Returns: {(city, date, bucket): {our_prob, posterior_mean, edge, ts}}
    For each key, keeps the LATEST signal (by ts) to simulate point-in-time.
    """
    rows = conn_t.execute(
        """SELECT city, market_date, bucket, our_prob, posterior_mean, edge, ts
           FROM v2_signals
           WHERE signal_source='xgb' AND lead_hours=24 AND market_date >= ?
           ORDER BY ts""",
        (epoch,),
    ).fetchall()

    signals = {}
    for city, mdate, bucket, our_prob, pmean, edge, ts in rows:
        key = (city, mdate, bucket)
        # Keep latest signal per key (point-in-time: latest before resolution)
        signals[key] = {
            "our_prob": our_prob,
            "posterior_mean": pmean,
            "edge": edge,
            "ts": ts,
        }
    log.info("Loaded %d XGB D-1 shadow signals (%d unique buckets)", len(rows), len(signals))
    return signals


def load_ols_signals(epoch: str, conn_t) -> dict:
    """Load OLS D-1 signals indexed by (city, market_date, bucket).

    Same structure as load_xgb_signals.
    """
    rows = conn_t.execute(
        """SELECT city, market_date, bucket, our_prob, posterior_mean, edge, ts
           FROM v2_signals
           WHERE signal_source='ols' AND lead_hours=24 AND market_date >= ?
           ORDER BY ts""",
        (epoch,),
    ).fetchall()

    signals = {}
    for city, mdate, bucket, our_prob, pmean, edge, ts in rows:
        key = (city, mdate, bucket)
        signals[key] = {
            "our_prob": our_prob,
            "posterior_mean": pmean,
            "edge": edge,
            "ts": ts,
        }
    log.info("Loaded %d OLS D-1 signals (%d unique buckets)", len(rows), len(signals))
    return signals


def load_actuals(conn_w) -> dict:
    """Load WU daily actual temps indexed by (city, date)."""
    rows = conn_w.execute(
        "SELECT city, date, max_temp, units FROM wu_daily WHERE max_temp IS NOT NULL"
    ).fetchall()
    return {(r[0], r[1]): {"temp": r[2], "units": r[3]} for r in rows}


# --- Section 1: Parameter Sweep ---

P_HIT_THRESHOLDS = [round(0.10 + i * 0.05, 2) for i in range(15)]  # 0.10 to 0.80
MARGINS = [round(i * 0.01, 3) for i in range(11)]  # 0.00 to 0.10
FLOOR_HOURS = list(range(10, 19))  # 10 to 18
MIN_ENTRIES = [round(0.40 + i * 0.10, 2) for i in range(5)]  # 0.40 to 0.80


def _collect_position_timeline(pos_row, model, conn_w, conn_t, conn_mts):
    """Replay a position once and collect all hourly guard evaluation data.

    Returns dict with:
      - metadata: id, city, date, bucket, entry_price, actual_pnl, was_winner, shares, excluded
      - timeline: list of {hour, p_hit, exit_ev, hold_ev, source} for each eligible hour
    """
    (
        pos_id,
        city,
        mdate,
        bucket,
        side,
        entry_price,
        actual_pnl,
        exit_strat,
        shares,
        cost_basis,
    ) = pos_row

    meta = {
        "id": pos_id,
        "city": city,
        "date": mdate,
        "bucket": bucket,
        "entry_price": entry_price,
        "actual_pnl": actual_pnl,
        "was_winner": actual_pnl > 0,
        "shares": shares,
        "cost_basis": cost_basis,
        "excluded": False,
        "timeline": [],
    }

    cfg = CITIES.get(city, {})
    tz_name = cfg.get("tz", "UTC")
    station = cfg.get("primary_station", "")
    is_c = cfg.get("temperature_unit", "fahrenheit") == "celsius"
    temp_col = "temp_c" if is_c else "temp_f"

    if not station:
        meta["excluded"] = True
        return meta

    bounds = parse_bucket_bounds(bucket, city)
    if bounds is None:
        meta["excluded"] = True
        return meta

    bucket_lo, bucket_hi = bounds

    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        meta["excluded"] = True
        return meta

    # Use the lowest possible guard_start so we collect ALL hours that
    # any floor_hour combo might need (FLOOR_HOURS starts at 10)
    earliest_guard_start = model.guard_start_hour(city)

    # Get station obs for this date
    obs_rows = conn_w.execute(
        f"""SELECT obs_time, {temp_col} as temp FROM station_obs_hourly
            WHERE station=? AND {temp_col} IS NOT NULL
            AND date(obs_time) BETWEEN date(?, '-1 day') AND date(?, '+1 day')
            ORDER BY obs_time""",
        (station, mdate, mdate),
    ).fetchall()

    if not obs_rows:
        meta["excluded"] = True
        return meta

    # Reconstruct running max hour by hour on market_date
    running_max = float("-inf")
    timeline = []

    for obs_time_str, temp in obs_rows:
        try:
            if "T" in str(obs_time_str):
                dt = datetime.fromisoformat(str(obs_time_str).replace("Z", "+00:00"))
            else:
                dt = datetime.strptime(str(obs_time_str), "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
            local_dt = dt.astimezone(tz)
            if local_dt.strftime("%Y-%m-%d") != mdate:
                continue

            local_hour = local_dt.hour
            running_max = max(running_max, temp)

            # Collect from earliest possible guard start
            if local_hour < earliest_guard_start:
                continue

            p_hit = model.p_bucket_hit(running_max, bucket_lo, bucket_hi, city, local_hour)

            # Get executable price at this hour
            bbo = _get_bbo_at_hour(conn_t, city, bucket, mdate, local_hour, tz)
            if bbo is None:
                bbo = _get_snapshot_at_hour(conn_mts, city, bucket, mdate, local_hour, tz)
            if bbo is None:
                continue  # No price data at this hour

            exit_ev, hold_ev = _compute_evs(p_hit, entry_price, bbo["yes_ask"], side)

            timeline.append(
                {
                    "hour": local_hour,
                    "p_hit": p_hit,
                    "exit_ev": exit_ev,
                    "hold_ev": hold_ev,
                    "source": bbo["source"],
                }
            )

        except Exception:
            continue

    meta["timeline"] = timeline
    return meta


def _evaluate_combo(cached_positions, p_hit_thresh, margin, floor_hour, min_entry):
    """Evaluate one parameter combo using pre-cached position timelines. Pure in-memory.

    Returns dict with: fires, tp, fp, net_delta, benefit, cost, bc_ratio,
    active_dates, active_positive, stability.
    """
    in_scope = []
    for pos in cached_positions:
        if pos["excluded"]:
            continue
        if pos["entry_price"] < min_entry:
            continue

        actual_pnl = pos["actual_pnl"]
        was_winner = pos["was_winner"]

        # Find first qualifying hour in timeline
        guard_fired = False
        guard_pnl = actual_pnl
        for t in pos["timeline"]:
            if t["hour"] < floor_hour:
                continue
            if t["p_hit"] < p_hit_thresh:
                continue
            if t["exit_ev"] <= t["hold_ev"] + margin:
                continue
            # Guard fires
            guard_fired = True
            shares = (
                pos["shares"]
                if pos["shares"]
                else pos["cost_basis"] / max(pos["entry_price"], 0.01)
            )
            guard_pnl = t["exit_ev"] * shares
            break

        in_scope.append(
            {
                "date": pos["date"],
                "actual_pnl": actual_pnl,
                "guard_pnl": guard_pnl,
                "guard_fired": guard_fired,
                "was_winner": was_winner,
            }
        )

    if not in_scope:
        return None

    fired = [r for r in in_scope if r["guard_fired"]]
    tp = [r for r in fired if not r["was_winner"]]  # fired on losers
    fp = [r for r in fired if r["was_winner"]]  # fired on winners

    hold_pnl = sum(r["actual_pnl"] for r in in_scope)
    guard_pnl = sum(r["guard_pnl"] for r in in_scope)
    net_delta = guard_pnl - hold_pnl

    # Benefit = losses saved (negative hold_pnl turned into guard_pnl)
    benefit = sum(r["guard_pnl"] - r["actual_pnl"] for r in tp)
    # Cost = gains forfeited (positive hold_pnl reduced by guard exit)
    cost = abs(sum(r["guard_pnl"] - r["actual_pnl"] for r in fp))
    bc_ratio = benefit / max(cost, 0.01)

    # Active-date stability
    by_date = defaultdict(lambda: {"hold": 0.0, "guard": 0.0, "fires": 0})
    for r in in_scope:
        by_date[r["date"]]["hold"] += r["actual_pnl"]
        by_date[r["date"]]["guard"] += r["guard_pnl"]
        if r["guard_fired"]:
            by_date[r["date"]]["fires"] += 1

    active = {d: v for d, v in by_date.items() if v["fires"] > 0}
    active_positive = sum(1 for v in active.values() if v["guard"] - v["hold"] > 0)
    stability = active_positive / max(len(active), 1) * 100

    return {
        "fires": len(fired),
        "tp": len(tp),
        "fp": len(fp),
        "net_delta": round(net_delta, 2),
        "benefit": round(benefit, 2),
        "cost": round(cost, 2),
        "bc_ratio": round(bc_ratio, 2),
        "hold_pnl": round(hold_pnl, 2),
        "guard_pnl": round(guard_pnl, 2),
        "active_dates": len(active),
        "active_positive": active_positive,
        "stability": round(stability, 1),
        "n_positions": len(in_scope),
    }


def _cache_timelines(positions, model, conn_w, conn_t, conn_mts, label=""):
    """Phase 1: Replay each position ONCE and cache full hourly timelines.

    Returns list of cached position dicts with metadata + timeline.
    """
    cached = []
    for i, pos in enumerate(positions, 1):
        tl = _collect_position_timeline(pos, model, conn_w, conn_t, conn_mts)
        cached.append(tl)
        if i % 100 == 0:
            log.info("  %s: cached %d/%d positions", label, i, len(positions))
    excluded = sum(1 for c in cached if c["excluded"])
    with_data = sum(1 for c in cached if not c["excluded"] and c["timeline"])
    log.info(
        "  %s: %d total, %d excluded, %d with timeline data",
        label,
        len(cached),
        excluded,
        with_data,
    )
    return cached


def run_param_sweep(
    positions,
    dates,
    model,
    conn_w,
    conn_t,
    conn_mts,
    output_dir: Path,
    cached_train=None,
    cached_test=None,
):
    """Section 1: Walk-forward parameter sweep.

    Train on dates[:8], test on dates[8:]. Report both.
    Phase 1 replays each position ONCE (DB-heavy), Phase 2 sweeps in-memory.

    If cached_train/cached_test are provided, skips Phase 1 caching.
    Returns (final_results, cached_train, cached_test) so callers can reuse.
    """
    train, test, train_dates, test_dates = split_walk_forward(positions, dates)
    log.info(
        "Walk-forward split: %d train (%s), %d test (%s)",
        len(train),
        f"{train_dates[0]}..{train_dates[-1]}",
        len(test),
        f"{test_dates[0]}..{test_dates[-1]}" if test_dates else "NONE",
    )

    if not test:
        log.warning("No test dates — walk-forward validation not possible")

    # Phase 1: Cache all position timelines ONCE (slow, DB-heavy)
    if cached_train is None:
        log.info("Phase 1: Caching position timelines...")
        cached_train = _cache_timelines(train, model, conn_w, conn_t, conn_mts, label="train")
    if cached_test is None:
        cached_test = (
            _cache_timelines(test, model, conn_w, conn_t, conn_mts, label="test") if test else []
        )

    # Phase 2: Sweep all combos in-memory (fast)
    coarse_results = []
    total_combos = len(P_HIT_THRESHOLDS) * len(MARGINS) * len(FLOOR_HOURS) * len(MIN_ENTRIES)
    log.info("Phase 2: Sweeping %d parameter combos in-memory on train block...", total_combos)

    for p_thresh in P_HIT_THRESHOLDS:
        for margin in MARGINS:
            for floor_h in FLOOR_HOURS:
                for min_ent in MIN_ENTRIES:
                    result_train = _evaluate_combo(
                        cached_train,
                        p_thresh,
                        margin,
                        floor_h,
                        min_ent,
                    )
                    if result_train is None:
                        continue
                    coarse_results.append(
                        {
                            "p_hit": p_thresh,
                            "margin": margin,
                            "floor_hour": floor_h,
                            "min_entry": min_ent,
                            "train": result_train,
                        }
                    )

    # Sort by train net_delta, take top 20 for test evaluation
    coarse_results.sort(key=lambda x: x["train"]["net_delta"], reverse=True)
    top_n = min(20, len(coarse_results))
    log.info("Top %d combos by train net_delta, evaluating on test block (in-memory)...", top_n)

    final_results = []
    for combo in coarse_results[:top_n]:
        if cached_test:
            result_test = _evaluate_combo(
                cached_test,
                combo["p_hit"],
                combo["margin"],
                combo["floor_hour"],
                combo["min_entry"],
            )
        else:
            result_test = None
        combo["test"] = result_test
        final_results.append(combo)

    # Also evaluate current params on both blocks (in-memory)
    current = _evaluate_combo(
        cached_train,
        0.30,
        0.030,
        15,
        0.60,
    )
    current_test = (
        _evaluate_combo(
            cached_test,
            0.30,
            0.030,
            15,
            0.60,
        )
        if cached_test
        else None
    )

    # Write report
    ts = datetime.now().strftime("%Y%m%d")
    report_path = output_dir / f"guard_param_sweep_{ts}.md"

    lines = [
        "# Guard Parameter Sweep — Walk-Forward Results\n",
        f"**Date**: {datetime.now(timezone.utc).isoformat()[:16]}Z\n",
        f"**Train**: {len(train)} positions, dates {train_dates[0]}..{train_dates[-1]}\n",
        f"**Test**: {len(test)} positions, dates {test_dates[0]}..{test_dates[-1]}\n"
        if test_dates
        else "**Test**: No test dates\n",
        f"**Total combos swept**: {total_combos}\n\n",
        "## Current Parameters (baseline)\n\n",
        "| Block | Fires | TP | FP | Net Delta | B/C | Stability |\n",
        "|-------|-------|----|----|-----------|-----|-----------|\n",
    ]
    if current:
        lines.append(
            f"| Train | {current['fires']} | {current['tp']} | {current['fp']} | "
            f"${current['net_delta']:+.2f} | {current['bc_ratio']:.2f} | {current['stability']:.0f}% |\n"
        )
    if current_test:
        lines.append(
            f"| Test | {current_test['fires']} | {current_test['tp']} | {current_test['fp']} | "
            f"${current_test['net_delta']:+.2f} | {current_test['bc_ratio']:.2f} | {current_test['stability']:.0f}% |\n"
        )

    lines.append(f"\n## Top {top_n} Combos by Train Net Delta\n\n")
    lines.append(
        "| # | p_hit | margin | floor | min_ent | Train Δ | Train Fires | "
        "Test Δ | Test Fires | Test B/C | Overfit? |\n"
    )
    lines.append(
        "|---|-------|--------|-------|---------|---------|-------------|"
        "--------|------------|----------|----------|\n"
    )

    for i, combo in enumerate(final_results, 1):
        t = combo["train"]
        te = combo.get("test")
        test_delta = f"${te['net_delta']:+.2f}" if te else "N/A"
        test_fires = str(te["fires"]) if te else "N/A"
        test_bc = f"{te['bc_ratio']:.2f}" if te else "N/A"
        overfit = ""
        if te and t["net_delta"] > 0 and te["net_delta"] < 0:
            overfit = "YES"
        elif te and t["net_delta"] > 0 and te["net_delta"] > 0:
            overfit = "no"
        lines.append(
            f"| {i} | {combo['p_hit']:.2f} | {combo['margin']:.3f} | "
            f"{combo['floor_hour']} | {combo['min_entry']:.2f} | "
            f"${t['net_delta']:+.2f} | {t['fires']} | "
            f"{test_delta} | {test_fires} | {test_bc} | {overfit} |\n"
        )

    # Diagnosis
    lines.append("\n## Diagnosis\n\n")
    any_positive_test = any(c.get("test") and c["test"]["net_delta"] > 0 for c in final_results)
    if any_positive_test:
        best_test = max(
            [c for c in final_results if c.get("test") and c["test"]["net_delta"] > 0],
            key=lambda c: c["test"]["net_delta"],
        )
        bt = best_test["test"]
        lines.append(
            f"**POSITIVE**: Best held-out combo (p_hit={best_test['p_hit']}, "
            f"margin={best_test['margin']}, floor={best_test['floor_hour']}, "
            f"min_ent={best_test['min_entry']}) achieves ${bt['net_delta']:+.2f} "
            f"on test block with {bt['fires']} fires, B/C={bt['bc_ratio']:.2f}.\n\n"
        )
        lines.append("Parameter recalibration may improve the guard.\n")
    else:
        lines.append(
            "**NEGATIVE**: No parameter combo achieves positive net delta on the held-out test block. "
            "The exceedance model's p_hit signal is fundamentally broken for this task. "
            "Recommend Approach C: fitted guard model.\n"
        )

    report_path.write_text("".join(lines))
    log.info("Parameter sweep report: %s", report_path)
    return final_results, cached_train, cached_test


# --- Section 2: XGB vs OLS Shadow Comparison ---


def _get_tier(entry_price: float) -> str:
    """Classify entry price into tier."""
    if entry_price < 0.10:
        return "lotto <10c"
    elif entry_price < 0.50:
        return "core 10-50c"
    elif entry_price < 0.70:
        return "mid 50-70c"
    elif entry_price < 0.85:
        return "expensive 70-85c"
    else:
        return "very_exp 85c+"


def _get_edge_bucket(edge: float) -> str:
    """Classify absolute edge into bucket."""
    ae = abs(edge)
    if ae < 0.03:
        return "<3%"
    elif ae < 0.05:
        return "3-5%"
    elif ae < 0.07:
        return "5-7%"
    elif ae < 0.10:
        return "7-10%"
    elif ae < 0.15:
        return "10-15%"
    else:
        return "15%+"


def _is_intl(city: str) -> bool:
    return CITIES.get(city, {}).get("temperature_unit", "fahrenheit") == "celsius"


def run_xgb_comparison(positions, xgb_signals, ols_signals, actuals, output_dir: Path):
    """Section 2: XGB vs OLS segmented shadow comparison on resolved NO positions."""
    # Build position records with matched signals
    records = []
    for pos in positions:
        pos_id, city, mdate, bucket, side, entry_price, pnl, exit_strat, shares, cost_basis = pos
        key = (city, mdate, bucket)

        xgb = xgb_signals.get(key)
        ols = ols_signals.get(key)
        actual = actuals.get((city, mdate))

        won = pnl > 0
        is_intl = _is_intl(city)
        tier = _get_tier(entry_price)
        region = "INTL" if is_intl else "US"

        rec = {
            "city": city,
            "date": mdate,
            "bucket": bucket,
            "entry_price": entry_price,
            "pnl": pnl,
            "won": won,
            "tier": tier,
            "region": region,
            "actual_temp": actual["temp"] if actual else None,
        }

        if xgb:
            rec["xgb_pmean"] = xgb["posterior_mean"]
            rec["xgb_prob"] = xgb["our_prob"]
            rec["xgb_edge"] = xgb["edge"]
        if ols:
            rec["ols_pmean"] = ols["posterior_mean"]
            rec["ols_prob"] = ols["our_prob"]
            rec["ols_edge"] = ols["edge"]

        records.append(rec)

    # Filter to records with both signals
    both = [
        r for r in records if "xgb_pmean" in r and "ols_pmean" in r and r["actual_temp"] is not None
    ]
    log.info(
        "XGB comparison: %d records with both signals + actuals (of %d total)",
        len(both),
        len(records),
    )

    if not both:
        log.warning("No records with both XGB and OLS signals — skipping comparison")
        return

    # Segment analysis
    segments = {
        "Overall": lambda r: True,
        "INTL": lambda r: r["region"] == "INTL",
        "US": lambda r: r["region"] == "US",
    }

    # Add tier segments
    for tier in ["lotto <10c", "core 10-50c", "mid 50-70c", "expensive 70-85c", "very_exp 85c+"]:
        segments[f"Tier: {tier}"] = lambda r, t=tier: r["tier"] == t

    # Add edge segments (using OLS edge)
    for eb in ["<3%", "3-5%", "5-7%", "7-10%", "10-15%", "15%+"]:
        segments[f"Edge: {eb}"] = lambda r, e=eb: (
            "ols_edge" in r and _get_edge_bucket(r["ols_edge"]) == e
        )

    ts = datetime.now().strftime("%Y%m%d")
    report_path = output_dir / f"xgb_vs_ols_segments_{ts}.md"

    lines = [
        "# XGB vs OLS Shadow Comparison — Segmented Results\n\n",
        f"**Date**: {datetime.now(timezone.utc).isoformat()[:16]}Z\n",
        f"**Records with both signals**: {len(both)}\n\n",
        "| Segment | N | OLS MAE | XGB MAE | MAE Δ | OLS WR | XGB WR | WR Δ | Agree% |\n",
        "|---------|---|---------|---------|-------|--------|--------|------|--------|\n",
    ]

    for seg_name, seg_filter in segments.items():
        seg_data = [r for r in both if seg_filter(r)]
        if not seg_data:
            continue

        n = len(seg_data)
        ols_mae = np.mean([abs(r["ols_pmean"] - r["actual_temp"]) for r in seg_data])
        xgb_mae = np.mean([abs(r["xgb_pmean"] - r["actual_temp"]) for r in seg_data])
        mae_delta = xgb_mae - ols_mae  # negative = XGB better

        ols_wr = np.mean([r["won"] for r in seg_data]) * 100
        # XGB WR: would XGB have called the same side?
        xgb_no_calls = [r for r in seg_data if r.get("xgb_edge", 0) < 0]  # XGB says NO
        xgb_wr = np.mean([r["won"] for r in xgb_no_calls]) * 100 if xgb_no_calls else 0

        # Agreement: both call NO
        agree = sum(1 for r in seg_data if r.get("xgb_edge", 0) < 0) / max(n, 1) * 100

        lines.append(
            f"| {seg_name} | {n} | {ols_mae:.2f} | {xgb_mae:.2f} | "
            f"{mae_delta:+.2f} | {ols_wr:.1f}% | {xgb_wr:.1f}% | "
            f"{xgb_wr - ols_wr:+.1f}% | {agree:.0f}% |\n"
        )

    # Per-city top/bottom
    city_deltas = defaultdict(list)
    for r in both:
        city_deltas[r["city"]].append(
            abs(r["xgb_pmean"] - r["actual_temp"]) - abs(r["ols_pmean"] - r["actual_temp"])
        )

    city_avg = {c: np.mean(v) for c, v in city_deltas.items() if len(v) >= 5}
    sorted_cities = sorted(city_avg.items(), key=lambda x: x[1])

    lines.append("\n## Top 10 Cities Where XGB Beats OLS (negative MAE delta)\n\n")
    lines.append("| City | N | XGB-OLS MAE Δ |\n|------|---|---------------|\n")
    for city, delta in sorted_cities[:10]:
        lines.append(f"| {city} | {len(city_deltas[city])} | {delta:+.2f} |\n")

    lines.append("\n## Bottom 10 Cities Where OLS Beats XGB\n\n")
    lines.append("| City | N | XGB-OLS MAE Δ |\n|------|---|---------------|\n")
    for city, delta in sorted_cities[-10:]:
        lines.append(f"| {city} | {len(city_deltas[city])} | {delta:+.2f} |\n")

    report_path.write_text("".join(lines))
    log.info("XGB comparison report: %s", report_path)


# --- Section 3: Composite Guard with XGB ---


def _evaluate_alpha_combo(
    cached_positions, xgb_signals, alpha, p_hit_thresh, margin, floor_hour, min_entry
):
    """Evaluate one α blend combo using pre-cached timelines + XGB signals. Pure in-memory.

    Blends p_hit = α * exceedance + (1-α) * xgb_bucket_prob at each hour,
    then applies the same guard logic as _evaluate_combo.
    """
    in_scope = []
    for pos in cached_positions:
        if pos["excluded"]:
            continue
        if pos["entry_price"] < min_entry:
            continue

        actual_pnl = pos["actual_pnl"]
        was_winner = pos["was_winner"]
        entry_price = pos["entry_price"]

        # Get XGB signal for blending
        key = (pos["city"], pos["date"], pos["bucket"])
        xgb = xgb_signals.get(key)

        guard_fired = False
        guard_pnl = actual_pnl
        for t in pos["timeline"]:
            if t["hour"] < floor_hour:
                continue

            exceedance_p = t["p_hit"]

            # Blend with XGB if available
            if xgb is not None and alpha < 1.0:
                xgb_p = xgb["our_prob"]
                blended_p = alpha * exceedance_p + (1 - alpha) * xgb_p
            else:
                blended_p = exceedance_p

            if blended_p < p_hit_thresh:
                continue

            # Recompute hold_ev with blended p_hit
            blended_hold_ev = (1.0 - blended_p) * (1.0 - entry_price) - blended_p * entry_price

            if t["exit_ev"] <= blended_hold_ev + margin:
                continue

            # Guard fires
            guard_fired = True
            shares = pos["shares"] if pos["shares"] else pos["cost_basis"] / max(entry_price, 0.01)
            guard_pnl = t["exit_ev"] * shares
            break

        in_scope.append(
            {
                "date": pos["date"],
                "actual_pnl": actual_pnl,
                "guard_pnl": guard_pnl,
                "guard_fired": guard_fired,
                "was_winner": was_winner,
            }
        )

    if not in_scope:
        return None

    fired = [r for r in in_scope if r["guard_fired"]]
    tp = [r for r in fired if not r["was_winner"]]
    fp = [r for r in fired if r["was_winner"]]

    hold_pnl = sum(r["actual_pnl"] for r in in_scope)
    guard_pnl_total = sum(r["guard_pnl"] for r in in_scope)
    net_delta = guard_pnl_total - hold_pnl

    benefit = sum(r["guard_pnl"] - r["actual_pnl"] for r in tp)
    cost = abs(sum(r["guard_pnl"] - r["actual_pnl"] for r in fp))
    bc_ratio = benefit / max(cost, 0.01)

    return {
        "fires": len(fired),
        "tp": len(tp),
        "fp": len(fp),
        "net_delta": round(net_delta, 2),
        "benefit": round(benefit, 2),
        "cost": round(cost, 2),
        "bc_ratio": round(bc_ratio, 2),
    }


def run_alpha_sweep(
    positions,
    dates,
    model,
    conn_w,
    conn_t,
    conn_mts,
    xgb_signals,
    best_params,
    output_dir: Path,
    cached_train=None,
    cached_test=None,
):
    """Section 3: Sweep α from 0.0 to 1.0 with walk-forward validation.

    Reuses cached timelines from Section 1 if provided. All α combos evaluated in-memory.
    """
    train, test, train_dates, test_dates = split_walk_forward(positions, dates)
    alphas = [round(i * 0.1, 1) for i in range(11)]  # 0.0 to 1.0

    p_hit_thresh = best_params.get("p_hit", 0.30)
    margin = best_params.get("margin", 0.030)
    floor_hour = best_params.get("floor_hour", 15)
    min_entry = best_params.get("min_entry", 0.60)

    # Reuse cached timelines from param sweep, or cache now
    if cached_train is None:
        log.info("Alpha sweep — caching position timelines...")
        cached_train = _cache_timelines(train, model, conn_w, conn_t, conn_mts, label="alpha-train")
    if cached_test is None:
        cached_test = (
            _cache_timelines(test, model, conn_w, conn_t, conn_mts, label="alpha-test")
            if test
            else []
        )

    ts = datetime.now().strftime("%Y%m%d")
    report_path = output_dir / f"guard_alpha_sweep_{ts}.md"

    lines = [
        "# Composite Guard α Sweep — Walk-Forward Results\n\n",
        f"**Date**: {datetime.now(timezone.utc).isoformat()[:16]}Z\n",
        f"**Base params**: p_hit={p_hit_thresh}, margin={margin}, floor={floor_hour}, min_entry={min_entry}\n",
        f"**Train**: {len(train)} positions ({train_dates[0]}..{train_dates[-1]})\n",
        f"**Test**: {len(test)} positions ({test_dates[0]}..{test_dates[-1]})\n"
        if test_dates
        else "",
        "\nα=1.0 → exceedance only (current), α=0.0 → XGB only\n\n",
        "| α | Train Fires | Train Δ | Train B/C | Test Fires | Test Δ | Test B/C |\n",
        "|---|-------------|---------|-----------|------------|--------|----------|\n",
    ]

    # Phase 2: Sweep all α combos in-memory
    for alpha in alphas:
        train_result = _evaluate_alpha_combo(
            cached_train, xgb_signals, alpha, p_hit_thresh, margin, floor_hour, min_entry
        )

        train_fired_str = str(train_result["fires"]) if train_result else "0"
        train_delta_str = f"${train_result['net_delta']:+.2f}" if train_result else "$0.00"
        train_bc_str = f"{train_result['bc_ratio']:.2f}" if train_result else "0.00"

        test_delta_str = "N/A"
        test_fires_str = "N/A"
        test_bc_str = "N/A"
        if cached_test:
            test_result = _evaluate_alpha_combo(
                cached_test, xgb_signals, alpha, p_hit_thresh, margin, floor_hour, min_entry
            )
            if test_result:
                test_delta_str = f"${test_result['net_delta']:+.2f}"
                test_fires_str = str(test_result["fires"])
                test_bc_str = f"{test_result['bc_ratio']:.2f}"

        lines.append(
            f"| {alpha:.1f} | {train_fired_str} | {train_delta_str} | "
            f"{train_bc_str} | {test_fires_str} | {test_delta_str} | {test_bc_str} |\n"
        )

    # Recommendation
    lines.append("\n## Recommendation\n\n")
    lines.append(
        "If test net delta is positive at any α < 1.0, XGB improves the guard. "
        "If α=1.0 (exceedance-only) is best on test, XGB does not help.\n"
    )

    report_path.write_text("".join(lines))
    log.info("Alpha sweep report: %s", report_path)


# --- Main ---


def main():
    parser = argparse.ArgumentParser(description="Guard Parameter Optimization + XGB Comparison")
    parser.add_argument("--epoch", default=DEFAULT_EPOCH, help="Epoch date (default: 2026-04-07)")
    parser.add_argument("--output", default="reports", help="Output directory (default: reports/)")
    args = parser.parse_args()

    output_dir = Path(args.output)
    output_dir.mkdir(exist_ok=True)

    log.info("=== Guard Optimization Analysis ===")
    log.info("Epoch: %s, Output: %s", args.epoch, output_dir)

    # Open DB connections
    conn_t = get_conn("trading")
    conn_w = get_conn("weather")
    conn_mts = get_conn("market")

    # Load data
    model = ExceedanceModel.from_db()
    positions = load_positions(args.epoch, conn_t)
    dates = get_sorted_dates(positions)
    xgb_signals = load_xgb_signals(args.epoch, conn_t)
    ols_signals = load_ols_signals(args.epoch, conn_t)
    actuals = load_actuals(conn_w)

    if not positions:
        log.error("No positions found — nothing to analyze")
        return

    log.info("Dates: %s", dates)

    # Section 1: Parameter sweep (caches timelines for reuse in Section 3)
    log.info("\n--- Section 1: Parameter Sweep (Walk-Forward) ---")
    sweep_results, cached_train, cached_test = run_param_sweep(
        positions, dates, model, conn_w, conn_t, conn_mts, output_dir
    )

    # Section 2: XGB vs OLS comparison
    log.info("\n--- Section 2: XGB vs OLS Shadow Comparison ---")
    run_xgb_comparison(positions, xgb_signals, ols_signals, actuals, output_dir)

    # Section 3: Composite α sweep (reuses cached timelines from Section 1)
    log.info("\n--- Section 3: Composite Guard α Sweep ---")
    # Use best train params from Section 1, or current if sweep found nothing
    if sweep_results and sweep_results[0]["train"]["net_delta"] > 0:
        best = sweep_results[0]
        best_params = {
            "p_hit": best["p_hit"],
            "margin": best["margin"],
            "floor_hour": best["floor_hour"],
            "min_entry": best["min_entry"],
        }
        log.info("Using best train params: %s", best_params)
    else:
        best_params = {"p_hit": 0.30, "margin": 0.030, "floor_hour": 15, "min_entry": 0.60}
        log.info("No positive train combo — using current params for α sweep")

    run_alpha_sweep(
        positions,
        dates,
        model,
        conn_w,
        conn_t,
        conn_mts,
        xgb_signals,
        best_params,
        output_dir,
        cached_train=cached_train,
        cached_test=cached_test,
    )

    # Cleanup
    conn_t.close()
    conn_w.close()
    conn_mts.close()

    log.info("\n=== Analysis Complete ===")
    log.info("Reports written to %s/", output_dir)


if __name__ == "__main__":
    main()
