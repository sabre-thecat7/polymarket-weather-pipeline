import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from scripts.report_d0_xgb_running_max_metrics import build_report_from_conn


@pytest.mark.asyncio
async def test_d0_xgb_live_order_revalidates_with_xgb_and_reposts(tmp_path, monkeypatch):
    import v2.oms as oms_module
    from v2 import config as v2cfg
    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_e2e.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 13, 16, 0, tzinfo=timezone.utc)
    market_date = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    full_label = "Will the high be between 70-71°F on May 13?"

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class Redis:
        async def hgetall(self, key):
            if "pm:market" in key:
                return {full_label: "0.60"}
            if "pm:forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": now.isoformat()}
            if key == "pm:obs:NYC":
                return {
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": (now - timedelta(minutes=5)).isoformat(),
                    "observed_market_local_date": market_date,
                }
            return {}

    class ModelServer:
        def __init__(self):
            self.calls = []

        def predict_xgb(
            self,
            city,
            forecasts,
            market_date,
            lead_hours,
            ensemble_spread=None,
            buckets=None,
        ):
            self.calls.append((city, market_date, lead_hours, buckets))
            return {"bucket_probs": {"70-71": 0.40, full_label: 0.40}}

        def predict(self, *args, **kwargs):
            raise AssertionError("D0 XGB E2E revalidation must use predict_xgb")

    class Exchange:
        def __init__(self):
            self.cancelled = []
            self.posts = []
            self.n = 0

        def create_signed_order(self, token_id, side, price, size, condition_id=None):
            self.n += 1
            return {
                "order_hash": f"0xhash{self.n}",
                "rounded_price": price,
                "shares": size / price,
                "signed_order": {"hash": f"0xhash{self.n}"},
            }

        async def post_signed_order(self, signed_order, side, token_id, price, size):
            self.posts.append(
                {
                    "signed_order": signed_order,
                    "side": side,
                    "token_id": token_id,
                    "price": price,
                    "size": size,
                }
            )
            return {"orderID": signed_order["hash"]}

        async def get_order(self, order_id):
            return {"size_matched": "0", "status": "CANCELLED"}

        async def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return True

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(oms_module, "datetime", FixedDateTime)
    exchange = Exchange()
    model_server = ModelServer()
    redis = Redis()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, redis=redis, model_server=model_server, mode="live")

        async def depth(token_id):
            return {"bid": 0.26, "ask": 0.30, "ask_depth": 100, "bid_depth": 100}

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_read_book_depth", side_effect=depth),
        ):
            initial = await oms.on_signal(
                {
                    "signal_id": 1,
                    "city": "NYC",
                    "market_date": market_date,
                    "bucket": "70-71",
                    "side": "NO",
                    "price": 0.25,
                    "size_usd": 75.0,
                    "edge": -0.10,
                    "signal_source": "xgb",
                    "variant": "xgb_base",
                    "lead_hours": 0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 5.0,
                    "order_action": "BUY",
                    "condition_id": "cond",
                    "clob_token_id": "token-no",
                }
            )

        assert initial is not None
        for _ in range(20):
            await asyncio.sleep(0.01)
            conn = _conn()
            status = conn.execute("SELECT status FROM v2_orders WHERE id = 1").fetchone()["status"]
            conn.close()
            if status == "acked":
                break

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_read_book_depth", side_effect=depth),
        ):
            stats = await oms.revalidate_d0_xgb_orders()
        await asyncio.sleep(0.05)

        assert stats["reposted"] == 1
        assert exchange.cancelled == ["0xhash1"]
        assert model_server.calls
        assert model_server.calls[-1][2] == 0
        assert model_server.calls[-1][3]

        for _ in range(20):
            await asyncio.sleep(0.01)
            conn = _conn()
            status = conn.execute("SELECT status FROM v2_orders WHERE id = 2").fetchone()["status"]
            conn.close()
            if status == "acked":
                break

        conn = _conn()
        conn.execute(
            """UPDATE v2_orders
               SET attempt_started_at = ?,
                   repost_count = ?,
                   posted_price = price
               WHERE id = 2""",
            (
                (now - timedelta(seconds=v2cfg.V2_D0_XGB_MAX_ATTEMPT_AGE_S + 5)).isoformat(),
                v2cfg.V2_D0_XGB_PASSIVE_IMPROVEMENTS_BEFORE_CROSS,
            ),
        )
        conn.commit()
        conn.close()

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_is_duplicate", return_value=False),
            patch.object(oms, "_read_book_depth", side_effect=depth),
        ):
            cross_stats = await oms.revalidate_d0_xgb_orders()

        assert cross_stats["crossed"] == 1
        assert exchange.cancelled == ["0xhash1", "0xhash2"]

        for _ in range(20):
            await asyncio.sleep(0.01)
            conn = _conn()
            status = conn.execute("SELECT status FROM v2_orders WHERE id = 3").fetchone()["status"]
            conn.close()
            if status == "acked":
                break

        conn = _conn()
        rows = conn.execute(
            """SELECT execution_algo, execution_stage, price, status, signal_id,
                      parent_order_id, root_signal_id, model_variant
               FROM v2_orders
               ORDER BY id"""
        ).fetchall()
        report = build_report_from_conn(
            conn,
            mode="live",
            hours=24,
            now=now + timedelta(minutes=1),
        )
        conn.close()

    assert len(rows) == 3
    assert rows[0]["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["signal_id"] == 1
    assert rows[0]["parent_order_id"] is None
    assert rows[0]["root_signal_id"] == 1
    assert rows[0]["model_variant"] == "xgb_base"
    assert rows[1]["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert rows[1]["status"] == "cancelled"
    assert rows[1]["execution_stage"].startswith("improve_")
    assert rows[1]["price"] > rows[0]["price"]
    assert rows[1]["signal_id"] == 1
    assert rows[1]["parent_order_id"] == 1
    assert rows[1]["root_signal_id"] == 1
    assert rows[1]["model_variant"] == "xgb_base"
    assert rows[2]["execution_algo"] == v2cfg.V2_D0_XGB_ALGO_NAME
    assert rows[2]["status"] == "acked"
    assert rows[2]["execution_stage"] == v2cfg.V2_D0_XGB_STAGE_CROSS
    assert rows[2]["price"] == pytest.approx(0.30)
    assert rows[2]["signal_id"] == 1
    assert rows[2]["parent_order_id"] == 2
    assert rows[2]["root_signal_id"] == 1
    assert rows[2]["model_variant"] == "xgb_base"
    assert report["summary"]["replacement_count"] == 2
    assert report["summary"]["lineage_missing_count"] == 0
    assert report["summary"]["non_exact_d0_count"] == 0
    assert exchange.n == 3
    assert exchange.posts[2]["side"] == "NO"
    assert exchange.posts[2]["token_id"] == "token-no"
    assert exchange.posts[2]["price"] == pytest.approx(0.30)
    assert exchange.posts[2]["size"] > 0


@pytest.mark.asyncio
async def test_d0_xgb_hash_only_ghost_unblocks_fresh_signal_after_auto_reconcile(
    tmp_path, monkeypatch
):
    import v2.oms as oms_module
    from v2 import config as v2cfg
    from v2.oms import OMS

    db_path = tmp_path / "d0_xgb_ghost_unblock.db"

    def _conn(name="trading"):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    now = datetime(2026, 5, 14, 14, 0, tzinfo=timezone.utc)
    market_date = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz else now.replace(tzinfo=None)

        @classmethod
        def fromisoformat(cls, value):
            return datetime.fromisoformat(value)

    class Redis:
        async def hgetall(self, key):
            if "pm:market" in key:
                return {"Will the high be between 70-71°F on May 14?": "0.50"}
            if "pm:forecast" in key:
                return {"gfs": "70.0", "ecmwf": "70.0", "ts": now.isoformat()}
            if key == "pm:obs:NYC":
                return {
                    "observed_max_source": "metar",
                    "latest_source": "metar",
                    "latest_time": (now - timedelta(minutes=5)).isoformat(),
                    "observed_market_local_date": market_date,
                }
            return {}

    class Exchange:
        def __init__(self):
            self.posts = []

        def create_signed_order(self, token_id, side, price, size, condition_id=None):
            return {
                "order_hash": "0xnewhash",
                "rounded_price": price,
                "shares": size / price,
                "signed_order": {"hash": "0xnewhash"},
            }

        async def post_signed_order(self, signed_order, side, token_id, price, size):
            self.posts.append({"side": side, "token_id": token_id, "price": price, "size": size})
            return {"orderID": "0xnewclob"}

        async def get_order(self, order_id):
            if order_id == "0xghost":
                return {"status": "not found"}
            return {"size_matched": "0", "status": "LIVE"}

        async def get_open_orders(self):
            return []

    monkeypatch.setattr(v2cfg, "V2_LIVE_ORDER_PLACEMENT_ENABLED", True)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_LIVE_CITIES", {"NYC"})
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MIN_AGE_S", 120)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_REQUIRED_PROOFS", 2)
    monkeypatch.setattr(v2cfg, "V2_D0_XGB_GHOST_AUTO_MAX_AGE_S", 6 * 60 * 60)
    monkeypatch.setattr(oms_module, "datetime", FixedDateTime)

    exchange = Exchange()
    redis = Redis()

    with patch("v2.oms.get_conn", side_effect=_conn):
        oms = OMS(exchange=exchange, redis=redis, model_server=None, mode="live")
        oms._hash_recovery_enabled = True
        conn = _conn()
        conn.execute(
            """INSERT INTO v2_orders (
                   ts, city, market_date, bucket, side, price, size_usd, shares,
                   edge, signal_source, status, mode, lead_hours, execution_algo,
                   condition_id, clob_token_id, order_hash, posted_price,
                   posted_shares, attempt_started_at, ghost_proof_count,
                   ghost_last_proof_at, created_at, updated_at, order_action
               ) VALUES (
                   ?, 'NYC', ?, '70-71', 'NO', 0.50, 10.0, 20.0,
                   -0.10, 'xgb', 'sent', 'live', 0, ?,
                   'cond', 'token-no', '0xghost', 0.50,
                   20.0, ?, 1, ?, ?, ?, 'BUY'
               )""",
            (
                (now - timedelta(seconds=300)).isoformat(),
                market_date,
                v2cfg.V2_D0_XGB_ALGO_NAME,
                (now - timedelta(seconds=300)).isoformat(),
                (now - timedelta(seconds=180)).isoformat(),
                (now - timedelta(seconds=300)).isoformat(),
                (now - timedelta(seconds=300)).isoformat(),
            ),
        )
        conn.commit()
        conn.close()

        stats = await oms.revalidate_d0_xgb_orders()

        conn = _conn()
        ghost_row = conn.execute(
            "SELECT status, terminal_reason FROM v2_orders WHERE id = 1"
        ).fetchone()
        conn.close()

        async def depth(token_id):
            return {"bid": 0.48, "ask": 0.52, "ask_depth": 100, "bid_depth": 100}

        with (
            patch.object(oms, "_is_trade_enabled", return_value=(True, None)),
            patch.object(oms, "_read_book_depth", side_effect=depth),
        ):
            fresh_order = await oms.on_signal(
                {
                    "signal_id": 2,
                    "city": "NYC",
                    "market_date": market_date,
                    "bucket": "70-71",
                    "side": "NO",
                    "price": 0.50,
                    "size_usd": 10.0,
                    "edge": -0.10,
                    "signal_source": "xgb",
                    "variant": "xgb_base",
                    "lead_hours": 0,
                    "observed_max_source": "metar",
                    "observed_max_age_min": 5.0,
                    "order_action": "BUY",
                    "condition_id": "cond",
                    "clob_token_id": "token-no",
                }
            )

    assert stats["cancelled"] == 1
    assert ghost_row["status"] == "cancelled"
    assert ghost_row["terminal_reason"] == v2cfg.V2_D0_XGB_GHOST_AUTO_TERMINAL_REASON
    assert fresh_order is not None
    assert fresh_order.get("reject_reason") != "duplicate_order_exists"
