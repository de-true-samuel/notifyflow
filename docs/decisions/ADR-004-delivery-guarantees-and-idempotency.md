# ADR-004: At-Least-Once Delivery & Multi-Layer Idempotency

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
Network failures can occur *after* a provider/webhook accepts a message and *before* the worker receives the HTTP `200`/SMTP `OK` response (or before the worker commits `DELIVERED` and calls `XACK`). Therefore, **strict exactly-once external delivery cannot be guaranteed by a local database transaction alone**.

## Options Considered

1. **At-Least-Once processing + 3-layer idempotency** *(Recommended Default)*
   - *Layer 1 (Ingestion):* `events.id` PK (`event_id`) + `payload_hash` check prevents duplicate events.
   - *Layer 2 (Fan-out):* `notifications.idempotency_key` unique constraint (`{event_id}:{rule_id}:{channel}:{target}`) prevents duplicate notifications when `events:ingest` replays.
   - *Layer 3 (Delivery):* Pass `Idempotency-Key: <notification_id>` header to webhooks/providers that support it, plus record every `delivery_attempts` row and skip already-`DELIVERED`/`CANCELLED` notifications.
   - *Pros:* Honest, industry-standard distributed-systems guarantee; prevents virtually all duplicate work; explicitly acknowledges the external boundary.
   - *Cons:* An uncooperative external webhook/SMTP server can still theoretically deliver twice in the narrow crash-after-send window.
2. **At-Most-Once delivery (ack before calling provider)**
   - *Pros:* Never sends duplicates.
   - *Cons:* Silently drops notifications whenever a worker crashes mid-flight — unacceptable for transactional alerts like `payment.completed`.
3. **Claiming "Exactly-Once"**
   - *Pros:* Sounds nice in marketing.
   - *Cons:* Technically incorrect without two-phase commit or universal provider-side idempotency.

## Decision
Adopt **At-Least-Once delivery semantics** with **3-layer idempotency** and explicitly document the external delivery boundary in `SPEC.md` (`NFR-3`), `ARCHITECTURE.md`, and `RELIABILITY_AND_FAILURE_MODES.md`.

## Consequences
- `+` Zero silent loss on crashes/replays
- `+` Safe duplicate event ingestion and outbox relay retries
- `-` Webhook consumers must still deduplicate on `Idempotency-Key` / `X-Notification-ID` for complete end-to-end safety
- **What would change this decision:** Never — this is a fundamental distributed-systems constraint (FLP / Two Generals problem).
