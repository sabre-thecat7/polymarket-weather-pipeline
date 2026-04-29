"""
Redemption of winning conditional tokens on Polymarket.

After a market resolves, winning tokens must be explicitly redeemed via
the CTF contract's redeemPositions() to convert them back to USDC.e.
Losing tokens are worth $0 and need no action.

Uses the Polymarket Relayer for gasless execution through the proxy wallet.

Requires Builder API credentials (3-layer resolution: env → .env → Keychain):
    POLY_BUILDER_API_KEY
    POLY_BUILDER_SECRET
    POLY_BUILDER_PASSPHRASE

Usage:
    python -m trading.redeem              # Show unredeemed positions
    python -m trading.redeem --execute    # Redeem all winning positions
"""

import json
import logging
import os
import sqlite3
import sys
from typing import Optional
from urllib.request import Request, urlopen

from web3 import Web3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from collectors.db import open_db
from db_router import get_conn

log = logging.getLogger(__name__)


def _connect_trading(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Open the explicit trading DB path when provided, otherwise use the router."""
    if db_path:
        return sqlite3.connect(db_path)
    return get_conn("trading")


# ── Contract addresses (Polygon mainnet) ─────────────────────────────
CTF_ADDRESS = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"
NEG_RISK_ADAPTER = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"  # NegRiskCtfExchange
USDC_ADDRESS = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"
PARENT_COLLECTION_ID = b"\x00" * 32  # Root positions

# Redemption burns all tokens for both outcomes; only winning ones pay out.
INDEX_SETS = [1, 2]

# ABI fragment for CTF redeemPositions (non-neg-risk markets)
CTF_REDEEM_ABI = [
    {
        "name": "redeemPositions",
        "type": "function",
        "inputs": [
            {"name": "collateralToken", "type": "address"},
            {"name": "parentCollectionId", "type": "bytes32"},
            {"name": "conditionId", "type": "bytes32"},
            {"name": "indexSets", "type": "uint256[]"},
        ],
        "outputs": [],
    }
]

# ABI fragment for NegRiskAdapter redeemPositions (weather/neg-risk markets)
# Per docs.polymarket.com/market-makers/inventory#redeeming-after-resolution
# Uses indexSets [1, 2] (binary outcomes) — NOT token amounts.
NEG_RISK_REDEEM_ABI = [
    {
        "name": "redeemPositions",
        "type": "function",
        "inputs": [
            {"name": "conditionId", "type": "bytes32"},
            {"name": "indexSets", "type": "uint256[]"},
        ],
        "outputs": [],
    }
]

# ABI fragment for balanceOf (ERC1155)
CTF_BALANCE_ABI = [
    {
        "name": "balanceOf",
        "type": "function",
        "inputs": [
            {"name": "account", "type": "address"},
            {"name": "id", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
    }
]


def _init_redemption_log(db_path: Optional[str] = None):
    """Ensure redemption_log table exists."""
    conn = _connect_trading(db_path)
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS redemption_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT DEFAULT (datetime('now')),
                condition_id TEXT NOT NULL,
                city TEXT,
                market_date TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                tx_id TEXT,
                tx_hash TEXT,
                usdc_before REAL,
                usdc_after REAL,
                payout REAL,
                error TEXT,
                UNIQUE(condition_id)
            )
        """)
        conn.commit()
    finally:
        conn.close()


def find_redeemable_positions(db_path: Optional[str] = None) -> list[dict]:
    """
    Find resolved winning positions that haven't been redeemed yet.

    Looks for:
    - Live orders (status != 'dry_run') that are resolved and won
    - OR positions that are closed with positive P&L exit type 'resolved'
    - Excluding condition_ids already in redemption_log with status='confirmed'
    """
    _init_redemption_log(db_path)

    # TODO(phase3): split to separate connections per tier (has order_log JOIN market_snapshots)
    conn = _connect_trading(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Method 1: From order_log — live orders that won
        redeemable = []

        # Check if order_log has the columns we need
        cols = {r[1] for r in conn.execute("PRAGMA table_info(order_log)").fetchall()}
        has_order_log = "won" in cols and "resolved" in cols

        if has_order_log:
            rows = conn.execute("""
                SELECT DISTINCT o.city, o.market_date, o.bucket, o.side,
                       ms.condition_id, ms.clob_token_yes, ms.clob_token_no
                FROM order_log o
                JOIN market_snapshots ms
                    ON ms.city = o.city
                    AND ms.market_date = o.market_date
                    AND ms.fetch_ts = (
                        SELECT MAX(fetch_ts) FROM market_snapshots
                        WHERE city = o.city AND market_date = o.market_date
                    )
                WHERE o.status NOT IN ('dry_run', 'intraday_exit')
                  AND o.resolved = 1
                  AND o.won = 1
                  AND ms.condition_id IS NOT NULL
                  AND ms.condition_id NOT IN (
                      SELECT condition_id FROM redemption_log
                      WHERE status IN ('confirmed', 'pending', 'submitted', 'no_payout')
                  )
            """).fetchall()

            for r in rows:
                redeemable.append(dict(r))

        # Method 2: From positions table — closed with resolved exit
        pos_rows = conn.execute("""
            SELECT DISTINCT p.city, p.market_date, p.bucket, p.side,
                   p.condition_id, p.token_id
            FROM positions p
            JOIN exits e ON e.position_id = p.id
            WHERE p.status = 'closed'
              AND e.exit_type = 'resolved'
              AND e.pnl > 0
              AND p.condition_id NOT IN (
                  SELECT condition_id FROM redemption_log
                  WHERE status IN ('confirmed', 'pending', 'submitted', 'no_payout')
              )
        """).fetchall()

        seen_conditions = {r["condition_id"] for r in redeemable if r.get("condition_id")}
        for r in pos_rows:
            if r["condition_id"] not in seen_conditions:
                redeemable.append(dict(r))
                seen_conditions.add(r["condition_id"])

        return redeemable
    finally:
        conn.close()


def _condition_id_bytes(condition_id: str) -> bytes:
    """Convert condition_id string to bytes32."""
    if isinstance(condition_id, str):
        if condition_id.startswith("0x"):
            return bytes.fromhex(condition_id[2:]).ljust(32, b"\x00")
        return bytes.fromhex(condition_id).ljust(32, b"\x00")
    return condition_id


def build_redeem_calldata(condition_id: str, neg_risk: bool = True) -> tuple[str, str]:
    """
    Encode the redeemPositions() calldata for a given condition_id.

    Args:
        condition_id: The market's condition ID (hex string, 0x-prefixed bytes32)
        neg_risk: If True, use NegRiskAdapter (weather markets). If False, use CTF directly.

    Returns:
        (target_address, calldata_hex) — target contract + encoded calldata.
    """
    w3 = Web3()
    cid_bytes = _condition_id_bytes(condition_id)

    if neg_risk:
        # Weather markets use NegRiskAdapter.redeemPositions(conditionId, indexSets)
        # indexSets = [1, 2] for binary outcomes (YES=1, NO=2)
        # This burns ALL tokens the caller holds for both outcomes and pays out winners.
        adapter = w3.eth.contract(address=NEG_RISK_ADAPTER, abi=NEG_RISK_REDEEM_ABI)
        calldata = adapter.encode_abi(
            abi_element_identifier="redeemPositions",
            args=[cid_bytes, INDEX_SETS],  # [1, 2]
        )
        return NEG_RISK_ADAPTER, calldata
    else:
        # Standard CTF redeemPositions for non-neg-risk markets
        ctf = w3.eth.contract(address=CTF_ADDRESS, abi=CTF_REDEEM_ABI)
        calldata = ctf.encode_abi(
            abi_element_identifier="redeemPositions",
            args=[
                Web3.to_checksum_address(USDC_ADDRESS),
                PARENT_COLLECTION_ID,
                cid_bytes,
                INDEX_SETS,
            ],
        )
        return CTF_ADDRESS, calldata


def _get_builder_creds() -> Optional[dict]:
    """
    Resolve Builder API credentials from env → .env → Keychain.
    Returns dict with key, secret, passphrase or None if not found.
    """
    from trading.executor import _get_keychain_secret, _load_env

    dotenv = _load_env()

    key = os.environ.get("POLY_BUILDER_API_KEY") or dotenv.get("POLY_BUILDER_API_KEY")
    secret = os.environ.get("POLY_BUILDER_SECRET") or dotenv.get("POLY_BUILDER_SECRET")
    passphrase = os.environ.get("POLY_BUILDER_PASSPHRASE") or dotenv.get("POLY_BUILDER_PASSPHRASE")

    # Try Keychain fallback
    if not key:
        key = _get_keychain_secret("polymarket", "builder_api_key")
    if not secret:
        secret = _get_keychain_secret("polymarket", "builder_secret")
    if not passphrase:
        passphrase = _get_keychain_secret("polymarket", "builder_passphrase")

    if key and secret and passphrase:
        return {"key": key, "secret": secret, "passphrase": passphrase}
    return None


def _get_relayer_client():
    """Initialize the Polymarket Relayer client for gasless transactions."""
    from py_builder_relayer_client.client import RelayClient
    from py_builder_signing_sdk.config import BuilderConfig
    from py_builder_signing_sdk.sdk_types import BuilderApiKeyCreds

    from trading.executor import _get_private_key

    creds = _get_builder_creds()
    if not creds:
        raise RuntimeError(
            "Builder API credentials not found. Set them via:\n"
            "  1. export POLY_BUILDER_API_KEY=... POLY_BUILDER_SECRET=... POLY_BUILDER_PASSPHRASE=...\n"
            "  2. Add to trading/.env file\n"
            "  3. security add-generic-password -s polymarket -a builder_api_key -w ...\n"
            "\nGet credentials from the Polymarket Builder Program."
        )

    builder_config = BuilderConfig(
        local_builder_creds=BuilderApiKeyCreds(
            key=creds["key"],
            secret=creds["secret"],
            passphrase=creds["passphrase"],
        )
    )

    private_key = _get_private_key()

    client = RelayClient(
        "https://relayer-v2.polymarket.com",
        137,  # Polygon mainnet
        private_key,
        builder_config,
    )
    return client


def _get_wallet_usdc(clob_client=None) -> Optional[float]:
    """Get current pUSD collateral balance from wallet."""
    if clob_client is None:
        try:
            from v2.clob_client import create_clob_client

            clob_client = create_clob_client()
        except Exception:
            return None

    try:
        from v2.clob_client import get_collateral_balance_usdc

        return get_collateral_balance_usdc(clob_client)
    except Exception as e:
        log.warning("Failed to fetch pUSD collateral balance: %s", e)
        return None


def redeem_positions(
    condition_ids: list[str],
    dry_run: bool = True,
    clob_client=None,
) -> list[dict]:
    """
    Redeem winning conditional tokens for a list of condition IDs.

    For neg-risk markets (weather), calls NegRiskAdapter.redeemPositions
    with indexSets [1, 2]. This burns all held tokens for both outcomes
    and pays out USDC for winners. Losers burn for $0 (safe to include).

    Args:
        condition_ids: List of condition IDs to redeem.
        dry_run: If True, just log what would be redeemed.
        clob_client: Optional CLOB client for balance checking.

    Returns:
        List of result dicts per condition_id.
    """
    _init_redemption_log()

    if not condition_ids:
        return []

    results = []

    # Get pre-redemption USDC balance
    usdc_before = _get_wallet_usdc(clob_client)

    if dry_run:
        for cid in condition_ids:
            target, calldata = build_redeem_calldata(cid)
            print(f"  [DRY] Would redeem condition={cid[:16]}... target={target[:10]}...")
            results.append({"condition_id": cid, "status": "dry_run", "target": target})
        return results

    # Live redemption via relayer
    try:
        relayer = _get_relayer_client()
    except RuntimeError as e:
        log.error("Cannot redeem: %s", e)
        # Log as unredeemed for manual follow-up
        for cid in condition_ids:
            _log_redemption(cid, "no_creds", error=str(e))
            results.append({"condition_id": cid, "status": "no_creds", "error": str(e)})
        return results

    from py_builder_relayer_client.models import OperationType, SafeTransaction

    # Batch all redemptions into a single relayer tx
    # Weather markets use NegRiskAdapter with indexSets [1, 2]
    transactions = []
    for cid in condition_ids:
        target, calldata = build_redeem_calldata(cid, neg_risk=True)
        tx = SafeTransaction(
            to=Web3.to_checksum_address(target),
            operation=OperationType.Call,
            data=calldata,
            value="0",
        )
        transactions.append(tx)
        _log_redemption(cid, "queued")

    try:
        desc = f"Redeem {len(condition_ids)} winning position(s)"
        log.info("Submitting redemption: %s", desc)
        response = relayer.execute(transactions, desc)
        tx_id = response.transaction_id if hasattr(response, "transaction_id") else str(response)
        tx_hash = response.transaction_hash if hasattr(response, "transaction_hash") else None

        log.info("Redemption submitted: tx_id=%s hash=%s", tx_id, tx_hash)

        # Mark as submitted now that tx is actually sent
        for cid in condition_ids:
            _update_redemption(cid, "submitted", tx_id=tx_id, tx_hash=tx_hash)

        # Poll for confirmation
        from py_builder_relayer_client.models import RelayerTransactionState as RTS

        try:
            relayer.poll_until_state(
                tx_id,
                states=[RTS.STATE_CONFIRMED.value, RTS.STATE_MINED.value],
                fail_state=RTS.STATE_FAILED.value,
                max_polls=30,
                poll_frequency=2,
            )
            final_status = "confirmed"
            log.info("Redemption confirmed: %s", tx_id)
        except Exception as e:
            log.warning("Redemption poll incomplete: %s (may still succeed)", e)
            final_status = "submitted"

        # Check post-redemption USDC balance
        usdc_after = _get_wallet_usdc(clob_client)
        payout = (
            (usdc_after - usdc_before)
            if usdc_before is not None and usdc_after is not None
            else None
        )

        if payout is not None and payout > 0:
            log.info(
                "Redemption payout: $%.2f (before=$%.2f, after=$%.2f)",
                payout,
                usdc_before,
                usdc_after,
            )
        elif payout is not None and payout <= 0 and final_status == "confirmed":
            # Tx confirmed but no payout — UMA Oracle may not have finished.
            # Don't mark as confirmed so it can be retried next cycle.
            final_status = "no_payout"
            log.warning(
                "Redemption tx confirmed but payout=$%.2f — "
                "UMA Oracle may not have called reportPayouts() yet",
                payout,
            )

        # Update all condition_ids
        for cid in condition_ids:
            _update_redemption(
                cid,
                final_status,
                tx_id=tx_id,
                tx_hash=tx_hash,
                usdc_before=usdc_before,
                usdc_after=usdc_after,
                payout=payout,
            )
            results.append(
                {
                    "condition_id": cid,
                    "status": final_status,
                    "tx_id": tx_id,
                    "tx_hash": tx_hash,
                    "payout": payout,
                }
            )

        return results

    except Exception as e:
        log.error("Redemption failed: %s", e)
        for cid in condition_ids:
            _update_redemption(cid, "failed", error=str(e))
            results.append({"condition_id": cid, "status": "failed", "error": str(e)})
        return results


def _log_redemption(condition_id: str, status: str, **kwargs):
    """Insert or update redemption_log."""
    with open_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO redemption_log (condition_id, status, error) VALUES (?, ?, ?)",
            [condition_id, status, kwargs.get("error")],
        )
        conn.commit()


def _update_redemption(condition_id: str, status: str, **kwargs):
    """Update redemption_log with results."""
    with open_db() as conn:
        conn.execute(
            """UPDATE redemption_log
               SET status = ?, tx_id = ?, tx_hash = ?,
                   usdc_before = ?, usdc_after = ?, payout = ?,
                   error = ?, ts = datetime('now')
               WHERE condition_id = ?""",
            [
                status,
                kwargs.get("tx_id"),
                kwargs.get("tx_hash"),
                kwargs.get("usdc_before"),
                kwargs.get("usdc_after"),
                kwargs.get("payout"),
                kwargs.get("error"),
                condition_id,
            ],
        )
        conn.commit()


PROXY_WALLET = None  # Lazily resolved from Keychain/env


def _get_proxy_wallet() -> str:
    """Get proxy wallet address (cached)."""
    global PROXY_WALLET
    if PROXY_WALLET:
        return PROXY_WALLET
    from trading.executor import _get_keychain_secret, _load_env

    dotenv = _load_env()
    PROXY_WALLET = (
        os.environ.get("POLY_FUNDER")
        or dotenv.get("POLY_FUNDER")
        or _get_keychain_secret("polymarket", "funder")
    )
    return PROXY_WALLET


def _check_clob_resolution(condition_ids: list[str], clob_client=None) -> list[str]:
    """
    Check CLOB API for on-chain resolution status.

    The CLOB API indicates resolution via the `tokens` array: when a token
    has `winner: True`, the market has fully resolved on-chain (UMA Oracle
    completed, reportPayouts called on CTF contract).

    Note: there is no top-level `resolved` field in the CLOB response.

    Returns list of condition_ids that are confirmed resolved on-chain.
    """
    if not condition_ids:
        return []

    if clob_client is None:
        from trading.executor import _get_clob_client

        clob_client = _get_clob_client()

    resolved = []
    for cid in condition_ids:
        try:
            market = clob_client.get_market(cid)
            if not market:
                log.debug("CLOB: %s not found", cid[:16])
                continue

            tokens = market.get("tokens", [])
            has_winner = any(t.get("winner") for t in tokens)
            is_closed = market.get("closed", False)

            if has_winner and is_closed:
                resolved.append(cid)
                winner = next((t["outcome"] for t in tokens if t.get("winner")), "?")
                log.debug("CLOB: %s resolved, winner=%s", cid[:16], winner)
            else:
                log.debug(
                    "CLOB: %s not resolved (closed=%s, has_winner=%s)",
                    cid[:16],
                    is_closed,
                    has_winner,
                )
        except Exception as e:
            log.debug("CLOB: %s check failed: %s", cid[:16], e)

    return resolved


def _check_data_api_redeemable() -> list[dict]:
    """
    Check Polymarket Data API for positions marked redeemable.

    Returns list of dicts with conditionId, size, currentValue, title, outcome.
    """
    proxy_wallet = _get_proxy_wallet()
    if not proxy_wallet:
        log.warning("No proxy wallet configured, cannot check Data API")
        return []

    url = f"https://data-api.polymarket.com/positions?user={proxy_wallet}&redeemable=true"
    try:
        req = Request(url, headers={"User-Agent": "polymarket-trader/1.0"})
        with urlopen(req, timeout=10) as resp:
            positions = json.loads(resp.read().decode())
    except Exception as e:
        log.warning("Data API redeemable check failed: %s", e)
        return []

    return [
        {
            "conditionId": p.get("conditionId"),
            "size": p.get("size", 0),
            "currentValue": p.get("currentValue", 0),
            "title": p.get("title", ""),
            "outcome": p.get("outcome", ""),
            "curPrice": p.get("curPrice", 0),
        }
        for p in positions
        if p.get("size", 0) > 0
    ]


def redeem_all(dry_run: bool = True, clob_client=None) -> dict:
    """
    Find and redeem all winning positions.

    Live: Data API discovery (redeemable=true) with CLOB resolution gate.
    Dry: DB discovery (unchanged).

    Returns summary dict.
    """
    # Live: try Data API first for redeemable discovery
    if not dry_run:
        try:
            from trading.data_api import DataAPIClient

            api = DataAPIClient()
            api_redeemable = api.get_positions(redeemable=True)
            if api_redeemable:
                condition_ids = [
                    p.get("conditionId")
                    for p in api_redeemable
                    if p.get("conditionId") and float(p.get("size", 0)) > 0
                ]
                condition_ids = list(set(cid for cid in condition_ids if cid))

                log.info("Data API: %d redeemable positions", len(condition_ids))

                if condition_ids:
                    # Gate on CLOB resolution (tokens[].winner must be True)
                    try:
                        resolved_cids = _check_clob_resolution(condition_ids, clob_client)
                        if not resolved_cids:
                            log.debug(
                                "Data API found %d redeemable but none resolved on-chain",
                                len(condition_ids),
                            )
                            return {
                                "n_redeemable": len(api_redeemable),
                                "n_conditions": 0,
                                "results": [],
                            }
                        condition_ids = resolved_cids
                    except Exception as e:
                        log.warning("CLOB resolution check failed, skipping redemption: %s", e)
                        return {
                            "n_redeemable": len(api_redeemable),
                            "n_conditions": 0,
                            "results": [],
                        }

                    for p in api_redeemable:
                        cid = p.get("conditionId", "?")
                        if cid in condition_ids:
                            print(f"  Redeem: {p.get('title', '?')[:50]} (cid={cid[:16]}...)")

                    results = redeem_positions(
                        condition_ids, dry_run=False, clob_client=clob_client
                    )
                    return {
                        "n_redeemable": len(api_redeemable),
                        "n_conditions": len(condition_ids),
                        "results": results,
                    }

                return {"n_redeemable": 0, "results": []}
            else:
                log.debug("Data API: no redeemable positions")
                return {"n_redeemable": 0, "results": []}
        except Exception as e:
            log.warning("Data API redeemable check failed, falling back to DB: %s", e)
            # Fall through to DB discovery below

    redeemable = find_redeemable_positions()

    if not redeemable:
        log.debug("No positions to redeem")
        return {"n_redeemable": 0, "results": []}

    # Deduplicate by condition_id
    seen = set()
    condition_ids = []
    for pos in redeemable:
        cid = pos.get("condition_id")
        if cid and cid not in seen:
            condition_ids.append(cid)
            seen.add(cid)

    # Gate: only redeem conditions fully resolved on-chain via UMA Oracle.
    #
    # Resolution flow: market closes → UMA proposal → 2h challenge period →
    # reportPayouts() on CTF contract → redeemPositions() pays out.
    #
    # CLOB API `resolved` field is the ONLY reliable indicator that
    # reportPayouts() has been called. Other signals are premature:
    #   - Gamma outcomePrices: set when outcome is known, BEFORE on-chain resolution
    #   - Data API redeemable: reflects expected state, not on-chain
    #   - CTF payoutDenominator: may return non-zero for neg-risk wrappers
    #
    # Tokens are NOT burned by premature redeemPositions() calls (returns $0
    # as no-op), but we avoid wasting Relayer txs.
    if not dry_run:
        try:
            resolved_cids = _check_clob_resolution(condition_ids, clob_client)

            if not resolved_cids:
                log.debug(
                    "Found %d redeemable but none resolved on-chain yet",
                    len(condition_ids),
                )
                return {"n_redeemable": len(redeemable), "n_conditions": 0, "results": []}

            condition_ids = resolved_cids
        except Exception as e:
            log.warning("CLOB resolution check failed, skipping redemption: %s", e)
            return {"n_redeemable": len(redeemable), "n_conditions": 0, "results": []}

    log.info(
        "Found %d redeemable positions (%d %s)",
        len(redeemable),
        len(condition_ids),
        "resolved on-chain" if not dry_run else "from DB",
    )

    for pos in redeemable:
        city = pos.get("city", "?")
        date = pos.get("market_date", "?")
        bucket = pos.get("bucket", "?")
        side = pos.get("side", "?")
        cid = pos.get("condition_id", "?")
        if cid not in condition_ids and not dry_run:
            continue  # Skip unresolved
        prefix = "[DRY] " if dry_run else ""
        print(f"  {prefix}Redeem: {city} {date} {side} {bucket} (cid={cid[:16]}...)")

    results = redeem_positions(condition_ids, dry_run=dry_run, clob_client=clob_client)

    return {
        "n_redeemable": len(redeemable),
        "n_conditions": len(condition_ids),
        "results": results,
    }


def get_unredeemed_summary(db_path: Optional[str] = None) -> dict:
    """Get summary of unredeemed positions for dashboard display."""
    redeemable = find_redeemable_positions(db_path)
    if not redeemable:
        return {"n_unredeemed": 0, "positions": []}

    return {
        "n_unredeemed": len(redeemable),
        "positions": redeemable,
    }


# ── CLI ──────────────────────────────────────────────────────────────


def main():
    config.setup_logging()
    dry_run = "--execute" not in sys.argv

    print(f"=== Position Redemption {'[DRY RUN]' if dry_run else '[LIVE]'} ===\n")

    result = redeem_all(dry_run=dry_run)

    print(f"\nFound: {result['n_redeemable']} redeemable positions")
    if result.get("n_conditions"):
        print(f"Conditions: {result['n_conditions']} unique")

    for r in result.get("results", []):
        status = r["status"]
        cid = r["condition_id"][:16]
        if status == "confirmed":
            payout = r.get("payout")
            payout_str = f" payout=${payout:.2f}" if payout else ""
            print(f"  {cid}... → CONFIRMED{payout_str}")
        elif status == "dry_run":
            print(f"  {cid}... → would redeem")
        elif status == "no_creds":
            print(f"  {cid}... → SKIPPED (no Builder API credentials)")
        else:
            print(f"  {cid}... → {status}")

    if not result.get("results") and result["n_redeemable"] == 0:
        print("  No winning positions to redeem.")

    if dry_run and result["n_redeemable"] > 0:
        print("\nRun with --execute to redeem for real.")


if __name__ == "__main__":
    main()
