# Architecture Decision Records (ADRs)

ADRs record **important technical decisions**, the **options considered**, the **trade-offs accepted**, and **what would change our mind**. They prevent future sessions (human or AI) from accidentally reversing a deliberate choice.

## Status Definitions

| Status | Meaning | Rule for AI Agents |
|---|---|---|
| **`Proposed (Default)`** | Recommended default drafted during planning. **Not yet confirmed by the owner.** | **STOP and ask the owner to confirm** before locking into code. |
| **`Accepted`** | Confirmed by the owner. | Do **not** reverse without explicit owner approval. |
| **`Superseded`** | Replaced by a newer ADR (linked). | Follow the replacement ADR. |
| **`Rejected`** | Explicitly considered and declined. | Do not re-propose without new evidence. |

## ADR Index

| ID | Title | Status | Related Spec / OQ |
|---|---|---|---|
| [ADR-001](ADR-001-tech-stack-and-python-runtime.md) | Tech Stack & Python Runtime (`3.12` vs `3.14`) | `Proposed (Default)` | `OQ-1`, `NFR-10` |
| [ADR-002](ADR-002-message-broker-redis-streams.md) | Message Broker: Redis Streams vs RabbitMQ vs Kafka | `Proposed (Default)` | `FR-11`, `NFR-4` |
| [ADR-003](ADR-003-transactional-outbox-pattern.md) | Transactional Outbox Pattern (PostgreSQL → Relay → Redis) | `Proposed (Default)` | `FR-4`, `NFR-2` |
| [ADR-004](ADR-004-delivery-guarantees-and-idempotency.md) | At-Least-Once Delivery & Multi-Layer Idempotency | `Proposed (Default)` | `FR-2`, `FR-14`, `NFR-3` |
| [ADR-005](ADR-005-preference-evaluation-timing.md) | User Preference Evaluation Timing (Fan-Out vs Pre-Send) | `Proposed (Default)` | `FR-6`, `OQ-2`, `OQ-4` |
| [ADR-006](ADR-006-retry-backoff-and-dlq-design.md) | Retry Backoff, Jitter, `Retry-After` & DLQ Design | `Proposed (Default)` | `FR-14`, `FR-15` |
| [ADR-007](ADR-007-provider-abstraction-and-mock-first.md) | Provider Protocols, Mailpit SMTP & Passive Failover | `Proposed (Default)` | `FR-12`, `FR-13` |
| [ADR-008](ADR-008-webhook-signing-and-ssrf-protection.md) | Webhook `HMAC-SHA256` Signing, Encryption & SSRF Defense | `Proposed (Default)` | `FR-16`, `NFR-6` |
| [ADR-009](ADR-009-template-versioning-and-rendering.md) | Immutable Versioned Templates & Sandboxed Jinja2 | `Proposed (Default)` | `FR-7`, `FR-8`, `OQ-6` |
| [ADR-010](ADR-010-rate-limiting-strategy.md) | Redis Per-Provider & Per-Destination Rate Limiting | `Proposed (Default)` | `FR-17` |
| [ADR-011](ADR-011-api-authentication-and-authorization.md) | Hashed API-Key Auth & RBAC Scopes | `Proposed (Default)` | `FR-18`, `OQ-8` |
| [ADR-012](ADR-012-scheduling-mechanism.md) | PostgreSQL-Backed Scheduler (`FOR UPDATE SKIP LOCKED`) | `Proposed (Default)` | `FR-19` |

## Note for the Owner

Before starting Milestone `M1` coding, review this table and flip each ADR you agree with from `Proposed (Default)` to `Accepted` (or edit the choice). You do not need to decide all 12 on day 1 — at minimum confirm `ADR-001`, `ADR-002`, `ADR-003`, and `ADR-011` before `M1`.
