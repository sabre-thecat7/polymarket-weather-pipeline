from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from db_router import DB_PATHS
from wallet_analytics.d0_nowcast import parse_bucket_bounds, settlement_result
from wallet_analytics.d0_replay import connect_readonly_sqlite, load_wu_final_max
from wallet_analytics.d0_shadow_store import ensure_d0_shadow_schema, settle_d0_shadow_candidate


def _connect_trading(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_utc(value: str | None) -> str:
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _unresolved_paper_candidates(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT *
        FROM d0_shadow_candidates
        WHERE settled_status = 'unresolved'
          AND paper_status = 'paper_filled'
        ORDER BY replay_ts
        """
    ).fetchall()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Settle D-0 shadow paper candidates.")
    parser.add_argument("--trading-db-path", default=DB_PATHS["trading"])
    parser.add_argument("--weather-db-path", default=DB_PATHS["weather"])
    parser.add_argument("--settled-at", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settled_at = _parse_utc(args.settled_at)
    settled = 0
    skipped = 0

    with (
        closing(_connect_trading(Path(args.trading_db_path))) as trading_conn,
        closing(connect_readonly_sqlite(Path(args.weather_db_path))) as weather_conn,
    ):
        ensure_d0_shadow_schema(trading_conn)
        for row in _unresolved_paper_candidates(trading_conn):
            final_max = load_wu_final_max(
                weather_conn,
                city=row["city"],
                market_date=row["market_date"],
            )
            if final_max is None:
                skipped += 1
                continue

            bounds = parse_bucket_bounds(row["bucket"], city=row["city"])
            result = settlement_result(
                entry_price=float(row["paper_fill_price"]),
                shares=float(row["paper_fill_shares"]),
                side=row["side"],
                bounds=bounds,
                final_max=final_max,
            )
            settled += settle_d0_shadow_candidate(
                trading_conn,
                candidate_key=row["candidate_key"],
                final_wu_max=final_max,
                settled_win=result.win,
                gross_profit=result.gross_profit,
                gross_loss=result.gross_loss,
                net_pnl=result.net_pnl,
                settled_at=settled_at,
            )

    print(f"settled={settled} skipped_missing_wu={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
