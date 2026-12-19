# NotifyFlow — Event-Driven Notification Platform

A distributed backend system for reliably delivering notifications (email, webhooks, SMS/push abstractions) triggered by application events. Built with Python, FastAPI, PostgreSQL, and Redis Streams.

> **Status:** Planning & architecture phase complete (scaffold + documentation only; no application code yet). See [docs/PROGRESS.md](docs/PROGRESS.md) and [docs/PLAN.md](docs/PLAN.md).

## Core Principle

> **Application services publish events; NotifyFlow handles rules, preferences, templates, retries, rate limits, failover, scheduling, and delivery.**

## What This Project Demonstrates

- Event-driven architecture & transactional outbox pattern
- Redis Streams consumer groups, `XACK`, pending-entry recovery (crash resilience)
- Idempotent event ingestion & delivery attempt tracking (at-least-once semantics)
- Independent per-channel workers (email, webhook, SMS, push)
- Exponential backoff with jitter, `Retry-After` respect, HTTP status classification, DLQ
- Cryptographically signed webhooks (`HMAC-SHA256` + timestamp replay protection) & SSRF defenses
- Per-provider and per-destination rate limiting + provider failover
- Versioned Jinja2 sandboxed templates & configurable notification rules
- Structured JSON logging, Prometheus metrics, Grafana dashboards, OpenTelemetry tracing
- Failure-injection tests & load-testing benchmarks (10k → 100k → 1M events)

## Repository Layout

```text
notifyflow/
├── AGENTS.md              # Permanent rules & conventions for AI coding agents
├── .env.example           # Documented environment variables (no secrets)
├── docs/                  # Full specification, architecture, ADRs, plan, runbooks
│   ├── decisions/         # Architecture Decision Records (ADR-001..ADR-012)
│   └── ...
├── src/notifyflow/        # Application package (empty scaffold until Task T-1+)
├── alembic/versions/      # Database migrations (empty until Task T-3+)
├── config/rules/          # Default YAML notification rules (added in Task T-9)
├── docker/                # Prometheus & Grafana configs (added in Milestone M7)
├── scripts/loadtest/      # Load-testing scripts (added in Milestone M9)
└── tests/                 # unit/, integration/, failure/, fixtures/
```

## Documentation Hub

Start with [docs/README.md](docs/README.md) for the full reading order:

| Document | Purpose |
|---|---|
| [AGENTS.md](AGENTS.md) | Permanent rules for AI coding agents (commands, boundaries, DoD) |
| [docs/PROBLEM.md](docs/PROBLEM.md) | Problem statement, users, MoSCoW scope, constraints, open questions |
| [docs/SPEC.md](docs/SPEC.md) | Single source of truth for **WHAT** (`FR-*`, `NFR-*`, acceptance criteria) |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | **HOW**: layout, Mermaid diagrams, DB schema, API contracts, security |
| [docs/RELIABILITY_AND_FAILURE_MODES.md](docs/RELIABILITY_AND_FAILURE_MODES.md) | Delivery guarantees, outbox, idempotency, retries, DLQ, SSRF, scenarios |
| [docs/PLAN.md](docs/PLAN.md) | Vertical-slice milestones (M0–M9), tasks (`T-1..T-38`), traceability table |
| [docs/IMPLEMENTATION_GUIDE.md](docs/IMPLEMENTATION_GUIDE.md) | Sub-phase execution order, decision gates, close-out checklists |
| [docs/TESTING_AND_LOAD.md](docs/TESTING_AND_LOAD.md) | Unit/integration/failure test matrix & load-test methodology |
| [docs/decisions/README.md](docs/decisions/README.md) | ADR index (all unconfirmed defaults marked `Proposed (Default)`) |
| [docs/PROGRESS.md](docs/PROGRESS.md) | Session-to-session handoff log |
| [docs/LEARNING.md](docs/LEARNING.md) | Engineering learning journal & concepts per milestone |
| [docs/PROMPTS.md](docs/PROMPTS.md) | Copy-paste `C-G-C-A-O-P` task prompts |
| [docs/DOC_REVIEW.md](docs/DOC_REVIEW.md) | Self-audit against the AI-agent direction guide |
| [docs/Event-Driven_Notification_Platform.md](docs/Event-Driven_Notification_Platform.md) | Original scope document (preserved unchanged) |

## Quickstart (Available After Milestone M1)

Tooling and Docker Compose are introduced in Tasks `T-1` and `T-2`. Once built:

```bash
cp .env.example .env
docker compose up --build
```
