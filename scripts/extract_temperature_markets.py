"""
Extract all "Highest Temperature in <City>" events and their associated
bucket markets from the raw Polymarket CSV dump.

Input:  ~/Downloads/Polymarket_july2022_dec2025/polymarket_events.csv
        ~/Downloads/Polymarket_july2022_dec2025/polymarket_markets.csv

Output: ~/polymarket/temperature_events.csv
        ~/polymarket/temperature_markets.csv
"""

import csv
import re
from pathlib import Path

SRC_DIR = Path.home() / "Downloads" / "Polymarket_july2022_dec2025"
OUT_DIR = Path.home() / "polymarket"

EVENTS_SRC = SRC_DIR / "polymarket_events.csv"
MARKETS_SRC = SRC_DIR / "polymarket_markets.csv"

EVENTS_OUT = OUT_DIR / "data" / "temperature_events.csv"
MARKETS_OUT = OUT_DIR / "data" / "temperature_markets.csv"

PATTERN = re.compile(r"highest temperature in", re.IGNORECASE)


def extract_events():
    """Filter events where title matches 'Highest temperature in <City>'."""
    matched = []
    event_ids = set()

    with open(EVENTS_SRC, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            title = row.get("title", "")
            if PATTERN.search(title):
                matched.append(row)
                event_ids.add(row["id"])

    with open(EVENTS_OUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(matched)

    print(f"Events: {len(matched)} temperature events extracted")

    # Show city breakdown
    cities = {}
    for row in matched:
        title = row["title"]
        m = re.search(r"highest temperature in (.+?) on", title, re.IGNORECASE)
        if m:
            city = m.group(1).strip()
            cities[city] = cities.get(city, 0) + 1
    for city, count in sorted(cities.items(), key=lambda x: -x[1]):
        print(f"  {city}: {count} events")

    return event_ids


def extract_markets(event_ids):
    """Filter markets whose event_id is in the temperature event set."""
    matched = []

    with open(MARKETS_SRC, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            if row.get("event_id") in event_ids:
                matched.append(row)

    with open(MARKETS_OUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(matched)

    print(f"Markets: {len(matched)} temperature bucket markets extracted")
    return matched


if __name__ == "__main__":
    print(f"Source: {SRC_DIR}")
    print(f"Output: {OUT_DIR}\n")

    event_ids = extract_events()
    extract_markets(event_ids)

    print("\nSaved to:")
    print(f"  {EVENTS_OUT}")
    print(f"  {MARKETS_OUT}")
