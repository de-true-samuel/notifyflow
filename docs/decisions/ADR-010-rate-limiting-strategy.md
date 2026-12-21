# ADR-010: Rate Limiting Strategy

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
External providers and merchant webhook endpoints enforce request quotas (e.g., 10,000 emails/min, 60 webhooks/min). Multiple concurrent workers must share a single coordinated rate limit so scaling `worker-webhook` to 8 instances doesn't multiply traffic 8× past a destination's limit (`FR-17`).

## Options Considered

1. **Redis atomic Lua sliding-window counter (or token bucket) keyed by `rl:provider:{name}` and `rl:webhook:{endpoint_id}`** *(Recommended Default)*
   - *Pros:* Coordinated across all worker instances; zero race conditions (Lua executes atomically inside Redis); reuses existing Redis instance; simple to inspect and test.
   - *Cons:* Adds one Redis round-trip per delivery attempt (<0.5 ms locally); depends on Redis availability.
   - *Wrong choice if:* Workers must stay strictly rate-limited even during a total Redis outage (mitigate with bounded per-worker fallback).
2. **In-memory Python token bucket per worker**
   - *Pros:* Zero Redis dependency.
   - *Cons:* Breaks as soon as `WORKER_CONCURRENCY > 1` or `--scale worker-webhook=4` (limit multiplies per process!).

## Decision
Use an **atomic Redis Lua token-bucket / fixed-or-sliding-window limiter** checked immediately before invoking providers (`rl:provider:{provider}`) and webhook destinations (`rl:webhook:{endpoint_id}`). When throttled:
- Do **not** burn `attempt_count` toward `DEAD_LETTER`.
- Reschedule notification with `status = 'RETRYING'` and `next_retry_at = now() + retry_after_ms` + small jitter.
- Increment `provider_rate_limits_total{scope, target}`.
If Redis errors unexpectedly during rate check, log `WARNING` and defer briefly (fail-closed for external webhook floods, bounded retry) — never silently swallow the error.

## Consequences
- `+` Horizontally accurate limits across any number of workers
- `+` Throttled messages wait politely instead of prematurely landing in DLQ
- `-` Extra Redis round-trip per attempt (negligible next to SMTP/HTTP latency)
- **What would change this decision:** Ultra-high throughput (>50k sends/sec) where local leaky-bucket batching with periodic Redis lease sync reduces Redis RTTs.
