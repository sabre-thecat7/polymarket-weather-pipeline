from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from wallet_analytics.intelligence import (
    ALLOWED_SIGNAL_SOURCES,
    DEFAULT_INTEL_DB_PATH,
    WatchedWallet,
    connect_intel_db,
    default_watched_wallets,
    init_intel_db,
    render_markdown_report,
    seed_watched_wallets,
    sync_wallet_intelligence,
)
from wallet_analytics.service import WalletAnalyticsError, normalize_wallet


def parse_wallet_arg(value: str) -> WatchedWallet:
    if "=" in value:
        label, wallet = value.split("=", 1)
        label = label.strip()
    else:
        wallet = value
        label = normalize_wallet(wallet)[:10]
    if not label:
        raise argparse.ArgumentTypeError("wallet label cannot be empty")
    wallet = wallet.strip()
    if wallet.lower().startswith("0x"):
        wallet = "0x" + wallet[2:]
    try:
        normalized_wallet = normalize_wallet(wallet)
    except WalletAnalyticsError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return WatchedWallet(label=label, wallet=normalized_wallet)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync public highest-temperature wallet intelligence into a sidecar SQLite DB."
    )
    parser.add_argument("--db-path", default=str(DEFAULT_INTEL_DB_PATH))
    parser.add_argument("--max-trades", type=int, default=3200)
    parser.add_argument(
        "--wallet",
        action="append",
        type=parse_wallet_arg,
        help="Watched wallet as label=0x...; may be repeated. Defaults to the three approved wallets.",
    )
    parser.add_argument(
        "--signal-source",
        choices=sorted(ALLOWED_SIGNAL_SOURCES),
        default="xgb",
        help="Read-only attribution source for side-aware model alignment.",
    )
    parser.add_argument(
        "--skip-model-alignment",
        action="store_true",
        help="Skip OLS/XGB attribution and only persist wallet trades.",
    )
    parser.add_argument(
        "--init-only",
        action="store_true",
        help="Create/upgrade sidecar schema and seed watched wallets without calling public APIs.",
    )
    parser.add_argument("--output-dir", default="reports")
    parser.add_argument("--no-report", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    db_path = Path(args.db_path)
    watched_wallets = args.wallet or default_watched_wallets()

    if args.init_only:
        with connect_intel_db(db_path) as conn:
            init_intel_db(conn)
            seed_watched_wallets(conn, watched_wallets)
            conn.commit()
        payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "db_path": str(db_path),
            "watched_wallets": [
                wallet.__dict__ | {"profile_url": wallet.profile_url} for wallet in watched_wallets
            ],
            "summary": {
                "trade_count": 0,
                "buy_yes_count": 0,
                "buy_no_count": 0,
                "notional": 0,
                "by_wallet": [],
                "by_side": [],
                "by_lead": [],
                "by_wallet_lead": [],
            },
            "alignment_summary": {"alignment_count": 0, "by_label": [], "by_source": []},
            "inserted_trades": 0,
            "inserted_alignment": 0,
            "notes": ["init-only: public APIs were not called"],
        }
    else:
        payload = sync_wallet_intelligence(
            db_path=db_path,
            watched_wallets=watched_wallets,
            max_trades=args.max_trades,
            signal_source=None if args.skip_model_alignment else args.signal_source,
        )

    print(json.dumps(payload, indent=2, sort_keys=True))
    if not args.no_report:
        output_dir = Path(args.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        output_path = output_dir / f"wallet_intelligence_sidecar_{stamp}.md"
        output_path.write_text(render_markdown_report(payload), encoding="utf-8")
        print(output_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
