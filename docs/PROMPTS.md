# PROMPTS: Ready-to-Use AI Agent Prompts for NotifyFlow

> Tailored `C-G-C-A-O-P` prompts based on `directing-an-ai-coding-agent.md` §8 & §18.
> **Rule:** Start a **fresh session per task** whenever possible.

---

## 1. Start-of-Session Orientation

```text
Read AGENTS.md, docs/PROGRESS.md, and Task [T-x] in docs/PLAN.md (plus any linked
SPEC FR/NFR and ADRs). Tell me:
1. Where we are right now
2. What [T-x] requires and its acceptance criteria
3. Any Open Questions or Proposed (Default) ADRs blocking [T-x]
4. Your step-by-step plan and exact files you will create/modify
Do NOT write any code yet.
```

---

## 2. Workhorse Task Implementation Prompt (`C-G-C-A-O-P`)

```text
Task [T-x]: [exact title from docs/PLAN.md] (implements [FR-x / NFR-x]).

Context:
- Read AGENTS.md, docs/PROGRESS.md, and the [T-x] entry in docs/PLAN.md.
- Relevant architecture/contracts: docs/ARCHITECTURE.md §[section]
- Existing pattern to follow: [e.g., src/notifyflow/api/routes/events.py]

Goal: [1–2 sentence outcome].

Constraints:
- Strictly respect layer boundaries (no SQL/Redis in api/routes/; no FastAPI in services).
- Always import as `notifyflow.*`.
- No new dependencies without asking me first.
- Keep it minimal; no speculative abstractions.

Acceptance criteria:
- Per Task [T-x] in docs/PLAN.md (and SPEC.md [FR-x]).

Out of scope:
- Per Task [T-x] "Out of scope" in docs/PLAN.md.

Process:
1. Restate the task, flag any ambiguity/Proposed ADR, and list files to create/edit. Wait for my OK.
2. Write FAILING tests first from the acceptance criteria; run them to prove they fail for the right reason.
3. Implement until tests pass.
4. Run `uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy src tests`.
5. Update docs/PLAN.md (status + traceability), docs/PROGRESS.md, and docs/LEARNING.md (3 lines).
6. Report: files changed, exact command outputs, AC checklist (met / not met / unverified), and anything uncertain.
If anything is ambiguous or conflicts between docs, STOP and ask instead of guessing.
```

---

## 3. Ready-to-Paste Prompt for Task `T-1` (First Coding Task!)

```text
Task T-1: Project Tooling, FastAPI App Factory & GET /health (implements NFR-10).

Context:
- Repository scaffold & docs exist in c:\Users\user\Documents\artifacts\notifyflow.
- No pyproject.toml or app code exists yet.
- Confirmed Python version: [REPLACE: 3.12 OR 3.14].
- ADR-001 status: [REPLACE: Accepted OR confirm choices].

Goal:
Initialize a minimal, working FastAPI package (`notifyflow`) managed by `uv` with
ruff, mypy (strict on src/), pytest, error envelope handlers, UTC clock helper,
prefixed ID generator, GET /health, and GitHub Actions CI.

Constraints:
- Import package as `notifyflow.*` (src layout).
- Use the standard error envelope in docs/ARCHITECTURE.md §5.1.
- No DB, Redis, Docker, auth, or event endpoints yet.
- Verify installed package versions instead of guessing.

Acceptance criteria:
- GET /health returns 200 {"status": "ok", "version": "0.1.0"}.
- Domain/HTTP/unhandled errors return the standard JSON error envelope with request_id.
- UTC helper rejects timezone-naive datetimes.
- Prefixed ID helper generates valid sortable `evt_`, `ntf_`, `att_`, `whk_`, `tpl_` IDs.
- `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, and `uv run mypy src tests` all pass.
- `.github/workflows/ci.yml` runs lint, format check, typecheck, and unit tests.

Out of scope: PostgreSQL, Redis, Docker Compose, Alembic, authentication, events.

Process:
1. Reply with your plan, exact dependencies + versions, and file list. Wait for my OK.
2. Write failing unit tests first.
3. Implement cleanly until all checks pass.
4. Summarize files changed, actual command outputs, and uncertainties.
```

---

## 4. Critical Spec / ADR Review Prompt

```text
Read docs/SPEC.md and docs/decisions/README.md as a skeptical senior distributed-systems engineer.
Do NOT edit any files. Report:
1. Ambiguities or unstated assumptions
2. Missing edge cases or race conditions
3. Contradictions between SPEC.md, ARCHITECTURE.md, and RELIABILITY_AND_FAILURE_MODES.md
4. Requirements that are not yet testable as written
5. Anything over-engineered for a solo v1 build
Be blunt — I want gaps, not reassurance.
```

---

## 5. Fresh-Session Skeptical Code Review

```text
Review the latest commit / diff against Task [T-x] in docs/PLAN.md and [FR-x] in docs/SPEC.md.
Act as a skeptical senior engineer. Do NOT modify code. List:
- Bugs or race conditions (especially DB tx / Redis XACK ordering)
- Missing edge cases or security issues (SSRF, secrets, injection, auth)
- Weak or modified tests (tests that can't fail)
- Scope creep / out-of-scope edits / unnecessary abstractions
Cite exact file paths and line numbers.
```

---

## 6. Debugging Prompt

```text
Bug: [one-line symptom]
Expected: [what should happen]
Actual: [what actually happened]
Reproduce: [exact curl / pytest command]
Error output: [paste REAL traceback / logs]
Tried: [what you already ruled out]

Process:
1. Do NOT change code yet. Give 2–3 ranked hypotheses and how to confirm each.
2. Write a FAILING test reproducing the bug.
3. Propose the minimal root-cause fix (no swallowing errors or band-aids).
```

---

## 7. Traceability & Gap Audit

```text
Audit the repository against docs/SPEC.md and docs/PLAN.md.
For every FR-* and NFR-*, report: Implemented / Partial / Missing, exact file path(s),
and test file/name proving it. Flag any code that traces to no requirement, and any
requirement missing negative/edge-case tests. Be blunt.
```

---

## 8. End-of-Session Handoff

```text
Update docs/PROGRESS.md (Done, In progress, Decisions made, Known issues, Next steps, Gotchas),
update docs/PLAN.md statuses + traceability rows, and append a 3-line entry to docs/LEARNING.md.
Keep it concise and strictly factual.
```

---

## 9. Learning / Tutor Prompt

```text
Explain [file path] to me as a junior backend engineer learning distributed systems.
For each key decision (e.g., SKIP LOCKED, XACK placement, HMAC verify, Lua script):
1. What it does
2. Why it's done this way
3. Give a concrete tiny example of the bug that happens without it
Then ask me 3 quiz questions and wait for my answers before grading them.
```
