"""
Backfill historical Polymarket temperature market data from Gamma API.

Fetches all resolved temperature events (not just active ones) and saves
volume + resolution data to temperature_markets.csv and the DB.

The Gamma API purges CLOB data for resolved markets, so we capture what's
still available before it disappears.

Usage:
    python -m scripts.backfill_market_history          # fetch + save
    python -m scripts.backfill_market_history --csv    # also update CSV
"""

import csv
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import GAMMA_API, USER_AGENT

log = logging.getLogger(__name__)

TITLE_PATTERN = re.compile(
    r"highest temperature in (.+?) on (.+)\?",
    re.IGNORECASE,
)

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(SCRIPTS_DIR), "data")
EVENTS_CSV = os.path.join(DATA_DIR, "temperature_events.csv")
MARKETS_CSV = os.path.join(DATA_DIR, "temperature_markets.csv")

MAX_PAGES = 30


def fetch_all_temperature_events(client):
    """Fetch all temperature events from Gamma API (active + resolved)."""
    log.info("Fetching all temperature events via tag_id=%d...", WEATHER_TAG_ID)
    all_events = _paginate_events(client)
    log.info("Found %d temperature events", len(all_events))

    # Deduplicate by event ID
    seen = set()
    unique = []
    for ev in all_events:
        eid = ev.get("id")
        if eid and eid not in seen:
            seen.add(eid)
            unique.append(ev)

    return unique


WEATHER_TAG_ID = 84


def _paginate_events(client, *, active=None, closed=None):
    """Paginate through Gamma events endpoint using weather tag."""
    events = []
    offset = 0
    limit = 50

    for _ in range(MAX_PAGES):
        params = {
            "tag_id": WEATHER_TAG_ID,
            "limit": limit,
            "offset": offset,
        }
        if active is not None:
            params["active"] = active
        if closed is not None:
            params["closed"] = closed

        try:
            resp = client.get(
                f"{GAMMA_API}/events",
                params=params,
                timeout=30,
            )
            if resp.status_code == 429:
                log.warning("Rate limited, waiting 5s...")
                time.sleep(5)
                continue
            resp.raise_for_status()
        except httpx.HTTPError as e:
            log.error("HTTP error fetching events: %s", e)
            break

        batch = resp.json()
        if not batch:
            break

        for event in batch:
            title = event.get("title", "")
            if TITLE_PATTERN.search(title):
                events.append(event)

        if len(batch) < limit:
            break
        offset += limit
        time.sleep(0.3)  # be nice to the API

    return events


def fetch_event_markets(client, event_id):
    """Fetch full market details for a specific event."""
    try:
        resp = client.get(
            f"{GAMMA_API}/events/{event_id}",
            timeout=30,
        )
        if resp.status_code == 429:
            time.sleep(5)
            resp = client.get(
                f"{GAMMA_API}/events/{event_id}",
                timeout=30,
            )
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPError as e:
        log.error("Failed to fetch event %s: %s", event_id, e)
        return None


def parse_event_meta(event):
    """Extract city and date from event title/slug."""
    title = event.get("title", "")
    match = TITLE_PATTERN.search(title)
    if not match:
        return None, None

    city = match.group(1).strip()
    date_str = match.group(2).strip()

    # Try parsing "March 8" etc.
    # Use closedTime or endDate for year context
    closed_time = event.get("closedTime", "")
    end_date = event.get("endDate", "")
    year = None
    for ts in [closed_time, end_date]:
        if ts and len(ts) >= 4:
            try:
                year = int(ts[:4])
                break
            except ValueError:
                pass
    if not year:
        year = datetime.now(timezone.utc).year

    try:
        dt = datetime.strptime(f"{date_str} {year}", "%B %d %Y")
        return city, dt.strftime("%Y-%m-%d")
    except ValueError:
        pass

    # Fallback: parse from slug
    slug = event.get("slug", "")
    m = re.search(r"on-(\w+)-(\d+)", slug)
    if m:
        month_map = {
            "january": 1,
            "february": 2,
            "march": 3,
            "april": 4,
            "may": 5,
            "june": 6,
            "july": 7,
            "august": 8,
            "september": 9,
            "october": 10,
            "november": 11,
            "december": 12,
        }
        mo = month_map.get(m.group(1).lower())
        day = int(m.group(2))
        if mo:
            return city, f"{year}-{mo:02d}-{day:02d}"

    return city, end_date[:10] if end_date else None


def flatten_event_to_rows(event):
    """Flatten an event + its markets into flat dicts for CSV export."""
    city, market_date = parse_event_meta(event)
    if not city:
        return []

    markets = event.get("markets", [])
    slug = event.get("slug", "")
    title = event.get("title", "")
    closed = event.get("closed", False)
    closed_time = event.get("closedTime", "")
    volume = event.get("volume", 0)

    rows = []
    for mkt in markets:
        question = mkt.get("question", mkt.get("groupItemTitle", ""))
        outcome_prices = mkt.get("outcomePrices", "[]")
        if isinstance(outcome_prices, list):
            outcome_prices = json.dumps(outcome_prices)

        rows.append(
            {
                "event_id": event.get("id"),
                "event_slug": slug,
                "event_title": title,
                "event_closed": closed,
                "event_closed_time": closed_time,
                "event_volume": volume,
                "city": city,
                "market_date": market_date,
                "market_id": mkt.get("id"),
                "condition_id": mkt.get("conditionId"),
                "question": question,
                "outcome_prices": outcome_prices,
                "last_trade_price": mkt.get("lastTradePrice"),
                "volume": mkt.get("volume", 0),
                "volume_num": mkt.get("volumeNum", mkt.get("volume", 0)),
                "best_bid": mkt.get("bestBid"),
                "best_ask": mkt.get("bestAsk"),
                "clob_token_ids": mkt.get("clobTokenIds", ""),
                "closed": mkt.get("closed", False),
                "closed_time": mkt.get("closedTime", ""),
                "active": mkt.get("active", False),
            }
        )

    return rows


def save_to_csv(all_rows, path):
    """Save market rows to CSV."""
    if not all_rows:
        print("No rows to save.")
        return

    fieldnames = list(all_rows[0].keys())
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_rows)
    print(f"Saved {len(all_rows)} market rows to {path}")


def save_to_db(all_rows):
    """Save resolved market data to the market_history table."""
    import sqlite3

    import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT,
                event_slug TEXT,
                city TEXT NOT NULL,
                market_date TEXT NOT NULL,
                question TEXT,
                bucket TEXT,
                bucket_mid REAL,
                outcome_prices TEXT,
                last_trade_price REAL,
                volume REAL,
                best_bid REAL,
                best_ask REAL,
                condition_id TEXT,
                event_closed INTEGER DEFAULT 0,
                event_closed_time TEXT,
                market_closed INTEGER DEFAULT 0,
                market_closed_time TEXT,
                yes_resolved REAL,
                fetched_ts TEXT DEFAULT (datetime('now')),
                UNIQUE(event_slug, question)
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_mh_city_date
            ON market_history(city, market_date)
        """)

        inserted = 0
        for row in all_rows:
            # Parse bucket
            bucket, bucket_mid = _parse_bucket(row["question"])

            # Parse yes_resolved
            yes_resolved = None
            try:
                prices = json.loads(row["outcome_prices"])
                yes_resolved = float(prices[0]) if prices else None
            except (json.JSONDecodeError, TypeError, ValueError, IndexError):
                pass

            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO market_history
                    (event_id, event_slug, city, market_date, question,
                     bucket, bucket_mid, outcome_prices, last_trade_price,
                     volume, best_bid, best_ask, condition_id,
                     event_closed, event_closed_time,
                     market_closed, market_closed_time, yes_resolved)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                    [
                        row["event_id"],
                        row["event_slug"],
                        row["city"],
                        row["market_date"],
                        row["question"],
                        bucket,
                        bucket_mid,
                        row["outcome_prices"],
                        row.get("last_trade_price"),
                        row.get("volume_num", row.get("volume")),
                        row.get("best_bid"),
                        row.get("best_ask"),
                        row.get("condition_id"),
                        1 if row.get("event_closed") else 0,
                        row.get("event_closed_time"),
                        1 if row.get("closed") else 0,
                        row.get("closed_time"),
                        yes_resolved,
                    ],
                )
                inserted += 1
            except sqlite3.Error as e:
                log.warning("DB insert error for %s: %s", row["question"][:50], e)

        conn.commit()
        print(f"Saved {inserted} rows to market_history table")

    finally:
        conn.close()


def _parse_bucket(question):
    """Parse bucket label and midpoint from question text.

    Handles:
      - "between 42-43°F"           → "42-43", 42.5
      - "35°F or below"             → "≤35",   34
      - "50°F or higher"            → "≥50",   51
      - "be 6 °C on"  (exact °C)    → "6°C",   6
      - "-1 °C or below"            → "≤-1°C", -2
      - "12 °C or higher"           → "≥12°C", 13
      - "between 6-8°C"             → "6-8°C", 7
    """
    q = str(question)

    # °F range: "between 42-43°F"
    m = re.search(r"between (\d+)-(\d+)\s*°\s*F", q)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return f"{lo}-{hi}", (lo + hi) / 2

    # °F or below
    m = re.search(r"(\d+)\s*°\s*F\s+or\s+below", q, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return f"≤{val}", val - 1

    # °F or higher
    m = re.search(r"(\d+)\s*°\s*F\s+or\s+(?:higher|above)", q, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return f"≥{val}", val + 1

    # °C range: "between 6-8°C" or "between 6-8 °C"
    m = re.search(r"between (-?\d+)-(-?\d+)\s*°\s*C", q)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return f"{lo}-{hi}°C", (lo + hi) / 2

    # °C or below
    m = re.search(r"(-?\d+)\s*°\s*C\s+or\s+below", q, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return f"≤{val}°C", val - 1

    # °C or higher/above
    m = re.search(r"(-?\d+)\s*°\s*C\s+or\s+(?:higher|above)", q, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return f"≥{val}°C", val + 1

    # Exact °C: "be 6 °C on" or "be -1 °C on"
    m = re.search(r"be (-?\d+)\s*°\s*C\s+on", q)
    if m:
        val = int(m.group(1))
        return f"{val}°C", val

    return None, None


def run():
    print("Backfilling historical Polymarket temperature markets...")
    print(f"API: {GAMMA_API}")
    print()

    with httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        events = fetch_all_temperature_events(client)
        print(f"Found {len(events)} temperature events total")

        # Count by city
        city_counts = {}
        for ev in events:
            city, _ = parse_event_meta(ev)
            city_counts[city] = city_counts.get(city, 0) + 1
        print("Cities:", dict(sorted(city_counts.items())))
        print()

        # Flatten all markets
        all_rows = []
        for i, ev in enumerate(events):
            rows = flatten_event_to_rows(ev)
            all_rows.extend(rows)
            if (i + 1) % 20 == 0:
                print(f"  Processed {i + 1}/{len(events)} events...")

        print(f"\nTotal market rows: {len(all_rows)}")

        # Count resolved vs active
        resolved = sum(1 for r in all_rows if r.get("closed"))
        active = len(all_rows) - resolved
        print(f"  Resolved: {resolved}, Active: {active}")

        # Summary by city
        city_summary = {}
        for r in all_rows:
            c = r["city"]
            if c not in city_summary:
                city_summary[c] = {"events": set(), "markets": 0, "volume": 0}
            city_summary[c]["events"].add(r["event_slug"])
            city_summary[c]["markets"] += 1
            try:
                city_summary[c]["volume"] += float(r.get("volume_num") or 0)
            except (ValueError, TypeError):
                pass

        print("\nPer-city summary:")
        print(f"  {'City':<15} {'Events':>7} {'Markets':>8} {'Volume':>12}")
        print(f"  {'-' * 15} {'-' * 7} {'-' * 8} {'-' * 12}")
        for city in sorted(city_summary):
            s = city_summary[city]
            print(f"  {city:<15} {len(s['events']):>7} {s['markets']:>8} ${s['volume']:>11,.0f}")

    # Save to DB
    save_to_db(all_rows)

    # Save to CSV if requested or if it already exists
    if "--csv" in sys.argv or os.path.exists(MARKETS_CSV):
        save_to_csv(all_rows, MARKETS_CSV)

    return all_rows


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
