"""Register the current OLS/Ridge serving baseline in the lineage registry."""

from __future__ import annotations

import argparse
import sys

import config
from db_router import get_conn
from v2.model_lineage_baseline import snapshot_ols_ridge_baseline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write lineage metadata. Defaults to dry-run with no DB writes.",
    )
    parser.add_argument(
        "--active-from",
        help="Optional active_from date for registered city entity profiles.",
    )
    args = parser.parse_args(argv)

    conn = get_conn("trading")
    try:
        result = snapshot_ols_ridge_baseline(
            conn,
            city_configs=config.CITIES,
            dry_run=not args.apply,
            active_from=args.active_from,
        )
    finally:
        conn.close()

    mode = "DRY RUN" if result.dry_run else "APPLY"
    print(f"OLS/Ridge baseline snapshot: {mode}")
    print(f"Serving rows: {result.total_serving_rows}")
    print(f"Planned:      {result.planned_count}")
    print(f"Registered:   {result.registered_count}")
    print(f"Skipped:      {result.skipped_count}")
    print(f"Errors:       {result.error_count}")
    for city_result in result.city_results:
        detail = city_result.reason or city_result.model_version_id or ""
        print(f"{city_result.status:10s} {city_result.city:24s} {detail}")

    return 1 if result.skipped_count or result.error_count else 0


if __name__ == "__main__":
    sys.exit(main())
