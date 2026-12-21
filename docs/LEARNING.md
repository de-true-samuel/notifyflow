# LEARNING — Engineering Journal

> Per `directing-an-ai-coding-agent.md` §16.6: after each session, add 3 short lines (`Learned`, `Mistake`, `Next time`). You own understanding every line you ship.

## Concepts to Master by Milestone

- **M1 (Walking Skeleton):** Why `GET /health` (liveness) differs from `GET /ready` (readiness); how `uv.lock` guarantees reproducible builds.
- **M2 (Ingestion & Outbox):** The **dual-write problem**; why `SELECT ... FOR UPDATE SKIP LOCKED` prevents concurrent relay collisions; canonical JSON hashing for idempotency conflicts.
- **M3 (Rules, Prefs, Templates):** Why `SandboxedEnvironment` + `StrictUndefined` matter; why immutable template versioning protects in-flight retries; preference timing trade-offs.
- **M4 (Workers & Providers):** Redis Streams consumer groups vs pub/sub vs lists; what PEL (Pending Entries List) and `XAUTOCLAIM` do after a crash; why `XACK` must follow DB commit.
- **M5 (Retries, DLQ, Rate Limiting):** Exponential backoff + jitter (thundering herd prevention); `Retry-After` RFC formats; atomic Redis Lua scripts; **why exactly-once external delivery is impossible from a DB transaction alone**.
- **M6 (Webhooks & Failover):** `HMAC-SHA256` signature + replay timestamp protection; constant-time comparison (`hmac.compare_digest`); SSRF & DNS rebinding; circuit breaker states (`HEALTHY` / `DEGRADED` / `UNHEALTHY`).
- **M7 (Observability):** Correlation IDs via `contextvars`; Prometheus counter vs histogram vs gauge; W3C `traceparent` propagation across async boundaries.
- **M8 (Failure Proofs & Auth):** Why testing failure paths proves more than happy paths; `SHA-256` API-key hashing vs `Fernet` symmetric encryption (when to hash vs encrypt!).
- **M9 (Load Testing):** Throughput vs latency (`p50`/`p95`/`p99`); Amdahl's law / contention points when worker scaling stops being linear.

## Session Entries

### 2026-12-19 — M0 Documentation & Architecture Setup
- **Learned:** Separating `SPEC.md` (WHAT), `ARCHITECTURE.md` (HOW), `RELIABILITY_AND_FAILURE_MODES.md` (failure invariants), and `Proposed (Default)` ADRs prevents an AI agent from silently inventing critical distributed-systems trade-offs.
- **Mistake:** *(None yet — project hasn't entered coding; watch out for scope creep across M0–M9!)*
- **Next time:** Confirm `OQ-1`–`OQ-5` and flip core ADRs to `Accepted` *before* issuing Task `T-1`, and run one task per fresh session.

### 2026-12-21 — T-1 Project Tooling, FastAPI App Factory & GET /health
- **Learned:** Returning `X-Request-ID` directly inside global exception handlers guarantees unhandled `500` responses still carry the header even when Starlette bypasses HTTP middleware post-processing; stdlib Crockford Base32 ULIDs keep `T-1` dependency-light and strictly monotonic inside same-ms bursts.
- **Mistake:** Initially missed a `starlette` deprecation warning (`httpx` vs `httpx2`) until `uv sync` pulled `starlette 1.11.2`.
- **Next time:** Present planned changes and decisions upfront before starting every new `T-x`, and keep verifying resolved package versions from `uv` instead of assuming.

### 2026-12-21 — T-2 Docker Compose Stack & GET /ready
- **Learned:** Injecting readiness check callables via `app.state` + FastAPI `Depends` keeps `api/routes/` free of `sqlalchemy`/`redis` imports while making `503` unit tests trivial without mocks or running containers.
- **Mistake:** Having `test_ready.py` in both `tests/unit/` and `tests/integration/` broke `mypy` until `explicit_package_bases = true` was enabled in `pyproject.toml`.
- **Next time:** Check Windows service permissions before assuming ports can be freed non-elevated; also keep `asyncio_default_fixture_loop_scope = "function"` explicit for `pytest-asyncio`.

### 2026-12-21 — T-3 Initial SQLAlchemy Models & Alembic Migration 001
- **Learned:** Running `alembic check` after `upgrade -> downgrade -> upgrade` catches any subtle drift between ORM `models.py` and the handwritten migration (`0` ops detected!). Using DB `CHECK` constraints for channels and lifecycle states keeps future migrations much simpler than Postgres `ENUM` types.
- **Mistake:** Running `tests/unit` and `tests/integration` separately in `T-2` hid a pytest import-file mismatch for duplicate `test_ready.py` filenames until `uv run pytest` ran across both (fixed with `--import-mode=importlib`).
- **Next time:** Always run bare `uv run pytest` (not only subdirectory subsets) so cross-directory collection bugs surface immediately.

### 2026-12-21 — T-4 API-Key Authentication & Scoped Authorization
- **Learned:** Returning a frozen `AuthenticatedKey` DTO (with only `id`, `name`, `key_prefix`, `scopes`) prevents raw keys or hashes from ever leaking into route logs or error traces; checking `X-API-Key` and `Bearer` headers with `hmac.compare_digest` gives clean constant-time verification with zero extra dependencies.
- **Mistake:** Forgot to annotate `_build_protected_app()` return type in the initial test draft (caught and fixed before running `mypy`).
- **Next time:** Always run `mypy` across `scripts/` too when adding CLI utilities, and keep `M1` cleanly merged before opening `M2`.

### 2026-12-21 — T-5 Event Schemas, Payload Size Guard & Canonical Hash
- **Learned:** In Pydantic v2, `default_factory` does not run when JSON explicitly sends `null`, so `mode="before"` validators handling `None` ensure both omitted and `null` `event_id`/`occurred_at` generate valid defaults cleanly.
- **Mistake:** Initial test file docstring exceeded the 100-char `ruff` line limit (caught and wrapped before verification).
- **Next time:** Review `ADR-004` explicitly with the owner before locking idempotency/conflict HTTP behavior in `T-6`.

### 2026-12-21 — T-6 POST /events with Idempotency & Atomic Outbox Write
- **Learned:** PostgreSQL `INSERT ... ON CONFLICT DO NOTHING ... RETURNING id` serializes concurrent duplicate `event_id` writers at the PK index so the losing transaction always reads the winner's committed row cleanly — zero retries and zero orphaned outbox rows.
- **Mistake:** Had to be intentional about keeping `api/routes/events.py` free of `sqlalchemy` imports by annotating the injected `session` parameter as `Any` and keeping all ORM logic in `events/service.py`.
- **Next time:** Note that `test_post_events` uses `AsyncClient` against an unreachable Redis URL (no outbound Redis call exists on `POST /events` at all); in `T-32` we'll also test stopping the live Redis container end-to-end with the outbox relay (`T-8`).

### 2026-12-21 — T-7 GET /events/{event_id} Inspection Endpoint
- **Learned:** Using `outerjoin(Template, ...)` in `get_event()` keeps webhook notifications (`template_id = NULL`) and templated notifications in one ordered query without N+1 lookups.
- **Mistake:** Without ORM `relationship()` definitions, SQLAlchemy flushed child `Notification` inserts before parent `Template` rows in the test fixture (fixed with `await session.flush()`).
- **Next time:** Flush parent rows explicitly whenever seeding related test fixtures without ORM relationships.

### 2026-12-21 — T-8 Transactional Outbox Relay Worker
- **Learned:** Holding `FOR UPDATE SKIP LOCKED` row locks while calling `XADD` prevents two concurrent relay workers from claiming the same outbox row; per-row exception handling lets earlier successes keep `published_at` while failed rows record `attempts`/`last_error` cleanly for automatic retry.
- **Mistake:** `redis 8.2.1` types `xrange()` with an optional/wide union return type, triggering 13 `mypy` errors in the test file until wrapped in a typed `_read_stream()` helper.
- **Next time:** Put thin typed helpers around `redis.asyncio` stream read commands so tests stay clean under strict `mypy`.

### 2026-12-21 — T-9 Declarative YAML Notification Rules Engine
- **Learned:** Checking `type(actual) is type(expected) and actual == expected` prevents Python's `1 == True` quirk when matching YAML rule conditions; keeping webhook `template_name` nullable while requiring it on email/sms/push catches config mistakes at startup.
- **Mistake:** None during implementation — declaring `pyyaml` explicitly + `types-PyYAML` made strict `mypy` pass on the first run.
- **Next time:** Confirm `ADR-005` (preference evaluation timing) before coding `T-10`.

### 2026-12-21 — T-10 User Preferences Service & API
- **Learned:** Rejecting `{"category": "security", "enabled": false}` with `422` at the API boundary (while still overriding in `is_notification_allowed`) gives honest UX AND defense-in-depth if a row is ever modified directly in PostgreSQL.
- **Mistake:** Multi-line `Literal[...]` formatting in `core/config.py` tripped `ruff format --check` (fixed via `uv run ruff format`).
- **Next time:** Confirm `ADR-009` and explicit `jinja2` dependency before coding `T-11`.

### 2026-12-21 — T-11 Versioned Sandboxed Jinja2 Templates & Seeding
- **Learned:** Using separate `SandboxedEnvironment` instances (`autoescape=True` for HTML email bodies, `autoescape=False` for plain-text subjects/SMS/push) prevents XSS without double-escaping `&` in text channels; `StrictUndefined` turns missing variables into immediate non-retryable `TemplateRenderError`s.
- **Mistake:** Tried switching branches while `ADR-009` edits were unstaged; resolved cleanly with `git stash push -u` / `git stash pop`.
- **Next time:** Always merge/branch *before* editing files for the next task.

### 2026-12-21 — T-12 Notification Lifecycle State Machine
- **Learned:** Testing all `8 × 8 = 64` `(source, target)` transitions exhaustively in one unit test leaves zero blind spots, and subclassing `InvalidStateTransitionError` from `ConflictError` integrates directly with the §5.1 `409` error envelope.
- **Mistake:** `ruff` `SIM300` flagged `TERMINAL_STATES == expected_terminal` (constant on LHS).
- **Next time:** Put expected local variables on the LHS when asserting equality against ALL_CAPS constants.

### 2026-12-21 — T-13 Event Processor & Fan-Out (Idempotent)
- **Learned:** Combining `ON CONFLICT (idempotency_key) DO NOTHING ... RETURNING id` with conditional `OutboxEvent` creation guarantees zero duplicate notifications AND zero duplicate stream outbox entries even when `events:ingest` replays.
- **Mistake:** Remember `Dockerfile` still needs `COPY config ./config` when `worker-events` ships in `T-14`.
- **Next time:** Keep recording `missing_recipient` as `CANCELLED` so a bad push token never blocks email delivery for the same event.

### 2026-12-21 — T-14 Redis Streams Consumer Base & Event Worker
- **Learned:** Calling `XAUTOCLAIM` before `XREADGROUP` ensures abandoned PEL entries are recovered promptly after crashes, and checking `XPENDING` `times_delivered` lets `StreamConsumer` move poison-pill messages to `notifications:dlq` and `XACK` them instead of looping forever.
- **Mistake:** None during implementation — all 120 tests, `ruff`, `mypy`, and `docker compose config` passed on the first run.
- **Next time:** Confirm `ADR-007` before implementing provider protocols and mock adapters in `T-15`.

### 2026-12-21 — T-15 Provider Protocols & Mock Providers
- **Learned:** Putting fault injection (`success`, `500`, `429`, `timeout`, `400`, plus scripted sequences) in a single `MockChannelProvider` base keeps `email`, `sms`, and `push` mocks tiny while conforming to runtime-checkable `Protocol`s.
- **Mistake:** None — clean first-try green (`126 passed`, 67 files typed).
- **Next time:** Request explicit owner approval for `aiosmtplib` before starting `T-16` (`SmtpEmailProvider`).

### 2026-12-21 — T-16 SmtpEmailProvider (Mailpit Integration)
- **Learned:** Sending MIME messages with both plain-text and HTML parts via `aiosmtplib.send(..., start_tls=use_tls)` works cleanly against Mailpit (`:1025`) and classifies `4xx`/transport errors as retryable while treating permanent `5xx` SMTP errors as non-retryable.
- **Mistake:** `httpx2.AsyncClient.delete()` does not accept `json=` directly (unlike `httpx`); cleanup uses `client.request("DELETE", ..., json=...)`.
- **Next time:** Remember `httpx2` signature differences when building `HttpWebhookProvider` or test helpers.

### 2026-12-21 — T-17 Generic Delivery Worker & First E2E Vertical Slice
- **Learned:** Splitting delivery into TX #1 (lock + re-check preferences + `SENDING`), external I/O outside any DB transaction, and TX #2 (`delivery_attempts` + final status) keeps slow SMTP/HTTP calls from holding PostgreSQL row locks.
- **Mistake:** Minor line-wrap formatting in `test_e2e_email_sms_push.py` caught by `ruff format --check`.
- **Next time:** Re-check the retry/DLQ transition seam when wiring `T-20` (`RETRYING` + `next_retry_at` + `notifications:dlq`).

### 2026-12-21 — T-18 Notification APIs (`GET`, `POST /retry`, `POST /cancel`)
- **Learned:** Extending `max_attempts = attempt_count + retry_budget` on admin DLQ replay grants a fresh retry cycle without ever resetting `attempt_count` or breaking `UNIQUE(notification_id, attempt_number)` monotonicity.
- **Mistake:** None — clean first-try green (`133 passed`, 74 files typed).
- **Next time:** Confirm `ADR-006` before coding the retry/backoff/`Retry-After` classifier in `T-19`.

### 2026-12-21 — T-19 Retry Engine, Backoff/Jitter, `Retry-After` & HTTP Classifier
- **Learned:** Separating pure retry math/classification (`retry.py`) with injectable `random.Random` and `now` makes jitter bounds, RFC 7231 HTTP-dates, and the entire status-code matrix deterministically testable with zero sleeps or mocks.
- **Mistake:** One line in `retry.py` exceeded 100 chars (fixed with `ruff format`).
- **Next time:** Wire `notifications:dlq`, `RETRYING` + `next_retry_at`, and `SENDING` reclaim cleanly in `T-20`.

### 2026-12-21 — T-20 Dead-Letter Queue & Worker Retry/DLQ Integration
- **Learned:** Committing `DEAD_LETTER` to PostgreSQL *before* calling `XADD notifications:dlq` ensures DB audit state is never lost if Redis briefly drops, and resuming already-`SENDING` rows cleanly solves crash-recovery `XAUTOCLAIM` replays.
- **Mistake:** Test expected `"http_400"` while `MockSmsProvider` sets `error_code="BAD_REQUEST"`, which classifies as `"bad_request"`.
- **Next time:** Confirm `ADR-010` before implementing the atomic Redis Lua rate limiter in `T-21`.

### 2026-12-21 — T-21 Redis Atomic Lua Rate Limiter
- **Learned:** Running `redis.call('TIME')` inside the Lua script eliminates worker clock-skew drift while keeping sliding-window pruning, counting, and insertion strictly atomic across concurrent workers (proven with a 20-coroutine burst allowing exactly 5).
- **Mistake:** Minor line-wrap formatting in `delivery_worker.py` caught by `ruff format --check`.
- **Next time:** Confirm `ADR-008` and approve `cryptography` before coding Webhook CRUD + SSRF + `Fernet` in `T-22`.

### 2026-12-21 — T-22 Webhook Endpoint CRUD, `Fernet` & SSRF Guard
- **Learned:** Inspecting *every* resolved IP from `socket.getaddrinfo` (not just the first) blocks multi-A-record DNS attacks that mix one public IP with one RFC1918 IP, and soft-deactivating webhooks preserves historical FK audit links.
- **Mistake:** None — clean first-try green (`184 passed`, 86 files typed).
- **Next time:** Re-run `validate_webhook_url` immediately before sending in `HttpWebhookProvider` (`T-24`) to guard against DNS rebinding, and disable redirects.

### 2026-12-21 — T-23 Webhook `HMAC-SHA256` Signing & Replay Verification
- **Learned:** Signing exact `raw_body` bytes prefixed with `"{timestamp}."` prevents JSON re-serialization drift and replay attacks outside the `±300s` window; `hmac.compare_digest` avoids timing leaks.
- **Mistake:** None — clean first-try green (`187 passed`, 88 files typed).
- **Next time:** Confirm `httpx2` runtime promotion (vs `httpx`) before coding `HttpWebhookProvider` in `T-24`.

### 2026-12-21 — T-24 `HttpWebhookProvider` & Send-Time SSRF Re-Check
- **Learned:** Running `validate_webhook_url` in `asyncio.to_thread` immediately before sending blocks DNS-rebinding attacks without stalling the event loop, and `follow_redirects=False` prevents `302` hops to internal metadata IPs.
- **Mistake:** None — clean first-try green (`190 passed`, 90 files typed).
- **Next time:** Decrypt `webhook_endpoints.secret_ciphertext` strictly in-memory inside `delivery_worker.py` right before `provider.send()` in `T-25`.

### 2026-12-21 — T-25 Dev `webhook-sink` & `worker-webhook` Compose Service
- **Learned:** Mounting `./scripts:/app/scripts:ro` keeps dev fault-injection receivers out of the production `Dockerfile` image, and running the sink on an ephemeral `127.0.0.1` `uvicorn` socket tests real HTTP, SSRF dev allow-list, `decrypt_secret`, and `HMAC-SHA256` verification end-to-end.
- **Mistake:** Loading a `@dataclass` module with `from __future__ import annotations` via `importlib.util.spec_from_file_location` requires registering `sys.modules[spec.name] = module` before `exec_module`; also `order.created` has no webhook rule (`payment.completed` does) and `RETRYING` must transition through `QUEUED` before `SENDING`.
- **Next time:** Verify dual preference re-checks and per-endpoint webhook rate limits across 2 concurrent workers in `T-26`.

### 2026-12-21 — T-26 Webhook Rate Limits & Dual Preference Check
- **Learned:** Running the atomic Redis rate-limit check *before* `decrypt_secret` and template rendering ensures throttled deliveries neither touch plaintext secrets nor waste rendering work while preserving `attempt_count == 0`.
- **Mistake:** `mypy --no-implicit-reexport` flagged accessing `delivery_worker.decrypt_secret` directly in the test (imported `decrypt_secret as real_decrypt` from `notifyflow.core.security` instead).
- **Next time:** Implement passive health circuit-breaker failover (`HEALTHY` / `DEGRADED` / `UNHEALTHY` / `HALF_OPEN`) in `T-27`.

### 2026-12-21 — T-27 Provider Failover & Passive Health Circuit Breaker
- **Learned:** Making `FailoverProvider` implement `ChannelProvider` lets it drop into `delivery_worker.py` with zero worker-loop changes while `delivery_attempts.provider` automatically records the fallback that actually delivered.
- **Mistake:** Defaulting `degraded_threshold=2` unconditionally broke `CircuitBreaker(failure_threshold=1)` (fixed by defaulting `degraded_threshold` to `min(2, failure_threshold)`).
- **Next time:** Confirm `ADR-012` (the last `Proposed (Default)` ADR) before starting the unified `PENDING`/`RETRYING` scheduler worker in `T-28`.

### 2026-12-21 — T-28 Durable Scheduler Worker (`PENDING` & `RETRYING`)
- **Learned:** One `FOR UPDATE SKIP LOCKED` poller covering both `PENDING` (`scheduled_at <= now()`) and `RETRYING` (`next_retry_at <= now()`) partial indexes gives atomic cancellation, zero Redis-loss risk, and exact-once outbox enqueueing across concurrent replicas.
- **Mistake:** Test fixture for the `reminder` template omitted `title` (caught by `StrictUndefined` rendering failure → `DEAD_LETTER`).
- **Next time:** Build single-line structured JSON logging with `contextvars` correlation IDs and secret redaction in `T-29`.

### 2026-12-21 — T-29 Structured JSON Logging & Secret Redaction
- **Learned:** Tagging our root `StreamHandler` with `set_name("notifyflow")` and replacing only matching handlers avoids duplicate JSON lines in production without wiping out `pytest`'s `caplog` capture handler.
- **Mistake:** Initially called `root.handlers.clear()`, which caused `caplog.records` to be empty even though valid JSON was printed to stdout.
- **Next time:** Confirm `prometheus-client` dependency and whether to split `T-30` (`T-30a` metrics + `/admin/*` APIs vs `T-30b` Prometheus/Grafana provisioning) before coding.

### 2026-12-21 — T-30a Prometheus `/metrics` & Admin Inspection APIs
- **Learned:** Using a dedicated `CollectorRegistry` avoids duplicate-metric registration errors in repeated `create_app()` test calls, and computing `/admin/providers` health from rolling `delivery_attempts` rows surfaces accurate cross-process health without extra worker scrape ports.
- **Mistake:** `ruff` `B008` flagged `Query(default=...)` parameter defaults (switched cleanly to `Annotated[..., Query(...)]`).
- **Next time:** Add Prometheus & Grafana provisioning under Compose `--profile monitoring` in `T-30b`.

### 2026-12-21 — T-30b Prometheus & Grafana Compose Provisioning
- **Learned:** Validating Grafana dashboard JSON and Prometheus scrape YAML in a fast unit test catches typos immediately without pulling multi-hundred-MB monitoring images during CI.
- **Mistake:** None — clean first-try green (`2 passed` + `docker compose --profile monitoring config -q`).
- **Next time:** Confirm `opentelemetry-*` dependency preference (or lightweight W3C `traceparent` propagation) before starting `T-31`.

### 2026-12-21 — T-31 W3C `traceparent` Distributed Tracing
- **Learned:** Because `events/outbox.py::_to_stream_fields` copies every key in `OutboxEvent.payload`, injecting `traceparent` into outbox payloads propagates trace context through PostgreSQL and Redis Streams with zero schema migration and zero extra dependencies.
- **Mistake:** Almost forgot to inject `traceparent` into `events/processor.py`'s downstream `notifications:*` outbox inserts (caught and wired both webhook and rule fan-out paths before committing).
- **Next time:** Build the automated M8 chaos & failure proof suite under `tests/failure/` in `T-32`.

### 2026-12-21 — T-32 Failure & Chaos Test Suite
- **Learned:** Running all 5 chaos proofs (`tests/failure/`) passed with zero production code edits needed — proving the core reliability contracts (isolation, idempotency, outbox durability, `XAUTOCLAIM` recovery, `Retry-After` cap, SSRF redirect block) hold end-to-end against real PostgreSQL and Redis.
- **Mistake:** `payment_completed` test fixture initially omitted `order_id`, hitting `StrictUndefined` template failure (`DEAD_LETTER`) before the mock email even fired.
- **Next time:** Complete the final MVP audit, secret check, and demo script in `T-33`.

### 2026-12-21 — T-33 Final MVP Audit, Security Pass & Demo Script
- **Learned:** Running AST layer-purity checks, full git-history secret scans, and `223` automated unit/integration/failure tests together catches any drift before closing an MVP cleanly.
- **Mistake:** One print string in `scripts/demo.py` hit 101 characters (`E501`).
- **Next time:** When rebuilding the live Compose stack, remember `docker compose up --build -d` updates `notifyflow-api-1` and launches all new workers (`worker-outbox`, `worker-events`, `worker-scheduler`, `worker-email`, `worker-sms`, `worker-push`, `worker-webhook`).

### 2026-12-21 — Minor Tech-Debt Cleanup (`chore/tech-debt-cleanup`)
- **Learned:** Setting an explicit `uid: Prometheus` in Grafana's provisioned datasource YAML ensures dashboard panels referencing `"uid": "Prometheus"` resolve reliably on first boot instead of hitting a random generated UID.
- **Mistake:** `parse_retry_after` previously accepted `nan`/`inf`/`-inf` strings via `float()`; fixed with `math.isfinite()`.
- **Next time:** Consider adding PostgreSQL + Redis service containers to `.github/workflows/ci.yml` so `tests/integration` and `tests/failure` also run on every PR.

### 2026-12-21 — Live Stack Hardening (`fix/compose-migrate-and-worker-metrics`)
- **Learned:** Testing Grafana dashboard expressions against live `/api/ds/query` caught a subtle PromQL bug: `delivered + failed` yields an empty vector when `failed` has zero series since boot (fixed with `or vector(0)` and `clamp_min(..., 1e-9)` instead of `1`).
- **Mistake:** `Dockerfile` initially didn't copy `alembic.ini` / `alembic/`, and `create_api_key.py` prints `prefix=nf_live_...` before the full `API_KEY` line.
- **Next time:** Wipe stale `notifyflow_redis_data` together with `notifyflow_postgres_data` when doing clean-slate stack tests.

<!-- Copy this template after each coding session:
### YYYY-MM-DD — T-x <title>
- **Learned:**
- **Mistake:**
- **Next time:**
-->
