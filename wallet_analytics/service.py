from __future__ import annotations

import csv
import json
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DEFAULT_SNAPSHOT_DIR = DATA_DIR / "wallet_analytics"
TEMPERATURE_MARKETS_CSV = DATA_DIR / "temperature_markets.csv"

DEFAULT_WALLET = "0x5f211a24da4c005d9438a1ea269673b85ed0b376"
DATA_API_BASE_URL = "https://data-api.polymarket.com"
USER_PNL_API_BASE_URL = "https://user-pnl-api.polymarket.com"
USER_AGENT = "polymarket-wallet-analytics/1.0"
DEFAULT_TIMEOUT = 20
DEFAULT_STALE_SECONDS = 15 * 60
MAX_PAGE_SIZE = 500
SNAPSHOT_SCHEMA_VERSION = 2

MONTHS = {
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


class WalletAnalyticsError(RuntimeError):
    """Raised when public wallet analytics cannot be loaded."""


@dataclass(frozen=True)
class TemperatureMarketMeta:
    condition_id: str
    event_id: str | None
    event_slug: str | None
    city: str | None
    market_date: str | None
    question: str | None


class DataApiWalletClient:
    def __init__(
        self,
        base_url: str = DATA_API_BASE_URL,
        pnl_base_url: str = USER_PNL_API_BASE_URL,
        timeout: int = DEFAULT_TIMEOUT,
    ):
        self.base_url = self._normalize_base_url(base_url)
        self.pnl_base_url = self._normalize_base_url(pnl_base_url)
        self.timeout = timeout

    @staticmethod
    def _normalize_base_url(base_url: str) -> str:
        parsed = urlparse(base_url.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("wallet analytics API base URL must be absolute https")
        return base_url.rstrip("/")

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        base_url: str | None = None,
    ) -> Any:
        query = urlencode(
            {key: value for key, value in (params or {}).items() if value is not None}
        )
        root = self._normalize_base_url(base_url) if base_url else self.base_url
        url = f"{root}{path}"
        if query:
            url = f"{url}?{query}"
        request = Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urlopen(request, timeout=self.timeout) as response:  # nosec B310
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise WalletAnalyticsError(f"API {path} returned HTTP {exc.code}") from exc
        except URLError as exc:
            raise WalletAnalyticsError(f"API {path} unreachable: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise WalletAnalyticsError(f"API {path} returned invalid JSON") from exc

    def fetch_paginated(
        self,
        path: str,
        *,
        wallet: str,
        limit: int,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        offset = 0
        while len(records) < limit:
            page_size = min(MAX_PAGE_SIZE, limit - len(records))
            params = {"user": wallet, "limit": page_size, "offset": offset}
            if extra_params:
                params.update(extra_params)
            page = self.get(path, params)
            if not isinstance(page, list):
                raise WalletAnalyticsError(f"Data API {path} returned {type(page).__name__}")
            records.extend(item for item in page if isinstance(item, dict))
            if len(page) < page_size:
                break
            offset += page_size
        return records

    def fetch_user_pnl(self, wallet: str) -> dict[str, Any]:
        try:
            payload = self.get(
                "/user-pnl",
                {"user_address": wallet},
                base_url=self.pnl_base_url,
            )
        except WalletAnalyticsError as exc:
            return {"history": [], "error": str(exc)}

        if not isinstance(payload, list):
            return {"history": [], "error": f"PNL API returned {type(payload).__name__}"}
        return {"history": [item for item in payload if isinstance(item, dict)], "error": None}

    def fetch_snapshot(
        self,
        *,
        wallet: str,
        max_trades: int,
        max_activity: int,
        max_positions: int,
        max_closed: int,
    ) -> dict[str, Any]:
        fetched_at = datetime.now(timezone.utc).isoformat()
        pnl_payload = self.fetch_user_pnl(wallet)
        return {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "wallet": wallet,
            "fetched_at": fetched_at,
            "source": "data-api.polymarket.com + user-pnl-api.polymarket.com",
            "limits": {
                "max_trades": max_trades,
                "max_activity": max_activity,
                "max_positions": max_positions,
                "max_closed": max_closed,
            },
            "pnl_history": pnl_payload["history"],
            "pnl_error": pnl_payload["error"],
            "trades": self.fetch_paginated(
                "/trades",
                wallet=wallet,
                limit=max_trades,
                extra_params={"takerOnly": "false"},
            ),
            "activity": self.fetch_paginated(
                "/activity",
                wallet=wallet,
                limit=max_activity,
                extra_params={"type": "TRADE"},
            ),
            "positions": self.fetch_paginated("/positions", wallet=wallet, limit=max_positions),
            "closed_positions": self.fetch_paginated(
                "/closed-positions", wallet=wallet, limit=max_closed
            ),
        }


class WalletSnapshotStore:
    def __init__(self, snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR):
        self.snapshot_dir = Path(snapshot_dir)

    def latest_path(self, wallet: str) -> Path:
        safe_wallet = normalize_wallet(wallet).lower()
        return self.snapshot_dir / f"{safe_wallet}_latest.json"

    def stamped_path(self, wallet: str, fetched_at: str) -> Path:
        safe_wallet = normalize_wallet(wallet).lower()
        stamp = re.sub(r"[^0-9]", "", fetched_at)[:14]
        return self.snapshot_dir / f"{safe_wallet}_{stamp}.json"

    def load_latest(
        self, wallet: str, *, max_age_seconds: int | None = None
    ) -> dict[str, Any] | None:
        path = self.latest_path(wallet)
        if not path.exists():
            return None
        if max_age_seconds is not None and time.time() - path.stat().st_mtime > max_age_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def save(self, wallet: str, snapshot: dict[str, Any]) -> Path:
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        latest = self.latest_path(wallet)
        stamped = self.stamped_path(wallet, str(snapshot.get("fetched_at") or ""))
        payload = json.dumps(snapshot, indent=2, sort_keys=True)
        latest_tmp = latest.with_suffix(".tmp")
        latest_tmp.write_text(payload, encoding="utf-8")
        latest_tmp.replace(latest)
        if stamped != latest and not stamped.exists():
            stamped.write_text(payload, encoding="utf-8")
        return latest


class TemperatureMarketIndex:
    def __init__(self, rows: list[TemperatureMarketMeta]):
        self.by_condition = {row.condition_id.lower(): row for row in rows if row.condition_id}
        self.by_event_slug = {row.event_slug.lower(): row for row in rows if row.event_slug}

    @classmethod
    def from_csv(cls, path: Path = TEMPERATURE_MARKETS_CSV) -> "TemperatureMarketIndex":
        if not path.exists():
            return cls([])
        rows: list[TemperatureMarketMeta] = []
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                condition_id = str(row.get("condition_id") or "").strip()
                if not condition_id:
                    continue
                rows.append(
                    TemperatureMarketMeta(
                        condition_id=condition_id,
                        event_id=blank_to_none(row.get("event_id")),
                        event_slug=blank_to_none(row.get("event_slug")),
                        city=blank_to_none(row.get("city")),
                        market_date=blank_to_none(row.get("market_date")),
                        question=blank_to_none(row.get("question")),
                    )
                )
        return cls(rows)

    def classify(self, item: dict[str, Any]) -> dict[str, Any]:
        condition_id = get_condition_id(item)
        event_slug = str(item.get("eventSlug") or item.get("event_slug") or "").strip()
        title = str(item.get("title") or item.get("question") or "").strip()

        meta = None
        if condition_id:
            meta = self.by_condition.get(condition_id.lower())
        if meta is None and event_slug:
            meta = self.by_event_slug.get(event_slug.lower())

        is_temperature = meta is not None or looks_like_temperature_market(title, event_slug)
        city = meta.city if meta else None
        market_date = meta.market_date if meta else None
        if not city:
            city = parse_city(event_slug, title)
        if not market_date:
            market_date = parse_market_date(event_slug)

        return {
            "is_temperature": is_temperature,
            "city": city,
            "market_date": market_date,
            "condition_id": condition_id,
            "event_slug": event_slug or (meta.event_slug if meta else None),
        }


def normalize_wallet(wallet: str) -> str:
    value = (wallet or "").strip()
    if not re.fullmatch(r"0x[a-fA-F0-9]{40}", value):
        raise WalletAnalyticsError("wallet must be a 0x-prefixed 40-byte address")
    return value.lower()


def blank_to_none(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def get_condition_id(item: dict[str, Any]) -> str | None:
    for key in ("conditionId", "condition_id", "market", "marketId"):
        value = str(item.get(key) or "").strip()
        if value.startswith("0x"):
            return value
    return None


def looks_like_temperature_market(title: str, event_slug: str) -> bool:
    haystack = f"{title} {event_slug}".lower()
    return "highest temperature in" in haystack or "highest-temperature-in" in haystack


def parse_city(event_slug: str, title: str) -> str | None:
    slug_match = re.search(r"highest-temperature-in-(.+?)-on-", event_slug or "")
    if slug_match:
        return title_case_slug(slug_match.group(1))
    title_match = re.search(r"highest temperature in (.+?) be ", title, flags=re.IGNORECASE)
    if title_match:
        return title_match.group(1).strip()
    title_match = re.search(r"highest temperature in (.+?) on ", title, flags=re.IGNORECASE)
    if title_match:
        return title_match.group(1).strip()
    return None


def title_case_slug(value: str) -> str:
    return " ".join(part.capitalize() for part in value.split("-") if part)


def parse_market_date(event_slug: str) -> str | None:
    match = re.search(
        r"-on-(january|february|march|april|may|june|july|august|september|october|november|december)-(\d{1,2})-(\d{4})",
        event_slug or "",
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    month = MONTHS[match.group(1).lower()]
    day = int(match.group(2))
    year = int(match.group(3))
    return f"{year:04d}-{month:02d}-{day:02d}"


def to_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(number) or math.isinf(number):
        return default
    return number


def trade_notional(trade: dict[str, Any]) -> float:
    direct = to_float(trade.get("usdcSize"), default=-1.0)
    if direct >= 0:
        return direct
    return to_float(trade.get("size")) * to_float(trade.get("price"))


def position_value(position: dict[str, Any]) -> float:
    return to_float(position.get("currentValue"))


def timestamp_to_iso(timestamp: Any) -> str | None:
    if timestamp is None or timestamp == "":
        return None
    try:
        seconds = float(timestamp)
        if seconds > 10_000_000_000:
            seconds /= 1000
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return str(timestamp)


def normalize_trade(trade: dict[str, Any], classification: dict[str, Any]) -> dict[str, Any]:
    timestamp = trade.get("timestamp")
    return {
        "timestamp": timestamp,
        "time": timestamp_to_iso(timestamp),
        "side": str(trade.get("side") or "").upper(),
        "price": to_float(trade.get("price")),
        "size": to_float(trade.get("size")),
        "notional": round(trade_notional(trade), 6),
        "outcome": trade.get("outcome"),
        "title": trade.get("title"),
        "event_slug": classification.get("event_slug"),
        "condition_id": classification.get("condition_id"),
        "city": classification.get("city"),
        "market_date": classification.get("market_date"),
        "is_temperature": bool(classification.get("is_temperature")),
        "transaction_hash": trade.get("transactionHash"),
    }


def normalize_position(position: dict[str, Any], classification: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": position.get("title"),
        "outcome": position.get("outcome"),
        "condition_id": classification.get("condition_id"),
        "event_slug": classification.get("event_slug"),
        "city": classification.get("city"),
        "market_date": classification.get("market_date"),
        "is_temperature": bool(classification.get("is_temperature")),
        "size": to_float(position.get("size")),
        "avg_price": to_float(position.get("avgPrice")),
        "cur_price": to_float(position.get("curPrice")),
        "initial_value": to_float(position.get("initialValue")),
        "current_value": position_value(position),
        "cash_pnl": to_float(position.get("cashPnl")),
        "realized_pnl": to_float(position.get("realizedPnl")),
        "redeemable": bool(position.get("redeemable")),
        "mergeable": bool(position.get("mergeable")),
    }


def normalize_pnl_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    points = []
    for point in history:
        if point.get("p") is None:
            continue
        timestamp = point.get("t")
        points.append(
            {
                "timestamp": timestamp,
                "time": timestamp_to_iso(timestamp),
                "profit": round(to_float(point.get("p")), 6),
            }
        )
    return points


def latest_pnl_point(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    normalized = normalize_pnl_history(history)
    return normalized[-1] if normalized else None


def extract_profile(snapshot: dict[str, Any]) -> dict[str, Any]:
    for group in ("trades", "activity", "positions"):
        for item in snapshot.get(group, []):
            if any(item.get(key) for key in ("name", "pseudonym", "bio")):
                return {
                    "name": item.get("name"),
                    "pseudonym": item.get("pseudonym"),
                    "bio": item.get("bio"),
                    "profile_image": item.get("profileImage"),
                }
    return {"name": None, "pseudonym": None, "bio": None, "profile_image": None}


def price_band(price: float) -> str:
    if price < 0.01:
        return "<1c"
    if price < 0.05:
        return "1-5c"
    if price < 0.10:
        return "5-10c"
    if price < 0.25:
        return "10-25c"
    if price < 0.50:
        return "25-50c"
    return ">=50c"


def add_group_value(groups: dict[str, dict[str, Any]], key: str | None, **values: float) -> None:
    name = key or "Unknown"
    bucket = groups.setdefault(name, {"name": name})
    for value_key, value in values.items():
        bucket[value_key] = round(to_float(bucket.get(value_key)) + value, 6)


def build_summary(
    *,
    trades: list[dict[str, Any]],
    positions: list[dict[str, Any]],
    closed_positions: list[dict[str, Any]],
    pnl_history: list[dict[str, Any]],
    pnl_error: str | None,
) -> dict[str, Any]:
    trade_notional_total = sum(item["notional"] for item in trades)
    temp_trades = [item for item in trades if item["is_temperature"]]
    current_value = sum(item["current_value"] for item in positions)
    open_pnl = sum(item["cash_pnl"] for item in positions)
    closed_sample_pnl = sum(to_float(item.get("realizedPnl")) for item in closed_positions)
    buy_count = sum(1 for item in trades if item["side"] == "BUY")
    sell_count = sum(1 for item in trades if item["side"] == "SELL")
    latest_profit = latest_pnl_point(pnl_history)
    profit_points = normalize_pnl_history(pnl_history)
    all_time_profit = None
    all_time_profit_timestamp = None
    if latest_profit is not None:
        all_time_profit = round(to_float(latest_profit.get("profit")), 2)
        all_time_profit_timestamp = latest_profit.get("time")

    return {
        "trade_count": len(trades),
        "temperature_trade_count": len(temp_trades),
        "temperature_trade_share": round(len(temp_trades) / len(trades), 4) if trades else 0,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "trade_notional": round(trade_notional_total, 2),
        "temperature_notional": round(sum(item["notional"] for item in temp_trades), 2),
        "avg_trade_notional": round(trade_notional_total / len(trades), 4) if trades else 0,
        "open_positions": len(positions),
        "open_current_value": round(current_value, 2),
        "open_cash_pnl": round(open_pnl, 2),
        "all_time_profit": all_time_profit,
        "all_time_profit_timestamp": all_time_profit_timestamp,
        "profit_points": len(profit_points),
        "profit_source": "user-pnl-api.polymarket.com/user-pnl" if latest_profit else None,
        "pnl_api_error": pnl_error,
        "closed_position_sample_count": len(closed_positions),
        "closed_position_sample_realized_pnl": round(closed_sample_pnl, 2),
    }


def build_breakdowns(
    *,
    trades: list[dict[str, Any]],
    positions: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    by_city: dict[str, dict[str, Any]] = {}
    by_event: dict[str, dict[str, Any]] = {}
    by_price: dict[str, dict[str, Any]] = {}
    by_outcome: dict[str, dict[str, Any]] = {}

    for trade in trades:
        add_group_value(by_city, trade.get("city"), trades=1, notional=trade["notional"])
        add_group_value(by_event, trade.get("event_slug"), trades=1, notional=trade["notional"])
        add_group_value(by_price, price_band(trade["price"]), trades=1, notional=trade["notional"])
        add_group_value(by_outcome, trade.get("outcome"), trades=1, notional=trade["notional"])
        if trade["side"] == "BUY":
            add_group_value(by_city, trade.get("city"), buys=1)
        elif trade["side"] == "SELL":
            add_group_value(by_city, trade.get("city"), sells=1)

    for position in positions:
        add_group_value(
            by_city,
            position.get("city"),
            current_value=position["current_value"],
            cash_pnl=position["cash_pnl"],
            open_positions=1,
        )

    return {
        "by_city": sort_groups(by_city, "notional", limit=30),
        "by_event": sort_groups(by_event, "notional", limit=30),
        "by_price_band": sort_groups(by_price, "trades", limit=10),
        "by_outcome": sort_groups(by_outcome, "notional", limit=30),
    }


def sort_groups(
    groups: dict[str, dict[str, Any]], sort_key: str, *, limit: int
) -> list[dict[str, Any]]:
    return sorted(groups.values(), key=lambda item: to_float(item.get(sort_key)), reverse=True)[
        :limit
    ]


def build_wallet_analytics_payload(
    *,
    wallet: str = DEFAULT_WALLET,
    refresh: bool = False,
    max_trades: int = 1000,
    max_activity: int = 500,
    max_positions: int = 1000,
    max_closed: int = 500,
    stale_seconds: int = DEFAULT_STALE_SECONDS,
    client: DataApiWalletClient | None = None,
    store: WalletSnapshotStore | None = None,
    temp_index: TemperatureMarketIndex | None = None,
) -> dict[str, Any]:
    wallet = normalize_wallet(wallet)
    client = client or DataApiWalletClient()
    store = store or WalletSnapshotStore()
    temp_index = temp_index or TemperatureMarketIndex.from_csv()

    snapshot = None if refresh else store.load_latest(wallet, max_age_seconds=stale_seconds)
    if snapshot is not None and not snapshot_satisfies_limits(
        snapshot,
        max_trades=max_trades,
        max_activity=max_activity,
        max_positions=max_positions,
        max_closed=max_closed,
    ):
        snapshot = None
    cache_status = "hit" if snapshot is not None else "miss"
    cache_path = str(store.latest_path(wallet))
    if snapshot is None:
        snapshot = client.fetch_snapshot(
            wallet=wallet,
            max_trades=max_trades,
            max_activity=max_activity,
            max_positions=max_positions,
            max_closed=max_closed,
        )
        cache_path = str(store.save(wallet, snapshot))
        cache_status = "refreshed" if refresh else "stored"

    trades = [
        normalize_trade(item, temp_index.classify(item)) for item in snapshot.get("trades", [])
    ]
    positions = [
        normalize_position(item, temp_index.classify(item))
        for item in snapshot.get("positions", [])
    ]
    closed_positions = list(snapshot.get("closed_positions", []))
    pnl_history = list(snapshot.get("pnl_history", []))

    trades.sort(key=lambda item: item.get("timestamp") or 0, reverse=True)
    positions.sort(key=lambda item: item.get("current_value") or 0, reverse=True)

    notes = [
        "All-time profit is sourced from Polymarket's user-pnl API.",
        "Closed-position realized P&L is sample-limited and is not used as total profit.",
        "Canceled and unfilled order intent is not public for arbitrary wallets.",
    ]
    if snapshot.get("pnl_error"):
        notes.append(f"PNL API unavailable: {snapshot['pnl_error']}")

    return {
        "wallet": wallet,
        "profile": extract_profile(snapshot),
        "snapshot": {
            "fetched_at": snapshot.get("fetched_at"),
            "source": snapshot.get("source"),
            "cache_status": cache_status,
            "cache_path": cache_path,
            "schema_version": snapshot.get("schema_version"),
            "limits": {
                "max_trades": snapshot.get("limits", {}).get("max_trades", max_trades),
                "max_activity": snapshot.get("limits", {}).get("max_activity", max_activity),
                "max_positions": snapshot.get("limits", {}).get("max_positions", max_positions),
                "max_closed": snapshot.get("limits", {}).get("max_closed", max_closed),
            },
        },
        "summary": build_summary(
            trades=trades,
            positions=positions,
            closed_positions=closed_positions,
            pnl_history=pnl_history,
            pnl_error=snapshot.get("pnl_error"),
        ),
        "breakdowns": build_breakdowns(trades=trades, positions=positions),
        "pnl_history": normalize_pnl_history(pnl_history)[-250:],
        "recent_trades": trades[:250],
        "positions": positions[:250],
        "closed_positions": closed_positions[:100],
        "notes": notes,
    }


def snapshot_satisfies_limits(
    snapshot: dict[str, Any],
    *,
    max_trades: int,
    max_activity: int,
    max_positions: int,
    max_closed: int,
) -> bool:
    if snapshot.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        return False
    limits = snapshot.get("limits") or {}
    required = {
        "max_trades": max_trades,
        "max_activity": max_activity,
        "max_positions": max_positions,
        "max_closed": max_closed,
    }
    return all(to_float(limits.get(key), default=-1) >= value for key, value in required.items())
