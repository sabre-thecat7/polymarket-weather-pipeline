"""Capture baseline model bias/MAE metrics for seasonal correction validation.

Runs walk-forward OLS backtest across all cities with WU actuals, saves
per-city per-lead per-date metrics to data/bias_baseline.csv.

This is the "before" snapshot — no model changes, just measurement.

Usage:
    python -m scripts.bias_baseline
    python -m scripts.bias_baseline --city NYC
"""

import csv
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from scripts.backtester import run_backtest  # noqa: E402

ALL_CITIES = list(config.CITIES.keys())
OUTPUT_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "bias_baseline.csv")

CSV_FIELDS = [
    "city",
    "date",
    "lead_hours",
    "actual",
    "posterior_mean",
    "error",
    "abs_error",
    "bias_correction",
    "hit",
    "top_bucket",
    "actual_bucket",
    "model_prob_actual",
    "posterior_std",
    "ensemble_spread",
    "sigma_scaling",
]


def capture_baseline(target_cities: list[str] | None = None):
    """Run walk-forward backtest and save flat metrics to CSV."""
    run_cities = target_cities or ALL_CITIES
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)

    all_rows = []
    for city in sorted(run_cities):
        print(f"[baseline] {city}...")
        try:
            results = run_backtest(
                city=city,
                walk_forward=True,
                use_wu=True,
                model_type="bayesian",
            )
        except Exception:  # noqa: BLE001
            print(f"  SKIP {city}")
            continue

        for r in results:
            all_rows.append({f: r.get(f) for f in CSV_FIELDS})

        _print_city_summary(results)

    # Write CSV
    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(all_rows)

    print(f"\nSaved {len(all_rows)} rows to {OUTPUT_PATH}")

    if all_rows:
        _print_summary(all_rows)


def _print_city_summary(results: list[dict]):
    """Print per-city summary line."""
    if not results:
        return
    errors = [r["error"] for r in results]
    mae = sum(abs(e) for e in errors) / len(errors)
    bias = sum(errors) / len(errors)
    hits = sum(1 for r in results if r["hit"])
    hr = hits / len(results) * 100
    mar_errs = [r["error"] for r in results if r["date"] >= "2026-03-01"]
    mar_bias = sum(mar_errs) / len(mar_errs) if mar_errs else 0
    print(
        f"  {len(results)} samples | MAE={mae:.2f} | "
        f"bias={bias:+.2f} | March bias={mar_bias:+.2f} | HR={hr:.0f}%"
    )


def _print_summary(rows: list[dict]):
    """Print aggregate summary statistics."""
    print("\n=== BASELINE SUMMARY ===")

    errors = [r["error"] for r in rows if r["error"] is not None]
    if not errors:
        print("No valid errors found.")
        return
    mae = sum(abs(e) for e in errors) / len(errors)
    bias = sum(errors) / len(errors)
    hits = sum(1 for r in rows if r["hit"])
    hr = hits / len(rows) * 100

    print(f"Overall: {len(rows)} samples | MAE={mae:.2f} | bias={bias:+.2f} | HR={hr:.0f}%")

    _print_march_summary(rows)
    _print_lead_summary(rows)
    _print_worst_cities(rows)


def _print_march_summary(rows: list[dict]):
    """March-only spring transition metrics."""
    mar = [r for r in rows if r["date"] >= "2026-03-01"]
    if not mar:
        return
    mar_errors = [r["error"] for r in mar if r["error"] is not None]
    if not mar_errors:
        return
    mar_mae = sum(abs(e) for e in mar_errors) / len(mar_errors)
    mar_bias = sum(mar_errors) / len(mar_errors)
    mar_hits = sum(1 for r in mar if r["hit"])
    mar_hr = mar_hits / len(mar) * 100
    print(
        f"March:   {len(mar)} samples | MAE={mar_mae:.2f} | bias={mar_bias:+.2f} | HR={mar_hr:.0f}%"
    )


def _print_lead_summary(rows: list[dict]):
    """Per-lead breakdown."""
    print("\nBy lead:")
    for lh in [0, 24, 48, 72]:
        lead_rows = [r for r in rows if r["lead_hours"] == lh]
        if not lead_rows:
            continue
        le = [r["error"] for r in lead_rows if r["error"] is not None]
        if not le:
            continue
        lmae = sum(abs(e) for e in le) / len(le)
        lbias = sum(le) / len(le)
        lhits = sum(1 for r in lead_rows if r["hit"])
        lhr = lhits / len(lead_rows) * 100
        print(
            f"  D-{lh // 24}: {len(lead_rows)} samples | "
            f"MAE={lmae:.2f} | bias={lbias:+.2f} | HR={lhr:.0f}%"
        )


def _print_worst_cities(rows: list[dict]):
    """Top 10 worst bias cities in March."""
    mar = [r for r in rows if r["date"] >= "2026-03-01"]
    if not mar:
        return
    city_bias = defaultdict(list)
    for r in mar:
        if r["error"] is not None:
            city_bias[r["city"]].append(r["error"])
    print("\nWorst March bias (model too cold = negative error, top 10):")
    ranked = sorted(city_bias.items(), key=lambda x: sum(x[1]) / len(x[1]))
    for city, errs in ranked[:10]:
        cb = sum(errs) / len(errs)
        print(f"  {city:14s} | bias={cb:+.2f} | n={len(errs)}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--city", help="Single city to run")
    args = parser.parse_args()

    cli_cities = [args.city] if args.city else None
    capture_baseline(cli_cities)
