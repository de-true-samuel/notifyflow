# Reliability, Security & Failure Modes

> Engineering reference for the hardest distributed-systems behaviors in NotifyFlow (`FR-2`, `FR-4`, `FR-11`–`FR-17`, `NFR-2`–`NFR-6`). Keep implementation aligned with the exact matrices and failure invariants defined here.

---

## 1. Delivery Guarantee Reality (At-Least-Once, Not Exactly-Once)

> **Core distributed-systems fact:** A local PostgreSQL transaction **cannot** guarantee exactly-once external email, SMS, push, or webhook delivery.

Consider this unavoidable failure window:
```text
Worker → HTTP POST webhook (or SMTP DATA)
       → External server accepts & sends message
       → TCP connection drops / worker OOM-killed BEFORE receiving 200 OK
       → Worker does NOT know whether delivery succeeded
       → Stream message remains in PEL → reclaimed via XAUTOCLAIM → retried
       → External server receives request a SECOND time
```

### Our 3-Layer Mitigation Strategy (`ADR-004`)
1. **Ingestion Idempotency:** `events.id` (`PRIMARY KEY`) + canonical `payload_hash` guarantees duplicate `POST /events` calls never create duplicate events or notifications.
2. **Fan-Out Idempotency:** `notifications.idempotency_key` (`UNIQUE`, formatted `{event_id}:{rule_id}:{channel}:{target_key}`) guarantees replaying `events:ingest` never creates duplicate notification rows.
3. **Delivery Idempotency:** Every outbound webhook (and any supporting provider) receives `Idempotency-Key: <notification_id>`. Workers check authoritative DB state (`DELIVERED` / `CANCELLED`) before sending, record every attempt in `delivery_attempts`, and `XACK` **only after** DB commit.

---

## 2. Transactional Outbox & Dual-Write Prevention (`ADR-003`)

**Never** do `DB commit` followed by direct `redis.xadd()` in request handlers without an outbox record:
- Write domain row + `outbox_events` row in **one** transaction.
- Outbox relay claims unpublished rows using:
  ```sql
  SELECT id, stream_name, message_type, entity_id, payload
  FROM outbox_events
  WHERE published_at IS NULL
  ORDER BY created_at ASC
  LIMIT :batch_size
  FOR UPDATE SKIP LOCKED
  ```
- Publish to Redis Stream via `XADD` (`MAXLEN ~ <REDIS_STREAM_MAXLEN>`).
- Mark `published_at = now()`.
- If `XADD` fails, increment `attempts`, save `last_error`, roll back / release lock, and retry on next poll.

---

## 3. Consumer Groups, `XACK` & Crash Recovery (`FR-11`)

Every worker runs the shared loop in `src/notifyflow/workers/base.py`:
1. Ensure stream & consumer group exist (`XGROUP CREATE <stream> <group> $ MKSTREAM`, ignoring `BUSYGROUP`).
2. Periodically run `XAUTOCLAIM <stream> <group> <consumer> <REDIS_CONSUMER_CLAIM_IDLE_MS> 0-0 COUNT 10` to reclaim messages abandoned by crashed workers.
3. Read new messages with `XREADGROUP GROUP <group> <consumer> COUNT 10 BLOCK <REDIS_BLOCK_MS> STREAMS <stream> >`.
4. Process each message:
   - Load authoritative row from PostgreSQL.
   - If already `DELIVERED` or `CANCELLED`, log `DEBUG` and `XACK` immediately (idempotent replay!).
   - Otherwise execute transition + provider call + DB commit.
5. Call `XACK` **strictly after** PostgreSQL commits the new state (`DELIVERED`, `RETRYING`, `DEAD_LETTER`, or `CANCELLED`).
6. On `SIGTERM`/`SIGINT`: stop claiming new messages, finish in-flight work within grace period (e.g., 10s), `XACK` completed items, close DB/Redis pools cleanly.

> **Poison-pill protection:** If a stream message is malformed (missing `notification_id`, unknown row after grace period), log `ERROR`, push metadata to `notifications:dlq`, increment metric, and `XACK` so one bad entry never loops forever.

---

## 4. Retry Policy, Backoff, Jitter & HTTP Status Classification (`FR-14`)

### 4.1 Backoff Formula
```python
raw_delay = min(max_delay_seconds, base_delay_seconds * (2 ** (attempt_number - 1)))
delay = random.uniform(0, raw_delay) if jitter_enabled else raw_delay
if retry_after_seconds is not None:
    delay = min(max_delay_seconds, max(delay, retry_after_seconds))
```
Defaults (from `.env.example`): `base_delay = 2.0s`, `max_delay = 300.0s`, `max_attempts = 5`, `jitter_enabled = true`.

### 4.2 `Retry-After` Parsing
- Support integer seconds (e.g., `Retry-After: 120`).
- Support HTTP-date format (RFC 7231, e.g., `Retry-After: Wed, 21 Oct 2026 07:28:00 GMT`).
- Clamp invalid/negative values to `0` and excessively large values to `RETRY_MAX_DELAY_SECONDS`.

### 4.3 HTTP & Error Classification Matrix

| Error / Status | Classification | Action | Trips Provider Health? |
|---|---|---|---|
| `200`–`299` | Success | `DELIVERED`, record attempt | Resets failure streak |
| `408` Request Timeout | Retryable | Backoff retry (until `max_attempts` → DLQ) | Yes |
| `429` Too Many Requests | Retryable | Backoff retry; honor `Retry-After` | Soft (degrade if sustained) |
| `500`, `502`, `503`, `504` | Retryable | Backoff retry; honor `Retry-After` on `503` | Yes |
| Network / Connect / Read Timeout / Temp DNS | Retryable | Backoff retry | Yes |
| `400` Bad Request | Permanent | Immediate `DEAD_LETTER` | No |
| `401` Unauthorized | Permanent (config) | Immediate `DEAD_LETTER` + `ERROR` log | No |
| `403` Forbidden | Permanent (config) | Immediate `DEAD_LETTER` + `ERROR` log | No |
| `404` Not Found | Permanent | Immediate `DEAD_LETTER` | No |
| `410` Gone | Permanent | Immediate `DEAD_LETTER` | No |
| `422` Unprocessable Entity | Permanent | Immediate `DEAD_LETTER` | No |
| `3xx` Redirect (webhooks) | Permanent / Blocked | Do not follow redirects automatically; record error → `DEAD_LETTER` | No |
| `TEMPLATE_RENDER_ERROR` | Permanent | Immediate `DEAD_LETTER` | No |
| `SSRF_BLOCKED` | Permanent (security) | Immediate `DEAD_LETTER` + `WARNING` security log | No |
| Internal rate limit hit (`rl:*`) | Deferred (NOT a failure) | Do **not** increment `attempt_count`; reschedule `RETRYING` shortly | No |

---

## 5. Dead-Letter Queue (DLQ) Handling (`FR-15`)

A notification enters DLQ when:
- `attempt_count >= max_attempts` on a retryable error, **OR**
- A permanent (non-retryable) error occurs.

Actions executed atomically where possible:
1. Append `delivery_attempts` row with full error, `response_code`, `provider`, `latency_ms`.
2. Transition `notifications.status → DEAD_LETTER`, store `last_error`.
3. `XADD notifications:dlq` with `{notification_id, event_id, channel, reason, failed_at}`.
4. Increment `notifications_dlq_total{channel, reason}`.
5. `XACK` the original channel stream message.

Manual admin replay (`POST /notifications/{id}/retry`):
- Allowed **only** when `status == DEAD_LETTER`.
- Grants a fresh retry cycle by bumping `max_attempts = attempt_count + RETRY_MAX_ATTEMPTS` (so `attempt_count` and `delivery_attempts.attempt_number` both remain strictly monotonic and history is never overwritten!).
- Transitions `DEAD_LETTER → QUEUED` and inserts an `outbox_events` entry.

---

## 6. Provider Failover & Health States (`FR-13`, `SHOULD`)

```text
HEALTHY  ──(N consecutive retryable errors, e.g., 5)──►  UNHEALTHY (circuit open for cooldown, e.g., 30s)
   ▲                                                          │
   │                                                          ▼ (cooldown elapsed)
   └─────────────(probe succeeds)──────────────────────  HALF_OPEN (allow 1 probe request)
                                                              │
                                                              └──(probe fails)──► UNHEALTHY
```

- `DEGRADED` marks elevated error rate before full circuit open (visible on `GET /admin/providers`).
- Permanent recipient/config errors (`400`, `404`, `422`, `TEMPLATE_RENDER_ERROR`) **never** increment provider failure counters.
- When the primary provider is `UNHEALTHY` (or fails retryably when fallback is available), the selector routes to the next healthy provider in the configured chain.

---

## 7. Webhook Signing & SSRF Protection (`FR-16`, `ADR-008`)

### 7.1 Signature Construction
```text
timestamp = str(int(time.time()))          # UTC Unix epoch seconds
signed_payload = f"{timestamp}.".encode("utf-8") + raw_body_bytes
digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
header: X-Signature: v1={digest}
```
Receiver verification rules (document in README/examples):
1. Extract `X-Timestamp` and `X-Signature` (`v1=<hex>`).
2. Reject if `abs(time.time() - int(timestamp)) > 300` (5-minute replay window).
3. Recompute HMAC over `f"{timestamp}.".encode() + raw_body_bytes`.
4. Compare with `hmac.compare_digest(expected, actual)` (never `==`).

### 7.2 SSRF Validation Checklist (Run on Registration AND Right Before Send)
1. Parse URL with `urllib.parse.urlsplit`.
2. Scheme must be `https` (in `production`); `http` permitted only when `APP_ENV != production` or host is in `WEBHOOK_ALLOWED_PRIVATE_HOSTS`.
3. Host must be non-empty and must not contain credentials (`user:pass@host`).
4. If `APP_ENV != production` and hostname matches an explicit entry in `WEBHOOK_ALLOWED_PRIVATE_HOSTS`, allow.
5. Otherwise resolve DNS (`socket.getaddrinfo`) and inspect **every** returned IP (IPv4 and IPv6):
   - Block `is_private`, `is_loopback`, `is_link_local` (includes cloud metadata `169.254.169.254`), `is_multicast`, `is_reserved`, `is_unspecified`.
6. Send with `follow_redirects=False` so a `302` cannot redirect to an internal host.
7. *(Bonus hardening)* Pin resolved IP or verify post-resolution to narrow DNS-rebinding TOCTOU windows.

---

## 8. Failure Mode Matrix

| Failure | What Happens | Data Lost? | Recovery |
|---|---|---|---|
| **Redis down during `POST /events`** | PG commits `events` + `outbox_events`; API returns `202` | No | Outbox relay publishes automatically when Redis returns |
| **Outbox relay crashes after `XADD`, before DB update** | Duplicate `event_id` lands on `events:ingest` | No | Event processor skips duplicates via `notifications.idempotency_key` |
| **Event processor crashes mid-fan-out** | Partial DB tx rolls back; Redis message stays in PEL | No | `XAUTOCLAIM` reclaims message; fan-out completes idempotently |
| **Webhook worker crashes mid-request** | Message stays in PEL (`> 30s`) | No | `XAUTOCLAIM` reclaims; retries with `Idempotency-Key` |
| **Webhook returns `503` indefinitely** | Retries with backoff + jitter; lands in DLQ after `max_attempts` | No | Email/SMS succeed normally; admin retries after merchant recovers |
| **Provider returns `429` with `Retry-After: 60`** | Honors `60s` delay (capped); does not hammer provider | No | Retries after cooldown |
| **Template missing variable** | `StrictUndefined` raises `TEMPLATE_RENDER_ERROR` | No | Immediate `DEAD_LETTER`; zero wasted retries |
| **PostgreSQL down during `POST /events`** | API returns `503 SERVICE_UNAVAILABLE` | No (never acked `202`) | Producer retries safely with same `event_id` |
| **Malicious webhook URL `http://169.254.169.254/`** | Blocked at `POST /webhooks` (`422 SSRF_BLOCKED`) and send time | No | Logged as security warning |

---

## 9. Signature Portfolio Demonstration Scenarios

### Scenario A — Channel Isolation & DLQ (Scope §33)
1. Emit `payment.completed` for `usr_demo` with email, SMS, and a webhook pointing to `webhook-sink` configured to return `503`.
2. Verify immediately after processing:
   - Email notification → `DELIVERED` (visible in Mailpit UI `:8025`)
   - SMS notification → `DELIVERED` (via `MockSmsProvider`)
   - Webhook notification → retries with increasing backoff → `DEAD_LETTER` after 5 attempts + visible in `GET /admin/failed-deliveries` and `notifications:dlq`
   - Parent event → `PROCESSED` (not failed!)
3. Flip `webhook-sink` to return `200`, call `POST /notifications/{id}/retry` with `admin` API key → webhook transitions `QUEUED → SENDING → DELIVERED`.

### Scenario B — Duplicate Events vs Distinct Identical Events (Scope §34)
1. Send `POST /events` twice with `event_id = "evt_dup_1"` and identical payload:
   - First call: `202 Accepted` (`status: "accepted"`)
   - Second call: `200 OK` (`status: "duplicate"`)
   - Assert exact count in DB: 1 event, 1 set of notifications.
2. Send `POST /events` with `event_id = "evt_dup_1"` and modified payload → `409 Conflict` (`EVENT_ID_CONFLICT`).
3. Send `POST /events` with `event_id = "evt_same_A"` and `event_id = "evt_same_B"` carrying identical payloads:
   - Both return `202 Accepted`
   - Assert exact count in DB: 2 events, 2 distinct notification sets.
