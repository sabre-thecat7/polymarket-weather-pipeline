"""
Collect Polymarket temperature bucket prices via Gamma API.
Runs every 30 minutes. Captures all active "Highest Temperature in <City>" markets.
"""

import json
import logging
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collectors.db import fetch_with_retry, log_collection, open_db
from config import GAMMA_API, USER_AGENT

log = logging.getLogger(__name__)

TITLE_PATTERN = re.compile(r"highest temperature in (.+?) on (.+)\?", re.IGNORECASE)
BUCKET_RANGE = re.compile(r"([\d.]+)\s*[-–]\s*([\d.]+)")
BUCKET_BELOW = re.compile(r"([\d.]+)\s*°?\s*[CF]?\s*or\s+below", re.IGNORECASE)
BUCKET_ABOVE = re.compile(r"([\d.]+)\s*°?\s*[CF]?\s*or\s+(?:higher|above)", re.IGNORECASE)

WEATHER_TAG_ID = 84
MAX_PAGES = 10


def fetch_temperature_events(client):
    """Discover active temperature events via Weather tag."""
    events = []
    offset = 0
    limit = 50

    for _ in range(MAX_PAGES):
        resp = fetch_with_retry(
            client,
            f"{GAMMA_API}/events",
            params={
                "tag_id": WEATHER_TAG_ID,
                "active": "true",
                "closed": "false",
                "limit": limit,
                "offset": offset,
            },
            timeout=30,
        )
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

    return events


def parse_event_meta(event):
    """Extract city and market_date from event title."""
    title = event.get("title", "")
    match = TITLE_PATTERN.search(title)
    if not match:
        return None, None

    city = match.group(1).strip()
    date_str = match.group(2).strip()

    # Parse "March 8" style dates
    now = datetime.now(timezone.utc)
    try:
        dt = datetime.strptime(f"{date_str} {now.year}", "%B %d %Y")
        if (now.month - dt.month) > 6:
            dt = dt.replace(year=now.year + 1)
        market_date = dt.strftime("%Y-%m-%d")
    except ValueError:
        # Fallback to endDate
        end_date = event.get("endDate", "")
        market_date = end_date[:10] if end_date else None

    return city, market_date


def parse_bucket_mid(question):
    """Extract midpoint temperature from bucket label.
    Handles '42-43°F', '35°F or below', '50°F or higher'.
    """
    match = BUCKET_RANGE.search(question)
    if match:
        lo = float(match.group(1))
        hi = float(match.group(2))
        return round((lo + hi) / 2, 1)
    match = BUCKET_BELOW.search(question)
    if match:
        return float(match.group(1))
    match = BUCKET_ABOVE.search(question)
    if match:
        return float(match.group(1))
    return None


def determine_lifecycle(market_date):
    """Determine D-2+, D-1, D-0, or RESOLVED based on current date."""
    if not market_date:
        return None
    try:
        md = datetime.strptime(market_date, "%Y-%m-%d").date()
    except ValueError:
        return None

    today = datetime.now(timezone.utc).date()
    delta = (md - today).days

    if delta >= 2:
        return "D-2+"
    elif delta == 1:
        return "D-1"
    elif delta == 0:
        return "D-0"
    else:
        return "RESOLVED"


def collect_markets():
    """Fetch all active temperature markets and snapshot prices."""
    total_inserted = 0
    errors = []
    fetch_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with httpx.Client(
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        events = fetch_temperature_events(client)
        log.info("Found %d active temperature events", len(events))

        for event in events:
            try:
                city, market_date = parse_event_meta(event)
                if not city:
                    continue
                lifecycle = determine_lifecycle(market_date)
                markets = event.get("markets", [])

                rows = []
                for mkt in markets:
                    question = mkt.get("question", mkt.get("groupItemTitle", ""))
                    bucket_mid = parse_bucket_mid(question)

                    prices_raw = mkt.get("outcomePrices", "")
                    if isinstance(prices_raw, str):
                        try:
                            prices = json.loads(prices_raw)
                        except (json.JSONDecodeError, TypeError):
                            prices = []
                    else:
                        prices = prices_raw or []

                    yes_price = _bounded_price(prices[0]) if len(prices) > 0 else None
                    no_price = _bounded_price(prices[1]) if len(prices) > 1 else None

                    volume = _float(mkt.get("volume"))
                    condition_id = mkt.get("conditionId", mkt.get("condition_id"))
                    clob_tokens = mkt.get("clobTokenIds", "")
                    if isinstance(clob_tokens, str):
                        try:
                            clob_tokens = json.loads(clob_tokens)
                        except (json.JSONDecodeError, TypeError):
                            clob_tokens = []
                    clob_token_yes = clob_tokens[0] if clob_tokens else None
                    clob_token_no = clob_tokens[1] if len(clob_tokens) > 1 else None

                    rows.append(
                        [
                            fetch_ts,
                            city,
                            market_date,
                            question,
                            bucket_mid,
                            yes_price,
                            no_price,
                            volume,
                            condition_id,
                            clob_token_yes,
                            lifecycle,
                            0,  # is_favorite
                            clob_token_no,
                        ]
                    )

                # Mark the highest-priced bucket as favorite
                if rows:
                    max_idx = max(
                        range(len(rows)),
                        key=lambda i: rows[i][5] or 0,  # yes_price
                    )
                    rows[max_idx][11] = 1  # is_favorite index

                inserted = _insert_snapshots(rows)
                total_inserted += inserted
                log.info("%s %s [%s]: %d buckets", city, market_date, lifecycle, inserted)

            except (httpx.HTTPError, ValueError, KeyError, sqlite3.OperationalError) as e:
                title = event.get("title", "?")
                errors.append(f"{title}: {e}")
                log.error("%s: %s", title, e)

    status = "ok" if not errors else "error"
    msg = "; ".join(errors) if errors else ""
    log_collection("market", status, msg, total_inserted)
    log.info("Market collection done: %d rows, status=%s", total_inserted, status)
    return total_inserted


def _insert_snapshots(rows):
    if not rows:
        return 0
    with open_db() as conn:
        cur = conn.executemany(
            "INSERT OR IGNORE INTO market_snapshots "
            "(fetch_ts, city, market_date, bucket_label, bucket_mid_f, yes_price, "
            "no_price, volume, condition_id, clob_token_yes, lifecycle, is_favorite, "
            "clob_token_no) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        return cur.rowcount


def _bounded_price(val):
    """Parse a price value, returning None if outside [0, 1]."""
    try:
        p = float(val)
    except (ValueError, TypeError):
        return None
    if p < 0 or p > 1:
        return None
    return p


def _float(val):
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


if __name__ == "__main__":
    from config import setup_logging

    setup_logging()
    collect_markets()
