"""Model running-max false positives from historical replay data.

Builds trigger-level observations for NO running-max exits using the same market
snapshot and station observation replay used by scripts.sim_exit_strategies.

For each triggered state, the script measures:
  - false-positive rate: exit hurts versus hold-to-binary
  - dollar cost of false positives
  - dollar benefit of saved losers
  - a first-pass out-of-sample classifier for false-positive risk
  - a first-pass out-of-sample regressor for exit-vs-hold dollar delta

Usage:
    python -m scripts.model_running_max_false_positive --source v2
    python -m scripts.model_running_max_false_positive --source both
    python -m scripts.model_running_max_false_positive --source v2 --post-epoch-only
"""

from __future__ import annotations

import argparse
import logging
from zoneinfo import ZoneInfo

import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import (
    brier_score_loss,
    mean_absolute_error,
    r2_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupKFold, cross_val_predict
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

import config
from models.signals import parse_bucket_boundaries
from scripts.sim_exit_strategies import (
    EXIT_SLIPPAGE,
    load_price_path,
    load_station_obs,
    run_simulation,
    sim_hold,
)
from scripts.sim_policy_matrix import DRY_EPOCH_DATE, load_v1_positions, load_v2_positions
from utils import parse_short_bucket

log = logging.getLogger(__name__)

PARTIAL_MARGIN = 2.0
PARTIAL_EXIT_FRACTION = 0.50

CATEGORICAL_FEATURES = [
    "source",
    "region",
    "lead",
    "tier",
    "trigger_stage",
]

NUMERIC_FEATURES = [
    "entry_price",
    "cost_basis",
    "abs_edge",
    "lead_hours",
    "local_hour",
    "obs_local_hour",
    "hours_since_entry",
    "distance_to_lo",
    "distance_to_hi",
    "bucket_width",
    "current_no_price",
    "current_mtm_pnl",
]


def _parse_ts(ts: str):
    from datetime import datetime, timezone

    if not ts:
        return datetime.min.replace(tzinfo=timezone.utc)
    ts = ts.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _load_positions(source: str, post_epoch_only: bool) -> list[dict]:
    positions: list[dict] = []
    if source in {"v1", "both"}:
        positions.extend(load_v1_positions())
    if source in {"v2", "both"}:
        positions.extend(load_v2_positions())

    positions = [p for p in positions if p.get("side") == "NO"]
    if post_epoch_only:
        positions = [p for p in positions if (p.get("market_date") or "") >= DRY_EPOCH_DATE]
    return positions


def _region_label(city: str) -> str:
    city_cfg = config.CITIES.get(city, {})
    unit = city_cfg.get("temperature_unit", "fahrenheit")
    return "INTL" if unit == "celsius" else "US"


def _lead_label(lead_hours: float | int | None) -> str:
    lead = lead_hours or 0
    if lead < 12:
        return "D-0"
    if lead < 36:
        return "D-1"
    return "D-2"


def _tier_label(entry_price: float | None) -> str:
    entry = entry_price or 0.0
    if entry < 0.30:
        return "NO_cheap"
    if entry < 0.60:
        return "NO_mid"
    if entry < 0.85:
        return "NO_expensive"
    return "NO_very_exp"


def _bucket_bounds(bucket: str) -> tuple[float, float]:
    lo, hi = parse_bucket_boundaries(bucket, None)
    if lo == 0 and hi == 0:
        lo, hi = parse_short_bucket(bucket)
    return float(lo), float(hi)


def _obs_local_hour(city: str, obs_ts: str) -> int | None:
    city_cfg = config.CITIES.get(city, {})
    tz_str = city_cfg.get("tz")
    if not tz_str:
        return None
    try:
        return _parse_ts(obs_ts).astimezone(ZoneInfo(tz_str)).hour
    except (LookupError, TypeError, ValueError):
        return None


def _build_price_series(price_path: list[tuple[str, float]]) -> list[tuple[object, float]]:
    series = []
    for ts, yes_price in price_path:
        if yes_price is None:
            continue
        series.append((_parse_ts(ts), float(yes_price)))
    return series


def _build_event_rows(positions: list[dict]) -> tuple[pd.DataFrame, dict]:
    rows: list[dict] = []
    skipped = {"no_price_path": 0, "no_obs": 0, "bad_bucket": 0, "unresolved": 0}
    price_cache: dict[tuple[str, str, str], list[tuple[str, float]]] = {}
    obs_cache: dict[tuple[str, str], list[tuple[str, float]]] = {}

    for pos in positions:
        city = pos["city"]
        market_date = pos["market_date"]
        bucket = pos["bucket"]
        price_key = (city, market_date, bucket)
        if price_key not in price_cache:
            price_cache[price_key] = load_price_path(city, market_date, bucket)
        price_path = price_cache[price_key]
        if not price_path:
            skipped["no_price_path"] += 1
            continue

        obs_key = (city, market_date)
        if obs_key not in obs_cache:
            obs_cache[obs_key] = load_station_obs(city, market_date)
        obs_data = obs_cache[obs_key]
        if not obs_data:
            skipped["no_obs"] += 1
            continue

        lo, hi = _bucket_bounds(bucket)
        if lo == 0 and hi == 0:
            skipped["bad_bucket"] += 1
            continue

        shares = pos.get("shares") or 0.0
        entry = pos.get("entry_price") or 0.0
        if shares <= 0 or entry <= 0:
            skipped["unresolved"] += 1
            continue

        hold_row = sim_hold(pos, price_path)
        if hold_row.get("pnl") is None:
            skipped["unresolved"] += 1
            continue

        hold_pnl = float(hold_row["pnl"])
        hold_per_share = hold_pnl / shares
        entry_dt = _parse_ts(pos.get("created_at") or "")
        price_series = _build_price_series(price_path)
        if not price_series:
            skipped["no_price_path"] += 1
            continue

        running_max = float("-inf")
        last_yes = None
        price_index = 0
        partial_state: dict | None = None

        for obs_ts, temp in obs_data:
            obs_dt = _parse_ts(obs_ts)
            if obs_dt < entry_dt:
                continue

            while price_index < len(price_series) and price_series[price_index][0] <= obs_dt:
                last_yes = price_series[price_index][1]
                price_index += 1

            if last_yes is None:
                continue

            running_max = max(running_max, float(temp))
            current_no_price = 1.0 - float(last_yes)
            exit_value = current_no_price * (1.0 - EXIT_SLIPPAGE)
            current_mtm_pnl = (current_no_price - entry) * shares
            base = {
                "source": pos.get("source", "v2"),
                "market_date": market_date,
                "group_id": f"{pos.get('source', 'v2')}:{market_date}",
                "city": city,
                "region": _region_label(city),
                "lead": _lead_label(pos.get("lead_hours")),
                "lead_hours": pos.get("lead_hours") or 0,
                "tier": _tier_label(entry),
                "entry_price": entry,
                "cost_basis": pos.get("cost_basis") or (shares * entry),
                "abs_edge": abs(pos.get("edge") or 0.0),
                "local_hour": pos.get("local_hour"),
                "obs_local_hour": _obs_local_hour(city, obs_ts),
                "hours_since_entry": (obs_dt - entry_dt).total_seconds() / 3600.0,
                "distance_to_lo": lo - running_max,
                "distance_to_hi": hi - running_max,
                "bucket_width": hi - lo,
                "current_no_price": current_no_price,
                "current_mtm_pnl": current_mtm_pnl,
                "hold_pnl": hold_pnl,
                "hold_win": int(hold_pnl > 0),
            }

            if partial_state is None and running_max > lo - PARTIAL_MARGIN:
                sold_shares = shares * PARTIAL_EXIT_FRACTION
                remaining_shares = shares - sold_shares
                partial_policy_pnl = ((exit_value - entry) * sold_shares) + (
                    hold_per_share * remaining_shares
                )
                partial_delta = partial_policy_pnl - hold_pnl
                rows.append(
                    {
                        **base,
                        "trigger_stage": "partial",
                        "event_ts": obs_ts,
                        "event_temp": float(temp),
                        "policy_pnl": partial_policy_pnl,
                        "delta_vs_hold": partial_delta,
                        "false_positive": int(partial_delta < 0),
                        "beneficial_exit": int(partial_delta > 0),
                    }
                )
                partial_state = {
                    "ts": obs_dt,
                    "sold_shares": sold_shares,
                    "remaining_shares": remaining_shares,
                    "partial_exit_value": exit_value,
                    "partial_policy_pnl": partial_policy_pnl,
                }

            if partial_state is not None and running_max >= lo:
                remaining_shares = partial_state["remaining_shares"]
                remaining_exit_pnl = (exit_value - entry) * remaining_shares
                remaining_hold_pnl = hold_per_share * remaining_shares
                remaining_delta = remaining_exit_pnl - remaining_hold_pnl
                full_policy_pnl = (
                    (partial_state["partial_exit_value"] - entry) * partial_state["sold_shares"]
                ) + remaining_exit_pnl
                rows.append(
                    {
                        **base,
                        "trigger_stage": "full",
                        "event_ts": obs_ts,
                        "event_temp": float(temp),
                        "time_since_partial_h": (obs_dt - partial_state["ts"]).total_seconds()
                        / 3600.0,
                        "policy_pnl": full_policy_pnl,
                        "delta_vs_hold": remaining_delta,
                        "false_positive": int(remaining_delta < 0),
                        "beneficial_exit": int(remaining_delta > 0),
                    }
                )
                break

    return pd.DataFrame(rows), skipped


def _policy_summary(positions: list[dict]) -> dict:
    replay = run_simulation(positions, strategies=["hold", "C"], verbose=False)
    hold_rows = {row["pos_id"]: row for row in replay.get("hold", [])}
    guard_rows = {row["pos_id"]: row for row in replay.get("running_max", [])}

    reduced_profitable = 0
    reduced_profitable_delta = 0.0
    improved_unprofitable = 0
    improved_unprofitable_delta = 0.0
    triggered = 0
    total_delta = 0.0

    for pos_id, hold in hold_rows.items():
        guarded = guard_rows.get(pos_id)
        if guarded is None:
            continue
        if guarded.get("exit_time") is not None:
            triggered += 1
        delta = float(guarded["pnl"] or 0.0) - float(hold["pnl"] or 0.0)
        total_delta += delta
        if (hold["pnl"] or 0.0) > 0 and delta < 0:
            reduced_profitable += 1
            reduced_profitable_delta += delta
        if (hold["pnl"] or 0.0) < 0 and delta > 0:
            improved_unprofitable += 1
            improved_unprofitable_delta += delta

    return {
        "n": len(hold_rows),
        "triggered": triggered,
        "reduced_profitable": reduced_profitable,
        "reduced_profitable_delta": reduced_profitable_delta,
        "improved_unprofitable": improved_unprofitable,
        "improved_unprofitable_delta": improved_unprofitable_delta,
        "net_delta": total_delta,
    }


def _event_summary(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()

    grouped = df.groupby("trigger_stage", dropna=False)
    rows = []
    for stage, group in grouped:
        fp_cost = (-group.loc[group["delta_vs_hold"] < 0, "delta_vs_hold"]).mean()
        tp_gain = group.loc[group["delta_vs_hold"] > 0, "delta_vs_hold"].mean()
        rows.append(
            {
                "stage": stage,
                "n": len(group),
                "dates": group["market_date"].nunique(),
                "false_positive_rate": group["false_positive"].mean(),
                "hold_win_rate": group["hold_win"].mean(),
                "avg_fp_cost": fp_cost if pd.notna(fp_cost) else 0.0,
                "avg_saved_loss": tp_gain if pd.notna(tp_gain) else 0.0,
                "avg_delta": group["delta_vs_hold"].mean(),
                "total_delta": group["delta_vs_hold"].sum(),
            }
        )
    return pd.DataFrame(rows)


def _make_preprocessor() -> ColumnTransformer:
    return ColumnTransformer(
        transformers=[
            (
                "categorical",
                Pipeline(
                    [
                        ("imputer", SimpleImputer(strategy="most_frequent")),
                        (
                            "onehot",
                            OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                        ),
                    ]
                ),
                CATEGORICAL_FEATURES,
            ),
            (
                "numeric",
                Pipeline(
                    [
                        ("imputer", SimpleImputer(strategy="median")),
                        ("scaler", StandardScaler()),
                    ]
                ),
                NUMERIC_FEATURES,
            ),
        ]
    )


def _fit_stage_models(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    metrics: list[dict] = []
    tables: dict[str, pd.DataFrame] = {}

    if df.empty:
        return pd.DataFrame(), tables

    for stage in ["partial", "full"]:
        stage_df = df[df["trigger_stage"] == stage].copy()
        if len(stage_df) < 25 or stage_df["false_positive"].nunique() < 2:
            continue

        groups = stage_df["group_id"]
        n_groups = groups.nunique()
        if n_groups < 3:
            continue

        splitter = GroupKFold(n_splits=min(5, n_groups))
        X = stage_df[CATEGORICAL_FEATURES + NUMERIC_FEATURES]
        y_fp = stage_df["false_positive"]
        y_delta = stage_df["delta_vs_hold"]

        classifier = Pipeline(
            [
                ("pre", _make_preprocessor()),
                ("model", LogisticRegression(max_iter=2000, C=0.5)),
            ]
        )
        fp_prob = cross_val_predict(
            classifier,
            X,
            y_fp,
            groups=groups,
            cv=splitter,
            method="predict_proba",
        )[:, 1]

        regressor = Pipeline(
            [
                ("pre", _make_preprocessor()),
                ("model", Ridge(alpha=1.0)),
            ]
        )
        delta_pred = cross_val_predict(
            regressor,
            X,
            y_delta,
            groups=groups,
            cv=splitter,
            method="predict",
        )

        metrics.append(
            {
                "stage": stage,
                "n": len(stage_df),
                "dates": n_groups,
                "auc": roc_auc_score(y_fp, fp_prob),
                "brier": brier_score_loss(y_fp, fp_prob),
                "delta_mae": mean_absolute_error(y_delta, delta_pred),
                "delta_r2": r2_score(y_delta, delta_pred),
            }
        )

        stage_df = stage_df.assign(fp_prob_oos=fp_prob, delta_pred_oos=delta_pred)
        tables[stage] = stage_df

    return pd.DataFrame(metrics), tables


def _coefficient_table(df: pd.DataFrame, stage: str) -> pd.DataFrame:
    stage_df = df[df["trigger_stage"] == stage].copy()
    if len(stage_df) < 25 or stage_df["false_positive"].nunique() < 2:
        return pd.DataFrame()

    X = stage_df[CATEGORICAL_FEATURES + NUMERIC_FEATURES]
    y = stage_df["false_positive"]
    model = Pipeline(
        [
            ("pre", _make_preprocessor()),
            ("model", LogisticRegression(max_iter=2000, C=0.5)),
        ]
    )
    model.fit(X, y)
    feature_names = model.named_steps["pre"].get_feature_names_out()
    coefs = model.named_steps["model"].coef_[0]
    coef_df = pd.DataFrame({"feature": feature_names, "coef": coefs})
    coef_df["abs_coef"] = coef_df["coef"].abs()
    return coef_df.sort_values("abs_coef", ascending=False).head(10)


def _print_policy_summary(title: str, stats: dict):
    print(f"\n{title}")
    print(
        "  N={n} triggered={triggered} reduced_profitable={reduced_profitable} "
        "reduced_profitable_delta=${reduced_profitable_delta:.2f} "
        "improved_unprofitable={improved_unprofitable} "
        "improved_unprofitable_delta=${improved_unprofitable_delta:.2f} "
        "net_delta=${net_delta:.2f}".format(**stats)
    )


def _print_event_summary(df: pd.DataFrame):
    summary = _event_summary(df)
    if summary.empty:
        print("\nNo trigger events available for modeling.")
        return

    print("\nTRIGGER EVENT SUMMARY")
    print(
        f"{'Stage':<10} {'N':>6} {'Dates':>6} {'FP':>8} {'HoldWin':>9} {'AvgFPCost':>12} {'AvgSave':>10} {'AvgDelta':>10} {'TotalDelta':>12}"
    )
    print("-" * 96)
    for row in summary.itertuples(index=False):
        print(
            f"{row.stage:<10} {row.n:>6d} {row.dates:>6d} {row.false_positive_rate * 100:>7.1f}% "
            f"{row.hold_win_rate * 100:>8.1f}% ${row.avg_fp_cost:>11.2f} ${row.avg_saved_loss:>9.2f} "
            f"${row.avg_delta:>9.2f} ${row.total_delta:>11.2f}"
        )


def _print_model_metrics(metrics_df: pd.DataFrame):
    if metrics_df.empty:
        print("\nNot enough grouped trigger data to fit an out-of-sample model.")
        return

    print("\nOUT-OF-SAMPLE MODEL METRICS")
    print(
        f"{'Stage':<10} {'N':>6} {'Dates':>6} {'AUC':>7} {'Brier':>8} {'DeltaMAE':>10} {'DeltaR2':>9}"
    )
    print("-" * 64)
    for row in metrics_df.itertuples(index=False):
        print(
            f"{row.stage:<10} {row.n:>6d} {row.dates:>6d} {row.auc:>6.3f} {row.brier:>8.3f} {row.delta_mae:>10.2f} {row.delta_r2:>9.3f}"
        )


def _print_probability_bins(stage: str, stage_df: pd.DataFrame):
    if stage_df.empty or "fp_prob_oos" not in stage_df:
        return

    bins = pd.cut(
        stage_df["fp_prob_oos"],
        bins=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
        include_lowest=True,
    )
    grouped = (
        stage_df.assign(prob_bin=bins)
        .groupby("prob_bin", observed=False)
        .agg(
            n=("false_positive", "size"),
            fp_rate=("false_positive", "mean"),
            avg_delta=("delta_vs_hold", "mean"),
        )
        .reset_index()
    )

    print(f"\n{stage.upper()} FP PROBABILITY BINS")
    print(f"{'Bin':<16} {'N':>6} {'RealizedFP':>11} {'AvgDelta':>10}")
    print("-" * 48)
    for row in grouped.itertuples(index=False):
        print(
            f"{str(row.prob_bin):<16} {row.n:>6d} {row.fp_rate * 100:>10.1f}% ${row.avg_delta:>9.2f}"
        )


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    parser = argparse.ArgumentParser(
        description="Model running-max false positives from replay data"
    )
    parser.add_argument("--source", choices=["v1", "v2", "both"], default="v2")
    parser.add_argument("--post-epoch-only", action="store_true")
    parser.add_argument("--csv-out", type=str, help="Optional path to save the trigger dataset")
    args = parser.parse_args()

    positions = _load_positions(args.source, args.post_epoch_only)
    print(
        f"Loaded {len(positions)} NO positions for source={args.source}"
        + (f" (market_date >= {DRY_EPOCH_DATE})" if args.post_epoch_only else "")
    )
    if not positions:
        print("No positions available.")
        return

    policy = _policy_summary(positions)
    _print_policy_summary("RUNNING-MAX POLICY SUMMARY", policy)

    events_df, skipped = _build_event_rows(positions)
    print("\nSkipped positions: " + ", ".join(f"{key}={value}" for key, value in skipped.items()))
    print(f"Built {len(events_df)} trigger events")
    _print_event_summary(events_df)

    metrics_df, modeled_tables = _fit_stage_models(events_df)
    _print_model_metrics(metrics_df)

    for stage in ["partial", "full"]:
        stage_df = modeled_tables.get(stage)
        if stage_df is not None and not stage_df.empty:
            _print_probability_bins(stage, stage_df)
            coef_df = _coefficient_table(events_df, stage)
            if not coef_df.empty:
                print(f"\n{stage.upper()} TOP FP RISK FEATURES")
                for row in coef_df.itertuples(index=False):
                    direction = "up" if row.coef > 0 else "down"
                    print(f"  {row.feature}: {direction} ({row.coef:+.3f})")

    if args.csv_out:
        events_df.to_csv(args.csv_out, index=False)
        print(f"\nSaved trigger dataset to {args.csv_out}")


if __name__ == "__main__":
    main()
