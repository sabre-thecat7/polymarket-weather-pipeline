---
name: edge-analysis
description: Backtest edge analysis, P&L calibration, and model vs market comparison
user-invocable: true
---

Run a comprehensive edge analysis comparing model performance to market and actual P&L.

1. Run `python -m scripts.agents.edge_analysis` for the automated report
2. Analyze the results:
   - **Model edge**: Is backtest hit rate > 40% overall? Is MAE improving?
   - **Edge calibration**: Does higher model edge correlate with higher win rate?
   - **P&L concentration**: What % of P&L comes from top 5 trades? Is this sustainable?
   - **US vs International**: Compare MAE and hit rates. Identify which city group has stronger edge.
   - **Lead time**: Which lead times (D-0/D-1/D-2/D-3) are most profitable?
3. Cross-reference with dry-run P&L:
   - For each city: compare backtest hit rate vs actual dry-run win rate
   - Identify cities where backtest predicts edge but dry-run shows losses (or vice versa)
   - Flag if P&L is driven by skill vs luck (concentration analysis)
4. Run `python -m scripts.backtester --walk-forward` if backtest data is stale (>7 days old)
5. Produce actionable recommendations:
   - Should any cities be disabled/added?
   - Should edge thresholds be adjusted?
   - Should position sizing change?
   - Is the strategy ready for live trading?
