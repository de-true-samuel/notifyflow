# ADR-003: Transactional Outbox Pattern

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
`POST /events` must both persist the event in PostgreSQL and publish it to Redis Streams. Doing both sequentially without an outbox creates the classic **dual-write bug**:
- If DB commit succeeds and Redis `XADD` fails → event is silently lost forever.
- If Redis `XADD` succeeds and DB commit fails → workers consume a ghost `event_id`.

## Options Considered

1. **PostgreSQL Transactional Outbox (`outbox_events`) + Polling Relay (`FOR UPDATE SKIP LOCKED`)** *(Recommended Default)*
   - *Pros:* Atomic DB transaction commits both business row and outbox row; survives Redis outages cleanly (`POST /events` still returns `202`!); simple SQL (`~50` lines of relay code); supports multiple relay instances safely.
   - *Cons:* Adds ~50–500 ms relay polling latency (completely fine for async notifications) and one extra DB table + background loop.
   - *Wrong choice if:* Sub-millisecond end-to-end delivery latency is strictly required.
2. **Direct `XADD` inside `POST /events` after DB commit**
   - *Pros:* Slightly simpler initially; lower immediate dispatch latency.
   - *Cons:* Fails the durability requirement (`NFR-2`) whenever Redis hiccups or the API crashes between commit and `XADD`.
3. **CDC with Debezium**
   - *Pros:* Zero polling, log-based streaming.
   - *Cons:* Requires Kafka Connect + Debezium — massive complexity overkill for v1.

## Decision
Use the **Transactional Outbox Pattern** for both event ingestion (`events` → `outbox_events`) and notification enqueueing (`notifications` → `outbox_events`). The relay polls unpublished rows with `SELECT ... FOR UPDATE SKIP LOCKED`, publishes to Redis Streams, and sets `published_at = now()`.

## Consequences
- `+` Zero lost accepted events during Redis downtime or process crashes
- `+` Demonstrates a signature distributed-systems pattern in a portfolio build
- `+` Relay crashes after `XADD` before `UPDATE` only cause harmless duplicates (handled by `ADR-004`)
- `-` Relay polling creates small baseline DB read load (mitigated by partial index `WHERE published_at IS NULL`)
- **What would change this decision:** Requiring ultra-low (<5 ms) dispatch latency with zero polling (could add Postgres `LISTEN/NOTIFY` wakeup as an optimization later).
