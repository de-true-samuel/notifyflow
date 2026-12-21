# NotifyFlow — Event-Driven Notification Platform

A distributed backend system for reliably delivering notifications (email, webhooks, SMS/push abstractions) triggered by application events. Built with Python 3.12, FastAPI, PostgreSQL 16, and Redis Streams.

> **Status:** MVP complete (`T-1` through `T-33`, Milestones `M0`–`M8`, all `12/12` ADRs accepted). Load testing and stretch goals (`M9`: `T-34`–`T-38`) remain optional. See [docs/PROGRESS.md](docs/PROGRESS.md) and [docs/PLAN.md](docs/PLAN.md).

## Core Principle

> **Application services publish events; NotifyFlow handles rules, preferences, templates, retries, rate limits, failover, scheduling, and delivery.**

## What This Project Implements

- **Event ingestion & transactional outbox (`FR-1`–`FR-4`):** `POST /events` (`202`/`200`/`409` idempotency + atomic `outbox_events`), `GET /events/{id}`, `FOR UPDATE SKIP LOCKED` relay worker (`worker-outbox`).
- **Rules, preferences & sandboxed templates (`FR-5`–`FR-7`):** declarative YAML rules (`config/rules/default.yaml`), `GET`/`PUT /users/{id}/preferences` (dual-check + mandatory `security`), versioned Jinja2 `SandboxedEnvironment` templates (`GET /templates`).
- **Lifecycle, workers & providers (`FR-9`–`FR-13`):** strict 8-state machine, independent Redis Streams workers (`worker-events`, `worker-email`, `worker-sms`, `worker-push`, `worker-webhook`), Mailpit SMTP + mock providers, passive `CircuitBreaker` + `FailoverProvider`.
- **Reliability & webhooks (`FR-14`–`FR-17`, `FR-19`):** exponential backoff + jitter + `Retry-After`, `notifications:dlq`, atomic Redis Lua sliding-window rate limiter, `GET`/`POST`/`DELETE /webhooks` (Fernet-encrypted secrets, `HMAC-SHA256` signing, dual-time SSRF guard, `follow_redirects=False`), local `webhook-sink`, durable PG `worker-scheduler`.
- **Security & observability (`FR-18`, `FR-20`–`FR-23`):** SHA-256 hashed API keys with RBAC scopes (`producer`, `preferences`, `admin`), structured JSON logging with secret redaction, Prometheus `GET /metrics`, 4 `/admin/*` endpoints, Grafana dashboard provisioning, zero-dependency W3C `traceparent` propagation.
- **Automated proof suites (`NFR-2`–`NFR-10`):** unit, integration, and `tests/failure/` chaos tests (Scenario A isolation/DLQ/replay, Scenario B duplicate burst/conflict/distinct, Redis outage recovery, `XAUTOCLAIM` crash recovery, `429 Retry-After` cap & `302` SSRF block).

## Repository Layout

```text
notifyflow/
├── AGENTS.md              # Permanent rules & conventions for AI coding agents
├── .env.example           # Documented environment variables (no secrets)
├── alembic/versions/      # Database migrations (001_initial_schema.py)
├── config/rules/          # Declarative YAML notification rules
├── docker/                # Prometheus & Grafana provisioning configs
├── docs/                  # Spec, architecture, 12 ADRs, plan, progress, learning log
├── scripts/               # create_api_key.py, webhook_sink.py, demo.py
├── src/notifyflow/        # Application package (api, core, db, events, notifications, ...)
└── tests/                 # unit/, integration/, failure/
```

## Quickstart

1. **Install dependencies & configure `.env`:**
   ```bash
   uv sync
   cp .env.example .env
   # Replace ADMIN_API_KEY_BOOTSTRAP and WEBHOOK_SECRET_ENCRYPTION_KEY in .env
   ```

2. **Boot the stack:**
   ```bash
   docker compose up --build -d
   # Optional local webhook sink (port 8090):
   docker compose --profile dev up -d webhook-sink
   # Optional Prometheus (9090) & Grafana (3000):
   docker compose --profile monitoring up -d prometheus grafana
   ```

3. **Run migrations & create API keys:**
   ```bash
   uv run alembic upgrade head
   uv run python scripts/create_api_key.py --name admin --scopes admin
   uv run python scripts/create_api_key.py --name producer --scopes producer
   ```

4. **Run the interactive demo against a running stack:**
   ```bash
   NOTIFYFLOW_PRODUCER_KEY=nf_live_... NOTIFYFLOW_ADMIN_KEY=nf_live_... uv run python scripts/demo.py
   ```
   Mailpit UI is available at `http://localhost:8025` (SMTP on `:1025`).

## Development & Verification Commands

```bash
uv run fastapi dev src/notifyflow/main.py
uv run pytest
uv run pytest tests/unit
uv run pytest tests/integration
uv run pytest tests/failure
uv run ruff check . && uv run ruff format --check .
uv run mypy src tests scripts/create_api_key.py scripts/webhook_sink.py scripts/demo.py
docker compose --profile dev --profile monitoring config -q
```

## Documentation Hub

Start with [docs/README.md](docs/README.md) for the full reading order: [docs/SPEC.md](docs/SPEC.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/RELIABILITY_AND_FAILURE_MODES.md](docs/RELIABILITY_AND_FAILURE_MODES.md), [docs/PLAN.md](docs/PLAN.md), [docs/TESTING_AND_LOAD.md](docs/TESTING_AND_LOAD.md), [docs/decisions/README.md](docs/decisions/README.md), [docs/PROGRESS.md](docs/PROGRESS.md), and [docs/LEARNING.md](docs/LEARNING.md).
