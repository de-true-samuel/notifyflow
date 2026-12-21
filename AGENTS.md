# AGENTS.md — NotifyFlow

Event-driven notification platform (Python + FastAPI + PostgreSQL + Redis Streams) for reliably delivering email, webhook, SMS, and push notifications from application events.

## Read Before Working

1. `docs/PROGRESS.md` — current status, decisions made, gotchas, and next steps.
2. `docs/PLAN.md` — active milestone, exact task definition (`T-x`), acceptance criteria, and traceability table.
3. `docs/SPEC.md` — single source of truth for **WHAT** (`FR-*`, `NFR-*`, acceptance criteria, glossary, open questions).
4. `docs/ARCHITECTURE.md` — **HOW** the system is organized (layout, schema, API contracts, error envelope, broker, security).
5. `docs/decisions/` — ADRs. Never reverse an `Accepted` ADR without explicit user approval. Never lock a `Proposed (Default)` ADR into code without confirming with the user first.

For deep dives when working on relevant tasks: `docs/RELIABILITY_AND_FAILURE_MODES.md`, `docs/TESTING_AND_LOAD.md`, `docs/IMPLEMENTATION_GUIDE.md`.

## Commands (Repo Root, `uv` Managed)

> Status: `pyproject.toml`, Docker Compose, and Alembic are created in `T-1`–`T-3`. Until then, only documentation/git commands apply.

- Install / sync: `uv sync`
- Dev API server: `uv run fastapi dev src/notifyflow/main.py`
- Run full stack: `docker compose up --build`
- Tests (all / unit / integration / failure): `uv run pytest`, `uv run pytest tests/unit`, `uv run pytest tests/integration`, `uv run pytest tests/failure`
- Lint & format check: `uv run ruff check . && uv run ruff format --check .`
- Typecheck: `uv run mypy src tests`
- Migrations: `uv run alembic upgrade head`

## Project Structure

```text
src/notifyflow/
├── api/routes/      # HTTP handlers ONLY: parse input, call service, return DTO
├── schemas/         # Pydantic API request/response DTOs
├── core/            # Settings, error envelope/handlers, auth/crypto/SSRF, UTC clock
├── db/              # SQLAlchemy engine/session, ORM models, Redis client
├── events/          # Event ingestion, validation, transactional outbox relay
├── notifications/   # Rule engine, preference evaluation, lifecycle state machine, scheduler
├── providers/       # Channel provider protocols + SMTP/mock/webhook adapters + failover selector
├── reliability/     # Retry/backoff/Retry-After, idempotency, rate limiting, DLQ, HMAC signing
├── templates/       # Sandboxed Jinja2 renderer + version resolution
├── workers/         # Consumer-group worker loops (event processor, email, webhook, sms, push, scheduler)
├── observability/   # Structured JSON logging, Prometheus metrics, OpenTelemetry setup
└── main.py          # FastAPI app factory, lifespan, middleware, router mounting (T-1+)
alembic/versions/    # DB migrations (never edit already-applied migrations)
config/rules/        # Declarative YAML notification rules
docker/              # Prometheus & Grafana provisioning
scripts/loadtest/    # Load-test scripts (M9)
tests/               # unit/, integration/, failure/, fixtures/
```

## Engineering Conventions

- **Simplicity first:** Choose the simplest design that satisfies a numbered requirement. Do **not** add generic repository/UoW wrappers, extra frameworks, or speculative abstractions.
- **Layer boundaries:** `api/routes/` contains **no** SQL queries, ORM calls, or Redis calls. Services (`events/`, `notifications/`, `reliability/`, `providers/`) must **not** depend on FastAPI `Request`/`Response`.
- **Imports:** Always import as `notifyflow.*`, never `src.notifyflow.*`.
- **Typing:** Full type hints on all public functions, services, and route handlers (`mypy` strict for `src/`).
- **Timestamps:** Always timezone-aware UTC (`datetime.now(UTC)`), serialized ISO-8601 (`Z` / `+00:00`). Reject naive datetimes.
- **IDs:** Prefixed ULID/UUID strings (`evt_...`, `ntf_...`, `att_...`, `whk_...`, `tpl_...`) per `docs/ARCHITECTURE.md` §4.1.
- **Errors:** Always use the standard error envelope in `docs/ARCHITECTURE.md` §5.1 (except `GET /health` and `/metrics`). Never swallow exceptions silently; always log degraded paths and failures with correlation IDs.
- **Security:**
  - Never store or log raw API keys or webhook signing secrets. Hash API keys; encrypt webhook secrets at rest (`Fernet`).
  - Validate outbound webhook URLs against SSRF rules (`docs/RELIABILITY_AND_FAILURE_MODES.md` §7).
  - Never commit `.env` or secrets. Document every new env var in `.env.example` and `docs/ARCHITECTURE.md`.
- **Traceability:** Tag tests (`FR-*`, `NFR-*`, `T-*`) and commits with Conventional Commits (e.g., `feat(events): add POST /events with outbox write (T-5, FR-1)`).
- **Patterns:** Read one existing route, service, and test before creating a new one.

## Rules of Engagement

1. **One task at a time.** Only work on the `T-x` the user names.
2. **Plan before code.** Restate the task, list exact files to create/modify, and flag open questions/ADRs. Wait for approval on anything non-trivial.
3. **Tests first (TDD).** Write failing tests from `T-x` acceptance criteria and `docs/SPEC.md` first; confirm they fail for the right reason before implementing.
4. **No scope creep or unapproved dependencies.** Do not add features, refactors, or packages outside `T-x`. Ask first.
5. **Respect the Won't list and cut order.** Do not build out-of-scope items (real SMS carrier, mobile app, marketing UI, Kafka/RabbitMQ cluster, frontend SPA).
6. **Never weaken tests.** Do not edit or delete existing tests just to pass. If a test looks wrong, explain why and ask.
7. **No guessing or hallucinating.** Verify installed library APIs/versions instead of inventing flags or methods. Say `"I don't know"` when unsure. If anything is in `docs/SPEC.md` Open Questions or marked `Proposed (Default)` in `docs/decisions/`, **STOP and ask**.
8. **Git safety & delivery:** Work on short-lived branches (`feat/t-x-short-name`). After verifying a task `T-x`, **commit and push** the branch to GitHub. If a diff tangles, revert (`git restore .`) and retry with a clearer plan.
9. **Confirm before starting a new task:** Before coding any new `T-x`, present the planned changes, files, dependencies, and decisions first and wait for owner confirmation.

## Definition of Done (Per Task)

- [ ] Every acceptance criterion for `T-x` in `docs/PLAN.md` passes with automated tests (happy path + edge/error cases).
- [ ] `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, and `uv run mypy src tests` pass.
- [ ] Manual verification done where applicable (`curl`, Mailpit UI, Redis CLI, Docker logs).
- [ ] Diff is clean: no unrelated edits, debug prints, `TODO` placeholders, mocked-out prod logic, or secrets.
- [ ] `docs/PLAN.md` (status + traceability table), `docs/PROGRESS.md`, and `docs/LEARNING.md` (3-line entry) updated.
- [ ] Changes committed and pushed to GitHub (`origin`) on the task branch.
- [ ] Final report includes: files changed, verification commands & actual output, AC status, and **notes / uncertainties**.
