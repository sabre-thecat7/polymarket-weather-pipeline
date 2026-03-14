"""
Operational agents for the weather trading pipeline.

Four specialized agents for monitoring, quality, and analysis:

  code_audit       — Static analysis for bugs, unit mismatches, dead code
  health_ops       — Collector freshness, dry-run P&L, pipeline health
  edge_analysis    — Backtest edge, P&L calibration, model vs market
  integration_test — Schema validation, data flow, migration checks

Usage:
    python -m scripts.agents.health_ops
    python -m scripts.agents.code_audit
    python -m scripts.agents.edge_analysis
    python -m scripts.agents.integration_test
    python -m scripts.agents.runner          # all four
    python -m scripts.agents.runner --agents health_ops edge_analysis
"""
