# ADR-007: Provider Protocols, Mailpit SMTP & Passive Failover

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
NotifyFlow must avoid coupling delivery workers to any single email/SMS/push vendor, support real local email inspection without paid API credentials, allow deterministic fault injection in tests, and support provider failover (`FR-12`, `FR-13`).

## Options Considered

1. **Typed Python `Protocol` interfaces + Mailpit SMTP (email) + `httpx` (webhooks) + Mock adapters (SMS/push/fault tests) + Passive Health Tracker** *(Recommended Default)*
   - *Pros:* Zero external vendor sign-up/secrets needed for local run or CI; Mailpit shows real rendered emails in a web UI (`:8025`); mock providers let tests inject exact `500`, `429`, `Retry-After`, and timeout scenarios; passive circuit breaker (`HEALTHY` / `DEGRADED` / `UNHEALTHY`) avoids active health-check spam.
   - *Cons:* Doesn't exercise a real telecom carrier or commercial email API out of the box (deferred to v1.2 Could goal).
   - *Wrong choice if:* Production SLA requires live SMS/email delivery on day 1 (still works cleanly — just plug in an adapter implementing the same protocol).
2. **Hard-code a single vendor SDK (e.g., SendGrid/Twilio)**
   - *Pros:* Direct real delivery.
   - *Cons:* Violates scope §5/§14, forces secrets/billing for tests, blocks failover demonstration.

## Decision
Define minimal typed `Protocol` interfaces (`providers/base.py`) returning a uniform `DeliveryResult(ok, provider, response_code, retryable, retry_after_seconds, error_code, error_message, external_id)`. Ship `SmtpEmailProvider` (Mailpit locally), `HttpWebhookProvider`, and controllable `MockEmailProvider` / `MockSmsProvider` / `MockPushProvider`. Add passive failover health tracker in Milestone `M6` (`Should`).

## Consequences
- `+` Offline/CI-friendly full end-to-end stack with zero paid API keys
- `+` Swapping in Resend/SES/Twilio later requires zero worker changes
- `-` Real-world SMTP bounce/deliverability webhooks are out of scope for v1
- **What would change this decision:** Adding a live production email/SMS provider adapter in v1.2.
