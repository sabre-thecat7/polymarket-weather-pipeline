"""MM Dashboard — FastAPI backend (port 8071).

Separate from directional dashboard. Reads from mm_* tables via analytics engine.

Usage:
    uvicorn mm_dashboard_api:app --port 8071
"""

import logging
import os
import sqlite3
import sys

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db_router import get_conn
from v2 import mm_config as mmcfg
from v2.analytics import (
    calibration_curve,
    compute_fill_metrics,
    compute_pnl_decomposition,
    detect_adverse_selection,
    edge_vs_outcome,
    lean_vs_symmetric,
    slice_by,
)
from v2.mm_bankroll import mm_bankroll_summary

log = logging.getLogger(__name__)

app = FastAPI(title="MM Dashboard")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _db():
    conn = get_conn("trading")
    conn.row_factory = sqlite3.Row
    return conn


# ── Summary (Tier 1 kill metrics) ──────────────────────────────────


@app.get("/api/mm/summary")
def api_summary():
    """Tier 1 kill/continue metrics + bankroll."""
    conn = _db()
    try:
        pnl = compute_pnl_decomposition(conn, table="mm_fill_log", mode=mmcfg.MM_TRADE_MODE)
        fills = compute_fill_metrics(
            conn,
            fills_table="mm_fill_log",
            quotes_table="mm_quote_log",
            mode=mmcfg.MM_TRADE_MODE,
        )
        lvs = lean_vs_symmetric(conn, table="mm_fill_log", mode=mmcfg.MM_TRADE_MODE)
        bankroll = mm_bankroll_summary(mode=mmcfg.MM_TRADE_MODE)

        return {
            "pnl": pnl,
            "fills": fills,
            "lean_vs_symmetric": lvs,
            "bankroll": bankroll,
            "config": {
                "mode": mmcfg.MM_TRADE_MODE,
                "enabled": mmcfg.MM_ENABLED,
                "bankroll_start": mmcfg.MM_BANKROLL_START,
                "max_net_bucket": mmcfg.MAX_NET_PER_BUCKET_USD,
                "max_gross_city": mmcfg.MAX_GROSS_PER_CITY_USD,
                "requote_interval": mmcfg.REQUOTE_INTERVAL_S,
            },
        }
    finally:
        conn.close()


# ── P&L ────────────────────────────────────────────────────────────


@app.get("/api/mm/pnl")
def api_pnl():
    """Daily P&L history from mm_pnl_daily."""
    conn = _db()
    try:
        rows = conn.execute(
            """SELECT date, spread_pnl, inventory_pnl, rebate_income,
                      adverse_selection_cost, net_pnl, total_fills, rt_matched,
                      fill_rate, rt_completion_rate, toxicity_rate,
                      lean_pnl, symmetric_pnl, total_volume,
                      mm_bankroll_start, mm_bankroll_end
               FROM mm_pnl_daily WHERE mode = ? ORDER BY date""",
            [mmcfg.MM_TRADE_MODE],
        ).fetchall()
        return {"daily": [dict(r) for r in rows]}
    finally:
        conn.close()


# ── Fills ──────────────────────────────────────────────────────────


@app.get("/api/mm/fills")
def api_fills(group_by: str = "city"):
    """Fill metrics grouped by dimension (city, tier, hour, quote_mode)."""
    conn = _db()
    try:
        return {
            "dimension": group_by,
            "data": slice_by(
                conn,
                table="mm_fill_log",
                mode=mmcfg.MM_TRADE_MODE,
                dimension=group_by,
            ),
        }
    finally:
        conn.close()


@app.get("/api/mm/fills/recent")
def api_fills_recent(limit: int = 50):
    """Recent individual fills with context."""
    conn = _db()
    try:
        rows = conn.execute(
            """SELECT ts, city, bucket, quote_side, fill_price, fill_size_usd,
                      fair_value, model_edge, quote_mode, is_rt_matched,
                      seconds_since_metar, pnl
               FROM mm_fill_log WHERE mode = ?
               ORDER BY ts DESC LIMIT ?""",
            [mmcfg.MM_TRADE_MODE, limit],
        ).fetchall()
        return {"fills": [dict(r) for r in rows]}
    finally:
        conn.close()


# ── Inventory ──────────────────────────────────────────────────────


@app.get("/api/mm/inventory")
def api_inventory():
    """Current open inventory by city and bucket."""
    conn = _db()
    try:
        rows = conn.execute(
            """SELECT city, bucket, side, quote_side,
                      COUNT(*) as positions,
                      ROUND(SUM(cost_basis), 2) as total_cost,
                      ROUND(SUM(shares), 1) as total_shares
               FROM mm_positions
               WHERE status = 'open' AND mode = ?
               GROUP BY city, bucket, side
               ORDER BY total_cost DESC""",
            [mmcfg.MM_TRADE_MODE],
        ).fetchall()

        # City-level summary
        city_summary = conn.execute(
            """SELECT city,
                      COUNT(*) as positions,
                      ROUND(SUM(cost_basis), 2) as gross_exposure,
                      ROUND(SUM(CASE WHEN side='YES' THEN cost_basis ELSE -cost_basis END), 2) as net_exposure
               FROM mm_positions
               WHERE status = 'open' AND mode = ?
               GROUP BY city ORDER BY gross_exposure DESC""",
            [mmcfg.MM_TRADE_MODE],
        ).fetchall()

        return {
            "buckets": [dict(r) for r in rows],
            "cities": [dict(r) for r in city_summary],
            "limits": {
                "max_net_bucket": mmcfg.MAX_NET_PER_BUCKET_USD,
                "max_gross_city": mmcfg.MAX_GROSS_PER_CITY_USD,
            },
        }
    finally:
        conn.close()


# ── Adverse Selection ──────────────────────────────────────────────


@app.get("/api/mm/adverse")
def api_adverse():
    """Adverse selection analysis."""
    conn = _db()
    try:
        flagged = detect_adverse_selection(conn, table="mm_fill_log", mode=mmcfg.MM_TRADE_MODE)
        return {
            "flagged_fills": len(flagged),
            "recent": flagged[-20:] if flagged else [],
        }
    finally:
        conn.close()


# ── Model Quality ─────────────────────────────────────────────────


@app.get("/api/mm/model")
def api_model():
    """Model quality metrics on MM fills."""
    conn = _db()
    try:
        cal = calibration_curve(conn, table="mm_fill_log", mode=mmcfg.MM_TRADE_MODE)
        evo = edge_vs_outcome(conn, table="mm_fill_log", mode=mmcfg.MM_TRADE_MODE)
        lvs = lean_vs_symmetric(conn, table="mm_fill_log", mode=mmcfg.MM_TRADE_MODE)
        return {
            "calibration": cal,
            "edge_vs_outcome": evo,
            "lean_vs_symmetric": lvs,
        }
    finally:
        conn.close()


# ── Quote Log ──────────────────────────────────────────────────────


@app.get("/api/mm/quotes")
def api_quotes(limit: int = 100):
    """Recent quote log entries."""
    conn = _db()
    try:
        rows = conn.execute(
            """SELECT ts, city, bucket, quote_side, action, reason,
                      price, fair_value, spread_posted, inventory_net_bucket
               FROM mm_quote_log WHERE mode = ?
               ORDER BY ts DESC LIMIT ?""",
            [mmcfg.MM_TRADE_MODE, limit],
        ).fetchall()
        return {"quotes": [dict(r) for r in rows]}
    finally:
        conn.close()


# ── HTML Dashboard ─────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
def dashboard_page():
    """Main MM dashboard — single page with all tabs."""
    return _DASHBOARD_HTML


_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>MM Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { background: #0d1117; color: #c9d1d9; font-family: 'SF Mono', monospace; font-size: 13px; }
  .header { background: #161b22; padding: 12px 20px; border-bottom: 1px solid #30363d; display: flex; justify-content: space-between; align-items: center; }
  .header h1 { font-size: 16px; color: #58a6ff; }
  .header .mode { padding: 4px 8px; border-radius: 4px; font-size: 11px; }
  .mode-dry { background: #1f6feb33; color: #58a6ff; }
  .mode-live { background: #f8514933; color: #f85149; }
  .tabs { display: flex; gap: 0; background: #161b22; border-bottom: 1px solid #30363d; }
  .tab { padding: 10px 20px; cursor: pointer; color: #8b949e; border-bottom: 2px solid transparent; }
  .tab:hover { color: #c9d1d9; }
  .tab.active { color: #58a6ff; border-bottom-color: #58a6ff; }
  .content { padding: 20px; max-width: 1400px; margin: 0 auto; }
  .panel { display: none; }
  .panel.active { display: block; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 20px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 16px; }
  .card .label { font-size: 11px; color: #8b949e; text-transform: uppercase; }
  .card .value { font-size: 24px; font-weight: bold; margin-top: 4px; }
  .card .value.positive { color: #3fb950; }
  .card .value.negative { color: #f85149; }
  .card .value.neutral { color: #c9d1d9; }
  table { width: 100%; border-collapse: collapse; margin-top: 12px; }
  th, td { padding: 8px 12px; text-align: right; border-bottom: 1px solid #21262d; }
  th { color: #8b949e; font-size: 11px; text-transform: uppercase; }
  td:first-child, th:first-child { text-align: left; }
  .kill { color: #f85149; font-weight: bold; }
  .pass { color: #3fb950; font-weight: bold; }
  .warn { color: #d29922; }
  canvas { max-height: 300px; margin-top: 16px; }
  #refresh-ts { color: #484f58; font-size: 11px; }
</style>
</head>
<body>
<div class="header">
  <h1>MM Dashboard</h1>
  <div>
    <span id="mode-badge" class="mode mode-dry">DRY</span>
    <span id="refresh-ts"></span>
  </div>
</div>
<div class="tabs">
  <div class="tab active" onclick="showTab('summary')">Summary</div>
  <div class="tab" onclick="showTab('pnl')">P&L</div>
  <div class="tab" onclick="showTab('fills')">Fills</div>
  <div class="tab" onclick="showTab('inventory')">Inventory</div>
  <div class="tab" onclick="showTab('model')">Model</div>
</div>
<div class="content">

<!-- Summary -->
<div id="summary" class="panel active">
  <h2 style="margin-bottom:12px; color:#58a6ff;">Tier 1 Kill Metrics</h2>
  <div class="grid" id="kill-metrics"></div>
  <h2 style="margin:20px 0 12px; color:#58a6ff;">P&L Decomposition</h2>
  <div class="grid" id="pnl-cards"></div>
  <h2 style="margin:20px 0 12px; color:#58a6ff;">Bankroll</h2>
  <div class="grid" id="bankroll-cards"></div>
</div>

<!-- P&L -->
<div id="pnl" class="panel">
  <canvas id="pnl-chart"></canvas>
  <table id="pnl-table"></table>
</div>

<!-- Fills -->
<div id="fills" class="panel">
  <div class="tabs" style="background:transparent; border:none; margin-bottom:12px;">
    <div class="tab active" onclick="loadFills('city')">By City</div>
    <div class="tab" onclick="loadFills('tier')">By Tier</div>
    <div class="tab" onclick="loadFills('hour')">By Hour</div>
    <div class="tab" onclick="loadFills('quote_mode')">By Mode</div>
  </div>
  <table id="fills-table"></table>
</div>

<!-- Inventory -->
<div id="inventory" class="panel">
  <div class="grid" id="inv-summary"></div>
  <table id="inv-table"></table>
</div>

<!-- Model -->
<div id="model" class="panel">
  <h2 style="margin-bottom:12px; color:#58a6ff;">Lean vs Symmetric</h2>
  <div class="grid" id="model-lvs"></div>
  <h2 style="margin:20px 0 12px; color:#58a6ff;">Calibration Curve</h2>
  <canvas id="cal-chart"></canvas>
  <h2 style="margin:20px 0 12px; color:#58a6ff;">Edge vs Outcome</h2>
  <table id="edge-table"></table>
</div>

</div>

<script>
function showTab(name) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tabs .tab').forEach(t => t.classList.remove('active'));
  document.getElementById(name).classList.add('active');
  event.target.classList.add('active');
}

function card(label, value, cls='neutral') {
  return `<div class="card"><div class="label">${label}</div><div class="value ${cls}">${value}</div></div>`;
}

function pnlClass(v) { return v > 0 ? 'positive' : v < 0 ? 'negative' : 'neutral'; }
function killClass(v, target, killAt, higher=true) {
  if (higher ? v >= target : v <= target) return 'pass';
  if (higher ? v <= killAt : v >= killAt) return 'kill';
  return 'warn';
}

async function loadSummary() {
  const r = await fetch('/api/mm/summary');
  const d = await r.json();
  const p = d.pnl, f = d.fills, b = d.bankroll, l = d.lean_vs_symmetric;

  document.getElementById('mode-badge').textContent = d.config.mode.toUpperCase();
  document.getElementById('mode-badge').className = 'mode mode-' + d.config.mode;

  document.getElementById('kill-metrics').innerHTML = [
    card('Fill Rate', (f.fill_rate*100).toFixed(2)+'%', killClass(f.fill_rate, 0.005, 0.001)),
    card('RT Completion', (f.rt_completion_rate*100).toFixed(1)+'%', killClass(f.rt_completion_rate, 0.30, 0.10)),
    card('Toxicity', (f.toxicity_rate*100).toFixed(1)+'%', killClass(f.toxicity_rate, 0.25, 0.50, false)),
    card('Net P&L', '$'+p.net_pnl.toFixed(0), pnlClass(p.net_pnl)),
    card('Lean > Sym?', l.lean_better ? 'YES' : 'NO', l.lean_better ? 'positive' : 'negative'),
    card('Total Fills', f.total_fills, 'neutral'),
  ].join('');

  document.getElementById('pnl-cards').innerHTML = [
    card('Spread (RT)', '$'+p.spread_pnl.toFixed(0), pnlClass(p.spread_pnl)),
    card('Inventory', '$'+p.inventory_pnl.toFixed(0), pnlClass(p.inventory_pnl)),
    card('Rebates', '$'+p.rebate_income.toFixed(0), 'positive'),
    card('Adverse Cost', '-$'+p.adverse_selection_cost.toFixed(0), 'negative'),
  ].join('');

  document.getElementById('bankroll-cards').innerHTML = [
    card('Effective', '$'+b.effective.toFixed(0), 'neutral'),
    card('Realized P&L', '$'+b.realized_pnl.toFixed(0), pnlClass(b.realized_pnl)),
    card('At Floor?', b.at_floor ? 'YES' : 'No', b.at_floor ? 'kill' : 'pass'),
  ].join('');

  document.getElementById('refresh-ts').textContent = 'Updated: ' + new Date().toLocaleTimeString();
}

async function loadPnl() {
  const r = await fetch('/api/mm/pnl');
  const d = await r.json();
  if (!d.daily.length) { document.getElementById('pnl-table').innerHTML = '<tr><td>No data yet</td></tr>'; return; }

  let cum = 0;
  let html = '<tr><th>Date</th><th>Spread</th><th>Inventory</th><th>Rebates</th><th>Adverse</th><th>Net</th><th>Cumul</th><th>Fills</th><th>RT</th></tr>';
  d.daily.forEach(r => {
    cum += r.net_pnl;
    html += `<tr><td>${r.date}</td><td>$${r.spread_pnl.toFixed(0)}</td><td>$${r.inventory_pnl.toFixed(0)}</td>
      <td>$${r.rebate_income.toFixed(0)}</td><td class="negative">-$${r.adverse_selection_cost.toFixed(0)}</td>
      <td class="${pnlClass(r.net_pnl)}">$${r.net_pnl.toFixed(0)}</td>
      <td class="${pnlClass(cum)}">$${cum.toFixed(0)}</td>
      <td>${r.total_fills}</td><td>${r.rt_matched}</td></tr>`;
  });
  document.getElementById('pnl-table').innerHTML = html;
}

async function loadFills(dim='city') {
  const r = await fetch('/api/mm/fills?group_by='+dim);
  const d = await r.json();
  let html = '<tr><th>'+dim+'</th><th>Fills</th><th>P&L</th><th>Avg P&L</th><th>Win Rate</th><th>RT</th></tr>';
  d.data.forEach(r => {
    html += `<tr><td>${r.value}</td><td>${r.n}</td><td class="${pnlClass(r.pnl)}">$${r.pnl.toFixed(0)}</td>
      <td>$${r.avg_pnl.toFixed(2)}</td><td>${(r.win_rate*100).toFixed(0)}%</td><td>${r.rt_count}</td></tr>`;
  });
  document.getElementById('fills-table').innerHTML = html;
}

async function loadInventory() {
  const r = await fetch('/api/mm/inventory');
  const d = await r.json();
  document.getElementById('inv-summary').innerHTML = [
    card('Open Positions', d.cities.reduce((s,c) => s+c.positions, 0), 'neutral'),
    card('Gross Exposure', '$'+d.cities.reduce((s,c) => s+c.gross_exposure, 0).toFixed(0), 'neutral'),
    card('Limit (bucket)', '$'+d.limits.max_net_bucket, 'neutral'),
    card('Limit (city)', '$'+d.limits.max_gross_city, 'neutral'),
  ].join('');

  let html = '<tr><th>City</th><th>Positions</th><th>Gross $</th><th>Net $</th></tr>';
  d.cities.forEach(c => {
    html += `<tr><td>${c.city}</td><td>${c.positions}</td><td>$${c.gross_exposure}</td>
      <td class="${pnlClass(c.net_exposure)}">$${c.net_exposure}</td></tr>`;
  });
  document.getElementById('inv-table').innerHTML = html;
}

async function loadModel() {
  const r = await fetch('/api/mm/model');
  const d = await r.json();
  const l = d.lean_vs_symmetric;
  document.getElementById('model-lvs').innerHTML = [
    card('Lean P&L', '$'+(l.lean.pnl||0).toFixed(0), pnlClass(l.lean.pnl)),
    card('Lean Fills', l.lean.n, 'neutral'),
    card('Sym P&L', '$'+(l.symmetric.pnl||0).toFixed(0), pnlClass(l.symmetric.pnl)),
    card('Sym Fills', l.symmetric.n, 'neutral'),
    card('Lean Better?', l.lean_better ? 'YES' : 'NO', l.lean_better ? 'positive' : 'negative'),
    card('Delta', '$'+(l.delta_pnl||0).toFixed(0), pnlClass(l.delta_pnl)),
  ].join('');

  let html = '<tr><th>Edge Bin</th><th>Fills</th><th>Avg P&L</th><th>Total P&L</th><th>Win Rate</th></tr>';
  (d.edge_vs_outcome||[]).forEach(r => {
    html += `<tr><td>${r.edge_bin}</td><td>${r.n}</td><td>$${r.avg_pnl.toFixed(2)}</td>
      <td class="${pnlClass(r.total_pnl)}">$${r.total_pnl.toFixed(0)}</td><td>${(r.win_rate*100).toFixed(0)}%</td></tr>`;
  });
  document.getElementById('edge-table').innerHTML = html;
}

// Initial load
loadSummary();
loadPnl();
loadFills('city');
loadInventory();
loadModel();
// Auto-refresh every 60s
setInterval(loadSummary, 60000);
</script>
</body>
</html>"""
