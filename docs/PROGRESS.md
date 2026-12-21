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

## In Progress
- None (awaiting review/commit of `feat/t-1-tooling-health` and owner OK before starting `T-2`).

## Decisions Made (Confirmed by Owner)
- **`ADR-001` / `OQ-1`:** Python `3.12`, FastAPI + Pydantic v2 + SQLAlchemy 2.x (async) + `asyncpg` + Alembic + PostgreSQL 16 + Redis 7 + `uv` + `ruff` + `mypy` + `pytest`.
- **`ADR-002`:** Redis Streams (`events:ingest`, per-channel streams, `notifications:dlq`).
- **`ADR-003`:** Transactional Outbox (`outbox_events` + `FOR UPDATE SKIP LOCKED` relay).
- **`ADR-011` / `OQ-8`:** Hashed API keys (`SHA-256`) with single-tenant RBAC scopes (`producer`, `preferences`, `admin`).
- **`OQ-2`–`OQ-7`, `OQ-9`:** Accepted proposed defaults in `docs/SPEC.md` §8 (no `recipients` table in `T-3`).
- **ID Generation (`T-1`):** Stdlib Crockford Base32 monotonic ULID (no `python-ulid`).
- **Local Env Plan:** Stop host service on port `5432` before `T-2` (keep Compose PG on `5432:5432`); skip `gh auth status`; agent may create `.env` from `.env.example` (verifying gitignored) with generated local dev secrets when needed (`T-2`/`T-4`/`T-22`).
- **Workflow Rules:** Before starting any new task, **always present planned changes and decisions first** and wait for OK. After completing and verifying every `T-x`, **commit and push to GitHub** and **always include notes/uncertainties** in the final report.
- **Test HTTP Client (`T-1`):** Use `httpx2` in `dev` deps instead of `httpx` to avoid `starlette 1.11.2` deprecation warning in `TestClient`.

## Pending Owner Confirmations (Before Later Tasks)
- Remaining ADRs (`ADR-004`–`ADR-010`, `ADR-012`) are still `Proposed (Default)` — confirm before the task that locks each one in (`T-6`, `T-10`, `T-11`, `T-14`, `T-15`, `T-19`, `T-21`, `T-22`, `T-28`).
- Approve `aiosmtplib` before `T-16` and `cryptography` before `T-22`.

## Known Issues / Tech Debt
- Host port `5432` is currently occupied (PID `9244`) — stop it before `T-2`.

## Next Steps
1. Review and commit/merge `feat/t-1-tooling-health` (optional push to trigger GitHub Actions CI).
2. Present `T-2` plan, files, dependencies (`sqlalchemy[asyncio]`, `asyncpg`, `redis`, `pytest-asyncio`), and decisions — **wait for owner OK before coding `T-2`**.
3. Before `T-2` runs Compose: stop host service on port `5432` and create `.env` from `.env.example` (verified gitignored).

## Gotchas for Next Session
- Always import as `notifyflow.*` (never `src.notifyflow.*`).
- On Windows PowerShell, use `curl.exe` instead of `curl`.
- `C:\Users\user\.local\bin` isn't on PATH; always invoke Python/tools via `uv run ...`.
- Do **not** commit `.env` or real secrets. Do **not** modify `docs/Event-Driven_Notification_Platform.md`.
- Always outline planned changes and decisions **before** starting a new `T-x` task.
