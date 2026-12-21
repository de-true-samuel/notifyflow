# ADR-012: Scheduling Mechanism (Delayed & Retry Scheduling)

- **Date:** 2026-12-19
- **Status:** `Accepted` (confirmed by owner 2026-12-21)

## Context
Both delayed/scheduled notifications (`scheduled_for`, `FR-19`) and non-blocking exponential backoff retries (`next_retry_at`, `FR-14`) need a durable mechanism to wait until a future UTC timestamp and then enqueue the notification onto the right channel Redis Stream — **without** losing scheduled items on Redis restarts or double-enqueueing across multiple scheduler replicas.

## Options Considered

1. **PostgreSQL polling scheduler (`FOR UPDATE SKIP LOCKED`) unifying both `PENDING` (`scheduled_at <= now()`) and `RETRYING` (`next_retry_at <= now()`)** *(Recommended Default)*
   - *Pros:* One unified durable mechanism for both retries and scheduled reminders; survives Redis and worker restarts with zero data loss; safe multi-instance concurrency via `SKIP LOCKED`; trivially supports cancellation (`UPDATE status = 'CANCELLED'` stops it cleanly); partial indexes keep polling fast.
   - *Cons:* Polling granularity (~1s default); not meant for sub-100ms timers.
   - *Wrong choice if:* Billions of scheduled jobs require hierarchical timing wheels or dedicated job engines.
2. **Celery Beat / APScheduler**
   - *Pros:* Built-in cron features.
   - *Cons:* Extra framework/state model duplicating what our Postgres state machine and Redis Streams already do cleanly.
3. **Redis Sorted Set (`ZSET` score = unix timestamp)**
   - *Pros:* Low-latency polling.
   - *Cons:* Non-authoritative duplicate state; vulnerable to Redis data loss; harder to cancel atomically with DB state.

## Decision
Use a single lightweight **`scheduler_worker`** polling PostgreSQL partial indexes (`WHERE status = 'PENDING'` and `WHERE status = 'RETRYING'`) every `SCHEDULER_POLL_INTERVAL_SECONDS` (`1.0s` default) using `SELECT ... FOR UPDATE SKIP LOCKED`, transitioning due rows to `QUEUED`, and inserting `outbox_events` rows in the same transaction (or publishing directly to Redis Streams with fallback).

## Consequences
- `+` Zero extra scheduler infrastructure or dependencies
- `+` Cancellation before due time is 100% atomic and race-free
- `+` Multi-replica scheduler safe out of the box
- `-` ~1s typical wakeup latency (more than adequate for reminders and retries)
- **What would change this decision:** Load tests showing scheduler polling saturating Postgres CPU (mitigate by tuning batch size, index, and poll interval, or partitioning `notifications`).
