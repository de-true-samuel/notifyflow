# NotifyFlow Documentation Hub

This directory is the single source of truth for **what** NotifyFlow builds, **how** it is designed, **why** key decisions were made, and **how** humans and AI coding agents coordinate development without ambiguity or drift.

## Reading Order (For Both Humans & Agents)

1. **[../AGENTS.md](../AGENTS.md)** — Permanent rules, commands, layer boundaries, and Definition of Done.
2. **[PROGRESS.md](PROGRESS.md)** — Live status, decisions locked in, known issues, and next steps.
3. **[PROBLEM.md](PROBLEM.md)** — Phase 0: Problem statement, users, MoSCoW scope, constraints, assumptions, and open questions.
4. **[SPEC.md](SPEC.md)** — Phase 1: Single source of truth for **WHAT** (`FR-*`, `NFR-*`, Given/When/Then acceptance criteria, edge cases, glossary).
5. **[ARCHITECTURE.md](ARCHITECTURE.md)** — Phase 2: **HOW** (tech stack, layout, Mermaid diagrams, full DB schema, API contracts, error envelope, broker, security, observability, deployment).
6. **[decisions/README.md](decisions/README.md)** — Architecture Decision Records (`ADR-001`–`ADR-012`). Check status (`Proposed (Default)` vs `Accepted`) before coding!
7. **[RELIABILITY_AND_FAILURE_MODES.md](RELIABILITY_AND_FAILURE_MODES.md)** — Deep dive on delivery guarantees, transactional outbox, idempotency, retries, DLQ, provider failover, webhook signing, SSRF, and signature failure scenarios.
8. **[PLAN.md](PLAN.md)** — Phase 3: Milestones (`M0`–`M9`), vertical-slice tasks (`T-1`–`T-38`), cut order, and full traceability table.
9. **[IMPLEMENTATION_GUIDE.md](IMPLEMENTATION_GUIDE.md)** — Ordered phase/sub-phase execution playbook, decision gates, and close-out checklists.
10. **[TESTING_AND_LOAD.md](TESTING_AND_LOAD.md)** — Unit, integration, failure-injection, duplicate-event, and load-testing plan (`10k` → `100k` → `1M`).
11. **[PROMPTS.md](PROMPTS.md)** — Ready-to-paste `C-G-C-A-O-P` prompts for orientation, task implementation, reviews, debugging, and audits.
12. **[LEARNING.md](LEARNING.md)** — 3-line session reflections + distributed-systems learning checklist.
13. **[DOC_REVIEW.md](DOC_REVIEW.md)** — Honest self-review of this documentation suite against `directing-an-ai-coding-agent.md`.
14. **[TECH_STACK_AND_SETUP.md](TECH_STACK_AND_SETUP.md)** — Complete checklist of host tools, Python packages, Docker images, ports, env vars, and verification commands (PowerShell & Bash).

## Original Scope Reference

- **[Event-Driven_Notification_Platform.md](Event-Driven_Notification_Platform.md)** — The original project scope document supplied by the owner. Preserved untouched for provenance.

## How Documents Relate (Traceability Chain)

```text
Event-Driven_Notification_Platform.md (raw scope)
  → PROBLEM.md (why, users, MoSCoW, constraints, open questions)
    → SPEC.md (FR-*, NFR-*, Given/When/Then ACs, glossary)
      → ARCHITECTURE.md + decisions/ADR-*.md (how + recorded trade-offs)
        → RELIABILITY_AND_FAILURE_MODES.md + TESTING_AND_LOAD.md (behavioral depth)
          → PLAN.md + IMPLEMENTATION_GUIDE.md (tasks T-1..T-38 + traceability)
            → Code (src/notifyflow/) + Tests (tests/) + Commits
```

## Rule for Resolving Conflicts

1. `SPEC.md` wins over `PROBLEM.md` and `Event-Driven_Notification_Platform.md` for **what** to build.
2. `ARCHITECTURE.md` and `Accepted` ADRs win for **how** to build.
3. If two documents disagree, **stop and ask the owner** (do not silently pick one), then update the stale document in the same commit.
4. Anything marked **`Proposed (Default)`** in `decisions/` or listed under **Open Questions** in `SPEC.md` requires owner confirmation before being locked into code.
