# ADR-006: Retry Backoff, Jitter & DLQ Design

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
External email providers and webhook endpoints fail transiently (`429`, `500`, `502`, `503`, `504`, timeouts) and permanently (`400`, `401`, `403`, `404`, `410`, bad template, SSRF block). Retrying immediately causes thundering herds; retrying forever wastes resources; silently dropping exhausted messages loses critical data.

## Options Considered

1. **Non-blocking PostgreSQL `next_retry_at` + capped exponential backoff + full jitter + `Retry-After` + DB `DEAD_LETTER` + `notifications:dlq` stream** *(Recommended Default)*
   - *Pros:* Workers never block (`sleep`) waiting for retries; jitter prevents synchronized retry storms after an outage recovers; `Retry-After` respects provider guidance; DLQ is both queryable via SQL (`GET /admin/failed-deliveries`) and observable via Redis Stream (`notifications:dlq`).
   - *Cons:* Retry precision depends on `SCHEDULER_POLL_INTERVAL_SECONDS` (default `1s`).
2. **In-worker `asyncio.sleep(backoff)`**
   - *Pros:* Tiny code.
   - *Cons:* Terrible in production — ties up worker slots, loses retry timer on crash, holds messages in PEL too long triggering duplicate `XAUTOCLAIM`.
3. **Separate Redis delayed sorted set (`ZSET`)**
   - *Pros:* Sub-second precision.
   - *Cons:* Loses durability on Redis crash; duplicates what `notifications.next_retry_at` already stores durably in Postgres.

## Decision
Use **non-blocking PostgreSQL-backed retries** (`status = 'RETRYING'`, `next_retry_at`) promoted by the scheduler worker, with formula `delay = min(max_delay, base_delay * 2^(attempt - 1))` and optional full jitter `uniform(0, delay)`, honoring `Retry-After` (capped at `RETRY_MAX_DELAY_SECONDS`). Classify HTTP status codes strictly (see [RELIABILITY_AND_FAILURE_MODES.md](../RELIABILITY_AND_FAILURE_MODES.md) §4). Exhausted or permanent failures move to `DEAD_LETTER` and emit to `notifications:dlq`.

## Consequences
- `+` Zero blocked worker threads during backoffs
- `+` Survives worker and Redis restarts with exact retry state preserved
- `+` Supports manual admin replay (`POST /notifications/{id}/retry`) preserving monotonic `attempt_number`
- `-` Scheduler polling adds ~1s jitter on short retries (totally fine for async delivery)
- **What would change this decision:** Requiring sub-100ms exact retry timing (unlikely for notifications).
