# Testing & Load-Testing Strategy

> Verification plan for `FR-*` and `NFR-*` (per `directing-an-ai-coding-agent.md` §10 & §12, plus scope §32–§35).
> Every test should be tagged with its requirement/task IDs (e.g., `test_fr2_duplicate_event_id_creates_no_extra_notifications`).

---

## 1. Test Pyramid & Directory Layout

| Suite | Directory | External Deps | Target Runtime | Run Command |
|---|---|---|---|---|
| **Unit** | `tests/unit/` | None (pure Python + mocks) | < 5 seconds | `uv run pytest tests/unit` |
| **Integration** | `tests/integration/` | Real PostgreSQL + Redis (+ Mailpit/sink where relevant) | < 60 seconds | `uv run pytest tests/integration` |
| **Failure / Chaos** | `tests/failure/` | Real PostgreSQL + Redis + controllable fault mocks/sink | < 90 seconds | `uv run pytest tests/failure` |
| **Load Tests** | `scripts/loadtest/` | Full Compose stack (mock providers for bottleneck isolation) | Manual / benchmark | See §5 |

---

## 2. Unit Test Coverage Matrix (`tests/unit/`)

| Module / Area | Key Cases (Happy + Edge/Error) | Traces To |
|---|---|---|
| Event schemas | Valid event, missing `event_id` auto-gen, invalid `event_type` regex, naive timestamps rejected, oversized payload rejected, non-object payload rejected | `FR-1`, `NFR-5` |
| Canonical payload hash | Key order invariance, nested dict invariance, whitespace invariance, single value change yields different hash | `FR-2` |
| Rule engine | Single event → multiple channels, no matching rule, optional exact payload condition, invalid YAML fails fast, unknown channel fails fast | `FR-5` |
| Preference policy | Explicit allow/deny, missing row default policy, transactional bypass rule (`OQ-4`), invalid channel rejected | `FR-6` |
| Template renderer | Normal rendering, HTML autoescaping (`<script>` escaped), `StrictUndefined` raises `TEMPLATE_RENDER_ERROR`, SSTI payload (`__class__.__mro__`) blocked | `FR-7` |
| State machine | All legal transitions allowed; illegal transitions (`DELIVERED → SENDING`, `CANCELLED → QUEUED`, `DELIVERED → RETRYING`) raise domain error | `FR-9` |
| Retry & backoff | Exponential progression, cap at `max_delay`, jitter bounds `[0, capped]`, `Retry-After` int seconds, `Retry-After` HTTP-date, invalid `Retry-After` ignored, HTTP status classification matrix (`200/400/401/403/404/408/410/422/429/500/502/503/504/302`) | `FR-14` |
| Webhook signing | Deterministic `HMAC-SHA256` vector, `v1=` prefix, tamper detection on body or timestamp, constant-time verify helper | `FR-16` |
| SSRF validator | Blocks `127.0.0.1`, `::1`, `169.254.169.254`, `10.0.0.1`, `172.16.0.1`, `192.168.1.1`, `0.0.0.0`, `user:pass@host`, `file://`, `ftp://`, `http://` in prod; allows `WEBHOOK_ALLOWED_PRIVATE_HOSTS` in dev only | `FR-16`, `NFR-6` |
| API key crypto | Hash deterministic, prefix extraction, never matches wrong key, Fernet encrypt/decrypt round-trip & wrong-key failure | `FR-18`, `FR-16` |
| Provider failover | Healthy → degraded → unhealthy after N consecutive retryable failures; permanent errors (`400`, `404`) do NOT trip circuit; half-open probe restores healthy | `FR-13` |
| Logging redaction | `x-api-key`, `authorization`, `signing_secret` stripped/masked in JSON log output | `FR-21`, `NFR-6` |

---

## 3. Integration Test Matrix (`tests/integration/`)

1. **Walking skeleton:** `GET /health` returns `200`; `GET /ready` returns `200` with PG + Redis up, `503` when unreachable.
2. **Auth & RBAC:** Missing key (`401`), wrong key (`401`), revoked/expired key (`401`), `producer` calling `/admin/*` or `/retry` (`403`), `admin` succeeds (`200`).
3. **Ingestion + Outbox:** `POST /events` writes both `events` and `outbox_events`; relay publishes to `events:ingest` and sets `published_at`; concurrent relays (`SKIP LOCKED`) never publish the same row twice.
4. **End-to-end Email:** `POST /events` (`order.created`) → outbox → event processor → `notifications:email` → email worker → Mailpit SMTP → `DELIVERED` + `delivery_attempts` row + visible in Mailpit API.
5. **End-to-end Webhook:** Register endpoint via `POST /webhooks` (verify secret returned once, absent on `GET /webhooks`) → emit event → webhook worker sends signed POST → receiver verifies `X-Signature` & `X-Timestamp` → `DELIVERED`.
6. **Preferences & Templates:** Disable SMS → `payment.failed` delivers email, records SMS `CANCELLED (suppressed_by_preference)`. Pin `v1` template → insert `v2` → retry `v1` notification renders `v1`.
7. **Scheduling & Cancel:** Emit event with `scheduled_for = now + 3s` → stays `PENDING` before due time → scheduler promotes after due time → `DELIVERED`. Emit future event → `POST /notifications/{id}/cancel` → never sent.
8. **Admin APIs & Metrics:** Verify `/admin/queues`, `/admin/workers`, `/admin/failed-deliveries`, `/admin/providers`, and `/metrics` counters increment accurately.

---

## 4. Failure & Chaos Tests (`tests/failure/`)

| Test Scenario | Setup / Fault Injected | Expected Outcome | Traces To |
|---|---|---|---|
| **Signature Scenario A: Channel Isolation & DLQ** | `payment.completed` generates email, SMS, webhook; webhook endpoint returns `503` continuously | Email `DELIVERED`, SMS `DELIVERED`, Webhook retries `5` times → `DEAD_LETTER` + appears on `notifications:dlq` & `/admin/failed-deliveries`; event status is `PROCESSED`. Flip webhook to `200`, admin retries → `DELIVERED` with `attempt_number = 6`. | `FR-11`, `FR-14`, `FR-15`, `FR-10`, `NFR-4` |
| **Signature Scenario B: Duplicate Event IDs** | Submit `evt_123` twice sequentially + 10× concurrently; submit `evt_123` with altered payload; submit `evt_A` & `evt_B` with identical payloads | Duplicate sequential → `200 duplicate`; 10× concurrent → exactly 1 event + 1 notification set; altered payload → `409 EVENT_ID_CONFLICT`; `evt_A` & `evt_B` → 2 events + 2 distinct notification sets. | `FR-2` |
| **Redis Down During Ingestion** | Pause/stop or mock Redis connection failure during `POST /events` | `POST /events` still returns `202` and persists event + outbox row; restoring Redis lets outbox relay publish and workers deliver. | `FR-1`, `FR-4`, `NFR-2` |
| **Rate Limit 429 + `Retry-After`** | Mock provider returns `429` with `Retry-After: 2` | Worker reschedules `next_retry_at >= now + 2s` without spamming or prematurely exhausting attempts. | `FR-14` |
| **Internal Rate Limiter Enforcement** | Send 20 webhooks to endpoint capped at `rate_limit_per_min = 5` | Max 5 sent inside window; remaining deferred without burning `attempt_count` toward DLQ; `provider_rate_limits_total` increments. | `FR-17` |
| **Worker Crash Mid-Delivery (`XAUTOCLAIM`)** | Leave an unacked message in stream PEL with idle > claim threshold | Healthy peer worker reclaims message via `XAUTOCLAIM`, completes delivery, commits DB, and `XACK`s. | `FR-11`, `NFR-3` |
| **Provider Failover** | Primary mock provider returns 5 consecutive `500`s; fallback mock provider returns `200` | Circuit opens on primary (`UNHEALTHY`); traffic automatically routes to fallback and delivers; `/admin/providers` reports state accurately. | `FR-13` |
| **Template Missing Variable** | Event payload omits required `{{order_id}}` | Notification transitions immediately to `DEAD_LETTER` after 1 attempt (`TEMPLATE_RENDER_ERROR`); no wasted retries. | `FR-7`, `FR-14` |
| **SSRF Redirect Attack** | Webhook returns `302 Location: http://169.254.169.254/` | Worker does NOT follow redirect; marks attempt failed (`DEAD_LETTER`). | `FR-16`, `NFR-6` |

---

## 5. Load-Testing Plan (`scripts/loadtest/`, Milestone `M9`)

### Goals (Scope §35)
Measure **where scaling stops being linear** — not just claim "it's scalable."

### Test Stages
1. **Baseline (`10,000` events):** Mock fast providers (`0–10 ms` latency), realistic payload (~500 bytes), default Docker Compose resources.
2. **Sustained Load (`100,000` events):** Measure sustained ingestion RPS, outbox drain lag, queue depth peak/recovery, DB CPU/connections, Redis memory.
3. **Scale-Out Target (`1,000,000` events):** Run batched synthetic workload if local disk/RAM allow, OR document full reproducible cloud/script command + extrapolation notes (confirm `OQ-9`).

### Metrics Captured per Run
- Ingestion `events/sec` & `POST /events` p50 / p95 / p99 latency
- End-to-end delivery `notifications/sec` & p50 / p95 / p99 latency
- Peak Redis Stream depth & drain time
- PostgreSQL CPU, active connections, slow queries
- Error / retry / rate-limit rates

### Worker Scaling Experiment Template (Fill In During `T-34`)

| Workers (per channel) | Events | Total Time (s) | Events/s | Notifications/s | `POST /events` p95 (ms) | E2E Delivery p95 (ms) | Bottleneck Observed |
|---|---|---|---|---|---|---|---|
| 1 | 10,000 | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| 2 | 10,000 | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| 4 | 10,000 | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| 8 | 10,000 | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| 16 | 10,000 | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |

*Record hardware specs (CPU cores, RAM, OS, Docker limits) alongside every benchmark run so numbers remain reproducible and honest.*
