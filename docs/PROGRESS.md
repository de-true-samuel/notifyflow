# PROGRESS — Session Handoff Log

> Read this first at the start of every session. Update it at the end of every session (per `directing-an-ai-coding-agent.md` §11.2). Keep it concise and factual.

## Last Updated
2026-12-21

## Done
- **M0 (Discovery, Spec, Architecture, Planning, Scaffold):**
  - Repository scaffold, full docs suite, 12 ADRs, `docs/TECH_STACK_AND_SETUP.md`, initial commit pushed (`810bcf8`).
- **Owner Decisions Confirmed (2026-12-21):**
  - Flipped **`ADR-001`**, **`ADR-002`**, **`ADR-003`**, and **`ADR-011`** to `Accepted` (in ADR files and `docs/decisions/README.md`).
  - Resolved **`OQ-1`–`OQ-9`** in `docs/SPEC.md` §8 (`OQ-1`: Python `3.12`; `OQ-3`: `payload.recipient.*` first, no `recipients` table in `T-3`; `OQ-8`: single-tenant RBAC; `OQ-10` deferred post-MVP).
- **T-1 (Project Tooling, FastAPI App Factory & `GET /health`):**
  - Branch: `feat/t-1-tooling-health`.
  - Installed CPython `3.12.14` via `uv`, created `.python-version`, `pyproject.toml`, `uv.lock` (deps: `fastapi`, `uvicorn[standard]`, `pydantic-settings`; dev: `httpx2`, `mypy`, `pytest`, `ruff`).
  - Implemented `src/notifyflow/{__init__,main}.py`, `core/{config,clock,ids,errors}.py` (stdlib monotonic Crockford Base32 ULID — no `python-ulid`), `schemas/errors.py`, `api/routes/health.py`, and `.github/workflows/ci.yml`.
  - Wrote failing unit tests first (TDD) in `tests/unit/test_health_and_errors.py`, then implemented to green: `14 passed`, `ruff check`, `ruff format --check`, `mypy src tests` (strict on `src/`), CI YAML parse all pass.

- **T-2 (Docker Compose Stack & `GET /ready` — complete):**
  - Merged `feat/t-1-tooling-health` into `main` (fast-forward) and pushed `origin/main` (`98345ec`); branched `feat/t-2-docker-ready`.
  - Added deps: `sqlalchemy[asyncio] 2.1.10`, `asyncpg 0.32.0`, `redis 8.2.1` (and transitive `greenlet 3.5.6`); dev: `pytest-asyncio 1.5.0`.
  - Created `.env` from `.env.example` with generated `ADMIN_API_KEY_BOOTSTRAP` (verified gitignored via `git check-ignore -v .env`).
  - Implemented `core/config.py` (DB/Redis/timeout settings), `db/{base,session,redis}.py`, layer-pure `GET /ready` in `api/routes/health.py` (AST test verifies no `sqlalchemy`/`redis`/`asyncpg` imports), `main.py` lifespan resource management, `Dockerfile`, `.dockerignore`, and `docker-compose.yml`.
  - Verified: `19 passed` unit tests, `2 passed` real-PG/Redis integration tests, `ruff check`, `ruff format --check`, `mypy src tests` (19 files), `docker compose config`, `docker compose build api`, `docker compose up -d --wait` (all 4 containers healthy: `postgres`, `redis`, `mailpit`, `api`), `/health` (`200`), `/ready` (`200` up, `503` with Redis stopped, `200` after Redis restart).

- **T-3 (Initial SQLAlchemy Models & Alembic Migration 001 — complete):**
  - Merged `feat/t-2-docker-ready` into `main` (fast-forward) and pushed `origin/main` (`9afb567`); branched `feat/t-3-initial-schema`.
  - Added dep: `alembic 1.20.1` (`mako 1.4.3`, `markupsafe 3.0.4`).
  - Added `alembic.ini`, `alembic/env.py` (async runner using `Settings().database_url`), `alembic/script.py.mako`, `alembic/versions/001_initial_schema.py`, `src/notifyflow/db/models.py` (all 8 core tables, FKs, unique constraints, CHECK constraints incl. webhook endpoint required on `channel='webhook'`, and 3 partial indexes).
  - Configured `--import-mode=importlib` in `pyproject.toml` so `uv run pytest` collects identically named test files across `tests/unit/` and `tests/integration/`.
  - Verified: `alembic upgrade head -> downgrade base -> upgrade head`, `alembic check` (`No new upgrade operations detected.`), `uv run pytest` (`24 passed`), `ruff check`, `ruff format --check`, `mypy src tests` (21 files).

- **T-4 (API-Key Authentication & Scoped Authorization — complete, closes Milestone `M1`!):**
  - Merged `feat/t-3-initial-schema` into `main` (fast-forward) and pushed `origin/main` (`4a6aadf`); branched `feat/t-4-api-key-auth`.
  - No new dependencies added (stdlib `hashlib`, `hmac`, `secrets`).
  - Implemented `src/notifyflow/core/security.py` (`nf_live_` key generation, SHA-256 hashing, `hmac.compare_digest`, header extraction preferring `X-API-Key` over Bearer, scope validation with `admin` override, `authenticate_api_key`, `create_api_key_record`), `src/notifyflow/api/deps.py` (`get_db_session`, `get_authenticated_key`, `require_scopes`), and `scripts/create_api_key.py`.
  - Wrote failing tests first (TDD) in `tests/unit/test_security.py` and `tests/integration/test_auth.py`, then implemented to green: `42 passed`, `ruff check`, `ruff format --check`, `mypy src tests scripts/create_api_key.py` (26 files).

- **T-5 (Event Schemas, Payload Size Guard & Canonical Hash — complete):**
  - Merged `feat/t-4-api-key-auth` into `main` (fast-forward) and pushed `origin/main` (`7b1445c`); branched `feat/t-5-event-schemas`.
  - No new dependencies added.
  - Implemented `src/notifyflow/schemas/events.py` (`EventCreate`, `EventAcceptedResponse`, `ensure_payload_size`) and `src/notifyflow/reliability/idempotency.py` (`compute_event_payload_hash`, `build_notification_idempotency_key`).
  - Verified: `67 passed in 23.68s`, `ruff check`, `ruff format --check`, `mypy src tests scripts/create_api_key.py` (30 files).

- **T-6 (`POST /events` with Idempotency & Atomic Outbox Write — complete):**
  - Merged `feat/t-5-event-schemas` into `main` (fast-forward) and pushed `origin/main` (`8fbe25a`); branched `feat/t-6-post-events`.
  - Flipped **`ADR-004`** (At-Least-Once Delivery & Multi-Layer Idempotency) to `Accepted` in `ADR-004` and `docs/decisions/README.md`.
  - Implemented `src/notifyflow/events/service.py` (`ingest_event` with race-safe `INSERT ... ON CONFLICT DO NOTHING`, atomic `outbox_events` insert, `hmac.compare_digest` payload hash conflict check), layer-pure `src/notifyflow/api/routes/events.py` (`POST /events`, `413` raw byte cap, `INVALID_TIMESTAMP` mapping, `202`/`200`/`409`), and mounted router in `src/notifyflow/main.py`.
  - Verified: `72 passed in 25.93s` (incl. 10× concurrent identical `event_id` and unreachable Redis returning `202`), `ruff check`, `ruff format --check`, `mypy src tests scripts/create_api_key.py` (34 files).

- **T-7 (`GET /events/{event_id}` Inspection Endpoint — complete):**
  - Merged `feat/t-6-post-events` into `main` (fast-forward) and pushed `origin/main` (`aa5dcdc`); branched `feat/t-7-get-event`.
  - No new dependencies added.
  - Added `EventNotificationSummary` and `EventDetailResponse` (`schemas/events.py`), `get_event` (`events/service.py` with `LEFT OUTER JOIN` on `templates`, ordered `created_at ASC, id ASC`), and `GET /events/{event_id}` (`api/routes/events.py`, requiring `producer` or `admin`).
  - Verified: `75 passed in 27.76s`, `ruff check`, `ruff format --check`, `mypy src tests scripts/create_api_key.py` (35 files).

- **T-8 (Transactional Outbox Relay Worker — complete, closes Milestone `M2`!):**
  - Merged `feat/t-7-get-event` into `main` (fast-forward) and pushed `origin/main` (`1d97c99`); branched `feat/t-8-outbox-relay`.
  - No new dependencies added.
  - Added outbox/stream config settings (`core/config.py`), `events/outbox.py` (`relay_outbox_batch` using `FOR UPDATE SKIP LOCKED`, `XADD` with `maxlen`/`approximate=True`, per-row failure tracking & recovery), `workers/outbox_worker.py` (graceful `SIGTERM`/`SIGINT` loop), and `worker-outbox` service in `docker-compose.yml`.
  - Verified: `78 passed` (incl. 20-row concurrent dual-relay & Redis-down recovery tests), `ruff check`, `ruff format --check` (70 files), `mypy src tests scripts/create_api_key.py` (39 files), `docker compose config --quiet`.

- **T-9 (Declarative YAML Notification Rules Engine — complete):**
  - Merged `feat/t-8-outbox-relay` into `main` (fast-forward) and pushed `origin/main` (`a5210ba`); branched `feat/t-9-rules-engine`.
  - Declared `pyyaml` explicitly in runtime deps and added `types-pyyaml 6.0.12.20261220` to `dev` deps.
  - Added `config/rules/default.yaml` (`order.created`, `payment.failed`, `payment.completed`, `reminder.scheduled`), `rules_config_path` in `core/config.py`, and `src/notifyflow/notifications/rules.py` (`NotificationRule`, `RuleEngine`, `RuleConfigError`).
  - Verified: `88 passed in 28.64s`, `ruff check`, `ruff format --check` (73 files), `mypy src tests scripts/create_api_key.py` (42 files).

- **T-10 (User Preferences Service & `GET/PUT /users/{id}/preferences` — complete):**
  - Merged `feat/t-9-rules-engine` into `main` (fast-forward) and pushed `origin/main` (`d6f9abc`); branched `feat/t-10-user-preferences`.
  - Flipped **`ADR-005`** (dual-check preference evaluation, mandatory `security`) to `Accepted`.
  - No new dependencies added.
  - Added `default_preference_missing_policy` (`core/config.py`), `schemas/preferences.py` (rejects `security + enabled=false` with `422`), `notifications/preferences.py` (policy matrix, idempotent PG upsert, `should_deliver_notification`), layer-pure `api/routes/preferences.py`, and mounted router in `main.py`.
  - Verified: `100 passed`, `ruff check`, `ruff format --check` (78 files), `mypy src tests scripts/create_api_key.py` (47 files).

- **T-11 (Versioned Sandboxed Jinja2 Templates & Seeding — complete):**
  - Merged `feat/t-10-user-preferences` into `main` (fast-forward) and pushed `origin/main` (`4c64e73`); branched `feat/t-11-templates`.
  - Flipped **`ADR-009`** (immutable versioned templates, seed-only in MVP, sandboxed Jinja2) to `Accepted`.
  - Added dep: `jinja2 3.1.6`.
  - Implemented `templates/renderer.py` (`SandboxedEnvironment`, `StrictUndefined`, HTML autoescape for `email`), `templates/seed.py` (7 default `v1` templates matching `config/rules/default.yaml`, idempotent `seed_default_templates`, `resolve_template`, `list_templates`), `schemas/templates.py`, layer-pure `api/routes/templates.py` (`GET /templates`, `admin` scope), and mounted router in `main.py`.
  - Verified: `109 passed in 31.26s`, `ruff check`, `ruff format --check` (85 files), `mypy src tests scripts/create_api_key.py` (54 files).

- **T-12 (Notification Lifecycle State Machine — complete):**
  - Merged `feat/t-11-templates` into `main` (fast-forward) and pushed `origin/main` (`d4c233d`); branched `feat/t-12-state-machine`.
  - No new dependencies added.
  - Added `src/notifyflow/notifications/state_machine.py` (`NotificationStatus`, `ALLOWED_TRANSITIONS`, `TERMINAL_STATES`, `CANCELLABLE_STATES`, `InvalidStateTransitionError`, `can_transition`, `transition_status`).
  - Verified: `112 passed` (exhaustive 64-pair matrix), `ruff check`, `ruff format --check` (87 files), `mypy src tests scripts/create_api_key.py` (56 files).

- **T-13 (Event Processor & Fan-Out — complete, closes Milestone `M3`!):**
  - Merged `feat/t-12-state-machine` into `main` (fast-forward) and pushed `origin/main` (`2930e02`); branched `feat/t-13-event-processor`.
  - No new dependencies added.
  - Implemented `src/notifyflow/events/processor.py` (`process_event` fanning events into pinned `notifications` + `outbox_events` atomically via `ON CONFLICT (idempotency_key) DO NOTHING`, preference suppression, missing recipient isolation, scheduled `PENDING` vs immediate `QUEUED`, webhook deferral to `T-24`).
  - Verified: `116 passed in 32.08s`, `ruff check`, `ruff format --check` (89 files), `mypy src tests scripts/create_api_key.py` (58 files).

- **T-14 (Redis Streams Consumer Base & Event Worker — complete):**
  - Merged `feat/t-13-event-processor` into `main` (fast-forward) and pushed `origin/main` (`a1a1869`); branched `feat/t-14-stream-consumer`.
  - No new dependencies added.
  - Added stream consumer settings (`core/config.py`), `workers/base.py` (`StreamConsumer` with idempotent `XGROUP CREATE ... MKSTREAM`, `XAUTOCLAIM`, `XREADGROUP`, `XACK` only after handler succeeds, poison-pill DLQ via `XPENDING`, `SIGTERM`/`SIGINT` shutdown), `workers/event_worker.py` (loads YAML rules, seeds default `v1` templates, handles `events:ingest`), `COPY config ./config` in `Dockerfile`, and `worker-events` in `docker-compose.yml`.
  - Verified: `120 passed in 34.37s`, `ruff check`, `ruff format --check` (92 files), `mypy src tests scripts/create_api_key.py` (61 files), `docker compose config --quiet`.

- **T-15 (Provider Protocols & Mock Providers — complete):**
  - Merged `feat/t-14-stream-consumer` into `main` (fast-forward) and pushed `origin/main` (`177b70f`); branched `feat/t-15-mock-providers`.
  - Flipped **`ADR-007`** (Provider Protocols, Mailpit SMTP & Passive Failover) to `Accepted`.
  - No new dependencies added.
  - Added `providers/base.py` (`DeliveryRequest`, `DeliveryResult`, runtime-checkable `Protocol`s, `MockChannelProvider` with fault modes + scripted sequences) and `MockEmailProvider`, `MockSmsProvider`, `MockPushProvider`.
  - Verified: `126 passed in 33.68s`, `ruff check`, `ruff format --check` (98 files), `mypy src tests scripts/create_api_key.py` (67 files).

- **T-16 (`SmtpEmailProvider` — Mailpit Integration — complete):**
  - Merged `feat/t-15-mock-providers` into `main` (fast-forward) and pushed `origin/main` (`b341e8f`); branched `feat/t-16-smtp-provider`.
  - Added dep: `aiosmtplib 5.1.3` (owner approved).
  - Added SMTP settings (`core/config.py`) and `SmtpEmailProvider` (`providers/email.py` — MIME plain+HTML, `X-Notification-ID`/`X-Event-ID`/`Idempotency-Key` headers, error classification into `DeliveryResult`).
  - Verified: real SMTP delivery visible in live Mailpit HTTP API (`:8025`), unreachable port returns retryable `DeliveryResult`, `128 passed`, `ruff check`, `ruff format --check` (99 files), `mypy src tests scripts/create_api_key.py` (68 files).

- **T-17 (Generic Delivery Worker & First E2E Vertical Slice — complete!):**
  - Merged `feat/t-16-smtp-provider` into `main` (fast-forward) and pushed `origin/main` (`6bf5654`); branched `feat/t-17-delivery-worker`.
  - No new dependencies added.
  - Implemented `src/notifyflow/workers/delivery_worker.py` (TX #1 claim/pref-check/`SENDING` → render/send outside DB lock → TX #2 `delivery_attempts` + final status; non-retryable `TEMPLATE_RENDER_ERROR` → `DEAD_LETTER`), added `email_provider_primary` (`core/config.py`), and added `worker-email`, `worker-sms`, `worker-push` services to `docker-compose.yml`.
  - Verified: full E2E `POST /events (order.created)` → outbox → `event_worker` → real Mailpit SMTP + `MockPushProvider` → `DELIVERED` + `delivery_attempts` (`130 passed in 37.31s`, `ruff check`, `ruff format --check` 101 files, `mypy` 70 files, `docker compose config --quiet`).

- **T-18 (Notification APIs — complete, closes Milestone `M4`!):**
  - Merged `feat/t-17-delivery-worker` into `main` (fast-forward) and pushed `origin/main` (`40cfe6e`); branched `feat/t-18-notifications-api`.
  - No new dependencies added.
  - Added `retry_max_attempts` (`core/config.py`), `schemas/notifications.py`, `notifications/service.py` (`get_notification`, `retry_notification` extending `max_attempts = attempt_count + retry_budget` + atomic `outbox_events` insert, `cancel_notification`), layer-pure `api/routes/notifications.py`, and mounted router in `main.py`.
  - Verified: `133 passed in 38.85s`, `ruff check`, `ruff format --check` (105 files), `mypy src tests scripts/create_api_key.py` (74 files).

- **T-19 (Retry Engine, Backoff/Jitter, `Retry-After` & HTTP Classifier — complete):**
  - Merged `feat/t-18-notifications-api` into `main` (fast-forward) and pushed `origin/main` (`29db6e3`); branched `feat/t-19-retry-engine`.
  - Flipped **`ADR-006`** (Non-blocking PostgreSQL retries, backoff/jitter/`Retry-After`, DLQ) to `Accepted`.
  - No new dependencies added.
  - Added retry settings (`core/config.py`) and `src/notifyflow/reliability/retry.py` (`classify_delivery_outcome`, `parse_retry_after`, `compute_retry_delay`).
  - Verified: `161 passed in 39.10s`, `ruff check`, `ruff format --check` (107 files), `mypy src tests scripts/create_api_key.py` (76 files).

- **T-20 (Dead-Letter Queue & Worker Retry/DLQ Integration — complete):**
  - Merged `feat/t-19-retry-engine` into `main` (fast-forward) and pushed `origin/main` (`a80355d`); branched `feat/t-20-retries-dlq`.
  - No new dependencies added.
  - Added `src/notifyflow/reliability/dlq.py` (`DLQ_STREAM`, best-effort post-TX `push_to_dlq`) and wired non-blocking `RETRYING` + `next_retry_at`, `Retry-After`, `DEAD_LETTER` + DLQ emission (incl. template failures), and `SENDING` reclaim recovery into `workers/delivery_worker.py`.
  - Verified: `164 passed` (incl. `429 Retry-After`, exhausted retries, permanent `400`, template error DLQ, and `SENDING` reclaim), `ruff check`, `ruff format --check` (109 files), `mypy src tests scripts/create_api_key.py` (78 files).

- **T-21 (Redis Atomic Lua Rate Limiter — complete):**
  - Merged `feat/t-20-retries-dlq` into `main` (fast-forward) and pushed `origin/main` (`237f740`); branched `feat/t-21-rate-limiter`.
  - Flipped **`ADR-010`** (Redis atomic Lua sliding-window limiter, fail-closed + defer without burning `attempt_count`) to `Accepted`.
  - No new dependencies added.
  - Added rate-limit settings (`core/config.py`), `src/notifyflow/reliability/rate_limit.py` (uses Redis `TIME` inside Lua), and wired provider + webhook destination checks into `workers/delivery_worker.py` (`_defer_for_rate_limit`).
  - Verified: `168 passed in 44.13s` (incl. 20-coroutine atomic burst allowing exactly 5, window expiry, Redis-down fail-closed warning, and deferred worker preserving `attempt_count == 0`), `ruff check`, `ruff format --check` (111 files), `mypy src tests scripts/create_api_key.py` (80 files).

- **T-22 (Webhook Endpoint CRUD, `Fernet` Encryption & SSRF Guard — complete, closes Milestone `M5`!):**
  - Merged `feat/t-21-rate-limiter` into `main` (fast-forward) and pushed `origin/main` (`57208de`); branched `feat/t-22-webhooks-crud`.
  - Flipped **`ADR-008`** (`HMAC-SHA256`, `Fernet`, dual-time SSRF validation, no redirects) to `Accepted`.
  - Added dep: `cryptography 51.0.1` (owner approved) and updated gitignored `.env` with a generated Fernet key (redacted).
  - Implemented `core/ssrf.py` (`validate_webhook_url`), Fernet helpers in `core/security.py` (`generate_webhook_secret`, `encrypt_secret`, `decrypt_secret`), `schemas/webhooks.py`, `notifications/webhooks.py` (soft-deactivate on `DELETE`), layer-pure `api/routes/webhooks.py` (`GET`/`POST`/`DELETE /webhooks`), and mounted router in `main.py`.
  - Verified: `184 passed in 49.31s`, `ruff check`, `ruff format --check` (117 files), `mypy src tests scripts/create_api_key.py` (86 files).

- **T-23 (Webhook `HMAC-SHA256` Signing & Replay Verification — complete):**
  - Merged `feat/t-22-webhooks-crud` into `main` (fast-forward) and pushed `origin/main` (`3c311b2`); branched `feat/t-23-webhook-signing`.
  - No new dependencies added.
  - Added `src/notifyflow/reliability/webhook_signing.py` (`sign_webhook_payload`, `verify_webhook_signature`, `v1=<hex>`, 300s replay window, constant-time `hmac.compare_digest`).
  - Verified: `187 passed in 45.81s`, `ruff check`, `ruff format --check` (119 files), `mypy src tests scripts/create_api_key.py` (88 files).

- **T-24 (`HttpWebhookProvider`, Send-Time SSRF Re-Check & Webhook Fan-Out — complete):**
  - Merged `feat/t-23-webhook-signing` into `main` (fast-forward) and pushed `origin/main` (`05d6ac5`); branched `feat/t-24-webhook-provider`.
  - Promoted `httpx2` from `dev` to runtime `dependencies` (already locked at `2.18.1`).
  - Implemented `src/notifyflow/providers/webhook.py` (`HttpWebhookProvider` with `asyncio.to_thread(validate_webhook_url)`, all 7 signed headers, `follow_redirects=False`, `Retry-After` parsing, status classification) and wired active scoped/global `webhook_endpoints` fan-out in `src/notifyflow/events/processor.py`.
  - Verified: `190 passed in 44.52s`, `ruff check`, `ruff format --check` (121 files), `mypy src tests scripts/create_api_key.py` (90 files).

- **T-25 (Dev `webhook-sink` Receiver & `worker-webhook` Compose Service — complete):**
  - Merged `feat/t-24-webhook-provider` into `main` (fast-forward) and pushed `origin/main` (`4fd3023`); branched `feat/t-25-webhook-sink`.
  - No new dependencies added.
  - Added `scripts/webhook_sink.py` (controllable FastAPI receiver on `:8090` with `POST /webhook`, `POST /admin/mode`, `GET`/`DELETE /admin/received`, `GET /health`, and HMAC verification via `verify_webhook_signature`).
  - Wired `--channel webhook` in `src/notifyflow/workers/delivery_worker.py` (loads `WebhookEndpoint` in TX 1, cancels inactive endpoints as `webhook_endpoint_inactive`, serializes canonical JSON envelope skipping Jinja2, decrypts `secret_ciphertext` strictly in memory via `decrypt_secret`, applies per-endpoint `rate_limit_per_min`, uses `HttpWebhookProvider`).
  - Added `worker-webhook` and `webhook-sink` (`profiles: ["dev", "test"]`, mounting `./scripts:/app/scripts:ro`) to `docker-compose.yml`.
  - Verified: `193 passed in 47.09s` (full suite incl. real in-process `uvicorn` E2E webhook `200`, `503` → retry → `DEAD_LETTER` + DLQ, and deactivated-endpoint cancel tests), `docker compose --profile dev config -q`, `ruff check .`, `ruff format --check .` (123 files), `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py` (92 files).

- **T-26 (Webhook Rate Limits & Dual Preference Check — complete):**
  - Merged `feat/t-25-webhook-sink` into `main` (fast-forward) and pushed `origin/main` (`ea49d75`); branched `feat/t-26-webhook-rl-prefs`.
  - No new dependencies added.
  - Moved Redis rate-limit check in `src/notifyflow/workers/delivery_worker.py` **before** `decrypt_secret` / template rendering so throttled deliveries never decrypt secrets or burn CPU/attempts.
  - Added `tests/integration/test_webhook_rl_and_prefs.py` verifying post-fan-out preference disable cancels cleanly (`CANCELLED: suppressed_by_preference`), mandatory `security` bypasses a disabled DB row, per-endpoint `rate_limit_per_min` is enforced across 2 concurrent worker connections (2 delivered, 3 deferred with `attempt_count == 0`, `decrypt_calls == 2`), and separate endpoints have isolated buckets.
  - Verified: `196 passed in 49.02s`, `ruff check .`, `ruff format --check .` (124 files), `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py` (93 files).

- **T-27 (`[SHOULD]` Provider Failover & Passive Health Circuit Breaker — complete, closes Milestone `M6`!):**
  - Merged `feat/t-26-webhook-rl-prefs` into `main` (fast-forward) and pushed `origin/main` (`9cdfcd1`); branched `feat/t-27-provider-failover`.
  - No new dependencies added.
  - Implemented `src/notifyflow/providers/failover.py` (`ProviderHealthState`, `CircuitBreaker` tracking `HEALTHY` → `DEGRADED` → `UNHEALTHY` → single-probe `HALF_OPEN` with injectable monotonic clock and ignoring permanent failures; `FailoverProvider` conforming to `ChannelProvider`).
  - Added `email_provider_fallback` (default `"none"`), `circuit_breaker_failure_threshold` (`5`), and `circuit_breaker_cooldown_seconds` (`30.0`) to `core/config.py` and `.env.example`, and wired `FailoverProvider` into `build_default_provider("email", settings)` in `workers/delivery_worker.py`.
  - Verified: `202 passed` (full unit + integration suite across `test_failover.py` & `test_provider_failover.py`), `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py`.

- **T-28 (`[SHOULD]` Durable Scheduler Worker — complete!):**
  - Merged `feat/t-27-provider-failover` into `main` (fast-forward) and pushed `origin/main` (`e923089`); branched `feat/t-28-scheduler-worker`.
  - Flipped **`ADR-012`** (PostgreSQL-backed `FOR UPDATE SKIP LOCKED` scheduler) to `Accepted` — **all 12/12 ADRs are now `Accepted`!**
  - No new dependencies added.
  - Added `scheduler_poll_interval_seconds` (`1.0`) and `scheduler_batch_size` (`100`) to `core/config.py`, implemented `src/notifyflow/notifications/scheduler.py` (`promote_due_notifications` promoting due `PENDING` and `RETRYING` rows to `QUEUED` + atomic `outbox_events` insert, preserving `scheduled_at` and clearing `next_retry_at`), `src/notifyflow/workers/scheduler_worker.py`, and `worker-scheduler` in `docker-compose.yml`.
  - Verified: `205 passed` (incl. `test_scheduler.py` concurrent 20-row `SKIP LOCKED`, future/cancelled exclusion, and `RETRYING` → scheduler → outbox → `DELIVERED`), `docker compose --profile dev config -q`, `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py`.

- **T-29 (Structured JSON Logging with Correlation IDs & Secret Redaction — complete!):**
  - Merged `feat/t-28-scheduler-worker` into `main` (fast-forward) and pushed `origin/main` (`cb8d2d0`); branched `feat/t-29-structured-logging`.
  - No new dependencies added (pure stdlib `logging`, `json`, `re`, `contextvars`).
  - Added `src/notifyflow/observability/{__init__,logging}.py` (`JsonLogFormatter`, `log_context`, `get_log_context`, `redact_mapping`, `redact_value`, `configure_logging` replacing only its named `"notifyflow"` handler so test/host capture handlers stay intact).
  - Updated `src/notifyflow/main.py` (`configure_logging`, `log_context(request_id=...)`, HTTP completion log with `method`, `path`, `status_code`, `latency_ms`), `src/notifyflow/workers/base.py` (binds `event_id`/`notification_id` per stream message), and all 4 worker entrypoints (`outbox_worker`, `event_worker`, `delivery_worker`, `scheduler_worker`) to use `configure_logging`.
  - Verified: `209 passed` (`test_logging.py` + full suite), `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py`.

- **T-30a (Prometheus `/metrics` & 4 `/admin/*` Inspection APIs — complete!):**
  - Merged `feat/t-29-structured-logging` into `main` (fast-forward) and pushed `origin/main` (`e63fdae`); branched `feat/t-30a-metrics-admin`.
  - Added dep: `prometheus-client==0.27.0` (owner approved).
  - Implemented `src/notifyflow/observability/metrics.py` (all 9 `FR-22` metrics on dedicated `REGISTRY` + `render_metrics()`), `src/notifyflow/schemas/admin.py`, `src/notifyflow/notifications/admin.py` (queries Redis Streams `XLEN`/`XINFO GROUPS`/`XINFO CONSUMERS` + PG outbox/`DEAD_LETTER`/rolling `delivery_attempts` health), layer-pure `src/notifyflow/api/routes/admin.py` (AST-verified zero DB/Redis imports, all 4 `/admin/*` routes enforce `admin` scope), `events_received_total` counter in `events/service.py`, `prometheus_enabled`/`prometheus_metrics_path` in `core/config.py`, and mounted `/metrics` + `admin_router` in `main.py`.
  - Verified: `212 passed in 33.97s`, `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py`.

- **T-30b (`[SHOULD]` Prometheus & Grafana Compose Provisioning — complete!):**
  - Merged `feat/t-30a-metrics-admin` into `main` (fast-forward) and pushed `origin/main` (`5b0068e`); branched `feat/t-30b-monitoring-compose`.
  - Added `docker/prometheus/prometheus.yml`, `docker/grafana/provisioning/datasources/prometheus.yml`, `docker/grafana/provisioning/dashboards/dashboards.yml`, `docker/grafana/dashboards/notifyflow.json` (5 panels per `FR-23`), and `prometheus` + `grafana` services under `profiles: ["monitoring"]` in `docker-compose.yml` (`grafana_data` volume).
  - Verified: `test_monitoring_config.py` (`2 passed`), `docker compose --profile monitoring config -q`, `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py`.

- **T-31 (`[SHOULD]` W3C `traceparent` Distributed Tracing — complete, closes Milestone `M7`!):**
  - Merged `feat/t-30b-monitoring-compose` into `main` (fast-forward) and pushed `origin/main` (`6501c22`); branched `feat/t-31-otel-tracing`.
  - No new dependencies added (zero-dependency stdlib W3C Trace Context propagation).
  - Added `otel_enabled`, `otel_service_name`, `otel_exporter_otlp_endpoint` (`core/config.py`), `src/notifyflow/observability/tracing.py` (`parse_traceparent`, `generate_traceparent`, `child_traceparent`, `inject_traceparent`, `trace_context` binding `trace_id`/`span_id` into `log_context`), wired HTTP middleware (`main.py`), `events/service.py`, `events/processor.py` (both webhook and rule outbox rows), and `workers/base.py` (extracts `traceparent` from stream fields & starts a child span).
  - Verified: `218 passed in 41.09s`, `ruff check .`, `ruff format --check .` (141 files), `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py` (110 files).

- **T-32 (Failure & Chaos Test Suite — complete!):**
  - Merged `feat/t-31-otel-tracing` into `main` (fast-forward) and pushed `origin/main` (`9cfc954`); branched `feat/t-32-failure-suite`.
  - No new dependencies added; zero production code edits needed.
  - Added 5 chaos/failure tests under `tests/failure/`: `test_channel_isolation_dlq.py` (Scenario A: email/SMS succeed while webhook `503`s → `RETRYING` → scheduler → `DEAD_LETTER` + DLQ → sink recovers `200` → admin replay → `DELIVERED`, attempts `[1, 2, 3]`), `test_duplicate_events.py` (Scenario B: 10× burst, `409` conflict, distinct identical), `test_redis_outage_and_recovery.py` (`202` on unreachable Redis + outbox failure tracking + recovery), `test_worker_crash_xautoclaim.py` (stuck `SENDING` PEL reclaim → `DELIVERED` + `XACK`), and `test_rate_limit_and_retry_after.py` (`429 Retry-After` cap, internal rate limit defer preserving `attempt_count == 0`, `302` metadata SSRF block).
  - Verified: `tests/failure` (`5 passed in 19.56s`), `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py`.

- **T-33 (Requirements Audit, Security Pass & Demo Script — complete, closes Milestone `M8` & MVP!):**
  - Merged `feat/t-32-failure-suite` into `main` (fast-forward) and pushed `origin/main` (`6f20b36`); branched `feat/t-33-audit-demo`.
  - No new dependencies added.
  - Security & layer-purity audit: `.env` not tracked (`git ls-files .env` empty), zero live secrets in tracked files or git history (only fake `"gAAAAAB..."` literal in `tests/unit/test_logging.py`), zero `sqlalchemy`/`redis`/`asyncpg` imports across all `src/notifyflow/api/routes/*.py`.
  - Added runnable HTTP demo script `scripts/demo.py` (`httpx2`) and updated `README.md` with MVP status, architecture summary, Compose profiles, and verification commands.
  - Verified: **`223 passed in 47.44s`** (full unit + integration + failure suite, 0 warnings), `ruff check .`, `ruff format --check .`, `mypy src tests scripts/create_api_key.py scripts/webhook_sink.py scripts/demo.py`, `docker compose --profile dev --profile monitoring config -q`.

- **Live Stack Hardening (`fix/compose-migrate-and-worker-metrics` — complete!):**
  - Added `COPY alembic.ini ./` & `COPY alembic ./alembic` to `Dockerfile` and a one-shot `migrate` service (`alembic upgrade head`, `restart: "no"`) in `docker-compose.yml` gating `api` + all 7 workers on `service_completed_successfully`.
  - Wired all remaining `FR-22` metrics: `notifications_created_total` (`events/processor.py`), `notifications_delivered_total`, `notifications_failed_total`, `notifications_retried_total`, `notifications_dlq_total`, `delivery_latency_seconds`, `queue_latency_seconds`, `provider_requests_total` (`workers/delivery_worker.py`).
  - Added `WORKER_METRICS_PORT` (`9101` default) and `start_worker_metrics_server()` (stdlib `prometheus_client.start_http_server`, zero new deps) in `event_worker.py` and `delivery_worker.py`; added `notifyflow-workers` scrape targets (`worker-events`, `worker-email`, `worker-sms`, `worker-push`, `worker-webhook`) in `docker/prometheus/prometheus.yml`; pinned explicit `uid: Prometheus` in Grafana datasource YAML; fixed Panel 2 PromQL (`or vector(0)` + `clamp_min(..., 1e-9)` so low-RPS zero-failure states report `1.0`).
  - Added `tests/integration/test_worker_metrics.py` and expanded `tests/unit/test_monitoring_config.py`.
  - Verified live: wiped `notifyflow_postgres_data`, ran `docker compose --profile dev --profile monitoring up --build -d --wait` (`migrate` upgraded `-> 001_initial_schema` & exited 0; all 13 long-running containers healthy), ran `scripts/demo.py` twice (`POST /events 202` → Mailpit SMTP `250 OK` in `48 ms` → `DELIVERED` + `mock_push`), verified all 6 Prometheus targets `up`, non-empty PromQL series across `events_received_total`/`notifications_created_total`/`notifications_delivered_total`/`delivery_latency_seconds`/`queue_latency_seconds`/`provider_requests_total`, Grafana `/api/health` (`ok`), and live `/api/ds/query` across all 5 dashboard panels (Panel 2 returns `1.0` after fix).

## In Progress
- None — **MVP (`T-1`–`T-33`) + live-stack migration/worker-metrics hardening + minor tech-debt cleanup (`outbox_worker` shared signal handler, `parse_retry_after` `nan`/`inf` guard, CI `mypy` + `scripts/` + `chore/**`, Grafana datasource `uid: Prometheus`) are merged to `main`!** Optional `M9` (`T-34`–`T-38`) awaits explicit owner request.

## Decisions Made (Confirmed by Owner)
- **`ADR-001` / `OQ-1`:** Python `3.12`, FastAPI + Pydantic v2 + SQLAlchemy 2.x (async) + `asyncpg` + Alembic + PostgreSQL 16 + Redis 7 + `uv` + `ruff` + `mypy` + `pytest`.
- **`ADR-002`:** Redis Streams (`events:ingest`, per-channel streams, `notifications:dlq`).
- **`ADR-003`:** Transactional Outbox (`outbox_events` + `FOR UPDATE SKIP LOCKED` relay).
- **`ADR-004`:** At-Least-Once delivery semantics with 3-layer idempotency (`Accepted` 2026-12-21).
- **`ADR-005` / `OQ-2` / `OQ-4`:** Dual-check preference evaluation (fan-out + pre-send); mandatory `security` cannot be opted out (`Accepted` 2026-12-21).
- **`ADR-006`:** Non-blocking PostgreSQL `next_retry_at` retries with capped exponential backoff + full jitter + `Retry-After` + DB `DEAD_LETTER` + `notifications:dlq` stream (`Accepted` 2026-12-21).
- **`ADR-007`:** Typed provider `Protocol`s, Mailpit SMTP, mock adapters, and passive failover (`Accepted` 2026-12-21).
- **`ADR-008`:** Webhook `HMAC-SHA256` signing (`v1=<hex>`), `Fernet` encryption at rest, dual-time SSRF filtering, redirects disabled (`Accepted` 2026-12-21).
- **`ADR-009` / `OQ-6`:** Immutable versioned templates in PostgreSQL, seed-only in MVP, rendered via Jinja2 `SandboxedEnvironment` + `StrictUndefined` + HTML autoescape (`Accepted` 2026-12-21).
- **`ADR-010`:** Redis atomic Lua sliding-window rate limiter (`rl:provider:*`, `rl:webhook:*`), fail-closed & defer without burning `attempt_count` (`Accepted` 2026-12-21).
- **`ADR-011` / `OQ-8`:** Hashed API keys (`SHA-256`) with single-tenant RBAC scopes (`producer`, `preferences`, `admin`).
- **`OQ-2`–`OQ-7`, `OQ-9`:** Accepted proposed defaults in `docs/SPEC.md` §8 (no `recipients` table in `T-3`).
- **ID Generation (`T-1`):** Stdlib Crockford Base32 monotonic ULID (no `python-ulid`).
- **Local Env Plan:** Stop host service on port `5432` before `T-2` (keep Compose PG on `5432:5432`); skip `gh auth status`; agent may create `.env` from `.env.example` (verifying gitignored) with generated local dev secrets when needed (`T-2`/`T-4`/`T-22`).
- **Workflow Rules:** Before starting any new task, **always present planned changes and decisions first** and wait for OK. After completing and verifying every `T-x`, **commit and push to GitHub** and **always include notes/uncertainties** in the final report.
- **Test HTTP Client (`T-1`):** Use `httpx2` in `dev` deps instead of `httpx` to avoid `starlette 1.11.2` deprecation warning in `TestClient`.

## Pending Owner Confirmations (Before Later Tasks)
- None — **all 12/12 ADRs are `Accepted`!** (Note: confirm worker Prometheus scrape mode before `T-30`.)

## Known Issues / Tech Debt
- Host Windows service `postgresql-x64-18` is set to `Automatic` startup — if the machine reboots, stop it again (or switch to `Manual`) before starting Compose on `5432`.

## Next Steps
1. Optional `M9` stretch tasks (`T-34` load benchmark, `T-35` template CRUD, `T-36` webhook secret rotation, `T-37` sandbox external adapter, `T-38` lightweight admin HTML view) — only on explicit owner request.
2. Optional: merge `chore/tech-debt-cleanup` (`outbox_worker` shared signal handler, `Retry-After` `nan`/`inf` guard, CI `mypy` + `scripts/`), add PG/Redis services to CI, and wire `notifications_dlq_total` for `StreamConsumer` poison-pill DLQs.

## Gotchas for Next Session
- Always import as `notifyflow.*` (never `src.notifyflow.*`).
- On Windows PowerShell, use `curl.exe` instead of `curl`.
- `C:\Users\user\.local\bin` isn't on PATH; always invoke Python/tools via `uv run ...`.
- Do **not** commit `.env` or real secrets. Do **not** modify `docs/Event-Driven_Notification_Platform.md`.
- Always outline planned changes and decisions **before** starting a new `T-x` task.
