"""
Multi-city trading dashboard.

Shows at a glance: city readiness, model quality, data coverage,
positions, and recent autoexec activity.

Usage:
    python -m scripts.cli_dashboard              # Full dashboard
    python -m scripts.cli_dashboard --models     # Model diagnostics only
    python -m scripts.cli_dashboard --signals    # Current signals only
"""

import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from collectors.db import get_db


def _section(title):
    print(f"\n{'─' * 60}")
    print(f"  {title}")
    print(f"{'─' * 60}")


def _bar(value, max_val, width=20):
    """Simple ASCII bar chart."""
    filled = int(value / max_val * width) if max_val > 0 else 0
    filled = min(filled, width)
    return "█" * filled + "░" * (width - filled)


def show_city_overview(conn):
    """Show all cities with readiness status."""
    _section("CITY OVERVIEW")

    # Load calibration state
    cal_rows = conn.execute(
        "SELECT city, tier, n_samples, delta, delta_calibrated, last_updated FROM calibration_state"
    ).fetchall()
    cal = {r[0]: r for r in cal_rows}

    # Header
    print(
        f"  {'City':15s} {'Trade':>6s} {'Tier':>5s} {'N':>5s} "
        f"{'Models':>7s} {'Alloc':>7s} {'Budget':>8s} {'Status':>12s}"
    )
    print(f"  {'─' * 15} {'─' * 6} {'─' * 5} {'─' * 5} {'─' * 7} {'─' * 7} {'─' * 8} {'─' * 12}")

    for city_name, city_cfg in config.CITIES.items():
        trade = "ON" if city_cfg.get("trade_enabled") else "off"
        n_models = len(city_cfg.get("nwp_models", config.NWP_MODELS))
        alloc = config.CITY_ALLOCATIONS.get(city_name, 0.02)
        budget = config.BANKROLL * alloc

        if city_name in cal:
            _, tier, n, delta, delta_cal, updated = cal[city_name]
            status = f"T{tier} n={n}"
        else:
            # Check if can_fit from DB
            nwp_count = conn.execute(
                "SELECT COUNT(*) FROM nwp_forecasts WHERE city = ? AND high_f IS NOT NULL",
                [city_name],
            ).fetchone()[0]
            status = "no model" if nwp_count > 0 else "no data"
            tier = "-"
            n = 0

        trade_fmt = f"{'  ' if trade == 'ON' else '  '}{trade}"
        print(
            f"  {city_name:15s} {trade_fmt:>6s} {str(tier):>5s} {n:>5d} "
            f"{n_models:>7d} {alloc:>6.0%} ${budget:>6.0f} {status:>12s}"
        )


def show_model_quality(conn):
    """Show model diagnostics for fitted cities."""
    _section("MODEL QUALITY")

    cal_rows = conn.execute("""
        SELECT city, tier, n_samples, intercept, regression_coefs,
               residual_std, residual_std_by_lead, delta, delta_calibrated,
               mean_spread, rolling_bias, rolling_n, last_updated
        FROM calibration_state
        ORDER BY city
    """).fetchall()

    if not cal_rows:
        print("  No fitted models yet.")
        return

    # Summary table
    print(
        f"  {'City':12s} {'R²':>7s} {'MAE':>6s} {'σ(D0)':>7s} {'σ(D2)':>7s} "
        f"{'δ':>6s} {'δ cal':>6s} {'Updated':>12s}"
    )
    print(f"  {'─' * 12} {'─' * 7} {'─' * 6} {'─' * 7} {'─' * 7} {'─' * 6} {'─' * 6} {'─' * 12}")

    for row in cal_rows:
        city = row[0]
        n = row[2]
        residual_std = row[5]
        std_by_lead = json.loads(row[6]) if row[6] else {}
        delta = row[7]
        delta_cal = "yes" if row[8] else "no"
        updated = row[12][:10] if row[12] else "?"

        sigma_d0 = std_by_lead.get("0", residual_std)
        sigma_d2 = std_by_lead.get("48", residual_std)

        # Compute R² by fitting model (or just show stored stats)
        # For dashboard we'll show residual std as proxy
        r2_str = "—"
        mae_str = "—"

        # Try to compute from model if we have training data
        try:
            from models.bayesian_temp import BayesianTempModel

            model = BayesianTempModel(city=city)
            if model.load_state():
                # Quick R² from calibration — we don't re-fit here
                r2_str = "—"  # would need re-fit to get R²
                mae_str = "—"
        except Exception:
            pass

        print(
            f"  {city:12s} {r2_str:>7s} {mae_str:>6s} {sigma_d0:>7.2f} {sigma_d2:>7.2f} "
            f"{delta:>6.3f} {delta_cal:>6s} {updated:>12s}"
        )

    # Detailed per-city info
    if "--models" in sys.argv:
        for row in cal_rows:
            city = row[0]
            coefs = json.loads(row[4]) if row[4] else {}
            rolling_bias = json.loads(row[10]) if row[10] else {}
            rolling_n = json.loads(row[11]) if row[11] else {}

            print(f"\n  --- {city} ---")
            beta = coefs.get("beta", {})
            gamma = coefs.get("gamma", {})
            print(f"  {'Model':25s} {'β':>8s} {'γ':>10s} {'w(D0)':>7s} {'w(D1)':>7s} {'w(D2)':>7s}")
            for m in beta:
                b, g = beta[m], gamma.get(m, 0)
                w0 = b
                w1 = b + g
                w2 = b + 2 * g
                print(f"  {m:25s} {b:>+8.4f} {g:>+10.6f} {w0:>+7.3f} {w1:>+7.3f} {w2:>+7.3f}")
            print(f"  intercept: {row[3]:+.3f}")

            # Rolling bias
            if rolling_bias:
                parts = []
                for lh in ["0", "24", "48", "72"]:
                    b = rolling_bias.get(lh, 0)
                    n = rolling_n.get(lh, 0)
                    if n > 0:
                        parts.append(f"D-{int(lh) // 24}={b:+.2f}(n={n})")
                if parts:
                    print(f"  rolling bias: {', '.join(parts)}")


def show_data_coverage(conn):
    """Show data coverage per city."""
    _section("DATA COVERAGE")

    print(
        f"  {'City':12s} {'NWP':>8s} {'Ensemble':>9s} {'Actuals':>8s} "
        f"{'ERA5':>8s} {'Hourly':>8s} {'Markets':>8s}"
    )
    print(f"  {'─' * 12} {'─' * 8} {'─' * 9} {'─' * 8} {'─' * 8} {'─' * 8} {'─' * 8}")

    for city_name, city_cfg in config.CITIES.items():
        station = city_cfg["primary_station"]

        nwp = conn.execute(
            "SELECT COUNT(*) FROM nwp_forecasts WHERE city = ? AND high_f IS NOT NULL", [city_name]
        ).fetchone()[0]

        ensemble = conn.execute(
            "SELECT COUNT(*) FROM ensemble_forecasts WHERE city = ?", [city_name]
        ).fetchone()[0]

        actuals = conn.execute(
            "SELECT COUNT(*) FROM station_daily WHERE station = ? "
            "AND source IN ('iem', 'obs_rollup', 'open_meteo')",
            [station],
        ).fetchone()[0]

        era5 = conn.execute(
            "SELECT COUNT(*) FROM station_daily WHERE station = ? AND source = 'era5'",
            [f"{station}_ERA5"],
        ).fetchone()[0]

        hourly = conn.execute(
            "SELECT COUNT(*) FROM station_obs_hourly WHERE station = ?", [station]
        ).fetchone()[0]

        markets = conn.execute(
            "SELECT COUNT(DISTINCT market_date) FROM market_snapshots WHERE city = ? "
            "AND market_date >= date('now')",
            [city_name],
        ).fetchone()[0]

        print(
            f"  {city_name:12s} {nwp:>8,d} {ensemble:>9,d} {actuals:>8,d} "
            f"{era5:>8,d} {hourly:>8,d} {markets:>8,d}"
        )


def show_positions(conn):
    """Show open positions grouped by city."""
    _section("OPEN POSITIONS")

    positions = conn.execute("""
        SELECT p.city, p.market_date, p.bucket, p.side,
               p.entry_price, p.shares, p.cost_basis,
               p.status, p.order_id
        FROM positions p
        WHERE p.status IN ('pending', 'open')
        ORDER BY p.city, p.market_date, p.bucket
    """).fetchall()

    if not positions:
        print("  No open positions.")
        return

    total_deployed = 0
    current_city = None
    for pos in positions:
        city, date, bucket, side, price, shares, cost, status, oid = pos
        if city != current_city:
            if current_city:
                print()
            print(f"  {city}:")
            current_city = city

        cost = cost or 0
        total_deployed += cost
        print(
            f"    {side:>3} {bucket:<8} {date}  "
            f"@{price:.2f}  {shares:.0f}sh  ${cost:.2f}  [{status}]"
        )

    print(
        f"\n  Total deployed: ${total_deployed:.2f} / "
        f"${config.CITIES.get('NYC', {}).get('bankroll', 100) if False else 100:.2f}"
    )


def show_recent_autoexec(conn):
    """Show recent autoexec runs."""
    _section("RECENT AUTOEXEC RUNS")

    runs = conn.execute("""
        SELECT ts, collector, status, message, rows_inserted
        FROM collector_log
        WHERE collector LIKE 'autoexec_%'
        ORDER BY ts DESC
        LIMIT 10
    """).fetchall()

    if not runs:
        print("  No autoexec runs logged.")
        return

    for ts, collector, status, msg, rows in runs:
        mode = collector.replace("autoexec_", "").upper()
        status_icon = "ok" if status == "ok" else "!!"
        age = ts[5:16] if ts else "?"
        print(f"  {age}  [{mode:4s}] {status_icon}  orders={rows}  {msg or ''}")


def show_signals(conn):
    """Generate and display current signals for all trade-enabled cities."""
    _section("CURRENT SIGNALS")

    from models.signals import generate_signals
    from trading.autoexec import EDGE_BY_LEAD, get_tradeable_dates

    trade_cities = [name for name, cfg in config.CITIES.items() if cfg.get("trade_enabled", False)]

    if not trade_cities:
        print("  No trade-enabled cities.")
        return

    for city in trade_cities:
        dates = get_tradeable_dates(city=city)
        if not dates:
            print(f"  {city}: no tradeable dates")
            continue

        for d in dates:
            target = d["market_date"]
            lead = d["lead_hours"]
            min_edge = EDGE_BY_LEAD.get(lead, 0.08)

            try:
                result = generate_signals(target, lead, city=city)
            except Exception as e:
                print(f"  {city} {target} ({d['lead_label']}): ERROR — {e}")
                continue

            if "error" in result:
                print(f"  {city} {target} ({d['lead_label']}): {result['error']}")
                continue

            mi = result.get("model_info", {})
            mean = mi.get("posterior_mean", "?")
            std = mi.get("posterior_std", "?")
            print(
                f"\n  {city} {target} ({d['lead_label']}, "
                f"min_edge={min_edge:.0%}): "
                f"μ={mean}°F ± {std}°F"
            )

            actionable = [
                s
                for s in result.get("signals", [])
                if s["side"] in ("YES", "NO") and abs(s["edge"]) >= min_edge
            ]
            if not actionable:
                print(f"    No signals above {min_edge:.0%} threshold")
            for s in actionable:
                print(
                    f"    {s['side']:>3} {s['bucket']:<8} "
                    f"edge={s['edge']:+.1%} "
                    f"${s['size_usd']:.2f} [{s['tier']}]"
                )


def show_pipeline_status(conn):
    """Quick pipeline health summary."""
    _section("PIPELINE STATUS")

    collectors = ["forecast", "ensemble", "station", "market"]
    for c in collectors:
        row = conn.execute(
            "SELECT ts, status, rows_inserted FROM collector_log "
            "WHERE collector = ? ORDER BY ts DESC LIMIT 1",
            [c],
        ).fetchone()

        if row:
            ts, status, rows = row
            minutes = conn.execute(
                "SELECT CAST((julianday('now') - julianday(?)) * 1440 AS INTEGER)", [ts]
            ).fetchone()[0]
            icon = "ok" if status == "ok" else "!!"
            age = f"{minutes}m" if minutes < 120 else f"{minutes // 60}h"
            print(f"  {c:>10}: {icon}  {age} ago  ({rows} rows)")
        else:
            print(f"  {c:>10}: NEVER RUN")

    # Scheduler check
    import subprocess

    result = subprocess.run(["pgrep", "-f", "scheduler.py"], capture_output=True, text=True)
    pids = [p for p in result.stdout.strip().split("\n") if p]
    sched = f"running (PID {pids[0]})" if pids else "NOT RUNNING"
    print(f"  {'scheduler':>10}: {sched}")

    # Autoexec mode
    mode = os.environ.get("AUTOEXEC_MODE", "dry")
    print(f"  {'autoexec':>10}: {mode}")


def main():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"{'=' * 60}")
    print("  POLYMARKET WEATHER TRADING DASHBOARD")
    print(f"  {now}")
    print(f"{'=' * 60}")

    conn = get_db()
    try:
        show_city_overview(conn)
        show_model_quality(conn)
        show_data_coverage(conn)

        if "--signals" in sys.argv:
            show_signals(conn)
        else:
            show_positions(conn)
            show_recent_autoexec(conn)
            show_pipeline_status(conn)

        if "--models" in sys.argv:
            # Detailed model view already handled in show_model_quality
            pass

    finally:
        conn.close()

    print()


if __name__ == "__main__":
    main()
