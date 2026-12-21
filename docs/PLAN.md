# PLAN: NotifyFlow — Milestones, Vertical-Slice Tasks & Traceability

> Phase 3 artifact (per `directing-an-ai-coding-agent.md` §6 & §12).
> Tasks are sized to be **reviewable in one focused session** (typically 15–60 min of agent work, ~3–8 files touched), ordered by **dependency and risk**, starting with a **walking skeleton**.
> Status legend: `[x]` Done | `[~]` In Progress | `[ ]` Pending | `[-]` Deferred / Cut.

---

## Milestone Overview

| Milestone | Theme | Priority | Key Outcome |
|---|---|---|---|
| **M0** | Scope, Spec, Architecture, ADRs, Repo Scaffold | MUST | Complete docs & directory tree pushed to GitHub |
| **M1** | Walking Skeleton & Auth Foundation (`T-1`–`T-4`) | MUST | `uv`, CI, Docker Compose (PG+Redis+Mailpit), Alembic, `/health`, `/ready`, API-key auth |
| **M2** | Event Ingestion & Transactional Outbox (`T-5`–`T-8`) | MUST | `POST /events` (`202`), idempotent `event_id`, `GET /events/{id}`, outbox relay |
| **M3** | Rules, Preferences, Templates & Lifecycle (`T-9`–`T-13`) | MUST | YAML rules, prefs API, versioned sandboxed templates, state machine, event processor |
| **M4** | Channel Workers & First E2E Delivery (`T-14`–`T-18`) | MUST | Stream consumer base (`XAUTOCLAIM`), Email (Mailpit), SMS/Push stubs, Notification APIs |
| **M5** | Reliability Core: Retries, DLQ & Rate Limits (`T-19`–`T-22`) | MUST | Backoff/jitter/`Retry-After`, HTTP classifier, DLQ, Redis Lua rate limiter |
| **M6** | Webhooks, Security & Failover (`T-23`–`T-27`) | MUST/SHOULD | Webhook CRUD + `Fernet`, `HMAC-SHA256`, SSRF guard, `HttpWebhookProvider`, failover |
| **M7** | Scheduling, Observability & Admin APIs (`T-28`–`T-31`) | MUST/SHOULD | Scheduler (`PENDING`/`RETRYING`), JSON logs, Prometheus + Grafana, `/admin/*`, OTel |
| **M8** | Signature Failure Proofs & Hardening (`T-32`–`T-33`) | MUST | Scenario A (channel isolation → DLQ → replay), Scenario B (dup vs distinct), security audit |
| **M9** | Load Testing & Stretch Goals (`T-34`–`T-38`) | SHOULD/COULD | Scaling curve (`1`–`16` workers), Template CRUD, secret rotation, real adapter, README polish |

---

## Cut Order (If Short on Time)

Never cut core reliability or security to rush stretch features. Cut in reverse order:
1. `T-38` (read-only HTML status page)
2. `T-37` (real third-party provider adapter)
3. `T-36` (webhook secret rotation)
4. `T-35` (full Template CRUD API — seeded templates suffice for v1)
5. `T-34` (`1M` full local run — keep `10k` + `100k` benchmark)
6. `T-31` (OpenTelemetry tracing — keep JSON logs + Prometheus metrics)
7. `T-27` (provider failover circuit breaker — keep protocol abstraction)

---

## Detailed Task List

### M0: Planning, Architecture & Repository Scaffold
- [x] **T-0** Scope analysis, folder structure, full documentation suite (`SPEC`, `ARCHITECTURE`, `RELIABILITY`, `TESTING`, `PLAN`, `IMPLEMENTATION_GUIDE`, `PROMPTS`, `LEARNING`, `PROGRESS`, `DOC_REVIEW`), 12 `Proposed (Default)` ADRs, GitHub push.

---

### M1: Walking Skeleton & Auth Foundation

- [x] **T-1: Project Tooling, FastAPI App Factory & `GET /health`**
- **Implements:** `NFR-10`
- **Depends on:** `T-0`, **confirm `OQ-1` / `ADR-001` (Python `3.12` vs `3.14`)**
- **Goal:** Bootable FastAPI skeleton with `uv`, `ruff`, `mypy`, `pytest`, error envelope, and GitHub Actions CI.
- **Files likely touched:** `pyproject.toml`, `.python-version`, `src/notifyflow/main.py`, `src/notifyflow/core/config.py`, `src/notifyflow/core/errors.py`, `src/notifyflow/core/clock.py`, `src/notifyflow/core/ids.py`, `src/notifyflow/api/routes/health.py`, `tests/unit/test_health_and_errors.py`, `.github/workflows/ci.yml`
- **Acceptance:** `GET /health` returns `200 {status: "ok", version}`; unhandled/domain errors return §5.1 error envelope; naive timestamp helper rejects naive datetimes; `uv run pytest`, `ruff check`, `ruff format --check`, `mypy src tests` pass; CI workflow valid.
- **Out of scope:** DB, Redis, Docker, auth, events.
- **Verify:** `uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy src tests`

- [x] **T-2: Docker Compose Stack (PostgreSQL, Redis, Mailpit) & `GET /ready`**
- **Implements:** `NFR-9`
- **Depends on:** `T-1`, `ADR-002`
- **Goal:** One-command local infra with working readiness probe checking PG and Redis.
- **Files likely touched:** `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `src/notifyflow/db/base.py`, `src/notifyflow/db/session.py`, `src/notifyflow/db/redis.py`, `src/notifyflow/api/routes/health.py`, `tests/integration/test_ready.py`
- **Acceptance:** `docker compose up -d postgres redis mailpit` healthy; `GET /ready` returns `200` when both reachable, `503` when DB or Redis unavailable.
- **Out of scope:** ORM tables (except base), workers, events.
- **Verify:** `docker compose up --build -d && curl -i localhost:8000/ready`

- [x] **T-3: Initial SQLAlchemy Models & Alembic Migration 001**
- **Implements:** `FR-1`, `FR-4`, `FR-7`, `FR-9`, `FR-16`, `FR-18`
- **Depends on:** `T-2`, `ADR-003`
- **Goal:** Create all core tables, foreign keys, unique constraints, and partial indexes via Alembic.
- **Files likely touched:** `alembic.ini`, `alembic/env.py`, `alembic/versions/001_initial_schema.py`, `src/notifyflow/db/models.py`, `tests/integration/test_migrations.py`
- **Acceptance:** `alembic upgrade head` and `downgrade base` + re-upgrade succeed cleanly; unique constraints (`events.id`, `notifications.idempotency_key`, `templates(name, version, channel)`, `api_keys.key_hash`, `delivery_attempts(notification_id, attempt_number)`) exist; partial indexes created.
- **Out of scope:** Seed data, API routes.
- **Verify:** `uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head`

- [x] **T-4: API-Key Authentication & Scoped Authorization**
- **Implements:** `FR-18`, `NFR-6`
- **Depends on:** `T-3`, **confirm `OQ-8` / `ADR-011`**
- **Goal:** Hashed API keys (`SHA-256`), constant-time compare, FastAPI scope dependencies (`producer`, `preferences`, `admin`), dev bootstrap helper.
- **Files likely touched:** `src/notifyflow/core/security.py`, `src/notifyflow/api/deps.py`, `scripts/create_api_key.py`, `tests/unit/test_security.py`, `tests/integration/test_auth.py`
- **Acceptance:** Missing/invalid/revoked/expired key → `401 UNAUTHORIZED`; valid key without required scope → `403 FORBIDDEN`; raw key never stored or logged; `GET /health` & `/ready` remain public.
- **Out of scope:** Multi-tenancy, OAuth/SSO.
- **Verify:** `uv run pytest tests/unit/test_security.py tests/integration/test_auth.py`

---

### M2: Event Ingestion & Transactional Outbox

- [x] **T-5: Event Schemas, Payload Size Guard & Canonical Hash**
- **Implements:** `FR-1`, `FR-2`, `NFR-5`
- **Depends on:** `T-1`
- **Goal:** Pure validation DTOs and canonical SHA-256 payload hashing.
- **Files likely touched:** `src/notifyflow/schemas/events.py`, `src/notifyflow/reliability/idempotency.py`, `tests/unit/test_event_schemas.py`
- **Acceptance:** Valid event passes; omitted `event_id` auto-generates `evt_*`; bad `event_type` regex, blank `source`/`subject_id`, non-object `payload`, naive timestamps → validation error; canonical hash invariant to key ordering and whitespace.
- **Out of scope:** DB writes, HTTP routes.
- **Verify:** `uv run pytest tests/unit/test_event_schemas.py`

- [x] **T-6: `POST /events` with Idempotency & Atomic Outbox Write**
- **Implements:** `FR-1`, `FR-2`, `FR-4`, `NFR-1`, `NFR-2`
- **Depends on:** `T-3`, `T-4`, `T-5`, **confirm `OQ-5` / `ADR-003` / `ADR-004`**
- **Goal:** Persist event + `outbox_events` row atomically; return `202 Accepted` immediately; handle duplicate/conflict/concurrent `event_id` safely.
- **Files likely touched:** `src/notifyflow/events/service.py`, `src/notifyflow/api/routes/events.py`, `src/notifyflow/main.py`, `tests/integration/test_post_events.py`
- **Acceptance:** Valid event → `202` + event & outbox rows committed; > `MAX_EVENT_PAYLOAD_BYTES` → `413`; duplicate `event_id` same hash → `200 duplicate` (no extra rows); duplicate `event_id` different hash → `409 EVENT_ID_CONFLICT`; 10× concurrent same `event_id` → 1 row; distinct `event_id` same payload → 2 rows; Redis down during POST → still `202`!
- **Out of scope:** Relay publishing, rule evaluation.
- **Verify:** `uv run pytest tests/integration/test_post_events.py`

- [x] **T-7: `GET /events/{event_id}` Inspection Endpoint**
- **Implements:** `FR-3`
- **Depends on:** `T-6`
- **Goal:** Return event metadata + list of generated notifications (empty list before processing).
- **Files likely touched:** `src/notifyflow/events/service.py`, `src/notifyflow/api/routes/events.py`, `src/notifyflow/schemas/events.py`, `tests/integration/test_get_event.py`
- **Acceptance:** Existing event → `200` with fields & `notifications: []` (or populated once generated); missing event → `404 EVENT_NOT_FOUND`; requires `producer` or `admin` scope.
- **Out of scope:** Pagination of events list.
- **Verify:** `uv run pytest tests/integration/test_get_event.py`

- [x] **T-8: Transactional Outbox Relay Worker**
- **Implements:** `FR-4`, `NFR-2`
- **Depends on:** `T-6`, `ADR-003`
- **Goal:** Poll unpublished `outbox_events` with `FOR UPDATE SKIP LOCKED`, `XADD` to Redis Stream, mark `published_at`.
- **Files likely touched:** `src/notifyflow/events/outbox.py`, `src/notifyflow/workers/outbox_worker.py`, `docker-compose.yml`, `tests/integration/test_outbox_relay.py`
- **Acceptance:** Publishes unpublished rows to `events:ingest`; sets `published_at`; two concurrent relays never publish the same row twice; Redis failure records `attempts`/`last_error` and recovers once Redis returns.
- **Out of scope:** Event fan-out.
- **Verify:** `uv run pytest tests/integration/test_outbox_relay.py`

---

### M3: Rules, Preferences, Templates & Lifecycle

- [x] **T-9: Declarative YAML Notification Rules Engine**
- **Implements:** `FR-5`
- **Depends on:** `T-1`
- **Goal:** Load, strictly validate on startup, and evaluate YAML rules mapping `event_type` (+ optional exact payload equality) to `(channel, category, template_name)`.
- **Files likely touched:** `config/rules/default.yaml`, `src/notifyflow/notifications/rules.py`, `tests/unit/test_rules.py`
- **Acceptance:** `order.created` → email + push; `payment.failed` → email + SMS; `payment.completed` → email + SMS + webhook; unknown event → `[]`; invalid YAML or unknown channel raises startup error.
- **Out of scope:** Dynamic rule CRUD API, complex DSL/eval.
- **Verify:** `uv run pytest tests/unit/test_rules.py`

- [x] **T-10: User Preferences Service & `GET/PUT /users/{id}/preferences`**
- **Implements:** `FR-6`
- **Depends on:** `T-3`, `T-4`, **confirm `OQ-2`, `OQ-4`, `ADR-005`**
- **Goal:** Persist and evaluate per-user `(channel, category)` preferences with documented default policy.
- **Files likely touched:** `src/notifyflow/schemas/preferences.py`, `src/notifyflow/notifications/preferences.py`, `src/notifyflow/api/routes/preferences.py`, `src/notifyflow/main.py`, `tests/unit/test_preferences.py`, `tests/integration/test_preferences_api.py`
- **Acceptance:** `PUT` upserts idempotently; `GET` returns effective prefs; invalid channel → `422`; default policy honors `DEFAULT_PREFERENCE_MISSING_POLICY` and `OQ-4` rule.
- **Out of scope:** Quiet-hour timezones.
- **Verify:** `uv run pytest tests/unit/test_preferences.py tests/integration/test_preferences_api.py`

- [x] **T-11: Versioned Sandboxed Jinja2 Templates & Seeding**
- **Implements:** `FR-7`, `NFR-6`
- **Depends on:** `T-3`, **confirm `OQ-3`, `OQ-6`, `ADR-009`**
- **Goal:** Safe Jinja2 renderer (`SandboxedEnvironment`, `StrictUndefined`, autoescape) + idempotent `v1` template seeding + read-only `GET /templates`.
- **Files likely touched:** `src/notifyflow/templates/renderer.py`, `src/notifyflow/templates/seed.py`, `src/notifyflow/schemas/templates.py`, `src/notifyflow/api/routes/templates.py`, `tests/unit/test_template_renderer.py`, `tests/integration/test_templates_seed.py`
- **Acceptance:** Renders valid template; HTML escapes `<script>`; missing variable raises non-retryable `TemplateRenderError`; SSTI (`__class__.__mro__`) blocked; seeding is idempotent; `GET /templates` filters by `channel`/`name`.
- **Out of scope:** `POST/PUT /templates` CRUD (deferred to `T-35`).
- **Verify:** `uv run pytest tests/unit/test_template_renderer.py tests/integration/test_templates_seed.py`

- [x] **T-12: Notification Lifecycle State Machine**
- **Implements:** `FR-9`
- **Depends on:** `T-3`
- **Goal:** Centralize enum & transition guard for all 8 lifecycle states (`PENDING`, `QUEUED`, `SENDING`, `DELIVERED`, `FAILED`, `RETRYING`, `CANCELLED`, `DEAD_LETTER`).
- **Files likely touched:** `src/notifyflow/notifications/state_machine.py`, `tests/unit/test_state_machine.py`
- **Acceptance:** All legal transitions succeed; all illegal transitions (`DELIVERED → SENDING`, `CANCELLED → QUEUED`, `DELIVERED → RETRYING`, etc.) raise `InvalidStateTransitionError`.
- **Out of scope:** DB persistence, HTTP routes.
- **Verify:** `uv run pytest tests/unit/test_state_machine.py`

- [x] **T-13: Event Processor & Fan-Out (Idempotent)**
- **Implements:** `FR-5`, `FR-6`, `FR-7`, `FR-9`
- **Depends on:** `T-8`, `T-9`, `T-10`, `T-11`, `T-12`
- **Goal:** Convert an ingested event into pinned notification rows (or `CANCELLED` if suppressed by preference, or `PENDING` if `scheduled_for > now`) + outbox rows atomically.
- **Files likely touched:** `src/notifyflow/events/processor.py`, `tests/integration/test_event_processor.py`
- **Acceptance:** `order.created` creates 2 notifications linked to `event_id` with pinned `template_id`; reprocessing same `event_id` creates 0 duplicate notifications; unknown event type marks `PROCESSED` with 0 notifications; disabled pref records `CANCELLED (suppressed_by_preference)`.
- **Out of scope:** Calling external providers.
- **Verify:** `uv run pytest tests/integration/test_event_processor.py`

---

### M4: Independent Channel Workers & First End-to-End Delivery

- [x] **T-14: Redis Streams Consumer Base (`XREADGROUP`, `XAUTOCLAIM`, Graceful Shutdown)**
- **Implements:** `FR-11`, `NFR-3`
- **Depends on:** `T-2`, `ADR-002`
- **Goal:** Shared async worker loop handling group creation, claiming, PEL recovery, poison-pill DLQ, and `SIGTERM` shutdown.
- **Files likely touched:** `src/notifyflow/workers/base.py`, `src/notifyflow/workers/event_worker.py`, `docker-compose.yml`, `tests/integration/test_stream_consumer.py`
- **Acceptance:** Creates consumer group idempotently; delivers messages to handler; `XACK`s only after handler succeeds; reclaims idle PEL entries via `XAUTOCLAIM`; handles `SIGTERM` cleanly.
- **Out of scope:** Channel providers.
- **Verify:** `uv run pytest tests/integration/test_stream_consumer.py`

- [x] **T-15: Provider Protocols & Mock Providers (`email`, `sms`, `push`)**
- **Implements:** `FR-12`
- **Depends on:** `T-1`, `ADR-007`
- **Goal:** Clean typed `Protocol` interfaces, `DeliveryRequest`/`DeliveryResult` dataclasses, and fault-injectable mock adapters.
- **Files likely touched:** `src/notifyflow/providers/base.py`, `src/notifyflow/providers/sms.py`, `src/notifyflow/providers/push.py`, `src/notifyflow/providers/email.py` (mock class), `tests/unit/test_mock_providers.py`
- **Acceptance:** Mock providers support configured success, `500`, `429 + Retry-After`, timeout, and permanent `400` responses; zero coupling to worker loop.
- **Out of scope:** SMTP, HTTP webhooks, failover circuit breaker.
- **Verify:** `uv run pytest tests/unit/test_mock_providers.py`

- [x] **T-16: `SmtpEmailProvider` (Mailpit Integration)**
- **Implements:** `FR-12`
- **Depends on:** `T-2`, `T-15`
- **Goal:** Async SMTP delivery to Mailpit (or configurable SMTP server) using rendered subject/body.
- **Files likely touched:** `src/notifyflow/providers/email.py`, `pyproject.toml` (only if `aiosmtplib` approved — confirm with owner first!), `tests/integration/test_smtp_provider.py`
- **Acceptance:** Sends email to Mailpit; message appears in Mailpit HTTP API (`:8025/api/v1/messages`) with correct recipient, subject, and body; connection refused returns retryable `DeliveryResult`.
- **Out of scope:** Real external email APIs, attachments.
- **Verify:** `uv run pytest tests/integration/test_smtp_provider.py`

- [x] **T-17: Generic Delivery Worker (`email`, `sms`, `push`) & Compose Services**
- **Implements:** `FR-9`, `FR-11`, `FR-12`
- **Depends on:** `T-13`, `T-14`, `T-15`, `T-16`
- **Goal:** First full vertical slice! Event → Outbox → Event Processor → Email/SMS/Push Workers → Mailpit / mocks → `delivery_attempts` + `DELIVERED`.
- **Files likely touched:** `src/notifyflow/workers/delivery_worker.py`, `docker-compose.yml`, `tests/integration/test_e2e_email_sms_push.py`
- **Acceptance:** `POST /events (order.created)` delivers real email to Mailpit and push via mock; DB records `DELIVERED` and `delivery_attempts` row; re-delivering an already `DELIVERED` message is a no-op + `XACK`; `CANCELLED` notification is skipped; missing template variable fails non-retryably.
- **Out of scope:** Backoff retries & rate limiter (`M5`), HTTP webhooks (`M6`).
- **Verify:** `uv run pytest tests/integration/test_e2e_email_sms_push.py`

- [x] **T-18: Notification APIs (`GET`, `POST /retry`, `POST /cancel`)**
- **Implements:** `FR-10`
- **Depends on:** `T-12`, `T-17`
- **Goal:** Inspect notification + ordered attempts, admin retry from `DEAD_LETTER`, cancel from `PENDING`/`QUEUED`/`RETRYING`.
- **Files likely touched:** `src/notifyflow/schemas/notifications.py`, `src/notifyflow/notifications/service.py`, `src/notifyflow/api/routes/notifications.py`, `src/notifyflow/main.py`, `tests/integration/test_notifications_api.py`
- **Acceptance:** `GET` returns notification + ordered `delivery_attempts`; `POST /retry` requires `admin` scope, only works on `DEAD_LETTER` (`409` otherwise), preserves monotonic `attempt_number`; `POST /cancel` works on `PENDING`/`QUEUED`/`RETRYING` (`409` on `DELIVERED`/`DEAD_LETTER`).
- **Out of scope:** Bulk retry/cancel.
- **Verify:** `uv run pytest tests/integration/test_notifications_api.py`

---

### M5: Reliability Core — Retries, DLQ & Rate Limiting

- [x] **T-19: Retry Engine, Backoff/Jitter, `Retry-After` & HTTP Classifier**
- **Implements:** `FR-14`
- **Depends on:** `T-1`, `ADR-006`
- **Goal:** Pure, thoroughly tested retry scheduling and status classification module matching `RELIABILITY_AND_FAILURE_MODES.md` §4.
- **Files likely touched:** `src/notifyflow/reliability/retry.py`, `tests/unit/test_retry.py`
- **Acceptance:** Exact matrix covered (`200–299`, `408`, `429`, `500/502/503/504`, `400/401/403/404/410/422`, `3xx`, timeout, `TEMPLATE_RENDER_ERROR`, `SSRF_BLOCKED`); jitter bounds `[0, capped]`; `Retry-After` integer and HTTP-date parsing capped at `max_delay`.
- **Out of scope:** DB/Redis scheduling loop.
- **Verify:** `uv run pytest tests/unit/test_retry.py`

- [x] **T-20: Dead-Letter Queue (`notifications:dlq`) & Worker Retry/DLQ Integration**
- **Implements:** `FR-14`, `FR-15`
- **Depends on:** `T-17`, `T-19`
- **Goal:** Wire retry classifier + `next_retry_at` + DLQ emission into `delivery_worker.py` (non-blocking — no `asyncio.sleep`!).
- **Files likely touched:** `src/notifyflow/reliability/dlq.py`, `src/notifyflow/workers/delivery_worker.py`, `tests/integration/test_retries_and_dlq.py`
- **Acceptance:** Retryable error < max attempts → `RETRYING` + `next_retry_at`; exhausted or permanent error → `DEAD_LETTER` + `XADD notifications:dlq` + `delivery_attempts` persisted.
- **Out of scope:** Scheduler poller (`T-28`), admin list route (`T-30`).
- **Verify:** `uv run pytest tests/integration/test_retries_and_dlq.py`

- [x] **T-21: Redis Atomic Lua Rate Limiter (Per Provider & Per Destination)**
- **Implements:** `FR-17`
- **Depends on:** `T-2`, `ADR-010`
- **Goal:** Coordinated atomic Redis rate limiter shared across horizontally scaled workers.
- **Files likely touched:** `src/notifyflow/reliability/rate_limit.py`, `src/notifyflow/workers/delivery_worker.py`, `tests/integration/test_rate_limit.py`
- **Acceptance:** Enforces `rl:provider:{provider}` and `rl:webhook:{endpoint_id}` across concurrent workers; throttled messages defer via `RETRYING` + `next_retry_at` **without** incrementing `attempt_count` toward DLQ; Redis error logs `WARNING` and defers safely.
- **Out of scope:** Inbound API rate limiting (separate concern).
- **Verify:** `uv run pytest tests/integration/test_rate_limit.py`

- [x] **T-22: Webhook Endpoint CRUD & Secret Encryption at Rest (`Fernet`)**
- **Implements:** `FR-16`, `NFR-6`
- **Depends on:** `T-3`, `T-4`, **confirm `OQ-7`, `ADR-008`**
- **Goal:** `GET /webhooks`, `POST /webhooks` (secret returned once), `DELETE /webhooks/{id}`; secrets encrypted via `Fernet`.
- **Files likely touched:** `src/notifyflow/core/ssrf.py`, `src/notifyflow/schemas/webhooks.py`, `src/notifyflow/api/routes/webhooks.py`, `src/notifyflow/main.py`, `tests/unit/test_ssrf.py`, `tests/integration/test_webhooks_api.py`
- **Acceptance:** `POST` returns `signing_secret` once; `GET` never exposes secret/ciphertext; SSRF URLs (`127.0.0.1`, `169.254.169.254`, `10.0.0.1`, `file://`, `http://` in prod) rejected with `422 SSRF_BLOCKED`; dev allow-list works only when `APP_ENV != production`.
- **Out of scope:** Outbound HTTP sending (`T-24`).
- **Verify:** `uv run pytest tests/unit/test_ssrf.py tests/integration/test_webhooks_api.py`

---

### M6: Webhooks Delivery, Local Sink & Provider Failover

- [x] **T-23: Webhook `HMAC-SHA256` Signing & Replay Verification Helper**
- **Implements:** `FR-16`, `NFR-6`
- **Depends on:** `T-1`, `ADR-008`
- **Goal:** Exact signature construction (`v1=<hex(HMAC-SHA256(secret, "{timestamp}.{raw_body}"))>`) + receiver verification helper.
- **Files likely touched:** `src/notifyflow/reliability/webhook_signing.py`, `tests/unit/test_webhook_signing.py`
- **Acceptance:** Deterministic test vector matches; modified body/timestamp fails verification; stale timestamp (>300s) rejected by verifier; constant-time compare used.
- **Out of scope:** HTTP transport.
- **Verify:** `uv run pytest tests/unit/test_webhook_signing.py`

- [x] **T-24: `HttpWebhookProvider` & Send-Time SSRF Re-Check**
- **Implements:** `FR-12`, `FR-16`, `NFR-6`
- **Depends on:** `T-15`, `T-22`, `T-23`
- **Goal:** Async `httpx` sender with timeouts, `follow_redirects=False`, send-time DNS/IP SSRF validation, signed headers, and `Idempotency-Key`.
- **Files likely touched:** `src/notifyflow/providers/webhook.py`, `src/notifyflow/events/processor.py` (fan-out to matching active `webhook_endpoints`), `tests/integration/test_webhook_provider.py`
- **Acceptance:** Sends all required headers (`X-Event-ID`, `X-Webhook-ID`, `X-Notification-ID`, `X-Timestamp`, `X-Signature`, `Idempotency-Key`); blocks `302` redirect to internal host; maps HTTP codes & timeouts via retry classifier.
- **Out of scope:** Failover across providers (webhooks go to merchant's URL).
- **Verify:** `uv run pytest tests/integration/test_webhook_provider.py`

- [x] **T-25: Dev `webhook-sink` Receiver & `worker-webhook` Compose Service**
- **Implements:** `FR-11`, `FR-16`, `NFR-9`
- **Depends on:** `T-24`
- **Goal:** Tiny controllable local webhook receiver returning configurable status (`200`, `429`, `500`, `503`, timeout, `302`) and verifying HMAC signatures!
- **Files likely touched:** `scripts/webhook_sink.py`, `docker-compose.yml`, `tests/integration/test_e2e_webhook.py`
- **Acceptance:** `POST /events` → `worker-webhook` → `webhook-sink` verifies `X-Signature` and logs received payload; flipping sink to `503` triggers retries → DLQ.
- **Out of scope:** Production deployment of sink (lives in `dev`/`test` Compose profile).
- **Verify:** `uv run pytest tests/integration/test_e2e_webhook.py`

- [x] **T-26: Notification Fan-Out Polish for `webhook` Rate Limits & Dual Preference Check**
- **Implements:** `FR-6`, `FR-17`
- **Depends on:** `T-21`, `T-25`, `ADR-005`
- **Goal:** Verify per-endpoint webhook rate limit and pre-send preference re-check inside `delivery_worker.py` (skipped cleanly for mandatory `security` category if `OQ-4` specifies).
- **Files likely touched:** `src/notifyflow/workers/delivery_worker.py`, `tests/integration/test_webhook_rl_and_prefs.py`
- **Acceptance:** Disabling user preference after scheduling/queueing cancels notification before send (`CANCELLED: suppressed_by_preference`); per-endpoint webhook rate limit honored across 2 worker instances.
- **Out of scope:** Failover.
- **Verify:** `uv run pytest tests/integration/test_webhook_rl_and_prefs.py`

- [x] **T-27: `[SHOULD]` Provider Failover & Passive Health Circuit Breaker**
- **Implements:** `FR-13`
- **Depends on:** `T-15`, `T-17`, `ADR-007`
- **Goal:** Primary/fallback provider selector tracking `HEALTHY`, `DEGRADED`, `UNHEALTHY` (open cooldown + `HALF_OPEN` probe).
- **Files likely touched:** `src/notifyflow/providers/failover.py`, `src/notifyflow/workers/delivery_worker.py`, `tests/unit/test_failover.py`, `tests/integration/test_provider_failover.py`
- **Acceptance:** 5 consecutive retryable failures open primary circuit → routes to fallback provider; permanent `400`/`404` does NOT trip health; after cooldown, 1 probe request closes circuit on success.
- **Out of scope:** Active background ping probes.
- **Verify:** `uv run pytest tests/unit/test_failover.py tests/integration/test_provider_failover.py`

---

### M7: Scheduling, Observability & Admin APIs

- [x] **T-28: `[SHOULD]` Durable Scheduler Worker (`PENDING` & `RETRYING`)**
- **Implements:** `FR-14`, `FR-19`
- **Depends on:** `T-13`, `T-20`, `ADR-012`
- **Goal:** Single unified `FOR UPDATE SKIP LOCKED` poller promoting due `PENDING` (`scheduled_at <= now()`) and `RETRYING` (`next_retry_at <= now()`) rows into `QUEUED` + `outbox_events`.
- **Files likely touched:** `src/notifyflow/notifications/scheduler.py`, `src/notifyflow/workers/scheduler_worker.py`, `docker-compose.yml`, `tests/integration/test_scheduler.py`
- **Acceptance:** Scheduled event waits in `PENDING` until due, then delivers; retryable failure automatically re-enqueues after backoff; cancelling before due time prevents delivery; 2 concurrent schedulers never double-enqueue.
- **Out of scope:** Recurring cron campaigns.
- **Verify:** `uv run pytest tests/integration/test_scheduler.py`

- [x] **T-29: Structured JSON Logging with Correlation IDs & Secret Redaction**
- **Implements:** `FR-21`, `NFR-6`
- **Depends on:** `T-1`
- **Goal:** Single-line JSON logger binding `request_id`, `event_id`, `notification_id`, `channel`, `provider`, `attempt`, `latency_ms` via `contextvars` with header/secret redaction.
- **Files likely touched:** `src/notifyflow/observability/logging.py`, `src/notifyflow/main.py`, `src/notifyflow/workers/base.py`, `tests/unit/test_logging.py`
- **Acceptance:** Every API/worker log parses as valid JSON; contains correlation IDs; `x-api-key`, `authorization`, `signing_secret` are redacted.
- **Out of scope:** Log aggregation backend (Loki/ELK).
- **Verify:** `uv run pytest tests/unit/test_logging.py`

- [x] **T-30a: Prometheus `/metrics` & 4 `/admin/*` Inspection APIs** + **T-30b: Prometheus & Grafana Compose Provisioning**
- **Implements:** `FR-20`, `FR-22`, `FR-23`
- **Depends on:** `T-17`, `T-20`, `T-27`
- **Goal:** Expose `/metrics` and all 4 admin inspection endpoints (`/admin/queues`, `/admin/workers`, `/admin/failed-deliveries`, `/admin/providers`), plus Compose monitoring profile. *(If diff exceeds ~6 files, split into `T-30a` metrics+admin and `T-30b` Prometheus/Grafana provisioning.)*
- **Files likely touched:** `src/notifyflow/observability/metrics.py`, `src/notifyflow/api/routes/admin.py`, `src/notifyflow/main.py`, `docker/prometheus/prometheus.yml`, `docker/grafana/dashboards/notifyflow.json`, `docker-compose.yml`, `tests/integration/test_admin_and_metrics.py`
- **Acceptance:** All metrics from `SPEC.md` `FR-22` exposed; all 4 `/admin/*` endpoints require `admin` scope (`403` for `producer`); Prometheus scrapes cleanly under `--profile monitoring`.
- **Out of scope:** Alertmanager paging rules.
- **Verify:** `uv run pytest tests/integration/test_admin_and_metrics.py`

- [x] **T-31: `[SHOULD]` OpenTelemetry / W3C `traceparent` Distributed Tracing**
- **Implements:** `FR-23`
- **Depends on:** `T-8`, `T-14`, `T-29`
- **Goal:** Optional W3C `traceparent` propagation from `POST /events` → `outbox_events` → Redis Streams → channel worker → provider attempt.
- **Files likely touched:** `src/notifyflow/observability/tracing.py`, `src/notifyflow/events/outbox.py`, `src/notifyflow/workers/base.py`, `tests/unit/test_tracing.py`
- **Acceptance:** Works with zero overhead when `OTEL_ENABLED=false`; preserves `traceparent` across outbox & stream boundaries when enabled.
- **Out of scope:** Paid tracing SaaS vendors.
- **Verify:** `uv run pytest tests/unit/test_tracing.py`

---

### M8: Signature Failure Proofs, Audit & Hardening

#### T-32: Failure & Chaos Test Suite (Signature Scenarios A & B + Crash Recovery)
- **Implements:** `FR-1`, `FR-2`, `FR-4`, `FR-10`, `FR-11`, `FR-13`, `FR-14`, `FR-15`, `FR-16`, `FR-17`, `NFR-2`, `NFR-3`, `NFR-4`
- **Depends on:** `T-25`, `T-28`, `T-30`
- **Goal:** Codify every scenario in `TESTING_AND_LOAD.md` §4 as automated tests.
- **Files likely touched:** `tests/failure/test_channel_isolation_dlq.py`, `tests/failure/test_duplicate_events.py`, `tests/failure/test_redis_outage_and_recovery.py`, `tests/failure/test_worker_crash_xautoclaim.py`, `tests/failure/test_rate_limit_and_retry_after.py`
- **Acceptance:** Scenario A (email ✓, SMS ✓, webhook `503` → DLQ → admin retry → `DELIVERED`) passes; Scenario B (dup vs conflict vs distinct identical) passes; Redis outage, `XAUTOCLAIM`, `429 Retry-After`, internal rate limit, SSRF redirect block all pass.
- **Out of scope:** Load tests (`T-34`).
- **Verify:** `uv run pytest tests/failure`

#### T-33: Requirements Audit, Security Pass & Demo Script
- **Implements:** `NFR-6`, `NFR-10`
- **Depends on:** `T-32`
- **Goal:** Fresh-session audit against `SPEC.md`, secret/dependency check, verify every `FR`/`NFR` traces to code + test, add runnable demo script (`scripts/demo.py` or `curl` playbook).
- **Files likely touched:** `scripts/demo.sh` (or `.py`), `README.md`, `docs/PLAN.md`, `docs/PROGRESS.md`
- **Acceptance:** Zero unaddressed Must gaps; zero secrets in git history; fresh clone + `docker compose up --build` runs cleanly.
- **Out of scope:** New features.
- **Verify:** Run traceability audit prompt (`docs/PROMPTS.md` §7) + full `pytest` + `ruff` + `mypy`.

---

### M9: Load Testing & Stretch Goals (`SHOULD` / `COULD`)

- [ ] **T-34** `[SHOULD]` **Load-Testing Harness & Scaling Benchmark (`1`, `2`, `4`, `8`, `16` workers)** — Implement `scripts/loadtest/`, execute `10k` and `100k` runs (document `1M` plan per `OQ-9`), record bottleneck table in `docs/TESTING_AND_LOAD.md`.
- [ ] **T-35** `[COULD]` **Template CRUD API (`POST /templates`, `PUT /templates/{id}`)** — Immutable version bump on update, Jinja2 syntax validation (`FR-8`).
- [ ] **T-36** `[COULD]` **Webhook Secret Rotation** — Dual-signing grace window (`X-Signature: v1=..., v1=...`) for zero-downtime merchant secret rotation.
- [ ] **T-37** `[COULD]` **Real External Sandbox Provider Adapter** — Behind existing `EmailProvider` / `SmsProvider` protocol (no worker edits).
- [ ] **T-38** `[COULD]` **Lightweight Admin Status View** — Plain HTML/JS read-only dashboard over `/admin/*` (no SPA framework).

---

## Traceability Matrix (`SPEC.md` ↔ `PLAN.md` ↔ Code ↔ Tests)

> Update Code, Tests, and Status as each `T-x` is completed!

| Req ID | Summary | Task(s) | Code (Target) | Tests (Target) | Status |
|---|---|---|---|---|---|
| `FR-1` | `POST /events` async `202` + validation | `T-3`, `T-5`, `T-6` | `db/models.py` (`events`), `schemas/events.py`, `api/routes/events.py`, `events/service.py` | `test_migrations.py`, `test_event_schemas.py`, `test_post_events.py` | ✅ Implemented (`T-6`) |
| `FR-2` | Event-level idempotency & conflict | `T-5`, `T-6`, `T-32` | `reliability/idempotency.py`, `events/service.py` | `test_event_schemas.py`, `test_post_events.py`, `test_duplicate_events.py` | 🔄 Implemented (`T-6`; chaos suite in `T-32`) |
| `FR-3` | `GET /events/{id}` inspection | `T-7` | `api/routes/events.py`, `events/service.py`, `schemas/events.py` | `test_get_event.py` | ✅ Implemented (`T-7`) |
| `FR-4` | Transactional outbox relay | `T-3`, `T-6`, `T-8`, `T-32` | `db/models.py` (`outbox_events`), `events/service.py`, `events/outbox.py`, `workers/outbox_worker.py` | `test_migrations.py`, `test_post_events.py`, `test_outbox_relay.py`, `test_redis_outage_and_recovery.py` | ✅ Implemented (`T-8`; chaos suite in `T-32`) |
| `FR-5` | Configurable YAML rule engine | `T-9`, `T-13` | `config/rules/default.yaml`, `notifications/rules.py`, `events/processor.py` | `test_rules.py`, `test_event_processor.py` | ✅ Implemented (`T-9`, `T-13`) |
| `FR-6` | User preferences API & evaluation | `T-10`, `T-13`, `T-26` | `schemas/preferences.py`, `notifications/preferences.py`, `api/routes/preferences.py`, `events/processor.py`, `workers/delivery_worker.py` | `test_preferences.py`, `test_preferences_api.py`, `test_event_processor.py`, `test_webhook_rl_and_prefs.py` | ✅ Implemented (`T-26`) |
| `FR-7` | Versioned sandboxed templates | `T-11`, `T-13` | `db/models.py` (`templates`), `templates/renderer.py`, `templates/seed.py`, `api/routes/templates.py`, `events/processor.py` | `test_migrations.py`, `test_template_renderer.py`, `test_templates_seed.py`, `test_event_processor.py` | ✅ Implemented (`T-11`, `T-13`) |
| `FR-8` | Template CRUD API *(Could)* | `T-35` | `api/routes/templates.py` | `test_templates_api.py` | ⏳ Deferred |
| `FR-9` | Notification lifecycle state machine | `T-3`, `T-12`, `T-13`, `T-17` | `db/models.py` (`notifications`, `delivery_attempts`), `notifications/state_machine.py`, `events/processor.py`, `workers/delivery_worker.py` | `test_migrations.py`, `test_state_machine.py`, `test_event_processor.py`, `test_e2e_email_sms_push.py` | ✅ Implemented (`T-17`) |
| `FR-10` | Notification GET / retry / cancel APIs | `T-18`, `T-32` | `schemas/notifications.py`, `api/routes/notifications.py`, `notifications/service.py` | `test_notifications_api.py` | ✅ Implemented (`T-18`; chaos suite in `T-32`) |
| `FR-11` | Independent Redis Streams workers | `T-14`, `T-17`, `T-25`, `T-32` | `workers/base.py`, `workers/event_worker.py`, `workers/delivery_worker.py` | `test_stream_consumer.py`, `test_e2e_email_sms_push.py`, `test_e2e_webhook.py`, `test_worker_crash_xautoclaim.py` | ✅ All 4 channel workers done (`T-25`; chaos in `T-32`) |
| `FR-12` | Provider protocols & adapters | `T-15`, `T-16`, `T-17`, `T-24` | `providers/{base,email,sms,push,webhook}.py` | `test_mock_providers.py`, `test_smtp_provider.py`, `test_webhook_provider.py` | ✅ Implemented (`T-24`) |
| `FR-13` | Provider failover *(Should)* | `T-27`, `T-32` | `providers/failover.py`, `workers/delivery_worker.py` | `test_failover.py`, `test_provider_failover.py` | ✅ Implemented (`T-27`; chaos in `T-32`) |
| `FR-14` | Retry backoff, jitter, `Retry-After` | `T-19`, `T-20`, `T-28`, `T-32` | `reliability/retry.py`, `workers/delivery_worker.py`, `notifications/scheduler.py`, `workers/scheduler_worker.py` | `test_retry.py`, `test_retries_and_dlq.py`, `test_scheduler.py` | ✅ Implemented (`T-28`; chaos in `T-32`) |
| `FR-15` | Dead-letter queue & replay | `T-20`, `T-30`, `T-32` | `reliability/dlq.py`, `workers/delivery_worker.py`, `api/routes/admin.py` | `test_retries_and_dlq.py`, `test_channel_isolation_dlq.py` | 🔄 DLQ emit done (`T-20`; admin list in `T-30`) |
| `FR-16` | Webhooks CRUD, HMAC, SSRF, encrypt | `T-22`, `T-23`, `T-24`, `T-25` | `db/models.py` (`webhook_endpoints`), `core/ssrf.py`, `core/security.py`, `api/routes/webhooks.py`, `reliability/webhook_signing.py`, `providers/webhook.py`, `workers/delivery_worker.py`, `scripts/webhook_sink.py` | `test_migrations.py`, `test_ssrf.py`, `test_webhooks_api.py`, `test_webhook_signing.py`, `test_webhook_provider.py`, `test_e2e_webhook.py` | ✅ Implemented (`T-25`) |
| `FR-17` | Per-provider/destination rate limiting | `T-21`, `T-26`, `T-32` | `reliability/rate_limit.py`, `workers/delivery_worker.py` | `test_rate_limit.py`, `test_webhook_rl_and_prefs.py`, `test_rate_limit_and_retry_after.py` | ✅ Implemented (`T-26`; chaos in `T-32`) |
| `FR-18` | API-key auth & RBAC scopes | `T-4` | `db/models.py` (`api_keys`), `core/security.py`, `api/deps.py`, `scripts/create_api_key.py` | `test_migrations.py`, `test_security.py`, `test_auth.py` | ✅ Implemented (`T-4`) |
| `FR-19` | Scheduled notifications *(Should)* | `T-28` | `notifications/scheduler.py`, `workers/scheduler_worker.py` | `test_scheduler.py` | ✅ Implemented (`T-28`) |
| `FR-20` | Admin inspection APIs | `T-30a` | `api/routes/admin.py`, `notifications/admin.py`, `schemas/admin.py` | `test_admin_and_metrics.py` | ✅ Implemented (`T-30a`) |
| `FR-21` | Structured JSON logging | `T-29` | `observability/logging.py`, `main.py`, `workers/*.py` | `test_logging.py` | ✅ Implemented (`T-29`) |
| `FR-22` | Prometheus `/metrics` | `T-30a`, `T-30b` | `observability/metrics.py`, `main.py`, `events/service.py`, `docker/prometheus/prometheus.yml` | `test_admin_and_metrics.py`, `test_monitoring_config.py` | ✅ Implemented (`T-30a`, `T-30b`) |
| `FR-23` | Grafana + OpenTelemetry *(Should)* | `T-30b`, `T-31` | `observability/tracing.py`, `docker/grafana/` | `test_monitoring_config.py`, `test_tracing.py` | ✅ Implemented (`T-30b`, `T-31`) |
| `NFR-1` | `POST /events` p95 < 50 ms | `T-6`, `T-34` | `api/routes/events.py` | `scripts/loadtest/` | ⏳ Pending |
| `NFR-2` | Outbox durability across Redis outage | `T-6`, `T-8`, `T-32` | `events/service.py`, `events/outbox.py` | `test_post_events.py`, `test_outbox_relay.py`, `test_redis_outage_and_recovery.py` | 🔄 Implemented (`T-8`; chaos suite in `T-32`) |
| `NFR-3` | Honest at-least-once + idempotency | `T-14`, `T-32` | `ADR-004`, `workers/base.py`, `RELIABILITY_AND_FAILURE_MODES.md` | `test_stream_consumer.py`, `test_worker_crash_xautoclaim.py` | 🔄 Partial (`T-14` PEL/`XAUTOCLAIM` verified) |
| `NFR-4` | Channel fault isolation | `T-17`, `T-32` | `workers/delivery_worker.py` | `test_e2e_email_sms_push.py`, `test_channel_isolation_dlq.py` | 🔄 Partial (`T-17`; chaos Scenario A in `T-32`) |
| `NFR-5` | UTC ISO-8601 timestamps everywhere | `T-1`, `T-5` | `core/clock.py`, `schemas/events.py` | `test_health_and_errors.py`, `test_event_schemas.py` | ✅ Implemented (`T-1`, `T-5`) |
| `NFR-6` | Security posture (keys, SSRF, SSTI) | `T-4`, `T-11`, `T-22`, `T-23`, `T-33` | `core/security.py`, `core/ssrf.py`, `reliability/webhook_signing.py`, `templates/renderer.py` | `test_security.py`, `test_auth.py`, `test_ssrf.py`, `test_webhooks_api.py`, `test_webhook_signing.py`, `test_template_renderer.py` | 🔄 Partial (`T-4`, `T-11`, `T-22`, `T-23` done) |
| `NFR-7` | Horizontal scaling & benchmark | `T-17`, `T-25`, `T-34` | `docker-compose.yml`, `scripts/loadtest/` | `TESTING_AND_LOAD.md` table | ⏳ Pending |
| `NFR-8` | Fast unit / real integration suites | `T-1`, `T-2`, `T-32` | `tests/` | `tests/unit/`, `tests/integration/test_ready.py` | 🔄 Partial (`T-1`, `T-2` done) |
| `NFR-9` | Single-command Docker Compose | `T-2`, `T-17`, `T-25`, `T-30` | `docker-compose.yml`, `Dockerfile` | `test_ready.py`, manual Compose + `curl.exe` smoke check | 🔄 Partial (`T-2` stack healthy) |
| `NFR-10` | `ruff` + `mypy` + `pytest` CI | `T-1`, `T-33` | `.github/workflows/ci.yml`, `pyproject.toml` | `tests/unit/test_health_and_errors.py`, GitHub Actions CI | 🔄 Implemented (`T-1` done; CI run pending push) |
