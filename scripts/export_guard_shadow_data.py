"""Export persisted running-max guard shadow evidence to CSV."""

from __future__ import annotations

import argparse
import csv
import sys

from v2.guard_shadow import fetch_guard_shadow_events


def main():
    parser = argparse.ArgumentParser(description="Export guard shadow evidence rows")
    parser.add_argument("--city", help="Optional city filter")
    parser.add_argument("--market-date", help="Optional market_date filter (YYYY-MM-DD)")
    parser.add_argument("--since", help="Optional lower bound timestamp")
    parser.add_argument("--csv-out", help="Write CSV to path instead of stdout")
    args = parser.parse_args()

    rows = fetch_guard_shadow_events(
        city=args.city,
        market_date=args.market_date,
        since_ts=args.since,
    )
    if not rows:
        print("No guard shadow evidence rows found.")
        return

    fieldnames = list(rows[0].keys())
    if args.csv_out:
        with open(args.csv_out, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"Exported {len(rows)} guard shadow rows to {args.csv_out}")
        return

    writer = csv.DictWriter(sys.stdout, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
