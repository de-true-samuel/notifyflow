# ARCHITECTURE: NotifyFlow — Event-Driven Notification Platform

> Phase 2 artifact (per `directing-an-ai-coding-agent.md` §5). Defines **HOW** NotifyFlow is structured, its data model, contracts, broker topology, state machine, security, observability, and deployment.
> Decisions with trade-offs live in [decisions/](decisions/README.md). Deep failure/retry/SSRF mechanics live in [RELIABILITY_AND_FAILURE_MODES.md](RELIABILITY_AND_FAILURE_MODES.md).

---

## 1. Tech Stack

| Layer | Choice | Why | ADR |
|---|---|---|---|
| **Language** | Python (`3.12` recommended default; `3.14.3` installed locally — confirm `OQ-1`) | Async ecosystem, FastAPI ergonomics, matches owner's portfolio | `ADR-001` |
| **Package mgr** | `uv` | Fast deterministic installs, lockfile, script runner | `ADR-001` |
| **Web API** | FastAPI + Pydantic v2 + Uvicorn | Async I/O, OpenAPI generation, strict validation | `ADR-001` |
| **ORM / Migrations** | SQLAlchemy 2.x (async) + `asyncpg` + Alembic | Explicit async SQL, safe migrations, `FOR UPDATE SKIP LOCKED` | `ADR-001` |
| **Database** | PostgreSQL 16 (Docker image) | Durable ACID state, JSONB payloads, partial indexes, row locking | `ADR-001` |
| **Message Broker** | Redis 7 (**Redis Streams**) | Consumer groups, `XACK`, `XAUTOCLAIM`, replay, low ops overhead | `ADR-002` |
| **HTTP Client** | `httpx` (`AsyncClient`) | Async webhooks, granular timeouts, easy mock transport in tests | `ADR-007` |
| **Templates** | Jinja2 (`SandboxedEnvironment`, `StrictUndefined`) | Safe rendering, autoescape, zero arbitrary code exec | `ADR-009` |
| **Local Email** | Mailpit (Docker SMTP + web UI on `:8025`) | Real SMTP end-to-end delivery inspection with zero external creds | `ADR-007` |
| **Secrets Crypto** | `cryptography` (`Fernet`) + `hashlib` (`SHA-256`) | Symmetric encryption for webhook secrets; hashing for API keys | `ADR-008`, `ADR-011` |
| **Rules Config** | PyYAML (`yaml.safe_load`) + Pydantic schema validation | Declarative rules validated strictly on startup | `ADR-001` |
| **Observability** | Structured JSON logging + `prometheus-client` + Grafana + OpenTelemetry (optional) | Industry-standard metrics, dashboards, distributed traces | `ADR-001` |
| **Testing / QA** | `pytest`, `pytest-asyncio`, `ruff`, `mypy` | Fast unit/integration/failure suite + strict static checks | `ADR-001` |
| **Containers** | Docker + Docker Compose | Single-command local stack, horizontal worker scaling | `ADR-001` |

---

## 2. System & Data-Flow Diagrams

### 2.1 High-Level Architecture

```mermaid
flowchart LR
  Producers[Producer Services] -->|POST /events + API Key| API[FastAPI API]
  Admin[Operator / Admin] -->|GET /admin/*, retry, cancel| API

  API -->|1. Tx: event + outbox| PG[(PostgreSQL)]
  PG -->|2. Poll SKIP LOCKED| Relay[Outbox Relay]
  Relay -->|3. XADD events:ingest| RS[(Redis Streams)]

  RS -->|XREADGROUP| EP[Event Processor Worker]
  EP -->|Load rules + prefs + templates| PG
  EP -->|Create notifications + outbox| PG

  PG -->|Due PENDING / RETRYING| Sched[Scheduler Worker]
  Sched -->|Outbox / XADD| RS

  RS -->|notifications:email| EW[Email Workers]
  RS -->|notifications:webhook| WW[Webhook Workers]
  RS -->|notifications:sms| SW[SMS Workers]
  RS -->|notifications:push| PW[Push Workers]

  EW -->|SMTP| Mailpit[Mailpit / Email Provider]
  WW -->|HTTPS + HMAC-SHA256| ExtWH[External Webhook Endpoints]
  SW -->|Protocol| SMSMock[SMS Provider]
  PW -->|Protocol| PushMock[Push Provider]

  EW & WW & SW & PW -->|Rate limit check| RL[(Redis Rate Limiter)]
  EW & WW & SW & PW -->|State + delivery_attempts| PG
  EW & WW & SW & PW -->|Exhausted / permanent error| DLQ[(Redis Stream: notifications:dlq)]
```

### 2.2 End-to-End Request Lifecycle (No Blocking on Request Path)

```mermaid
sequenceDiagram
  participant P as Producer
  participant API as FastAPI API
  participant DB as PostgreSQL
  participant R as Outbox Relay
  participant Redis as Redis Streams
  participant EP as Event Processor
  participant W as Channel Worker
  participant Pr as Provider / Webhook

  P->>API: POST /events (evt_123, order.created)
  API->>API: Auth + payload size + schema + UTC validation
  API->>DB: BEGIN; INSERT events; INSERT outbox_events; COMMIT
  API-->>P: 202 Accepted {event_id: "evt_123", status: "accepted"}

  R->>DB: SELECT ... FROM outbox_events WHERE published_at IS NULL FOR UPDATE SKIP LOCKED
  R->>Redis: XADD events:ingest {event_id, traceparent}
  R->>DB: UPDATE outbox_events SET published_at = now()

  EP->>Redis: XREADGROUP events:ingest
  EP->>DB: Evaluate rules + preferences + pin template_id
  EP->>DB: INSERT notifications (idempotency_key unique) + outbox rows (or PENDING if scheduled)
  EP->>Redis: XACK events:ingest

  W->>Redis: XREADGROUP notifications:webhook
  W->>DB: Load notification; verify not CANCELLED; transition SENDING
  W->>Redis: Rate limit check (rl:provider, rl:webhook)
  W->>Pr: HTTP POST signed payload (Idempotency-Key: ntf_*)
  alt 2xx Success
    W->>DB: INSERT delivery_attempt (SUCCESS); UPDATE notification DELIVERED
  else Retryable (5xx, 429, timeout)
    W->>DB: INSERT delivery_attempt (FAILED); UPDATE notification RETRYING, next_retry_at
  else Exhausted or Permanent (4xx, template error, SSRF)
    W->>DB: INSERT delivery_attempt (FAILED); UPDATE notification DEAD_LETTER
    W->>Redis: XADD notifications:dlq {notification_id, reason}
  end
  W->>Redis: XACK notifications:webhook
```

### 2.3 Module Layering Rules

```mermaid
flowchart TD
  Routes["api/routes/ (HTTP only)"] --> Schemas["schemas/ (Pydantic DTOs)"]
  Routes --> Services["events/ + notifications/ + reliability/"]
  Workers["workers/ (Stream loops & lifecycle)"] --> Services
  Services --> Providers["providers/ (Protocols + adapters)"]
  Services --> Templates["templates/ (Sandboxed Jinja2)"]
  Services --> DB["db/ (ORM models, session, Redis client)"]
  Routes --> Core["core/ (Config, auth, errors, crypto, SSRF, clock)"]
  Services --> Core
  Workers --> Obs["observability/ (Logs, metrics, tracing)"]
  Routes --> Obs
```

**Forbidden imports (enforced during code review):**
- `api/routes/` **must not** import `sqlalchemy`, `redis`, or `notifyflow.db.models` directly.
- `events/`, `notifications/`, `reliability/`, `providers/`, `templates/` **must not** import `fastapi`.
- No circular imports between `workers/` and `api/`.

---

## 3. Folder Structure & Responsibilities

```text
src/notifyflow/
├── main.py                      # FastAPI app factory, lifespan (DB/Redis/rules init), middleware, routers
├── api/
│   └── routes/
│       ├── health.py            # GET /health, GET /ready
│       ├── events.py            # POST /events, GET /events/{id}
│       ├── notifications.py     # GET /notifications/{id}, POST /{id}/retry, POST /{id}/cancel
│       ├── preferences.py       # GET/PUT /users/{id}/preferences
│       ├── templates.py         # GET /templates (MVP read-only), POST/PUT (Could)
│       ├── webhooks.py          # GET/POST/DELETE /webhooks
│       └── admin.py             # GET /admin/queues, workers, failed-deliveries, providers
├── schemas/                     # Pydantic v2 request/response DTOs & error envelope models
├── core/
│   ├── config.py                # Pydantic BaseSettings reading .env
│   ├── errors.py                # Domain exceptions + FastAPI global exception handlers
│   ├── security.py              # API key hashing/verification, Fernet encryption, HMAC helpers
│   ├── ssrf.py                  # URL parsing, DNS resolution, private/metadata IP blocker
│   ├── clock.py                 # UTC now() helper & timezone-aware validator
│   └── ids.py                   # Prefixed ULID/UUID generator (evt_, ntf_, att_, whk_, tpl_)
├── db/
│   ├── base.py                  # SQLAlchemy DeclarativeBase + metadata
│   ├── session.py               # Async engine, sessionmaker, FastAPI dependency
│   ├── redis.py                 # Async Redis client factory + health check
│   └── models.py                # All ORM table definitions & constraints
├── events/
│   ├── service.py               # ingest_event(), get_event(), canonical payload hash
│   ├── outbox.py                # Outbox relay poller (SKIP LOCKED -> XADD -> mark published)
│   └── processor.py             # Event fan-out (rules + prefs + templates + webhook targets)
├── notifications/
│   ├── state_machine.py         # Allowed transitions map + transition_status() guard
│   ├── rules.py                 # YAML loader, startup validator, rule matcher
│   ├── preferences.py           # Preference CRUD + evaluation logic
│   ├── service.py               # get_notification(), retry_notification(), cancel_notification()
│   └── scheduler.py             # Polls due PENDING & RETRYING rows -> outbox/stream
├── providers/
│   ├── base.py                  # DeliveryRequest, DeliveryResult, ChannelProvider protocols
│   ├── email.py                 # SmtpEmailProvider (Mailpit/SMTP), MockEmailProvider
│   ├── webhook.py               # HttpWebhookProvider (httpx + SSRF check + signing)
│   ├── sms.py                   # MockSmsProvider
│   ├── push.py                  # MockPushProvider
│   └── failover.py              # Passive health tracker, circuit breaker, provider selector
├── reliability/
│   ├── retry.py                 # Status classification, exponential backoff + jitter, Retry-After
│   ├── rate_limit.py            # Redis Lua sliding-window / token-bucket limiter
│   ├── webhook_signing.py       # HMAC-SHA256 signature generator & verifier
│   ├── idempotency.py           # Deterministic notification idempotency keys & payload hashing
│   └── dlq.py                   # DLQ stream publisher & query helper
├── templates/
│   ├── renderer.py              # Jinja2 SandboxedEnvironment + StrictUndefined + autoescape
│   └── seed.py                  # Idempotent v1 default template seeding
├── workers/
│   ├── base.py                  # StreamConsumer base (XREADGROUP, XAUTOCLAIM, graceful SIGTERM, XACK)
│   ├── event_worker.py          # Consumes events:ingest -> event processor
│   ├── delivery_worker.py       # Generic channel delivery executor parameterized by channel
│   ├── outbox_worker.py         # Runs events/outbox.py loop
│   └── scheduler_worker.py      # Runs notifications/scheduler.py loop
└── observability/
    ├── logging.py               # JSON formatter + contextvars (request_id, event_id, notification_id)
    ├── metrics.py               # Prometheus metric definitions + /metrics router helper
    └── tracing.py               # Optional OpenTelemetry tracer setup + context inject/extract
```

> **Simplicity note:** No generic `BaseRepository<T>` or `UnitOfWork` wrapper classes. Services use SQLAlchemy `AsyncSession` directly inside explicit transaction blocks (`async with session.begin():`).

---

## 4. Data Model (PostgreSQL)

### 4.1 ID & Timestamp Conventions

- **IDs:** String primary keys with 3-letter prefixes + ULID (lexicographically sortable by time, safe in URLs/logs), e.g., `evt_01J...`, `ntf_01J...`, `att_01J...`, `whk_01J...`, `tpl_01J...`, `key_01J...`, `out_01J...`. If a producer supplies a valid `event_id` matching `^[A-Za-z0-9][A-Za-z0-9._:-]{2,127}$`, store it verbatim.
- **Timestamps:** All columns are `TIMESTAMPTZ` (UTC). API rejects timezone-naive datetimes.

### 4.2 Entity-Relationship Diagram

```mermaid
erDiagram
  EVENTS ||--o{ NOTIFICATIONS : generates
  TEMPLATES ||--o{ NOTIFICATIONS : pins
  WEBHOOK_ENDPOINTS ||--o{ NOTIFICATIONS : targets
  NOTIFICATIONS ||--o{ DELIVERY_ATTEMPTS : records

  EVENTS {
    varchar id PK
    varchar event_type
    varchar source
    varchar subject_id
    jsonb payload
    char payload_hash
    timestamptz occurred_at
    timestamptz scheduled_for
    varchar status
    timestamptz created_at
    timestamptz processed_at
  }
  OUTBOX_EVENTS {
    varchar id PK
    varchar stream_name
    varchar message_type
    varchar entity_id
    jsonb payload
    timestamptz created_at
    timestamptz published_at
    int attempts
    text last_error
  }
  NOTIFICATIONS {
    varchar id PK
    varchar event_id FK
    varchar user_id
    varchar channel
    varchar category
    varchar template_id FK
    varchar webhook_endpoint_id FK
    varchar recipient
    varchar idempotency_key UK
    varchar status
    text status_reason
    int attempt_count
    int max_attempts
    timestamptz scheduled_at
    timestamptz next_retry_at
    timestamptz delivered_at
    text last_error
    timestamptz created_at
    timestamptz updated_at
  }
  DELIVERY_ATTEMPTS {
    varchar id PK
    varchar notification_id FK
    int attempt_number
    varchar provider
    varchar idempotency_key
    varchar status
    int response_code
    int latency_ms
    text error
    timestamptz started_at
    timestamptz completed_at
  }
  TEMPLATES {
    varchar id PK
    varchar name
    int version
    varchar channel
    text subject
    text body
    boolean is_active
    timestamptz created_at
  }
  USER_PREFERENCES {
    varchar user_id PK
    varchar channel PK
    varchar category PK
    boolean enabled
    timestamptz updated_at
  }
  WEBHOOK_ENDPOINTS {
    varchar id PK
    varchar user_id
    text url
    text secret_ciphertext
    jsonb event_types
    int rate_limit_per_min
    boolean active
    timestamptz created_at
  }
  API_KEYS {
    varchar id PK
    varchar name
    varchar key_prefix
    char key_hash UK
    jsonb scopes
    boolean active
    timestamptz expires_at
    timestamptz created_at
  }
```

### 4.3 Notification Lifecycle State Machine

```mermaid
stateDiagram-v2
  [*] --> PENDING: created (scheduled_for > now or awaiting enqueue)
  [*] --> QUEUED: created (immediate)
  PENDING --> QUEUED: scheduler due
  PENDING --> CANCELLED: cancel API or preference suppressed
  QUEUED --> SENDING: worker claims
  QUEUED --> CANCELLED: cancel API or preference suppressed
  SENDING --> DELIVERED: provider 2xx / SMTP accepted
  SENDING --> FAILED: attempt failed (transient failure marker)
  SENDING --> RETRYING: retryable error, attempts < max
  SENDING --> DEAD_LETTER: permanent error OR attempts >= max
  FAILED --> RETRYING: backoff computed
  FAILED --> DEAD_LETTER: max attempts reached
  RETRYING --> QUEUED: next_retry_at due (scheduler)
  RETRYING --> CANCELLED: cancel API
  DEAD_LETTER --> QUEUED: admin manual retry
  DELIVERED --> [*]
  CANCELLED --> [*]
```

**Note on `CANCELLED` vs `FAILED`:**
- `CANCELLED` is terminal (cannot transition back).
- `FAILED` is an optional transient audit step; if implemented directly as `SENDING → RETRYING` / `SENDING → DEAD_LETTER`, keep `FAILED` reserved for explicit attempt records (`delivery_attempts.status = 'FAILED'`) so notification rows stay unambiguous (or record `FAILED` on non-retryable inspection). Final enum keeps all 8 states from the scope doc (`PENDING`, `QUEUED`, `SENDING`, `DELIVERED`, `FAILED`, `RETRYING`, `CANCELLED`, `DEAD_LETTER`) guarded by `notifications/state_machine.py`.

### 4.4 Key Indexes & Constraints

| Table | Index / Constraint | Purpose |
|---|---|---|
| `events` | `PRIMARY KEY (id)` | Event-level idempotency (`FR-2`) |
| `events` | `INDEX (event_type, created_at DESC)` | Querying recent events by type |
| `events` | `INDEX (subject_id, created_at DESC)` | User event history lookup |
| `outbox_events` | `PARTIAL INDEX (created_at) WHERE published_at IS NULL` | Fast `SKIP LOCKED` relay polling |
| `notifications` | `UNIQUE (idempotency_key)` | Prevents duplicate notification creation on replay |
| `notifications` | `PARTIAL INDEX (scheduled_at) WHERE status = 'PENDING'` | Fast scheduler polling (`FR-19`) |
| `notifications` | `PARTIAL INDEX (next_retry_at) WHERE status = 'RETRYING'` | Fast retry polling (`FR-14`) |
| `notifications` | `INDEX (event_id)` | `GET /events/{id}` join |
| `notifications` | `INDEX (status, channel, updated_at DESC)` | `GET /admin/failed-deliveries` |
| `delivery_attempts` | `UNIQUE (notification_id, attempt_number)` | Monotonic attempt ordering |
| `templates` | `UNIQUE (name, version, channel)` | Immutable versioned templates (`FR-7`) |
| `user_preferences` | `PRIMARY KEY (user_id, channel, category)` | Fast upsert & lookup (`FR-6`) |
| `webhook_endpoints` | `INDEX (active, user_id)` | Fast fan-out matching |
| `api_keys` | `UNIQUE (key_hash)` | Constant-time auth lookup (`FR-18`) |

> **Canonical payload hash (`events.payload_hash`):** `SHA-256` of `json.dumps({"event_type": ..., "source": ..., "subject_id": ..., "payload": ...}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`. Used to detect `409 Conflict` when a producer reuses an `event_id` with different content (`FR-2`, `OQ-5`).

---

## 5. API Contracts

### 5.1 Standard Error Envelope (All Non-2xx Responses)

```json
{
  "error": {
    "code": "INVALID_STATE_TRANSITION",
    "message": "Cannot retry a notification in DELIVERED state.",
    "details": {
      "notification_id": "ntf_01J...",
      "current_status": "DELIVERED"
    },
    "request_id": "req_01J..."
  }
}
```

Standard error codes: `UNAUTHORIZED` (401), `FORBIDDEN` (403), `EVENT_NOT_FOUND` (404), `NOTIFICATION_NOT_FOUND` (404), `WEBHOOK_NOT_FOUND` (404), `TEMPLATE_NOT_FOUND` (404), `EVENT_ID_CONFLICT` (409), `INVALID_STATE_TRANSITION` (409), `PAYLOAD_TOO_LARGE` (413), `INVALID_TIMESTAMP` (422), `INVALID_WEBHOOK_URL` (422), `SSRF_BLOCKED` (422), `INVALID_TEMPLATE` (422), `VALIDATION_ERROR` (422), `RATE_LIMITED` (429), `INTERNAL_ERROR` (500), `SERVICE_UNAVAILABLE` (503).

*(Exceptions: `GET /health`, `GET /ready`, and `GET /metrics` use standard health/Prometheus formats.)*

### 5.2 Authentication Header

All protected endpoints require one of:
- `X-API-Key: nf_live_<random>` (preferred)
- `Authorization: Bearer nf_live_<random>`

### 5.3 Endpoint Reference

| Method & Path | Scope | Purpose | Key Responses |
|---|---|---|---|
| `GET /health` | None | Liveness probe | `200 {status: "ok", version}` |
| `GET /ready` | None | Readiness (checks PG + Redis) | `200` / `503 {status, db, redis}` |
| `GET /metrics` | Internal | Prometheus metrics exposition | `200 text/plain` |
| `POST /events` | `producer`, `admin` | Ingest event + outbox atomically | `202` accepted, `200` duplicate (`OQ-5`), `409` payload mismatch, `413`, `422` |
| `GET /events/{id}` | `producer`, `admin` | Event + generated notifications | `200`, `404` |
| `GET /notifications/{id}` | `producer`, `admin` | Notification + ordered `delivery_attempts` | `200`, `404` |
| `POST /notifications/{id}/retry` | `admin` | Replay `DEAD_LETTER` notification | `202`, `404`, `409` |
| `POST /notifications/{id}/cancel` | `producer`, `admin` | Cancel `PENDING`/`QUEUED`/`RETRYING` | `200`, `404`, `409` |
| `GET /users/{id}/preferences` | `preferences`, `admin` | Read user channel/category prefs | `200` |
| `PUT /users/{id}/preferences` | `preferences`, `admin` | Upsert user prefs | `200`, `422` |
| `GET /templates` | `admin` | List templates (filters: `channel`, `name`) | `200` |
| `POST /templates` *(Could)* | `admin` | Create template version | `201`, `409`, `422` |
| `PUT /templates/{id}` *(Could)* | `admin` | Publish next immutable version | `201`, `404`, `422` |
| `GET /webhooks` | `preferences`, `admin` | List endpoints (**no secrets returned**) | `200` |
| `POST /webhooks` | `preferences`, `admin` | Register endpoint (returns secret **once**) | `201`, `422` (`SSRF_BLOCKED`) |
| `DELETE /webhooks/{id}` | `preferences`, `admin` | Deactivate/delete webhook endpoint | `204`, `404` |
| `GET /admin/queues` | `admin` | Stream lengths, lag, pending, DLQ, outbox | `200` |
| `GET /admin/workers` | `admin` | Active consumers, idle ms, pending counts | `200` |
| `GET /admin/failed-deliveries` | `admin` | Paginated `DEAD_LETTER` list | `200` |
| `GET /admin/providers` | `admin` | Provider health, errors, cooldowns | `200` |

### 5.4 Key Payload Examples

**`POST /events` Request:**
```json
{
  "event_id": "evt_01JXYZ123",
  "event_type": "order.created",
  "source": "order-service",
  "subject_id": "usr_456",
  "occurred_at": "2026-08-25T17:00:00Z",
  "scheduled_for": null,
  "payload": {
    "order_id": "ord_789",
    "amount": 125.50,
    "currency": "NGN",
    "recipient": {
      "email": "user@example.com",
      "phone": "+2348000000000",
      "push_token": "tok_demo_123"
    }
  }
}
```
**`202 Accepted` Response:**
```json
{
  "event_id": "evt_01JXYZ123",
  "status": "accepted",
  "received_at": "2026-08-25T17:00:00.123Z"
}
```

**`POST /webhooks` Request / `201 Created` Response:**
```json
// Request
{
  "user_id": "usr_456",
  "url": "https://merchant.example/webhooks/order",
  "event_types": ["order.created", "payment.completed"],
  "rate_limit_per_min": 60
}
// Response (secret shown ONCE — never returned again)
{
  "id": "whk_01JXYZ456",
  "user_id": "usr_456",
  "url": "https://merchant.example/webhooks/order",
  "event_types": ["order.created", "payment.completed"],
  "rate_limit_per_min": 60,
  "active": true,
  "signing_secret": "whsec_...",
  "created_at": "2026-08-25T17:00:00Z"
}
```

**`PUT /users/{user_id}/preferences` Request:**
```json
{
  "preferences": [
    { "channel": "email", "category": "transactional", "enabled": true },
    { "channel": "sms",   "category": "transactional", "enabled": false },
    { "channel": "push",  "category": "transactional", "enabled": true },
    { "channel": "email", "category": "marketing",     "enabled": false }
  ]
}
```

**`GET /events/{event_id}` Response (`200 OK`):**
```json
{
  "event_id": "evt_01JXYZ123",
  "event_type": "order.created",
  "source": "order-service",
  "subject_id": "usr_456",
  "status": "PROCESSED",
  "occurred_at": "2026-08-25T17:00:00Z",
  "scheduled_for": null,
  "created_at": "2026-08-25T17:00:00.123Z",
  "notifications": [
    {
      "id": "ntf_01JXYZ900",
      "channel": "email",
      "category": "transactional",
      "template_name": "order_confirmation",
      "template_version": 1,
      "status": "DELIVERED",
      "attempt_count": 1,
      "last_error": null
    }
  ]
}
```

**`GET /notifications/{id}` Response (`200 OK`):**
```json
{
  "id": "ntf_01JXYZ900",
  "event_id": "evt_01JXYZ123",
  "user_id": "usr_456",
  "channel": "webhook",
  "category": "transactional",
  "template_id": null,
  "webhook_endpoint_id": "whk_01JXYZ456",
  "recipient": "https://merchant.example/webhooks/order",
  "status": "DEAD_LETTER",
  "status_reason": "max_attempts_exhausted",
  "attempt_count": 5,
  "max_attempts": 5,
  "scheduled_at": null,
  "next_retry_at": null,
  "delivered_at": null,
  "last_error": "HTTP 503 Service Unavailable",
  "created_at": "2026-08-25T17:00:00.200Z",
  "updated_at": "2026-08-25T17:04:12.400Z",
  "delivery_attempts": [
    {
      "id": "att_01JXYZ901",
      "attempt_number": 1,
      "provider": "http_webhook",
      "status": "FAILED",
      "response_code": 503,
      "latency_ms": 142,
      "error": "HTTP 503 Service Unavailable",
      "started_at": "2026-08-25T17:00:00.250Z",
      "completed_at": "2026-08-25T17:00:00.392Z"
    }
  ]
}
```

**`POST /notifications/{id}/retry` Response (`202 Accepted`):**
```json
{ "id": "ntf_01JXYZ900", "status": "QUEUED", "attempt_count": 5, "max_attempts": 10, "message": "Re-queued for delivery (fresh retry budget granted)" }
```

**Admin Endpoint Shapes (`GET /admin/*`):**
```json
// GET /admin/queues
{ "outbox_unpublished": 0, "dlq_length": 1, "streams": { "events:ingest": { "length": 120, "pending": 0, "lag": 0 } } }
// GET /admin/workers
{ "workers": [{ "channel": "webhook", "group": "webhook-workers", "name": "worker-webhook-1", "pending": 0, "idle_ms": 420 }] }
// GET /admin/failed-deliveries?channel=webhook&limit=20&offset=0
{ "total": 1, "limit": 20, "offset": 0, "items": [{ "id": "ntf_01JXYZ900", "event_id": "evt_01JXYZ123", "channel": "webhook", "attempt_count": 5, "last_error": "HTTP 503 Service Unavailable", "updated_at": "2026-08-25T17:04:12.400Z" }] }
// GET /admin/providers
{ "providers": [{ "channel": "email", "name": "smtp", "priority": 1, "health": "HEALTHY", "consecutive_failures": 0, "cooldown_until": null }] }
```

---

## 6. Redis Streams Topology

| Stream Key | Consumer Group | Producer | Consumers | Payload Fields |
|---|---|---|---|---|
| `events:ingest` | `event-processors` | Outbox Relay | `event_worker` | `event_id`, `enqueued_at`, `traceparent` |
| `notifications:email` | `email-workers` | Outbox Relay / Scheduler | `delivery_worker --channel email` | `notification_id`, `enqueued_at`, `traceparent` |
| `notifications:webhook` | `webhook-workers` | Outbox Relay / Scheduler | `delivery_worker --channel webhook` | `notification_id`, `enqueued_at`, `traceparent` |
| `notifications:sms` | `sms-workers` | Outbox Relay / Scheduler | `delivery_worker --channel sms` | `notification_id`, `enqueued_at`, `traceparent` |
| `notifications:push` | `push-workers` | Outbox Relay / Scheduler | `delivery_worker --channel push` | `notification_id`, `enqueued_at`, `traceparent` |
| `notifications:dlq` | `dlq-inspectors` (optional) | Delivery Workers | Admin inspection / replay | `notification_id`, `event_id`, `channel`, `reason`, `failed_at` |

> **Thin messages:** Streams carry only IDs (`event_id`, `notification_id`) + trace metadata, **not** full PII payloads. Workers always read authoritative state from PostgreSQL (avoids stale payload races, simplifies `CANCELLED` checks, keeps Redis memory small).

### Redis Key Prefixes (Non-Stream)
- `rl:provider:{provider_name}` — provider rate-limit counter/bucket
- `rl:webhook:{endpoint_id}` — destination webhook rate-limit counter/bucket
- `provider:health:{provider_name}` — optional shared passive health state (for failover across multiple worker instances)

---

## 7. Security Design Summary

1. **API Auth (`FR-18`):** SHA-256 hash stored in `api_keys.key_hash`; constant-time check via `hmac.compare_digest`; raw keys never logged. Bootstrap admin key loaded via env only in dev/seed script.
2. **Webhook Secrets (`FR-16`):** Encrypted at rest with `Fernet` using `WEBHOOK_SECRET_ENCRYPTION_KEY`; returned once on `POST /webhooks`; never included in `GET` responses or logs.
3. **Webhook Signing (`FR-16`):** `X-Signature: v1=<hex(HMAC-SHA256(secret, "{X-Timestamp}.{raw_body}"))>`. Receivers should verify signature in constant time and reject `|now - X-Timestamp| > 300s`.
4. **SSRF Protection (`FR-16`):** Resolve DNS before connecting; reject private/loopback/link-local/metadata/reserved IPs; enforce `https://` in production; disable auto-redirects (see [RELIABILITY_AND_FAILURE_MODES.md](RELIABILITY_AND_FAILURE_MODES.md) §7).
5. **Template Sandboxing (`FR-7`):** Jinja2 `SandboxedEnvironment` + `StrictUndefined` + `autoescape=True` for HTML bodies.
6. **Input & Size Limits (`FR-1`):** Request body capped at `MAX_EVENT_PAYLOAD_BYTES` (default `64 KiB`).
7. **Secrets Hygiene:** `.env` gitignored; `.env.example` holds placeholders only; no hardcoded secrets in code or tests.

---

## 8. Observability Architecture

- **Structured Logging:** JSON lines to `stdout` using Python `logging` + `contextvars` binding `request_id`, `event_id`, `notification_id`, `channel`, `provider`, `attempt`, `trace_id`. Redaction filter strips `authorization`, `x-api-key`, `signing_secret`.
- **Prometheus Metrics:** `GET /metrics` on API service; workers expose an optional metrics port (or push/multiprocess registry — confirm in `T-30` to avoid silent missing worker metrics!).
- **Grafana:** Provisioned dashboards in `docker/grafana/dashboards/` under Compose `--profile monitoring`.
- **OpenTelemetry:** Optional W3C `traceparent` injection into `outbox_events.payload` and Redis Stream entries so traces span API → Outbox → Event Processor → Channel Worker → Provider.

---

## 9. Deployment & Docker Compose Topology

Local `docker-compose.yml` services (created in `T-2` and extended in `M3`–`M7`):

| Service | Image / Build | Port(s) | Profile | Purpose |
|---|---|---|---|---|
| `postgres` | `postgres:16-alpine` | `5432` | default | Durable state |
| `redis` | `redis:7-alpine` | `6379` | default | Redis Streams + rate limiting |
| `mailpit` | `axllent/mailpit` | `1025` (SMTP), `8025` (UI) | default | Inspect real sent emails |
| `migrate` | app image (`alembic upgrade head`) | — | default | Runs DB migrations once before start |
| `api` | app image (`uvicorn`) | `8000` | default | FastAPI REST API + `/metrics` |
| `worker-outbox` | app image | — | default | Outbox relay |
| `worker-scheduler` | app image | — | default | Delayed & retry scheduler |
| `worker-events` | app image | — | default | `events:ingest` consumer |
| `worker-email` | app image | — | default | Scalable (`--scale worker-email=N`) |
| `worker-webhook` | app image | — | default | Scalable (`--scale worker-webhook=N`) |
| `worker-sms` | app image | — | default | Scalable mock SMS worker |
| `worker-push` | app image | — | default | Scalable mock Push worker |
| `webhook-sink` | tiny dev receiver script | `8090` | `dev` / `test` | Local test webhook endpoint (can return 200/429/500/503/timeout) |
| `prometheus` | `prom/prometheus` | `9090` | `monitoring` | Scrapes metrics |
| `grafana` | `grafana/grafana` | `3000` | `monitoring` | Provisioned dashboards |

---

## 10. Configuration Reference

All environment variables are listed with safe local defaults in [../.env.example](../.env.example). Any new environment variable added during implementation **must** be added to both `.env.example` and `src/notifyflow/core/config.py`.

---

## 11. Testing Strategy Summary

Full matrix in [TESTING_AND_LOAD.md](TESTING_AND_LOAD.md):
- **`tests/unit/`** — Pure fast tests (no DB/Redis): schema validation, rules matcher, preference policy, state machine, backoff/jitter/`Retry-After`, HTTP classification, HMAC signer, SSRF IP blocker, sandboxed template renderer, canonical payload hash.
- **`tests/integration/`** — Real PostgreSQL + Redis: end-to-end `POST /events` → outbox → `events:ingest` → fan-out → worker → Mailpit / webhook-sink → `delivery_attempts`, auth scopes, cancel/retry APIs, `SKIP LOCKED` concurrency.
- **`tests/failure/`** — Chaos/fault scenarios: webhook `503` while email/SMS succeed, duplicate `event_id` burst, identical payload distinct `event_id`, Redis outage during `POST /events`, worker crash mid-delivery + `XAUTOCLAIM` recovery, `429` with `Retry-After`, provider failover.
- **`scripts/loadtest/`** — Reproducible throughput/latency benchmark (`1`, `2`, `4`, `8`, `16` workers).
