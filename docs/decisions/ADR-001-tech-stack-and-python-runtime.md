# ADR-001: Tech Stack & Python Runtime

- **Date:** 2026-12-19
- **Status:** `Proposed (Default)` — *Owner must confirm Python `3.12` vs `3.14` (`OQ-1`)*

## Context
NotifyFlow requires an async backend framework, durable relational storage with JSONB and row locking, a broker, structured observability, containerization, and fast deterministic tooling for a solo developer working with AI coding agents. Local environment currently has `uv 0.12.13`, `Python 3.14.3`, and `Docker 29.9.3`.

## Options Considered

1. **Python 3.12 (Docker/CI) + FastAPI + SQLAlchemy 2.x (async) + `asyncpg` + PostgreSQL 16 + Redis 7 + `uv`** *(Recommended Default)*
   - *Pros:* Proven wheel availability for `asyncpg`, `cryptography`, `opentelemetry-*`, `pydantic`; matches FastAPI's async model; matches sibling portfolio projects.
   - *Cons:* Differs from the host's installed `3.14.3` unless `uv` installs `3.12` or dev runs in Docker.
   - *Wrong choice if:* You strongly prefer running everything natively on `3.14.3` without installing another Python version.
2. **Python 3.14 (host + Docker/CI) + same stack**
   - *Pros:* Zero extra Python version download; uses latest interpreter already installed.
   - *Cons:* Some observability/C-extension wheels (`asyncpg`, OpenTelemetry gRPC exporter) can lag or require source builds on newer minor releases.
3. **Go or TypeScript/Node**
   - *Pros:* High concurrency out of the box (Go).
   - *Cons:* Contradicts the scope document (§30) which explicitly specifies Python + FastAPI + asyncio + Pydantic + SQLAlchemy.

## Decision
Use **FastAPI + Pydantic v2 + SQLAlchemy 2.x (async) + `asyncpg` + Alembic + PostgreSQL 16 + Redis 7 + `uv` + `ruff` + `mypy` + `pytest`**. Recommend pinning **Python `3.12`** in `.python-version`, Docker, and CI — pending owner confirmation of `OQ-1`.

## Consequences
- `+` Fast, deterministic dependency resolution with `uv.lock`
- `+` Strong typing and async I/O suited for webhook/SMTP fan-out
- `-` Need to verify wheel builds if owner chooses `3.14`
- **What would change this decision:** Confirming all locked dependencies install cleanly on `3.14` in Docker + GitHub Actions.
