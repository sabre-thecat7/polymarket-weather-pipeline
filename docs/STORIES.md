# Phase: #31b Order Book Depth Integration
Mode: tight
Started: 2026-03-23
Last updated: 2026-03-23 (all 3 stories complete)

---

## Story 1: L2 Order Book in WebSocket + Redis
Status: done

As the execution layer, I want real-time L2 order book depth stored in Redis
so that execution algos can read depth before placing orders.

Acceptance criteria:
- [ ] clob_ws.py subscribes with level=2, initial_dump=true, custom_feature_enabled=true
- [ ] In-memory book maintained per token (bids/asks dicts, rebuilt on reconnect)
- [ ] pm:depth:{token_id} written to Redis on every book update
- [ ] KEY_DEPTH and TTL_DEPTH added to v2/config.py
- [ ] Existing pm:prices:{token} (BBO) continues working unchanged

### Chunks:
- [ ] Chunk 1: Add KEY_DEPTH, TTL_DEPTH to v2/config.py
- [ ] Chunk 2: Add in-memory book dict + depth computation to clob_ws.py
- [ ] Chunk 3: Write pm:depth:{token} to Redis on snapshot and price_change events
- [ ] Chunk 4: Update WebSocket subscription to level=2, initial_dump=true, custom_feature_enabled=true

### Test evaluation:
| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| _compute_depth() | Days | Medium | Rarely | UNIT TEST | Math that feeds algo sizing |
| _handle_snapshot() book parse | Immediate | Low | Rarely | No test (log) | Crashes visibly |
| _handle_price_change() delta | Hours | Medium | Rarely | UNIT TEST | Delta wrong = silent drift |
| Redis depth write | Immediate | Low | Rarely | No test (log) | Existing pattern |

E2e tests: not yet written
Docs updated: no

---

## Story 2: OMS Reads Depth + Passes to Algos
Status: done

As the OMS, I want to read order book depth from Redis and pass it to execution
algos so that algo sizing decisions are informed by real market state.

Acceptance criteria:
- [ ] OMS reads pm:depth:{token} before algo dispatch
- [ ] book_depth populated with real value (not hardcoded 0)
- [ ] Falls back to 0 if Redis key missing or stale
- [ ] IcebergOrder: chunks at 25% of visible depth
- [ ] AggressiveTaker: logs warning if size > depth at ask
- [ ] PassiveLimit: skips if queue depth > $500

### Chunks:
- [ ] Chunk 1: OMS reads pm:depth:{token} from Redis, passes to algos
- [ ] Chunk 2: IcebergOrder uses real depth for chunk sizing
- [ ] Chunk 3: AggressiveTaker logs warning when size > depth
- [ ] Chunk 4: PassiveLimit skips when queue > $500

### Test evaluation:
| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| OMS depth read + fallback | Hours | Low | Rarely | No test (log) | Redis read, visible |
| Iceberg chunk sizing | Days | Money | Rarely | UNIT TEST | Wrong chunks = market impact |
| Aggressive depth warning | Immediate | Low | Rarely | No test (log) | Just a log |
| Passive queue skip | Hours | Medium | Rarely | UNIT TEST | Silent skip needs verification |

E2e tests: not yet written
Docs updated: no

---

## Story 3: Dry Fill Simulation (Book Walk)
Status: done

As the validation system, I want dry-mode fills to simulate realistic execution
by walking the order book so that P&L reflects actual spread impact.

Acceptance criteria:
- [ ] Dry fill computes simulated_fill_price by walking book levels
- [ ] simulated_fill_price becomes entry_price and cost_basis on dry positions
- [ ] Slippage logged per order
- [ ] Dashboard shows avg slippage KPI
- [ ] Falls back to target price + warning when no book data

### Chunks:
- [ ] Chunk 1: Add simulated_fill_price column to v2_orders
- [ ] Chunk 2: Book walk function (compute fill price at size by walking asks)
- [ ] Chunk 3: Wire into OMS dry fill — simulated price as entry_price
- [ ] Chunk 4: Dashboard slippage KPI

### Test evaluation:
| Function/Path | Discovery | Cost | Changes? | Decision | Reason |
|---|---|---|---|---|---|
| walk_book() math | Days | Money | Rarely | UNIT TEST | Core math, affects all dry P&L |
| simulated_fill_price column | Immediate | Low | Once | No test | Schema, verify manually |
| Dashboard slippage KPI | Immediate | Low | Rarely | No test | Visual |

E2e tests: not yet written
Docs updated: no

---

## Story 4: Polymarket Resolution via WebSocket
Status: done

As the position manager, I want to resolve positions from Polymarket's market_resolved
WebSocket event so that positions close within minutes of settlement, with WU as fallback.

Acceptance criteria:
- [x] clob_ws handles market_resolved events, writes to Redis
- [x] Position resolver checks Polymarket first, WU fallback
- [x] resolution_source tracked per position
- [x] Modular design for Kalshi extensibility

### Chunks:
- [x] Chunk 1: KEY_RESOLVED config, resolution_source column
- [x] Chunk 2: _handle_market_resolved in clob_ws
- [x] Chunk 3: Resolver priority — Polymarket first, WU fallback
- [x] Chunk 4: Tests (2 new, 108 total pass)
