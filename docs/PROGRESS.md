# PROGRESS — Session Handoff Log

> Read this first at the start of every session. Update it at the end of every session (per `directing-an-ai-coding-agent.md` §11.2). Keep it concise and factual.

## Last Updated
2026-12-19

## Done
- **M0 (Discovery, Spec, Architecture, Planning, Scaffold):**
  - Created repository directory structure (`src/notifyflow/*`, `alembic/versions/`, `config/rules/`, `docker/`, `scripts/loadtest/`, `tests/{unit,integration,failure,fixtures}/`) with `.gitkeep` markers.
  - Wrote `.gitignore`, `.env.example`, `README.md`, `AGENTS.md`.
  - Wrote full documentation suite: `docs/README.md`, `docs/PROBLEM.md`, `docs/SPEC.md`, `docs/ARCHITECTURE.md`, `docs/RELIABILITY_AND_FAILURE_MODES.md`, `docs/TESTING_AND_LOAD.md`, `docs/PLAN.md`, `docs/IMPLEMENTATION_GUIDE.md`, `docs/LEARNING.md`, `docs/PROMPTS.md`, `docs/DOC_REVIEW.md`.
  - Drafted 12 ADRs (`ADR-001`–`ADR-012`), all clearly marked `Proposed (Default)` for owner confirmation.
  - Preserved original scope file `docs/Event-Driven_Notification_Platform.md` untouched.

## In Progress
- **Owner review of Open Questions & ADRs** before starting `T-1`.

## Decisions Made (Confirmed by Owner)
- None locked in yet! All 12 ADRs are currently `Proposed (Default)`.

## Pending Owner Confirmations (Blockers Before Coding)
- **`OQ-1` / `ADR-001`:** Confirm Python `3.12` (Docker/CI default) vs `3.14` (installed locally).
- **`ADR-002`, `ADR-003`, `ADR-011`:** Confirm Redis Streams, Transactional Outbox, and API-key auth before `M1`.
- **`OQ-2`–`OQ-8`:** Review table in `docs/SPEC.md` §8 before affected tasks (`T-4`, `T-6`, `T-10`, `T-11`, `T-20`).

## Known Issues / Tech Debt
- No `pyproject.toml`, Docker Compose, CI workflow, or application code yet (intentionally deferred to `T-1`–`T-3`).
- Local machine has Python `3.14.3` installed; no Python `3.12` currently installed locally (uv can fetch it automatically once confirmed).

## Next Steps
1. Owner reviews `docs/SPEC.md` §8 Open Questions and flips agreed ADRs in `docs/decisions/` from `Proposed (Default)` to `Accepted`.
2. Start a fresh session using the **T-1** prompt in `docs/PROMPTS.md` (`pyproject.toml`, `uv`, `ruff`, `mypy`, `pytest`, `GET /health`, GitHub Actions CI).
3. Proceed vertically through `M1` → `M2` → `M3` → `M4` → `M5` → `M6` → `M7` → `M8` → `M9`.

## Gotchas for Next Session
- Always import as `notifyflow.*` (never `src.notifyflow.*`).
- Repo lives at `c:\Users\user\Documents\artifacts\notifyflow` (separate from other projects in `artifacts/`).
- Do **not** commit `.env` or real secrets. Do **not** modify `docs/Event-Driven_Notification_Platform.md`.
- Check `directing-an-ai-coding-agent.md` discipline: **plan before code, tests first (TDD), one `T-x` task per session.**
