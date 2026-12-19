# PROBLEM: NotifyFlow — Event-Driven Notification Platform

> Phase 0 artifact (per `directing-an-ai-coding-agent.md` §3). Captures **why** the project exists, **who** uses it, **scope boundaries** (Must / Should / Could / Won't), **constraints**, **assumptions**, and **open questions**.

---

## 1. Problem Statement

```text
Backend engineering teams building event-driven applications (e.g., e-commerce,
payments, SaaS) need a reliable way to deliver multi-channel notifications
(email, webhooks, SMS, push) triggered by business events because embedding
provider calls directly inside core services creates tight coupling, slow
requests, silent message loss, and duplicate sends during failures.
Today, each service typically calls email/webhook APIs synchronously or with
ad-hoc retries, which blocks user-facing requests, fails completely when a
single downstream provider is down, offers no audit trail or replay, and
duplicates notifications on timeouts or retries.
Success looks like: producers submit an event and receive `202 Accepted` in
< 50 ms p95; duplicate `event_id` submissions never produce duplicate
notifications; a failing webhook never blocks email/SMS delivery for the same
event; transient errors retry with exponential backoff + jitter; exhausted
deliveries land inspectable in a DLQ and can be manually retried; and load
testing produces concrete throughput/latency curves showing where worker
scaling stops being linear.
```

---

## 2. Portfolio & Learning Goals

This project is also a hands-on engineering portfolio build demonstrating practical mastery of:

- Event-driven architecture & decoupling producers from delivery
- Message brokers (`Redis Streams`, consumer groups, `XACK`, PEL crash recovery)
- Transactional outbox pattern (avoiding dual-write loss between DB and broker)
- At-least-once delivery guarantees & idempotency (and why exactly-once external delivery isn't guaranteed by DB transactions alone)
- Independent per-channel async worker pools
- Exponential backoff, jitter, `Retry-After` handling, HTTP status classification, DLQ
- Per-provider & per-destination rate limiting + provider failover
- Outbound webhook cryptography (`HMAC-SHA256` + timestamp replay protection) & SSRF mitigation
- Versioned sandboxed templates & configurable rules
- Structured JSON logging, Prometheus metrics, Grafana dashboards, OpenTelemetry tracing
- Systematic failure-injection tests & load benchmarking

---

## 3. Users & User Stories

| Role | Description |
|---|---|
| **Producer Service** | Internal backend service (e.g., `order-service`, `payment-service`) that publishes domain events via API key |
| **End User (Recipient)** | Person or account receiving notifications (and owning channel/category preferences) |
| **Webhook Consumer** | External merchant/partner HTTP endpoint receiving signed webhook deliveries |
| **Platform Operator / Admin** | Engineer inspecting queues, workers, failed deliveries, provider health, and manually retrying or cancelling notifications |

### Core User Stories

- **US-1 (Producer):** As a producer service, I want to `POST /events` with a unique `event_id`, `event_type`, `source`, `subject_id`, and `payload` and get `202 Accepted` immediately, so that my business request is not blocked by notification delivery.
- **US-2 (Producer):** As a producer service, I want duplicate submissions of the same `event_id` to be handled idempotently (no duplicate notifications created), so that I can safely retry network timeouts.
- **US-3 (Producer):** As a producer service, I want two events with *different* `event_id`s but identical payloads to be treated as distinct events, so that legitimate repeated actions (e.g., two identical orders) both notify the user.
- **US-4 (Recipient):** As a user, I want to configure which channels/categories I receive notifications on, so that I don't receive unwanted SMS/marketing messages.
- **US-5 (Webhook Consumer):** As a webhook consumer, I want every webhook delivery signed with `HMAC-SHA256` and timestamped, so that I can verify authenticity and reject forged or replayed requests.
- **US-6 (Operator):** As an admin, I want to inspect an event and see every notification and delivery attempt generated from it, so that I can answer "why did this user receive (or not receive) this message?"
- **US-7 (Operator):** As an admin, I want notifications that exhaust retries to land in an inspectable dead-letter queue with full error details, and be able to manually retry them, so that outages don't silently drop messages.
- **US-8 (Operator):** As an admin, I want one failing channel (e.g., webhook returning `503`) to never block other channels (email, SMS) for the same event.
- **US-9 (Producer):** As a producer service, I want to schedule a notification for a future UTC timestamp (`scheduled_for`) and cancel it before it sends, so that reminders and delayed messages work cleanly.
- **US-10 (Operator):** As an admin, I want structured logs, Prometheus metrics, queue depths, worker states, and provider health endpoints, so that I can diagnose bottlenecks and outages quickly.

---

## 4. Scope (MoSCoW)

> Remember: the **Won't** list is as important as the **Must** list — it prevents scope creep for both humans and AI agents.

### Must (MVP — v1.0 Core)

Everything required to prove the core event-driven, reliable, multi-channel notification architecture end-to-end:

1. **Foundation & Walking Skeleton:** Repo tooling (`uv`, `ruff`, `mypy`, `pytest`), FastAPI app, `GET /health`, PostgreSQL + Redis + Mailpit via Docker Compose, Alembic migrations, GitHub Actions CI.
2. **Event Ingestion & Outbox:** `POST /events` (returns `202 Accepted`), `GET /events/{id}`, payload validation & size limit, idempotent `event_id` deduplication, transactional outbox table + relay publishing to Redis Streams.
3. **Rules, Preferences & Versioned Templates:** Declarative YAML notification rules (`config/rules/default.yaml`), `GET/PUT /users/{id}/preferences`, versioned sandboxed Jinja2 templates (`name:version`), template resolution pinned onto the notification row at creation time.
4. **Notification Lifecycle & Persistence:** Explicit state machine (`PENDING`, `QUEUED`, `SENDING`, `DELIVERED`, `FAILED`, `RETRYING`, `CANCELLED`, `DEAD_LETTER`), `delivery_attempts` audit table, `GET /notifications/{id}`, `POST /notifications/{id}/retry`, `POST /notifications/{id}/cancel`.
5. **Independent Channel Workers & Providers:** Redis Streams consumer groups (`XREADGROUP`, `XACK`, `XAUTOCLAIM` recovery), provider abstraction protocol, working **Email** (Mailpit SMTP + mock), working **Webhook** (real HTTP `httpx` + `HMAC-SHA256` signing + timestamp + SSRF defense), **SMS** & **Push** provider abstractions (mock/logging adapters).
6. **Reliability Core:** Exponential backoff + jitter, `Retry-After` header support, HTTP status classification (retryable vs permanent), DLQ stream + `DEAD_LETTER` DB state, per-provider & per-destination Redis rate limiting, delivery idempotency key (`ntf_...` / attempt record).
7. **Webhook Management & Security:** `GET/POST/DELETE /webhooks`, encrypted signing secrets at rest (never returned after creation), SSRF blocking on registration and send time, API-key authentication with scoped roles (`producer`, `admin`, `preferences`), hashed keys stored in DB.
8. **Observability & Admin Inspection:** Structured JSON logs with `event_id`/`notification_id`/`attempt`/`trace_id` correlation, Prometheus `/metrics`, `GET /admin/queues`, `GET /admin/workers`, `GET /admin/failed-deliveries`, `GET /admin/providers`.
9. **Core Proof Tests:** Unit, integration, failure-injection tests — explicitly proving both signature scenarios from the scope doc:
   - Scenario A: `payment.completed` → email ✓, SMS ✓, webhook fails 503 → retries → DLQ (isolation).
   - Scenario B: duplicate `event_id` → no duplicate notifications; different `event_id` with identical payload → distinct notifications.

### Should (v1.1 — After Core MVP Passes End-to-End)

1. **Provider Failover & Health Tracking:** Primary/secondary provider chain per channel with passive health states (`healthy` / `degraded` / `unhealthy` circuit breaker).
2. **Scheduled / Delayed Notifications:** `scheduled_for` support on events/notifications, PostgreSQL-backed scheduler worker promoting due rows via `SELECT ... FOR UPDATE SKIP LOCKED`, cancellation before enqueue.
3. **Observability Stack:** Provisioned Grafana dashboard JSON + Prometheus scrape config in Docker Compose, optional OpenTelemetry tracing (`OTEL_ENABLED=true`).
4. **Load Testing & Scaling Curve:** Scripted benchmark (`10k`, `100k` locally; documented `1M` methodology/run) measuring 1 / 2 / 4 / 8 / 16 workers and identifying the exact scaling bottleneck.

### Could (v1.2 — Stretch Goals, Only After v1.1)

1. Full Template CRUD API (`GET /templates`, `POST /templates`, `PUT /templates/{id}` creating new immutable versions) with JSON Schema payload validation per `event_type`.
2. Webhook signing secret rotation with dual-signature grace window.
3. Real external email/SMS sandbox adapter (e.g., Resend / Postmark / Twilio sandbox) behind existing provider interfaces.
4. Read-only lightweight admin status page (plain HTML/JS, no SPA framework).

### Won't (Explicitly Out of Scope)

- Building an actual SMS carrier or telecom integration
- Building an email server / MTA (use Mailpit locally, SMTP or external provider in prod)
- Building mobile apps (iOS/Android) or real APNs/FCM certificate management
- Building a full marketing automation platform (campaigns, segmentation, A/B testing, unsubscribe UI portals)
- Visual drag-and-drop workflow/rule builders
- ML-based notification optimization / send-time prediction
- End-user account registration/login/SSO/OAuth portal (producers & admins use API keys)
- Frontend SPA frameworks (React/Vue/Next.js)
- Kafka or RabbitMQ cluster in v1 (see `ADR-002`)
- Multi-region active-active deployment or Kubernetes manifests in v1
- Strict "exactly-once external email/SMS delivery" claims (mathematically impossible without cooperative external idempotency)

---

## 5. Initial Data Sketch (Conceptual)

Full column definitions, constraints, and indexes live in [ARCHITECTURE.md](ARCHITECTURE.md) §4.

- **events** — Immutable incoming domain events (`id` unique `evt_*`, `event_type`, `source`, `subject_id`, `payload` JSONB, `occurred_at`, `scheduled_for`, `status`, `created_at`).
- **outbox_events** — Transactional outbox rows written in the same DB transaction as `events` (or `notifications`) so broker publish is crash-safe.
- **notifications** — One row per generated `(event, rule, channel, target)` with pinned `template_id`, `status`, `attempt_count`, `next_retry_at`, `scheduled_at`, `idempotency_key`, `last_error`.
- **delivery_attempts** — Append-only audit log of every attempt against a provider/webhook (`attempt_number`, `provider`, `status`, `response_code`, `error`, `latency_ms`, `started_at`, `completed_at`).
- **templates** — Immutable versioned templates (`name`, `version`, `channel`, `subject`, `body`, `created_at`).
- **user_preferences** — Per-user opt-in/opt-out by `(user_id, channel, category)`.
- **webhook_endpoints** — Registered destination URLs with encrypted `secret_ciphertext`, subscribed `event_types`, `active`, `rate_limit_per_min`.
- **api_keys** — Hashed API keys with scopes (`producer`, `admin`, `preferences`), status, and optional expiration.

---

## 6. Constraints & Assumptions

### Constraints

- **Language & runtime:** Python (see `ADR-001` — local machine has `3.14.3` installed; confirm `3.12` vs `3.14` pinning).
- **Package manager:** `uv` (installed: `0.12.13`).
- **Database:** PostgreSQL (single instance via Docker Compose for local/dev).
- **Broker & rate limiting:** Redis (Redis Streams; single instance via Docker Compose for local/dev).
- **Containerization:** Docker & Docker Compose (installed: Docker `29.9.3`).
- **Developer:** Solo developer + AI coding agent; optimize for clarity, learnability, and reviewable diffs.
- **Budget:** Free/local tools only for development (Mailpit, Redis, Postgres, Prometheus, Grafana).
- **Style:** Backend-first infrastructure project; no frontend required for core proof.

### Assumptions (To Verify)

- External email/SMS/push delivery is exercised locally via Mailpit (real SMTP inspection) and controllable mock providers (capable of injecting `500`, `429`, timeouts, and `Retry-After`).
- `subject_id` in incoming events uniquely identifies a recipient user, and recipient contact details (`email`, `phone`, `device_token`) are either provided inside `payload` (e.g., `payload.recipient_email`) or resolved via a minimal local stub directory (see **Open Question OQ-3**).
- Producers trust NotifyFlow's `event_id` uniqueness contract: caller-supplied `event_id` guarantees dedup; server-generated `event_id` creates a new event every time.
- All timestamps are UTC (`ISO-8601`). Per-user quiet-hour timezones are deferred beyond v1.
- Initial local load testing runs on a single developer machine via Docker Compose, so absolute RPS numbers reflect local hardware; the goal is observing relative scaling curves (`1` → `16` workers) and identifying bottlenecks.

---

## 7. Open Questions (Owner Input Required)

These are **not** silently guessed. See also [SPEC.md](SPEC.md) §8 and [decisions/README.md](decisions/README.md).

- **OQ-1 (Python version):** Pin Python `3.12` (safest wheel compatibility for OpenTelemetry/asyncpg/SQLAlchemy in Docker) or `3.14` (currently installed locally)? (`ADR-001`)
- **OQ-2 (Preference timing):** Evaluate user preferences at **event fan-out time** (simple, audit-friendly) or **both fan-out and immediately before delivery** (essential for scheduled/delayed notifications)? (`ADR-005`)
- **OQ-3 (Recipient contact lookup):** Where do `email`, `phone`, and `push_token` come from when an event only has `subject_id`? Option A: event `payload.recipient` map; Option B: a `recipients` contact table in Postgres; Option C: both (table fallback from payload).
- **OQ-4 (Transactional vs Marketing bypass):** Can a user disable **transactional** categories (e.g., `payment.completed`, `security.alert`), or are opt-outs enforced only on non-mandatory/marketing categories?
- **OQ-5 (Duplicate `event_id` response & conflict policy):** When `POST /events` receives an existing `event_id`: return `200 OK` or `202 Accepted` with `status: "duplicate"`? And if the *payload differs* for the same `event_id`, return `409 Conflict` or ignore?
- **OQ-6 (Template management in v1):** Seed templates from files/migrations in v1 and expose read-only API first, or include full `POST/PUT /templates` CRUD in MVP?
- **OQ-7 (Webhook fan-out scoping):** Does a webhook endpoint belong to a specific `user_id` (`subject_id`), or can a global/merchant endpoint subscribe to all events of a given `event_type`?
- **OQ-8 (Auth boundary & `user_id` isolation):** Single-tenant internal platform (any `producer` API key can emit for any `subject_id`), or tenant-scoped API keys?
- **OQ-9 (Target hardware & SLA for load tests):** Confirm acceptable local benchmark targets for `10k` / `100k` / `1M` events (e.g., `1M` simulated via fast mock providers or skipped/documented for single-laptop constraints).
- **OQ-10 (Hosting / deployment target):** Confirm whether portfolio demo stays local Docker Compose only for v1, or deploys to a specific cloud host (deferred to a post-MVP ADR).
