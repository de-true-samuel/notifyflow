# IMPLEMENTATION_GUIDE: Phase-by-Phase Execution Playbook

> Coordinates execution order, **decision gates**, TDD loop discipline, and phase close-out checks for both the owner and AI coding agents. Detailed task definitions live in [PLAN.md](PLAN.md).

---

## Global Working Loop (Every Single Task `T-x`)

Follow `directing-an-ai-coding-agent.md` §9 strictly:

```text
1. SELECT   Pick ONE task T-x from PLAN.md (fresh session!).
2. GATE     Check if T-x depends on an Open Question (OQ-*) or Proposed ADR.
            If YES → STOP and resolve with owner first.
3. BRIEF    Paste the C-G-C-A-O-P prompt (docs/PROMPTS.md).
4. PLAN     Agent lists exact files + approach. Owner reviews & approves.
5. TESTS    Agent writes failing tests from acceptance criteria FIRST.
            Run pytest → verify they fail for the RIGHT reason.
6. BUILD    Agent implements minimal code until tests pass.
7. VERIFY   Run pytest + ruff check + ruff format --check + mypy + manual check.
8. REVIEW   Inspect full git diff (watch §10.2 red flags!).
9. COMMIT   Conventional Commit tagged with IDs (e.g., feat(events): ... (T-6, FR-1)).
10. LOG     Update PLAN.md (status + traceability), PROGRESS.md, LEARNING.md (3 lines).
```

---

## Phase Gates & Close-Out Checklists

### Phase 0 → Phase 1 Gate (MUST Complete Before `T-1`)
- [x] `PROBLEM.md`, `SPEC.md`, `ARCHITECTURE.md`, `PLAN.md`, `AGENTS.md`, ADRs written & pushed.
- [ ] Owner confirms **`OQ-1` / `ADR-001`** (Python `3.12` vs `3.14`).
- [ ] Owner confirms **`ADR-002`** (Redis Streams), **`ADR-003`** (Transactional Outbox), **`ADR-011`** (API-key auth / `OQ-8`).
- [ ] Owner skims `SPEC.md` §8 Open Questions (`OQ-2`–`OQ-7`) and approves or edits defaults.
- [ ] Flip approved ADRs from `Proposed (Default)` → `Accepted`.

---

### Phase 1: Walking Skeleton & Auth (`M1`: `T-1` → `T-2` → `T-3` → `T-4`)
**Gate:** `OQ-1` (`T-1`), `OQ-8` (`T-4`).
- `T-1`: Project tooling, FastAPI factory, `/health`, error envelope, CI.
- `T-2`: Docker Compose (`postgres`, `redis`, `mailpit`), `/ready`.
- `T-3`: SQLAlchemy models + Alembic `001_initial_schema`.
- `T-4`: Hashed API-key auth + RBAC scopes + `scripts/create_api_key.py`.

**Phase 1 Close-Out:**
- [ ] `docker compose up --build` starts healthy; `/health` = `200`, `/ready` = `200`.
- [ ] `alembic upgrade head` & `downgrade base` & `upgrade head` succeed.
- [ ] `pytest`, `ruff`, `mypy` pass locally and in GitHub Actions CI.
- [ ] `PLAN.md`, `PROGRESS.md`, `LEARNING.md` updated and pushed.

---

### Phase 2: Event Ingestion & Outbox (`M2`: `T-5` → `T-6` → `T-7` → `T-8`)
**Gate:** `OQ-5` (`T-6`).
- `T-5`: Event schemas + canonical hash.
- `T-6`: `POST /events` (`202` + duplicate + `409` conflict + outbox).
- `T-7`: `GET /events/{id}`.
- `T-8`: Outbox relay worker (`SKIP LOCKED` → `events:ingest`).

**Phase 2 Close-Out:**
- [ ] Manual curl: `POST /events` twice with same `event_id` returns `202` then `200 duplicate`.
- [ ] Stopping Redis temporarily still returns `202` on `POST /events`; starting Redis drains outbox automatically.
- [ ] Docs updated, committed, pushed, CI green.

---

### Phase 3: Rules, Preferences, Templates & Fan-Out (`M3`: `T-9` → `T-10` → `T-11` → `T-12` → `T-13`)
**Gate:** `OQ-2`, `OQ-3`, `OQ-4`, `OQ-6`.
- `T-9`: YAML rules loader & matcher.
- `T-10`: Preferences service & API.
- `T-11`: Versioned sandboxed Jinja2 templates + seeding + `GET /templates`.
- `T-12`: State machine guard (`8` states).
- `T-13`: Idempotent event processor / fan-out.

**Phase 3 Close-Out:**
- [ ] Reprocessing same `event_id` creates **0** duplicate notifications.
- [ ] Disabling SMS suppresses SMS (`CANCELLED: suppressed_by_preference`).
- [ ] SSTI test payload blocked by `SandboxedEnvironment`.
- [ ] Docs updated, committed, pushed, CI green.

---

### Phase 4: Workers & First Real Delivery (`M4`: `T-14` → `T-15` → `T-16` → `T-17` → `T-18`)
**Gate:** Approve `aiosmtplib` dependency before `T-16`.
- `T-14`: `StreamConsumer` base (`XREADGROUP`, `XAUTOCLAIM`, `SIGTERM`).
- `T-15`: Provider protocols + fault-injectable mock adapters.
- `T-16`: `SmtpEmailProvider` (Mailpit).
- `T-17`: `delivery_worker.py` + Compose channel workers.
- `T-18`: `GET /notifications/{id}`, `POST /retry`, `POST /cancel`.

**Phase 4 Close-Out:**
- [ ] **First full vertical slice works!** `POST /events (order.created)` → real email visible in Mailpit (`:8025`).
- [ ] `delivery_attempts` populated with latency & provider name.
- [ ] Docs updated, committed, pushed, CI green.

---

### Phase 5: Reliability Core (`M5`: `T-19` → `T-20` → `T-21` → `T-22`)
**Gate:** `OQ-7` (`T-22`), confirm `cryptography` dependency if not added in `T-4`.
- `T-19`: Retry backoff/jitter/`Retry-After`/HTTP classifier.
- `T-20`: DLQ (`notifications:dlq`) + non-blocking `RETRYING` in worker.
- `T-21`: Redis Lua rate limiter (per provider & per webhook endpoint).
- `T-22`: Webhook CRUD API + `Fernet` secret encryption + SSRF validator.

**Phase 5 Close-Out:**
- [ ] `GET /webhooks` never returns `signing_secret` or ciphertext.
- [ ] `POST /webhooks` rejects `http://169.254.169.254/` with `422 SSRF_BLOCKED`.
- [ ] Rate-limited messages do **not** burn `attempt_count`.
- [ ] Docs updated, committed, pushed, CI green.

---

### Phase 6: Webhook Delivery & Failover (`M6`: `T-23` → `T-24` → `T-25` → `T-26` → `T-27`)
- `T-23`: `HMAC-SHA256` signer & verifier.
- `T-24`: `HttpWebhookProvider` + send-time SSRF re-check + webhook fan-out.
- `T-25`: Dev `webhook-sink` + Compose `worker-webhook`.
- `T-26`: Per-endpoint RL & pre-send preference re-check verification.
- `T-27` *(Should)*: Passive failover & circuit breaker.

**Phase 6 Close-Out:**
- [ ] `webhook-sink` cryptographically verifies `X-Signature` & `X-Timestamp`.
- [ ] `302` redirect to private IP is blocked.
- [ ] Docs updated, committed, pushed, CI green.

---

### Phase 7: Scheduling, Observability & Admin (`M7`: `T-28` → `T-29` → `T-30` → `T-31`)
- `T-28` *(Should)*: Unified scheduler worker (`PENDING` + `RETRYING`).
- `T-29`: Structured JSON logging + correlation IDs + redaction.
- `T-30`: Prometheus `/metrics` + `/admin/*` + Grafana dashboard JSON.
- `T-31` *(Should)*: Optional OpenTelemetry tracing.

**Phase 7 Close-Out:**
- [ ] Delayed event (`scheduled_for = now + 5s`) delivers after 5s; cancel before 5s prevents send.
- [ ] Worker metrics appear accurately (verify whether multiprocess/per-worker scrape port is needed during `T-30`!).
- [ ] `--profile monitoring` brings up Prometheus + Grafana cleanly.
- [ ] Docs updated, committed, pushed, CI green.

---

### Phase 8: Signature Proofs & Audit (`M8`: `T-32` → `T-33`)
- `T-32`: Full `tests/failure/` suite proving Scenario A, Scenario B, Redis outage, `XAUTOCLAIM`, `429 Retry-After`, rate limiting, SSRF redirect.
- `T-33`: Fresh-session traceability audit against `SPEC.md` + security pass + runnable demo script.

**Phase 8 Close-Out (MVP Release Ready!):**
- [ ] Fresh-session skeptical code review completed.
- [ ] Every `[MUST]` row in `PLAN.md` traceability table is `✅ Done` with passing tests.
- [ ] Zero secrets in repo history; README tested from a clean clone.

---

### Phase 9: Load Testing & Stretch (`M9`: `T-34`–`T-38`)
**Gate:** `OQ-9` (`T-34`). Follow cut order in `PLAN.md` if time-constrained.
- [ ] Fill out scaling curve table (`1, 2, 4, 8, 16` workers) in `docs/TESTING_AND_LOAD.md` with honest bottleneck analysis.
- [ ] Only attempt `T-35`–`T-38` after `M8` + `T-34` are green!
