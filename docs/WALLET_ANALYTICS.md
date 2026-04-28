# Wallet Analytics

The wallet dashboard is served at `/wallet` and backed by `/api/wallet-analytics`.

Profit comes from Polymarket's public `user-pnl-api.polymarket.com/user-pnl` endpoint. The latest `p` value in that time series is used for the headline all-time profit metric.

The `/closed-positions` endpoint is still collected for drill-down context, but its `realizedPnl` values are treated as a sample-limited diagnostic. They are not summed into all-time profit.
