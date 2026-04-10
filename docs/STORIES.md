# Phase: Limit Order Lifecycle Management
Mode: batch
Started: 2026-04-09
Last updated: 2026-04-09

---

## Story 1: Order Revalidation Sweep
Status: done

As the V2 trading system, I want to periodically revalidate open unfilled limit orders
against current model predictions so that orders with evaporated edge are cancelled
before adverse fills.

Acceptance criteria:
- [ ] New async task `order_revalidation_loop` runs every signal cycle (~15 min)
- [ ] For each open unfilled order (sent/acked), re-query model for current edge
- [ ] Cancel if: edge flipped direction, edge < MIN_EDGE (3%)
- [ ] Reprice if: edge valid but price changed >2 ticks (delegate to U5)
- [ ] Keep if: edge valid, price unchanged
- [ ] Live: cancel on CLOB + DB. Dry: DB only
- [ ] Per-cycle log: `REVALIDATION: checked=N, cancelled=N, repriced=N, kept=N`
- [ ] Errors logged as WARNING, never crash the loop

### Chunks:
- [x] Chunk 1: `_get_current_edge()` helper — model lookup for (city, date, bucket, side) — verified
- [x] Chunk 2: Core `_revalidate_open_orders()` — scan, apply cancel/keep rules, CLOB cancel — verified
- [x] Chunk 3: `order_revalidation_loop` async task wired into main.py (20 tasks total) — verified

---

## Story 2: Order TTL Enforcement
Status: done

As the V2 trading system, I want to enforce max age on unfilled orders so stale orders
from previous forecast cycles don't get filled at outdated prices.

Acceptance criteria:
- [ ] Config: ORDER_TTL_LIVE_S = 21600 (6h), ORDER_TTL_DRY_S = 43200 (12h)
- [ ] Config: ORDER_TTL_D0_CUTOFF_H = 15 (cancel D-0 past 3pm local)
- [ ] TTL check integrated into revalidation sweep (Story 1 chunk 2)
- [ ] Cancelled orders logged with reason: ttl_expired or past_d0_peak

### Chunks:
- [x] Chunk 1: Config constants + TTL/D-0 peak logic in revalidation sweep — verified
Note: TTL and D-0 peak checks integrated into Story 1's revalidate_open_orders()

---

## Story 3: Committed Capital Tracking
Status: done

As the V2 trading system, I want budget checks to include committed capital (open
unfilled live orders) so we don't over-allocate when orders sit on the book.

Acceptance criteria:
- [ ] `_load_committed_capital()` — SUM(size_usd) of live orders in (sent, acked)
- [ ] Budget = bankroll * 0.80 - deployed - committed
- [ ] Per-city budget also accounts for committed
- [ ] Dashboard: committed field in summary endpoint
- [ ] Cancelled orders free committed capital immediately

### Chunks:
- [x] Chunk 1: Budget already counts committed capital (sent/acked/new/partial in _load_deployed_capital) — verified
- [x] Chunk 2: Dashboard API `committed` field added to /api/summary — verified
Note: _load_deployed_capital already includes unfilled orders in budget calculation.
Only needed dashboard separation of committed vs deployed.
