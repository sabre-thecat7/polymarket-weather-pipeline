from datetime import datetime, timedelta

import pandas as pd

from db_router import DB_PATHS, get_conn
from v2 import config as v2cfg

US_CITIES = {
    "Atlanta",
    "Boston",
    "Chicago",
    "Dallas",
    "Denver",
    "Houston",
    "Los Angeles",
    "Miami",
    "NYC",
    "Phoenix",
    "Seattle",
}


def run_query(conn, query, params=None):
    return pd.read_sql_query(query, conn, params=params or ())


def _city_placeholders(cities):
    return ",".join("?" for _ in cities)


def main():
    today = datetime.now().date().isoformat()
    yesterday = (datetime.now().date() - timedelta(days=1)).isoformat()
    live_cities = sorted(v2cfg.V2_LIVE_CITIES)

    with get_conn("trading") as conn:
        print("--- 1. Measurement Source ---")
        print(f"Run date: {today}")
        print(f"Trading DB: {DB_PATHS['trading']}")
        print(f"Weather DB via ATTACH: {DB_PATHS['weather']}")

        print("\n--- 2. Live Cities ---")
        print(f"Configured live cities ({len(live_cities)}): {live_cities}")

        print("\n--- 3. Recent Live-City Signals ---")
        signal_query = f"""
        WITH latest_signals AS (
            SELECT city, market_date, panel_gap, posterior_mean, panel_mean, ts,
                   ROW_NUMBER() OVER (PARTITION BY city, market_date ORDER BY ts DESC) AS rn
            FROM v2_signals
            WHERE city IN ({_city_placeholders(live_cities)})
              AND market_date >= ?
        )
        SELECT city, market_date, panel_gap, posterior_mean, panel_mean, ts
        FROM latest_signals
        WHERE rn = 1
        ORDER BY market_date, city
        """
        df_signals = run_query(conn, signal_query, [*live_cities, yesterday])
        print(f"Latest live-city signal rows since {yesterday}: {len(df_signals)}")
        if not df_signals.empty:
            df_signals["abs_panel_gap"] = df_signals["panel_gap"].abs()
            max_gap = df_signals["abs_panel_gap"].max()
            celsius_rows = df_signals[~df_signals["city"].isin(US_CITIES)]
            shadow_hits = int((celsius_rows["abs_panel_gap"] > 5).sum())
            print(f"Max abs panel_gap: {max_gap:.2f}")
            print(f"Celsius live-city rows with abs(panel_gap) > 5: {shadow_hits}")
        else:
            print("No recent live-city signals found.")

        print("\n--- 4. Panel-Gap Hard Blocks ---")
        block_query = """
        SELECT city, market_date, ts, reason, panel_gap
        FROM v2_signal_blocks
        WHERE ts >= ?
          AND reason = 'panel_gap_hard_block'
        ORDER BY ts DESC
        """
        df_blocks = run_query(conn, block_query, [yesterday])
        total_blocks = len(df_blocks)
        live_block_count = (
            int(df_blocks["city"].isin(live_cities).sum()) if not df_blocks.empty else 0
        )
        print(f"Total hard blocks since {yesterday}: {total_blocks}")
        print(f"Live vs non-live: {live_block_count} / {total_blocks - live_block_count}")
        if not df_blocks.empty:
            print("Top cities:")
            print(df_blocks["city"].value_counts().head(5).to_string())
            print("Recent examples:")
            print(df_blocks.head(3).to_string(index=False))

        print("\n--- 5. Live TP SELL Chain ---")
        sell_orders_query = """
        SELECT status, COUNT(*) AS count
        FROM v2_orders
        WHERE mode = 'live'
          AND COALESCE(order_action, 'BUY') = 'SELL'
          AND created_at >= datetime('now', '-48 hours')
        GROUP BY status
        ORDER BY status
        """
        df_sell_orders = run_query(conn, sell_orders_query)
        if df_sell_orders.empty:
            print("No live SELL orders in the last 48h.")
        else:
            print(df_sell_orders.to_string(index=False))

        sell_fills_query = """
        SELECT COUNT(*) AS count
        FROM v2_fills f
        JOIN v2_orders o ON f.order_id = o.id
        WHERE o.mode = 'live'
          AND COALESCE(o.order_action, 'BUY') = 'SELL'
          AND f.fill_ts >= datetime('now', '-48 hours')
        """
        df_sell_fills = run_query(conn, sell_fills_query)
        print(f"Live SELL fills in last 48h: {int(df_sell_fills['count'].iloc[0])}")

        print(f"\n--- 6. Post-Fix Model Accuracy (since {yesterday}) ---")
        accuracy_query = f"""
        WITH latest_signals AS (
            SELECT city, market_date, posterior_mean,
                   ROW_NUMBER() OVER (PARTITION BY city, market_date ORDER BY ts DESC) AS rn
            FROM v2_signals
            WHERE city IN ({_city_placeholders(live_cities)})
              AND signal_source = 'ols'
              AND market_date >= ?
        )
        SELECT s.city, s.market_date, s.posterior_mean, w.max_temp, w.units
        FROM latest_signals s
        JOIN wu_daily w ON s.city = w.city AND s.market_date = w.date
        WHERE s.rn = 1
        ORDER BY s.market_date, s.city
        """
        df_accuracy = run_query(conn, accuracy_query, [*live_cities, yesterday])
        if df_accuracy.empty:
            print("No resolved live-city accuracy rows yet.")
        else:
            df_accuracy["abs_error"] = (
                df_accuracy["posterior_mean"] - df_accuracy["max_temp"]
            ).abs()
            print(f"Resolved rows: {len(df_accuracy)}")
            print("MAE by market_date:")
            print(df_accuracy.groupby("market_date")["abs_error"].mean().round(3).to_string())
            print("Largest outliers:")
            print(
                df_accuracy.sort_values("abs_error", ascending=False)[
                    ["city", "market_date", "posterior_mean", "max_temp", "units", "abs_error"]
                ]
                .head(5)
                .to_string(index=False)
            )

        print(f"\n--- 7. Post-Fix Closed P&L Summary (market_date >= {yesterday}) ---")
        pnl_query = """
        SELECT mode,
               COUNT(*) AS trades,
               ROUND(SUM(pnl), 2) AS pnl,
               ROUND(
                   SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END) /
                   NULLIF(ABS(SUM(CASE WHEN pnl < 0 THEN pnl ELSE 0 END)), 0),
                   3
               ) AS pf
        FROM v2_positions
        WHERE status = 'closed'
          AND market_date >= ?
          AND mode IN ('live', 'dry')
        GROUP BY mode
        ORDER BY mode
        """
        df_pnl = run_query(conn, pnl_query, [yesterday])
        if df_pnl.empty:
            print("No post-fix closed positions yet.")
        else:
            print(df_pnl.to_string(index=False))


if __name__ == "__main__":
    main()
