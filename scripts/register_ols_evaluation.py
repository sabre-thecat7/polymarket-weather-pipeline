"""Record OLS/Ridge baseline signal evaluation slices in the lineage registry."""

from __future__ import annotations

import argparse
import sys

from db_router import get_conn
from v2.config import DRY_EPOCH_DATE
from v2.model_lineage_evaluation import record_ols_baseline_signal_evaluation


def _parse_leads(raw: str | None) -> list[int] | None:
    if raw is None or raw.strip() == "":
        return None
    leads = []
    for part in raw.split(","):
        value = part.strip()
        if value:
            leads.append(int(value))
    return leads


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write evaluation metadata. Defaults to dry-run with no DB writes.",
    )
    parser.add_argument("--min-market-date", default=DRY_EPOCH_DATE)
    parser.add_argument("--max-market-date")
    parser.add_argument(
        "--lead-hours",
        help="Optional comma-separated lead hours to include, e.g. 0,24,48.",
    )
    parser.add_argument("--evaluation-run-id")
    args = parser.parse_args(argv)

    trading_conn = get_conn("trading")
    weather_conn = get_conn("weather")
    try:
        result = record_ols_baseline_signal_evaluation(
            trading_conn,
            weather_conn,
            min_market_date=args.min_market_date,
            max_market_date=args.max_market_date,
            allowed_lead_hours=_parse_leads(args.lead_hours),
            dry_run=not args.apply,
            evaluation_run_id=args.evaluation_run_id,
            notes="OLS/Ridge baseline_v1 same-key signal simulation ledger",
        )
    finally:
        trading_conn.close()
        weather_conn.close()

    mode = "DRY RUN" if result.dry_run else "APPLY"
    print(f"OLS/Ridge baseline evaluation ledger: {mode}")
    print(f"Evaluation run:        {result.evaluation_run_id}")
    print(f"Score window:          {result.score_start_date} -> {result.score_end_date}")
    print(f"Signal rows:           {result.total_signal_rows}")
    print(f"Deduped signal keys:   {result.deduped_signal_keys}")
    print(f"Scored signal keys:    {result.scored_signal_keys}")
    print(f"Missing actual keys:   {result.missing_actual_keys}")
    print(f"Missing model keys:    {result.missing_model_version_keys}")
    print(f"Planned slices:        {result.planned_slice_count}")
    print(f"Registered slices:     {result.registered_slice_count}")

    return 1 if result.missing_model_version_keys else 0


if __name__ == "__main__":
    sys.exit(main())
