# ADR-002: Message Broker — Redis Streams

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
The platform needs independent per-channel queues, consumer groups, explicit acknowledgements, crash recovery for unacknowledged messages, replay capability, and low operational overhead for local Docker Compose and a solo developer. Redis is already needed for rate limiting (`FR-17`).

## Options Considered

1. **Redis Streams (via Redis 7)** *(Recommended Default)*
   - *Pros:* Single extra service (already used for rate limiting); native consumer groups (`XREADGROUP`), explicit `XACK`, pending entry list (PEL) + `XAUTOCLAIM` crash recovery, easy inspection (`XLEN`, `XPENDING`, `XINFO`), replayable IDs.
   - *Cons:* In-memory bounded capacity (`MAXLEN`); no native per-message delayed delivery or complex exchange routing (we handle scheduling/retries in PostgreSQL, `ADR-012`); weaker durability than disk-backed brokers under power loss (mitigated by PostgreSQL transactional outbox, `ADR-003`).
   - *Wrong choice if:* You need multi-million-message retained event logs on disk (use Kafka) or complex AMQP routing topologies (use RabbitMQ).
2. **RabbitMQ**
   - *Pros:* Mature AMQP semantics, native DLX (dead-letter exchanges), priority queues, disk persistence.
   - *Cons:* Extra broker container alongside Redis (still needed for rate limiting); heavier operational setup for v1; doesn't teach Streams/PEL directly.
3. **Apache Kafka**
   - *Pros:* Massive throughput, durable partitioned log, long retention.
   - *Cons:* Severe operational overkill for a solo v1 build; poor fit for per-notification retry/cancel workflows.

## Decision
Use **Redis Streams** for `events:ingest`, per-channel streams (`notifications:{email,webhook,sms,push}`), and `notifications:dlq`, paired with PostgreSQL as the system of record.

## Consequences
- `+` Minimal infrastructure (Postgres + Redis only)
- `+` Great hands-on learning of consumer groups, `XACK`, PEL, and `XAUTOCLAIM`
- `+` Easy to scale per-channel workers independently
- `-` Must explicitly build delayed retries/scheduling in Postgres (`ADR-012`)
- `-` Must set `MAXLEN ~` carefully and never treat Redis as durable truth
- **What would change this decision:** Needing >100k sustained msgs/sec with multi-day broker retention or multi-consumer broadcast replay across independent teams.
