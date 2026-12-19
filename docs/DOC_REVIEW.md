# DOC_REVIEW: Self-Audit Against `directing-an-ai-coding-agent.md`

> Honest review performed immediately after drafting the documentation suite, comparing every file against the instructions, checklists (§17), failure modes (§15), traceability (§12), and task-sizing rules (§6) in `Journal/Notes/directing-an-ai-coding-agent.md`.

---

## 1. "Before You Start a Project" Checklist (§17)

| Checklist Item | Status | Evidence / Note |
|---|---|---|
| Problem statement written (users, pain, success measure) | ✅ Done | `docs/PROBLEM.md` §1 |
| Scope: Must / Should / Could / **Won't** listed | ✅ Done | `docs/PROBLEM.md` §4 & `docs/SPEC.md` §2 |
| Requirements have IDs & testable ACs (incl. edge cases) | ✅ Done | `docs/SPEC.md` `FR-1`–`FR-23`, `NFR-1`–`NFR-10` + §8.1 examples |
| Data model sketched | ✅ Done | `docs/PROBLEM.md` §5 & `docs/ARCHITECTURE.md` §4 (full ER + indexes) |
| Constraints, assumptions & Open Questions recorded | ✅ Done | `docs/PROBLEM.md` §6–§7 & `docs/SPEC.md` §8 (`OQ-1`–`OQ-10`) |
| Tech choices made *with reasons* (ADRs) | ⚠️ Proposed | `ADR-001`–`ADR-012` drafted, **all `Proposed (Default)` until owner confirms** |
| API contracts / interfaces defined | ✅ Done | `docs/ARCHITECTURE.md` §5 (error envelope + request/response JSON shapes) |
| Plan broken into small vertical-slice tasks; walking skeleton first | ⚠️ Mostly | `docs/PLAN.md` (`T-1`–`T-38`), see critique #3 below |
| `AGENTS.md` written & concise | ✅ Done | `AGENTS.md` (84 lines — scannable, non-bloated) |
| Git repo initialized; tests/lint/CI set up | ⚠️ Partial | Git repo initialized & pushed; `pyproject.toml`/tests/CI intentionally in `T-1` |

---

## 2. Concrete Bugs Caught & Fixed During This Review Pass

1. **Broken task cross-references in `SPEC.md` §8 (`OQ-6`, `OQ-7`, `OQ-2`):**
   - `OQ-6` pointed to `T-36` (Secret Rotation) instead of `T-35` (Template CRUD). **Fixed.**
   - `OQ-7` pointed to `T-20` (DLQ) instead of `T-22` (Webhook CRUD). **Fixed.**
   - `OQ-2` missed `T-13` (fan-out) and `T-26` (pre-send preference check). **Fixed.**
2. **Missing `OQ-10` in `PROBLEM.md` §7:** `SPEC.md` listed `OQ-10` (hosting target), while `PROBLEM.md` stopped at `OQ-9`. **Fixed.**
3. **Missing JSON response contracts in `ARCHITECTURE.md` §5.4:** Initially only `POST /events`, `POST /webhooks`, and `PUT /preferences` had exact JSON examples; `GET /events/{id}`, `GET /notifications/{id}`, `POST /retry`, and all four `/admin/*` endpoints lacked shapes (would invite field-name drift between routes and tests). **Fixed.**
4. **Subtle state-machine retry-budget bug on `POST /notifications/{id}/retry`:** Saying "resets retry cycle while keeping `attempt_number` monotonic" without defining how `attempt_count < max_attempts` works would have caused a replayed DLQ notification to bounce right back to `DEAD_LETTER` after 1 failure! **Fixed:** explicitly specified `max_attempts = attempt_count + RETRY_MAX_ATTEMPTS` in `ARCHITECTURE.md` and `RELIABILITY_AND_FAILURE_MODES.md`.
5. **Missing concrete input/output examples in `SPEC.md` (§8.3 of guide):** Added §8.1 table covering `event_type` regex, `event_id` regex, UTC vs naive timestamps, `idempotency_key` format, and `Retry-After` capping. **Fixed.**
6. **Typo in `ARCHITECTURE.md` Mermaid diagram:** `transient transient marker` → `transient failure marker`. **Fixed.**
7. **Oversized `T-30` flagged:** Added explicit split guidance (`T-30a` metrics/admin, `T-30b` Prometheus/Grafana provisioning) so diffs stay reviewable. **Fixed.**

---

## 3. Honest Critique: Where This Documentation Could Still Be Better

These are real gaps left intentionally honest (not hidden):

1. **You (the human) were NOT interviewed first (§3.9).**
   The scope doc (`Event-Driven_Notification_Platform.md`) is detailed, so I bypassed the "ask one question at a time" interview and drafted `Proposed (Default)` ADRs + `OQ-1`–`OQ-10` instead. That means **all 12 decisions are currently *my* recommendations, not *your* confirmed decisions.** Don't skip reviewing them before `T-1`.
2. **Volume / Context-Weight Trade-off (§7.2 & §11.1):**
   The doc suite totals ~1,900 lines across core docs + ADRs (not counting the original 1,462-line scope doc). That maximizes accuracy and removes guesswork, **but** an AI agent reading *every* file at once will waste context. Mitigation: `AGENTS.md` is short (84 lines), and `PROMPTS.md` instructs agents to read only the specific `T-x`, linked `FR-*`, and relevant section — **discipline in prompts matters!**
3. **`T-1`–`T-4` are slightly horizontal before the first vertical slice (`T-17`):**
   Creating all 8 database tables in `T-3` upfront violates pure vertical slicing slightly (the guide prefers adding tables slice-by-slice). For a solo developer using Alembic, one clean `001_initial_schema` reduces migration churn — **trade-off chosen deliberately**, though if you prefer pure vertical slices, split `T-3` across `M2`/`M3`/`M5`.
4. **No explicit `docs/SCHEMA.sql` or OpenAPI YAML stub:**
   API contracts live in Markdown examples rather than a machine-checkable OpenAPI file. FastAPI generates OpenAPI automatically once routes exist, so verify generated `/openapi.json` against `ARCHITECTURE.md` §5 at the end of `M4` and `M6`.
5. **No `recipients` contact table DDL yet (depends on `OQ-3`):**
   If you choose Option B/C for `OQ-3`, add the `recipients` table column definition to `ARCHITECTURE.md` §4 before `T-3`.
6. **Worker Prometheus metrics scraping design is deferred to `T-30`:**
   In Python, multi-process workers cannot share Prometheus counters with the FastAPI process's `/metrics` endpoint without either `prometheus_client` multiprocess mode, per-worker HTTP metrics ports scraped by Prometheus, or querying Postgres/Redis. Decide that at `T-30` instead of discovering empty worker graphs later.
7. **Original scope doc mentions `notifications` `template_id` for webhooks vs email:**
   We correctly made `template_id` nullable for webhooks (raw JSON event payload signed) and `webhook_endpoint_id` nullable for email/SMS/push — double-check `T-3` migration enforces a sensible `CHECK` constraint (e.g., `channel = 'webhook' => webhook_endpoint_id IS NOT NULL`).
8. **Missing `README.md` webhook receiver verification snippet:**
   Once `T-23` is implemented, add a copy-paste 15-line Python verification snippet to `README.md` so portfolio visitors immediately see how merchants validate `X-Signature`.
