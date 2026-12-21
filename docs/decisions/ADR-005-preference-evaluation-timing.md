# ADR-005: User Preference Evaluation Timing

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21) — *Owner confirmed dual-check (`OQ-2`) and mandatory `security` (`OQ-4`)*

## Context
The scope doc (§10) explicitly highlights a key design trade-off:
> Should user preferences be evaluated when the event arrives, or immediately before delivery?

Example: A user schedules a marketing reminder for 7 days from now (`scheduled_for`), then disables marketing emails on day 3.

## Options Considered

1. **Fan-out time only**
   - *Pros:* Simple, fast workers, zero extra DB lookup at send time.
   - *Cons:* Respects stale preferences for delayed/scheduled/retried notifications — user could still get an email they opted out of 4 days ago!
2. **Pre-send only**
   - *Pros:* Always respects latest preference.
   - *Cons:* Creates unnecessary queued notifications and Redis Stream churn for users who already opted out.
3. **Dual-check: Fan-out time AND immediately before send (for `PENDING`/scheduled/retried)** *(Recommended Default)*
   - *Pros:* Avoids queue waste when already opted out **and** prevents sending after an opt-out occurs between scheduling and delivery. Records `CANCELLED` (`status_reason="suppressed_by_preference"`) for auditability ("why didn't the user receive this?").
   - *Cons:* One extra indexed PK lookup per delivery attempt (~0.5 ms in Postgres).
   - *Wrong choice if:* Ultra-high throughput makes a single PK lookup unacceptable (in which case cache preferences in Redis briefly).

## Decision
Use **dual-check preference evaluation** (fan-out + right before provider call inside worker), recording suppressed notifications as `CANCELLED` with `status_reason = "suppressed_by_preference"`. Pending owner confirmation of `OQ-2` and whether `transactional` category allows opt-out (`OQ-4`).

## Consequences
- `+` Full audit trail answering "why didn't this user get notified?"
- `+` Prevents embarrassing post-unsubscribe deliveries on scheduled/retried messages
- `-` Slightly more rows in `notifications` table (suppressed records)
- **What would change this decision:** Extreme notification volume where storing suppressed rows bloats Postgres (could switch to a lightweight metric/audit counter instead).
