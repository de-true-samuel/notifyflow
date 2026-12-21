# SPEC: NotifyFlow — Event-Driven Notification Platform

> Single source of truth for **WHAT** to build (Phase 1 artifact per `directing-an-ai-coding-agent.md` §4).
> Every functional requirement (`FR-*`) and non-functional requirement (`NFR-*`) has a stable ID, priority bucket, and testable acceptance criteria (`Given / When / Then`).
> **Rule:** If a requirement references an Open Question (`OQ-*`) or a `Proposed (Default)` ADR, **STOP and confirm with the owner before locking it into code.**

---

## 1. Purpose

NotifyFlow is a backend, event-driven notification platform that decouples business services from notification delivery. Producer services publish immutable domain events via `POST /events` and immediately receive `202 Accepted`. NotifyFlow persists the event durably, guarantees crash-safe asynchronous publication, fans events out via configurable rules and user preferences into versioned notifications, and delivers each channel independently (email, webhooks, SMS/push abstractions) with retries, exponential backoff + jitter, rate limiting, provider failover, dead-letter queuing, scheduling, full audit history, and observability.

---

## 2. Scope Summary

Detailed MoSCoW breakdown and rationale live in [PROBLEM.md](PROBLEM.md) §4.

### In Scope (Must — MVP v1.0)
- `POST /events` (idempotent, async `202 Accepted`), `GET /events/{id}`
- Transactional outbox + Redis Streams event & per-channel queues
- Declarative YAML notification rules (`config/rules/default.yaml`)
- User preferences (`GET/PUT /users/{id}/preferences`)
- Versioned sandboxed Jinja2 templates pinned at notification creation
- Notification lifecycle state machine + `delivery_attempts` audit trail
- `GET /notifications/{id}`, `POST /notifications/{id}/retry`, `POST /notifications/{id}/cancel`
- Independent channel workers (`email`, `webhook`, `sms`, `push`) with consumer groups & crash recovery
- Email delivery (Mailpit SMTP + mock), Webhook delivery (HTTP + `HMAC-SHA256` + timestamp + SSRF defense), SMS/Push abstractions (mock providers)
- Exponential backoff + jitter, `Retry-After` handling, HTTP status classification, DLQ
- Per-provider and per-destination rate limiting
- Webhook endpoint management (`GET/POST/DELETE /webhooks`) with encrypted secrets
- API-key authentication & RBAC scopes (`producer`, `admin`, `preferences`)
- Structured JSON logging, Prometheus `/metrics`, Admin endpoints (`queues`, `workers`, `failed-deliveries`, `providers`)
- Unit, integration, and failure-injection tests (including both signature scenarios)

### In Scope (Should — v1.1)
- Provider failover with passive health tracking / circuit breaker
- Scheduled/delayed notifications (`scheduled_for`) via durable DB scheduler
- Grafana dashboards + Prometheus config in Docker Compose + OpenTelemetry tracing
- Load-testing harness & scaling benchmark report (`1`–`16` workers; `10k`, `100k`, documented `1M`)

### In Scope (Could — v1.2 Stretch)
- Template CRUD API (`GET/POST/PUT /templates`) with strict payload schema validation
- Webhook secret rotation (dual-signature grace period)
- Real external sandbox provider adapter (behind existing protocol)
- Lightweight read-only HTML admin status view

### Out of Scope (Explicit Exclusions)
- Real SMS carrier / telco integration
- Custom email server / MTA
- Mobile apps or real APNs/FCM push certificate management
- Marketing automation platform (campaigns, segmentation, A/B tests)
- Visual workflow/rule builder UI
- ML notification optimization
- End-user login/SSO/account portal
- SPA frontend frameworks (React/Vue/Next.js)
- Kafka or RabbitMQ cluster in v1

---

## 3. Users & Roles

| Role | Auth Scope | Capabilities |
|---|---|---|
| **Producer Service** | `producer` API key | `POST /events`, `GET /events/{id}`, `GET /notifications/{id}`, `POST /notifications/{id}/cancel` (own events/notifications) |
| **Preferences Client** | `preferences` (or `admin`) API key | `GET/PUT /users/{id}/preferences`, `GET/POST/DELETE /webhooks` |
| **Operator / Admin** | `admin` API key | All endpoints + `POST /notifications/{id}/retry`, `/templates` mutations, `/admin/*` |
| **Webhook Receiver** | N/A (external) | Receives signed HTTP `POST` calls; verifies `X-Signature` & `X-Timestamp` |
| **Monitoring Scraper** | Network-internal (or configurable) | Scrapes `GET /health`, `GET /ready`, `GET /metrics` |

---

## 4. Functional Requirements

> Priority tags: `[MUST]` (v1.0 MVP), `[SHOULD]` (v1.1), `[COULD]` (v1.2).

### 4.1 Event Ingestion & Idempotency

#### **FR-1** `[MUST]` Event Ingestion (`POST /events`)
Accept valid domain events, persist them durably alongside an outbox record in a single PostgreSQL transaction, and return `202 Accepted` without waiting for notification delivery.
- **Acceptance Criteria:**
  - *Valid event (with client `event_id`):* Given a valid `producer` API key and body `{event_id, event_type, source, subject_id, occurred_at?, scheduled_for?, payload}`, when `POST /events` is called, then the event and an `outbox_events` row are persisted atomically, response is `202 Accepted` with `{event_id, status: "accepted", received_at}`, and no provider HTTP/SMTP call occurs on the request path.
  - *Valid event (without `event_id`):* Given `event_id` is omitted, when `POST /events` is called, then NotifyFlow generates a unique `evt_<ulid>` ID and returns it in the `202` response.
  - *Missing/invalid required fields:* Given `event_type` is empty/invalid format (must match `^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$`), `source` is blank, `subject_id` is blank, or `payload` is not a JSON object, when `POST /events` is called, then `422 Unprocessable Entity` is returned with the standard error envelope and nothing is persisted.
  - *Payload too large:* Given serialized JSON body exceeds `MAX_EVENT_PAYLOAD_BYTES` (default `65536`), then `413 Payload Too Large` (`PAYLOAD_TOO_LARGE`) is returned.
  - *Naive timestamp:* Given `occurred_at` or `scheduled_for` lacks timezone info (e.g., `"2026-08-30T10:00:00"`), then `422` (`INVALID_TIMESTAMP`) is returned.
  - *Past `scheduled_for`:* Given `scheduled_for` is in the past (default grace: > 5s ago), then event is accepted and treated as immediately due (or rejected — see `FR-19` edge cases).
  - *Broker temporarily down:* Given Redis is unreachable during `POST /events`, then the event and `outbox_events` row are still committed in PostgreSQL and `202 Accepted` is returned; the outbox relay publishes it once Redis recovers.

#### **FR-2** `[MUST]` Event-Level Idempotency
Guarantee duplicate submissions of the same `event_id` never create duplicate notifications, while distinct `event_id`s with identical payloads are processed independently.
- **Acceptance Criteria:**
  - *Duplicate `event_id`, same payload:* Given `evt_123` already exists, when `POST /events` is called again with `evt_123` and identical canonical payload, then **no** new event row, outbox row, or notification rows are created, and the API responds with `{event_id: "evt_123", status: "duplicate"}` (`200 OK` — pending `OQ-5`).
  - *Duplicate `event_id`, concurrent requests:* Given 10 simultaneous `POST /events` requests with `evt_race_1`, then PostgreSQL `PRIMARY KEY` / `ON CONFLICT` constraint ensures exactly 1 event row and 1 set of notifications exist.
  - *Duplicate `event_id`, different payload:* Given `evt_123` exists with payload A, when `POST /events` arrives with `evt_123` and payload B, then `409 Conflict` (`EVENT_ID_CONFLICT`) is returned and original event A is preserved (pending `OQ-5`).
  - *Distinct `event_id`, identical payload:* Given `evt_123` and `evt_456` carry identical `event_type`, `source`, `subject_id`, and `payload`, then **both** are persisted and generate separate notification sets.

#### **FR-3** `[MUST]` Event Inspection (`GET /events/{event_id}`)
Return persisted event details and all notifications generated by that event (plus their current status).
- **Acceptance Criteria:**
  - *Existing event:* Returns `200 OK` with event metadata, `status`, `created_at`, and list of generated notifications (`id`, `channel`, `template_name`, `template_version`, `status`, `attempt_count`, `last_error`).
  - *Unknown event:* Returns `404 Not Found` (`EVENT_NOT_FOUND`).

#### **FR-4** `[MUST]` Transactional Outbox Relay
Background relay polls unpublished `outbox_events` rows using `SELECT ... FOR UPDATE SKIP LOCKED`, publishes them to Redis Streams (`events:ingest`), and marks `published_at`.
- **Acceptance Criteria:**
  - *Crash between publish and mark:* If the relay crashes after `XADD` and before DB `UPDATE`, it republishes the same `event_id`; the downstream Event Processor handles the duplicate idempotently via DB unique constraint on `notifications.idempotency_key` (no duplicate notifications created).
  - *Multiple relay instances:* Two concurrent relay workers never claim the same outbox row simultaneously due to `SKIP LOCKED`.
  - *Redis outage recovery:* Rows remain unpublished with `attempts`/`last_error` updated and publish automatically once Redis returns.

---

### 4.2 Rules, Preferences & Templates

#### **FR-5** `[MUST]` Configurable Notification Rules Engine
Determine which `(channel, category, template_name, template_version?)` notifications an event generates using a declarative YAML config file (`config/rules/default.yaml`).
- **Acceptance Criteria:**
  - *Single event → multiple channels:* Given `order.created` maps to `email` + `push`, when processed, then 2 notifications are created linked to `event_id`.
  - *No matching rule:* Given an unknown `event_type` with no rule, then the event is marked `PROCESSED` with 0 notifications and logged at `INFO` (not treated as an error or DLQ item).
  - *Multiple rules / conditions:* Supports optional `condition` match (exact field equality on `payload`, e.g., `payload.currency == "NGN"`); complex DSLs/eval are **forbidden**.
  - *Invalid rule config on startup:* Missing required keys, unknown channel names, or invalid YAML causes fast-fail startup error with clear message.
  - *Idempotent fan-out:* Reprocessing the same `event_id` produces zero extra notification rows thanks to unique `idempotency_key` (`{event_id}:{rule_id}:{channel}:{destination_key}`).

#### **FR-6** `[MUST]` User Notification Preferences (`GET / PUT /users/{user_id}/preferences`)
Allow managing per-user enable/disable flags by `(channel, category)` and honor them when dispatching notifications.
- **Acceptance Criteria:**
  - *Update & retrieve:* `PUT /users/usr_123/preferences` persists preference entries (idempotent upsert) and `GET` returns the full current preference set with defaults clearly indicated.
  - *Disabled channel skipped:* Given `sms` is disabled for `usr_123` on category `transactional` (if opt-out allowed per `OQ-4`), when `payment.failed` triggers email + SMS, then email is queued and SMS is **not** delivered (recorded as `CANCELLED` with `status_reason: "suppressed_by_preference"` or skipped per audit policy — documented in `ARCHITECTURE.md` §4.2).
  - *No preferences stored yet:* Default policy applies (`DEFAULT_PREFERENCE_MISSING_POLICY=allow_transactional` — transactional allowed, marketing opt-in/default documented).
  - *Evaluation timing:* Follows `ADR-005` (pending owner confirmation: fan-out time vs dual-check right before send for scheduled notifications).
  - *Invalid channel/category:* Unknown channel value returns `422` (`VALIDATION_ERROR`).

#### **FR-7** `[MUST]` Versioned Sandboxed Templates
Store templates independently with explicit immutable `(name, version, channel)` keys and render messages safely without code execution.
- **Acceptance Criteria:**
  - *Version pinning:* When a notification is created, `template_id` (pointing to a specific `name:version`) is pinned on the notification row. Updating the active template to `v2` does **not** alter retries of an existing notification pinned to `v1`.
  - *Safe rendering:* Uses Jinja2 `SandboxedEnvironment` with `autoescape=True` for HTML email bodies and `StrictUndefined` (so missing required template variables fail deterministically rather than silently rendering blank strings).
  - *Missing variable:* Given template requires `{{order_id}}` and event payload lacks it, then rendering fails with a **non-retryable** `TEMPLATE_RENDER_ERROR` and transitions immediately to `DEAD_LETTER` (no wasted retries).
  - *Template injection blocked:* Jinja2 attributes/imports like `{{ "".__class__.__mro__ }}` are rejected by `SandboxedEnvironment`.
  - *Seeded defaults:* Default `v1` templates for `order_confirmation`, `order_created`, `payment_completed`, `payment_failed`, and `reminder` are seeded idempotently for local/demo workflows.

#### **FR-8** `[COULD]` Template Management API (`GET /templates`, `POST /templates`, `PUT /templates/{id}`)
Expose API endpoints to list templates, create a template version, and publish a new version (immutable history — `PUT` never overwrites an existing version's body in place if referenced by notifications).
- **Acceptance Criteria:**
  - `GET /templates` supports filtering by `channel` and `name`.
  - `POST /templates` validates Jinja2 syntax before persisting; invalid syntax returns `422` (`INVALID_TEMPLATE`).
  - Updating a template creates `version = previous_max + 1` (or rejects in-place edit if `version` already exists with `409 Conflict`).

---

### 4.3 Notification Lifecycle, Inspection & Controls

#### **FR-9** `[MUST]` Explicit Notification Lifecycle State Machine
Persist every notification's lifecycle status and validate all state transitions centrally.
- **Allowed states:** `PENDING`, `QUEUED`, `SENDING`, `DELIVERED`, `FAILED`, `RETRYING`, `CANCELLED`, `DEAD_LETTER`.
- **Acceptance Criteria:**
  - Valid transitions enforced by a single transition helper (see `ARCHITECTURE.md` §4.3); illegal transitions (e.g., `DELIVERED → SENDING`, `CANCELLED → DELIVERED`) raise a domain error and are rejected.
  - Every delivery execution appends a row in `delivery_attempts` with `attempt_number`, `provider`, `idempotency_key`, `started_at`, `completed_at`, `latency_ms`, `status`, `response_code`, and `error`.
  - Terminal states (`DELIVERED`, `CANCELLED`) are immutable unless an admin explicitly invokes retry on `DEAD_LETTER` (never on `DELIVERED`).

#### **FR-10** `[MUST]` Notification Inspection, Manual Retry & Cancel APIs
- `GET /notifications/{id}`: Returns full notification state, pinned template info, timestamps, and ordered `delivery_attempts` list (`404` if missing).
- `POST /notifications/{id}/retry`: Admin-only. Moves a `DEAD_LETTER` notification back to `QUEUED`, resets retry cycle counter (preserving historical `attempt_number` monotonically!), writes an outbox/stream message, returns `202 Accepted`. Calling on `DELIVERED`/`SENDING`/`QUEUED` returns `409 Conflict` (`INVALID_STATE_TRANSITION`).
- `POST /notifications/{id}/cancel`: Cancels a `PENDING`, `QUEUED`, or `RETRYING` notification (`200 OK`, status → `CANCELLED`). Calling on `DELIVERED` or `DEAD_LETTER` returns `409 Conflict`. Workers double-check status is not `CANCELLED` right before calling external providers.

---

### 4.4 Channel Workers, Providers & Failover

#### **FR-11** `[MUST]` Independent Per-Channel Workers (Redis Streams)
Run independent worker processes/groups per channel (`email`, `webhook`, `sms`, `push`) plus the `event_processor` worker.
- **Acceptance Criteria:**
  - Each channel reads from its own Redis Stream (`notifications:email`, `notifications:webhook`, `notifications:sms`, `notifications:push`) using consumer groups (`XREADGROUP`).
  - Messages are acknowledged (`XACK`) **only after** PostgreSQL commits the new state (`DELIVERED`, `RETRYING`, `DEAD_LETTER`, or `CANCELLED`).
  - Unacknowledged messages idle longer than `REDIS_CONSUMER_CLAIM_IDLE_MS` (default `30s`) are reclaimed via `XAUTOCLAIM` by a healthy worker after a worker crash.
  - Channel isolation: If all webhook workers are paused or failing `100%` with `503`, email and SMS notifications for the same event still reach `DELIVERED` unimpeded.
  - Graceful shutdown: On `SIGTERM`/`SIGINT`, workers stop claiming new messages, finish in-flight attempt within timeout, commit state, `XACK`, and exit cleanly.

#### **FR-12** `[MUST]` Provider Abstraction & Channel Adapters
All channel deliveries go through typed Python `Protocol` interfaces (`EmailProvider`, `SmsProvider`, `PushProvider`, `WebhookDispatcher`).
- **Acceptance Criteria:**
  - **Email:** Working `SmtpEmailProvider` (delivers to local Mailpit over SMTP in Compose) + `MockEmailProvider` (unit/load/fault tests).
  - **Webhook:** Working `HttpWebhookProvider` using `httpx.AsyncClient` with strict timeouts, disabled redirects (or re-validated redirect target — see `FR-16`), and SSRF validation.
  - **SMS & Push:** Working `MockSmsProvider` and `MockPushProvider` conforming to the same interface, recording structured delivery metadata and supporting simulated failure injection for tests.
  - Adding a new provider requires implementing the protocol + registering in the provider registry — zero changes to worker loop logic.

#### **FR-13** `[SHOULD]` Provider Failover & Health Tracking
Support ordered primary/fallback provider chains per channel (e.g., `smtp` → `mock_email`, or `provider_a` → `provider_b` in tests) with passive health tracking.
- **Acceptance Criteria:**
  - When the primary provider fails with a retryable error (`5xx`, timeout, connection error), the selector can fail over to the healthy fallback provider on the same or next attempt (per `ADR-007`).
  - Health tracker tracks consecutive failures and marks providers `HEALTHY`, `DEGRADED`, or `UNHEALTHY` (open circuit for cooldown window, then half-open probe).
  - `GET /admin/providers` exposes current state, error rate, and cooldown expiration per provider.
  - Permanent recipient errors (e.g., `400 Bad Request` / invalid email address) do **not** trip provider health or fail over needlessly.

---

### 4.5 Reliability: Retries, DLQ, Rate Limiting & Webhooks

#### **FR-14** `[MUST]` Retry Engine, Exponential Backoff, Jitter & `Retry-After`
Retry transient failures using capped exponential backoff with jitter and status-code classification (exact matrix in [RELIABILITY_AND_FAILURE_MODES.md](RELIABILITY_AND_FAILURE_MODES.md) §4).
- **Acceptance Criteria:**
  - Formula: `min(max_delay, base_delay * 2^(attempt - 1))` with optional full jitter (`uniform(0, capped_delay)`), configurable via env vars.
  - `Retry-After` header (integer seconds or HTTP-date) on `429`/`503` overrides computed backoff when larger, capped at a safe maximum (`RETRY_MAX_DELAY_SECONDS`).
  - Retryable failures: timeout, connection/DNS error, `408`, `429`, `500`, `502`, `503`, `504`.
  - Non-retryable (immediate `DEAD_LETTER`): `400`, `401`, `403`, `404`, `410`, `422`, `TEMPLATE_RENDER_ERROR`, SSRF block.
  - Delivery idempotency key (`ntf_<id>`) is passed via `Idempotency-Key` header on webhooks and provider calls that accept it.
  - Retries are **not** executed via blocking `time.sleep` inside the worker; notifications are scheduled for `next_retry_at` and re-enqueued when due.

#### **FR-15** `[MUST]` Dead-Letter Queue (DLQ)
Move notifications that exhaust `RETRY_MAX_ATTEMPTS` or hit a non-retryable error into `DEAD_LETTER` state and push a reference to `notifications:dlq`.
- **Acceptance Criteria:**
  - DLQ record preserves `notification_id`, `event_id`, `channel`, `recipient`, `provider`, `last_error`, `last_response_code`, `attempt_count`, and timestamps.
  - `GET /admin/failed-deliveries` lists `DEAD_LETTER` notifications with pagination and optional filters (`channel`, `event_id`, `since`).
  - Admin can replay via `POST /notifications/{id}/retry` (`FR-10`).

#### **FR-16** `[MUST]` Webhook Registration, Signing, Replay Protection & SSRF Defense
Manage webhook destinations securely and cryptographically sign every outbound webhook request.
- **Registration API:** `GET /webhooks`, `POST /webhooks`, `DELETE /webhooks/{id}` (soft-deactivate or delete — document choice).
  - `POST /webhooks` generates (or accepts) a signing secret, stores it **encrypted at rest** (`Fernet`), and returns the raw secret **once** in the `201 Created` response.
  - `GET /webhooks` and `GET /admin/*` **never** return the signing secret or ciphertext.
- **Headers sent on every webhook delivery:**
  - `X-Event-ID`: `<event_id>`
  - `X-Webhook-ID`: `<webhook_endpoint_id>`
  - `X-Notification-ID`: `<notification_id>`
  - `X-Timestamp`: Unix epoch seconds (UTC)
  - `X-Signature`: `v1=<hex(HMAC-SHA256(secret, "{timestamp}.{raw_body}"))>`
  - `Idempotency-Key`: `<notification_id>`
  - `Content-Type`: `application/json`
- **SSRF defense (both at registration AND immediately before sending to prevent DNS rebinding):**
  - Only `https://` allowed in production (`http://` allowed only in dev/test or allow-listed hosts).
  - Reject loopback (`127.0.0.0/8`, `::1`), link-local (`169.254.0.0/16` incl. cloud metadata `169.254.169.254`), RFC1918 private ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), multicast, and reserved IPs — except explicit entries in `WEBHOOK_ALLOWED_PRIVATE_HOSTS` when `APP_ENV != production`.
  - Disable automatic HTTP redirects (or enforce SSRF check on every hop).

#### **FR-17** `[MUST]` Rate Limiting (Per Provider & Per Destination)
Prevent workers from exceeding external provider quotas or hammering a single webhook receiver.
- **Acceptance Criteria:**
  - Uses atomic Redis Lua token-bucket or sliding-window check keyed by `rl:provider:{provider}` and `rl:webhook:{endpoint_id}`.
  - When a delivery is rate-limited, it does **not** increment `attempt_count` toward DLQ; instead it is deferred with `next_retry_at` and `provider_rate_limits_total` metric increments.
  - If Redis is unreachable, rate limiter fails safely according to explicit policy (logged warning + bounded local fallback or defer — defined in `ADR-010`).

---

### 4.6 Security, Auth & Admin

#### **FR-18** `[MUST]` API-Key Authentication & Authorization
Protect all non-health API endpoints with `X-API-Key` (or `Authorization: Bearer <key>`) headers mapped to hashed records in `api_keys`.
- **Acceptance Criteria:**
  - Raw API keys are **never** stored in PostgreSQL or logged.
  - Missing/invalid/revoked/expired key → `401 Unauthorized` (`UNAUTHORIZED`).
  - Valid key lacking required scope (e.g., `producer` calling `/admin/*` or `/notifications/{id}/retry`) → `403 Forbidden` (`FORBIDDEN`).
  - Constant-time hash comparison (`hmac.compare_digest`).
  - `GET /health` and `GET /ready` remain unauthenticated.

#### **FR-19** `[SHOULD]` Scheduled & Delayed Notifications
Support `scheduled_for` (UTC ISO-8601) on events so notifications wait in PostgreSQL until due.
- **Acceptance Criteria:**
  - Given `scheduled_for` is 10 minutes in the future, when processed by the Event Processor, then notifications are created with `status = PENDING` and `scheduled_at = scheduled_for`, and are **not** pushed to channel streams yet.
  - A durable Scheduler worker polls due rows (`status = 'PENDING' AND scheduled_at <= now()` and due `RETRYING` rows `next_retry_at <= now()`) with `SELECT ... FOR UPDATE SKIP LOCKED`, transitions them to `QUEUED`, and writes outbox/stream entries.
  - Cancelling a `PENDING` scheduled notification before `scheduled_at` prevents it from ever being sent (`FR-10`).
  - Multiple scheduler instances never double-enqueue the same due notification.

#### **FR-20** `[MUST]` Admin Inspection APIs
Expose read-only operational endpoints (requiring `admin` scope):
- `GET /admin/queues` — stream length (`XLEN`), consumer group lag, pending counts (`XPENDING`), DLQ depth, outbox unpublished count.
- `GET /admin/workers` — consumer names, channel, idle time, pending count from Redis Streams `XINFO CONSUMERS`.
- `GET /admin/failed-deliveries` — paginated `DEAD_LETTER` notifications with filters (`channel`, `event_id`, `since`).
- `GET /admin/providers` — provider name, channel, configured priority, health state, recent failure rate.

---

### 4.7 Observability

#### **FR-21** `[MUST]` Structured JSON Logging & Correlation IDs
Emit single-line JSON logs containing `timestamp`, `level`, `logger`, `message`, `event_id`, `notification_id`, `channel`, `provider`, `attempt`, `status`, `latency_ms`, and `request_id`/`trace_id` when present. Secrets, API keys, raw webhook signing secrets, and full PII bodies are never logged.

#### **FR-22** `[MUST]` Prometheus Metrics
Expose `GET /metrics` (Prometheus text exposition format) tracking at minimum:
- `events_received_total{event_type, status}`
- `notifications_created_total{channel}`
- `notifications_delivered_total{channel, provider}`
- `notifications_failed_total{channel, provider, reason}`
- `notifications_retried_total{channel, provider}`
- `notifications_dlq_total{channel, reason}`
- `delivery_latency_seconds{channel, provider}` (histogram)
- `queue_latency_seconds{channel}` (histogram)
- `provider_requests_total{channel, provider, status_code}`
- `provider_errors_total{channel, provider}`
- `provider_rate_limits_total{scope, target}`
- `webhook_success_total` / `webhook_failure_total{status_code}`
- `outbox_unpublished_count` / `stream_pending_count{stream}` (gauges)

#### **FR-23** `[SHOULD]` OpenTelemetry Distributed Tracing & Grafana Dashboards
- Propagate trace context (`traceparent` / W3C) from `POST /events` → outbox row → Redis Stream fields → channel worker → delivery attempt.
- Enabled cleanly via `OTEL_ENABLED=true` (zero overhead/errors when disabled).
- Provision a Grafana dashboard JSON in `docker/grafana/dashboards/` displaying: Notifications/sec, Delivery Success Rate, p95 Delivery Latency, Queue Depth & Lag, Provider Error Rate.

---

## 5. Non-Functional Requirements

| ID | Category | Target (Concrete & Testable) |
|---|---|---|
| **NFR-1** | **Ingestion Latency** | `POST /events` p95 < 50 ms locally (excluding cold start / network); zero outbound provider calls on request thread. |
| **NFR-2** | **Durability** | Accepted events (`202`) survive Redis restart, worker crash, or API restart because PostgreSQL commits event + outbox atomically. |
| **NFR-3** | **Delivery Semantics** | **At-least-once** internal processing and delivery dispatch with documented idempotency controls; docs explicitly state exactly-once external delivery cannot be guaranteed by DB transactions alone. |
| **NFR-4** | **Channel Fault Isolation** | 100% failure or hang on one channel (e.g., webhook timeout/503) never delays or fails another channel's notifications for the same event. |
| **NFR-5** | **Timestamps** | All stored/serialized timestamps are timezone-aware UTC (`ISO-8601`). Naive timestamps rejected on input. |
| **NFR-6** | **Security** | Hashed API keys (never raw in DB/logs), encrypted webhook secrets (`Fernet`), `HMAC-SHA256` webhook signatures with timestamp, SSRF filtering at registration & send time, sandboxed Jinja2 rendering, payload size cap, no secrets in Git. |
| **NFR-7** | **Scalability** | Stateless API and channel workers run horizontally (`--scale worker-webhook=N`); load tests benchmark 1, 2, 4, 8, 16 workers and document where scaling stops being linear. |
| **NFR-8** | **Testability** | Unit tests run without DB/Redis in < 5 seconds; integration and failure tests run against real PostgreSQL + Redis (Compose or testcontainers). |
| **NFR-9** | **Operational Readiness** | Single command (`docker compose up --build`) boots API, PostgreSQL, Redis, Mailpit, workers, and optional monitoring profile with health checks. |
| **NFR-10** | **Code Quality** | `ruff check`, `ruff format --check`, `mypy` (strict on `src/`), and `pytest` pass on every commit in GitHub Actions CI. |

---

## 6. Data Model Summary

Full SQL DDL, types, constraints, and indexes are specified in [ARCHITECTURE.md](ARCHITECTURE.md) §4.

- `api_keys` (auth keys, hashed)
- `events` (immutable incoming events, PK `id = evt_*`)
- `outbox_events` (transactional outbox for broker publication)
- `templates` (versioned templates, unique `(name, version, channel)`)
- `user_preferences` (unique `(user_id, channel, category)`)
- `webhook_endpoints` (destination URL, encrypted signing secret, event subscriptions, rate limit)
- `notifications` (state machine row, FK → `events` & `templates`, unique `idempotency_key`)
- `delivery_attempts` (append-only log of attempts, FK → `notifications`)
- *(Optional per `OQ-3`)* `recipients` (local contact lookup directory for `email`, `phone`, `push_token`)

---

## 7. Constraints & Assumptions

See [PROBLEM.md](PROBLEM.md) §6 for full list:
- Python + `uv` + FastAPI + SQLAlchemy 2.x (async) + Alembic + PostgreSQL + Redis Streams + Docker Compose.
- Solo developer + AI coding agent; simplicity over speculative abstractions.
- Free/local dev tools only.

---

## 8. Open Questions (Resolved Decisions Tracked Here)

| ID | Question | Decision / Default | Status | Blocks Task(s) |
|---|---|---|---|---|
| **OQ-1** | Pin Python `3.12` or `3.14`? | **Python `3.12`** in `.python-version`, Docker, and CI (`ADR-001`) | `Resolved` (2026-12-21) | `T-1` |
| **OQ-2** | Evaluate preferences at fan-out only, or dual-check before send too? | Dual-check: fan-out + right before send for `PENDING`/`RETRYING` (`ADR-005`) | `Resolved` (2026-12-21) | `T-10`, `T-13`, `T-26`, `T-28` |
| **OQ-3** | Where do recipient addresses (`email`, `phone`, `push_token`) come from? | Prefer `payload.recipient.*` first; **no `recipients` table in `T-3`** | `Resolved` (2026-12-21) | `T-11` |
| **OQ-4** | Can users opt out of `transactional` category notifications? | No for `security`/`mandatory`; yes for `marketing` and optional `transactional` channels | `Resolved` (2026-12-21) | `T-10` |
| **OQ-5** | Duplicate `event_id`: `200` vs `202`? Different payload: `409`? | `200 OK` `{status: "duplicate"}` for identical canonical payload; `409 Conflict` for payload mismatch | `Resolved` (2026-12-21) | `T-6` |
| **OQ-6** | Template CRUD API in MVP or seed-only in MVP + CRUD in v1.2? | Seed from files in MVP (`T-11`); full CRUD API in Could (`T-35`) | `Resolved` (2026-12-21) | `T-11`, `T-35` |
| **OQ-7** | Webhook endpoints scoped per `user_id` or global event subscription? | Optional `user_id`: if set, matches `event.subject_id`; if `NULL`, matches all events of subscribed `event_type` | `Resolved` (2026-12-21) | `T-22` |
| **OQ-8** | Single-tenant internal platform or multi-tenant API keys? | Single-tenant with RBAC scopes (`producer`, `preferences`, `admin`) (`ADR-011`) | `Resolved` (2026-12-21) | `T-4` |
| **OQ-9** | Load-test `1M` events target on local laptop? | Benchmark `10k` & `100k` locally; document `1M` script/methodology and extrapolation notes | `Resolved` (2026-12-21) | `T-34` |
| **OQ-10** | Hosting / deployment target for live portfolio demo? | Local Docker Compose first; hosting decision deferred to post-MVP ADR | `Deferred` (Post-MVP) | Post-MVP |

---

## 8.1 Concrete Validation & Normalization Examples

| Field / Input | Example Input | Expected Result |
|---|---|---|
| `event_type` (valid) | `"order.created"`, `"payment.refund.completed"` | Accepted |
| `event_type` (invalid) | `"OrderCreated"`, `"order"`, `""`, `"123.abc"` | `422 VALIDATION_ERROR` |
| `event_id` (valid) | `"evt_123"`, `"order-service:ord-456"` | Stored verbatim |
| `event_id` (omitted / null) | omitted | Auto-generated `"evt_<ulid>"` |
| `event_id` (invalid) | `"a"`, `"has spaces"`, `"../evil"` | `422 VALIDATION_ERROR` |
| `occurred_at` (valid) | `"2026-08-25T17:00:00Z"`, `"2026-08-25T18:00:00+01:00"` | Stored as UTC `2026-08-25T17:00:00Z` |
| `occurred_at` (naive) | `"2026-08-25T17:00:00"` | `422 INVALID_TIMESTAMP` |
| `idempotency_key` (notification) | event `evt_123`, rule `r_order_email`, channel `email`, target `user@example.com` | `"evt_123:r_order_email:email:user@example.com"` |
| `Retry-After` (seconds) | `"429"` with `Retry-After: 45` | Delay = `max(computed_delay, 45)` capped at `RETRY_MAX_DELAY_SECONDS` |
| `Retry-After` (over cap) | `"429"` with `Retry-After: 86400` (`max_delay=300`) | Clamped to `300s` |

---

## 9. Glossary (Consistent Naming — Do Not Drift)

| Term | Exact Definition in NotifyFlow | Avoid Calling It |
|---|---|---|
| **Event** | Immutable fact submitted by a producer service (`evt_*`), e.g., `order.created`. | "Message", "Job", "Task" |
| **Outbox Event** | DB row written atomically with an event/enqueue request so a relay publishes it reliably to Redis Streams. | "Queue item" |
| **Rule** | Declarative mapping from `event_type` (+ optional condition) to one or more `(channel, category, template_name)` outputs. | "Trigger", "Workflow" |
| **Notification** | Durable per-channel delivery unit (`ntf_*`) generated from one event + one rule entry + one recipient/endpoint. | "Event", "Email" (when generic) |
| **Delivery Attempt** | Single execution try (`att_*`) against a provider or webhook endpoint for a notification. | "Retry" (attempt 1 is not a retry) |
| **Provider** | Concrete channel sender implementing a provider protocol (`SmtpEmailProvider`, `MockSmsProvider`). | "Gateway", "Carrier" |
| **Channel** | Delivery medium: `email`, `webhook`, `sms`, or `push`. | "Medium", "Transport" |
| **Category** | Logical preference grouping: `transactional`, `marketing`, `security`, `reminder`. | "Topic", "Tag" |
| **Template** | Versioned message definition (`name`, `version`, `channel`, `subject`, `body`). | "Layout", "Format" |
| **Webhook Endpoint** | Registered external HTTP target (`whk_*`) subscribed to event types with an encrypted HMAC signing secret. | "Callback", "Hook" |
| **DLQ** | Dead-Letter Queue — both the `DEAD_LETTER` DB status and the `notifications:dlq` Redis Stream. | "Error bin", "Trash" |
| **Idempotency Key** | Deterministic key preventing duplicate processing (`event_id` for ingestion; `{event_id}:{rule_id}:{channel}:{target}` for notification creation; `ntf_*` header on outbound calls). | "Dedup token" |
| **Producer** | Upstream service that sends events to `POST /events`. | "Client" (ambiguous with webhook receiver) |
| **Subject / User** | The entity an event is about (`subject_id`, mapped to `user_id` on notifications/preferences). | "Customer", "Member" |
