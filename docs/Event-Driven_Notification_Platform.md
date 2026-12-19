# Event-Driven Notification Platform

## 1. Project Overview

The Event-Driven Notification Platform is a distributed backend system for reliably delivering notifications triggered by application events.

Instead of application services directly sending emails, SMS messages, push notifications, or webhooks, they publish events to the platform.

The notification system consumes those events, determines what should be delivered, and asynchronously handles delivery.

Conceptually:

```
┌──────────────────┐
│   Application    │
│    Services      │
└────────┬─────────┘
         │
   Publish Event
         │
         ▼
┌─────────────────────┐
│    Event Broker     │
└─────────┬───────────┘
          │
   ┌──────────────────┼──────────────────┐
   │                  │                  │
   ▼                  ▼                  ▼
┌────────────┐   ┌────────────┐   ┌────────────┐
│   Email    │   │    SMS     │   │  Webhook   │
│   Worker   │   │   Worker   │   │   Worker   │
└─────┬──────┘   └─────┬──────┘   └─────┬──────┘
      │                │                │
      ▼                ▼                ▼
Email Provider    SMS Provider     External API
```

The interesting problem isn't sending an email.

It's making sure that millions of notifications can be delivered reliably despite duplicate events, provider failures, rate limits, network failures, worker crashes, and downstream services being unavailable.

---

## 2. Project Goals

The platform should demonstrate practical experience with:

- event-driven architecture
- message brokers
- asynchronous processing
- distributed workers
- retries
- idempotency
- dead-letter queues
- rate limiting
- webhook delivery
- scheduling
- provider failover
- transactional data handling
- observability

The central design principle is:

> **Application services publish events; the notification infrastructure handles delivery.**

This keeps notification logic out of the application's core business services.

---

## 3. Example Use Case

Imagine an e-commerce application.

An order is created:

```
Order Service
     │
     │ OrderCreated
     ▼
Event Broker
```

The notification platform receives:

```json
{
  "event_type": "order.created",
  "event_id": "evt_123",
  "user_id": "usr_456",
  "data": {
    "order_id": "ord_789",
    "amount": 125.50
  }
}
```

The platform determines that the user should receive:

**Email**

> "Your order has been received."

**Push notification**

> "Order #789 confirmed."

**Webhook**

```
POST https://merchant.example/webhooks/order
```

The application itself doesn't need to manage any of this.

---

## 4. Scope

### In Scope

**Event ingestion**

- event publishing
- event validation
- event persistence
- event IDs
- event schemas

**Notification processing**

- notification rules
- templates
- channels
- user preferences
- worker processing

**Delivery**

- email
- webhook
- SMS abstraction
- push abstraction

**Reliability**

- retries
- exponential backoff
- dead-letter queues
- idempotency
- delivery guarantees
- provider failover

**Scheduling**

- delayed notifications
- scheduled notifications
- retry scheduling

**Operations**

- metrics
- structured logging
- delivery history
- tracing
- administration APIs

---

## 5. Out of Scope

Initially avoid:

- implementing an actual SMS carrier
- implementing an email server
- building mobile applications
- implementing a full marketing automation platform
- complex visual workflow builders
- machine-learning-based notification optimization

The project should focus on the backend infrastructure.

---

## 6. High-Level Architecture

```
        ┌────────────────┐
        │ Application(s) │
        └───────┬────────┘
                │
                ▼
        ┌────────────────┐
        │   Event API    │
        └───────┬────────┘
                │
                ▼
        ┌────────────────┐
        │  Event Broker  │
        └───────┬────────┘
                │
 ┌──────────────┼──────────────┐
 │              │              │
 ▼              ▼              ▼
Rule Engine  Preference     Scheduler
             Engine
 │              │              │
 └──────────────┼──────────────┘
                │
                ▼
        Notification Queues
                │
 ┌──────────────┼──────────────────┐
 ▼              ▼                  ▼
Email Workers  Webhook Workers   Push Workers
 │              │                  │
 ▼              ▼                  ▼
Email Provider  External Services  Push Provider
```

PostgreSQL stores the durable state.

Redis/RabbitMQ handles asynchronous messaging.

---

## 7. Event Model

Every incoming event receives a unique identifier.

Example:

```json
{
  "event_id": "evt_01J...",
  "event_type": "payment.completed",
  "source": "payment-service",
  "occurred_at": "2026-08-25T17:00:00Z",
  "subject_id": "usr_123",
  "payload": {
    "payment_id": "pay_456",
    "amount": 25000,
    "currency": "NGN"
  }
}
```

The `event_id` is critical.

If the same event arrives twice:

```
evt_123
evt_123
```

the system should be able to recognize that they represent the same event.

---

## 8. Event Ingestion

Expose an API such as:

```
POST /events
```

**Request:**

```json
{
  "event_type": "order.created",
  "source": "order-service",
  "subject_id": "user_123",
  "payload": {
    "order_id": "order_456"
  }
}
```

**Response:**

```json
{
  "event_id": "evt_789",
  "status": "accepted"
}
```

The API should return quickly.

It should not wait for the email/SMS/webhook to be delivered.

```
HTTP Request
     │
     ▼
Persist Event
     │
     ▼
Publish Event
     │
     ▼
Return 202 Accepted
```

Actual notification processing happens asynchronously.

---

## 9. Notification Rules

The platform needs a mechanism to determine what notifications an event should generate.

Example:

```yaml
rules:
  - event: order.created
    notifications:
      - channel: email
        template: order_confirmation
      - channel: push
        template: order_created

  - event: payment.failed
    notifications:
      - channel: email
        template: payment_failed
      - channel: sms
        template: payment_failed_sms
```

So:

```
order.created
   │
   ├── email
   └── push
```

while:

```
payment.failed
   │
   ├── email
   └── SMS
```

This separates business events from notification behavior.

---

## 10. User Preferences

Users should be able to control how they receive notifications.

Example:

```json
{
  "user_id": "usr_123",
  "email": true,
  "sms": false,
  "push": true,
  "marketing": false
}
```

The system evaluates preferences before creating a notification.

For example:

```
PaymentFailed
   │
   ├── Email → enabled  ✓
   ├── SMS   → disabled ✗
   └── Push  → enabled  ✓
```

This introduces an important design question:

> Should user preferences be evaluated when the event arrives or immediately before delivery?

That trade-off should be documented.

---

## 11. Notification Lifecycle

Each notification should have its own state.

```
      ┌───────────┐
      │  PENDING  │
      └─────┬─────┘
            │
            ▼
      ┌───────────┐
      │  QUEUED   │
      └─────┬─────┘
            │
            ▼
      ┌───────────┐
      │  SENDING  │
      └─────┬─────┘
            │
      ┌─────┴─────┐
      │           │
      ▼           ▼
  DELIVERED     FAILED
                  │
                  ▼
                RETRY
                  │
            max attempts?
              /       \
            no         yes
            │           │
            ▼           ▼
         QUEUED        DLQ
```

Possible states:

- PENDING
- QUEUED
- SENDING
- DELIVERED
- FAILED
- RETRYING
- CANCELLED
- DEAD_LETTER

---

## 12. Delivery Workers

Each channel can have dedicated workers.

```
Email Queue
   │
   ├── Worker 1
   ├── Worker 2
   └── Worker 3

Webhook Queue
   │
   ├── Worker 1
   ├── Worker 2
   └── Worker 3
```

This lets you scale channels independently.

For example, if webhook traffic suddenly increases:

```
Email workers:   5
SMS workers:     3
Webhook workers: 20
```

rather than scaling the entire system.

---

## 13. Email Delivery

The email worker takes a notification:

```json
{
  "notification_id": "ntf_123",
  "recipient": "user@example.com",
  "template": "order_confirmation",
  "data": {
    "order_id": "ord_456"
  }
}
```

and renders:

```
Template
   +
Data
   ↓
Rendered Email
   ↓
Email Provider
```

The platform should treat the provider as an external dependency.

---

## 14. Provider Abstraction

Don't couple the platform directly to one provider.

Define an interface conceptually like:

```
EmailProvider
   ├── ProviderA
   └── ProviderB
```

Then:

```
Notification Worker
        │
        ▼
Provider Interface
        │
    ┌───┴────┐
    ▼        ▼
Provider A  Provider B
```

This allows:

- provider failover
- provider migration
- provider-specific rate limits
- provider comparison

The same pattern can apply to SMS and push notifications.

---

## 15. Provider Failover

Suppose:

```
Provider A
   ↓
500 errors
```

The platform can switch to:

```
Provider B
   ↓
success
```

A more sophisticated design can maintain provider health:

```
Provider A → healthy
Provider B → healthy
Provider C → degraded
```

and dynamically select providers.

---

## 16. Retry System

External providers will fail.

Examples:

- HTTP 500
- timeout
- connection failure
- rate limiting
- temporary DNS failure

The platform should retry transient failures.

Example:

```
Attempt 1
   ↓
timeout
   ↓
wait 1 sec
   ↓
Attempt 2
   ↓
429
   ↓
wait 4 sec
   ↓
Attempt 3
   ↓
success
```

Use:

- exponential backoff
- maximum attempts
- maximum delay
- jitter

Provider `Retry-After` headers should be respected where appropriate.

---

## 17. Dead-Letter Queue

If delivery continually fails:

```
Attempt 1 → fail
Attempt 2 → fail
Attempt 3 → fail
Attempt 4 → fail
Attempt 5 → fail
      ↓
     DLQ
```

The notification should remain inspectable.

Store:

- notification ID
- recipient
- provider
- error
- attempt count
- timestamps
- response code

An administrator should be able to manually retry it.

---

## 18. Idempotency

This is one of the most important concepts in the project.

Consider:

```
Worker
   ↓
Send email
   ↓
Provider accepts email
   ↓
Network connection dies
   ↓
Worker never receives response
```

The worker doesn't know whether the email was delivered.

It retries.

Now:

```
Email #1 → delivered
Email #2 → delivered
```

The user receives two emails.

The platform should therefore use idempotency wherever the provider supports it and maintain its own delivery state.

A delivery record might contain:

```
notification_id
attempt_id
provider
idempotency_key
status
```

You should explicitly document that exactly-once external delivery cannot generally be guaranteed merely by having a database transaction.

That's a valuable distributed-systems distinction.

---

## 19. Webhook Delivery

Webhooks are particularly interesting because the platform becomes responsible for calling arbitrary external systems.

Example:

```
OrderCreated
     ↓
Webhook Queue
     ↓
POST https://client.com/webhooks/order
```

Headers:

```
X-Event-ID
X-Webhook-ID
X-Signature
X-Timestamp
```

The payload:

```json
{
  "event": "order.created",
  "data": {
    "order_id": "ord_123"
  }
}
```

---

## 20. Webhook Security

Webhooks should be signed.

Conceptually:

```
payload
   +
secret
   ↓
HMAC-SHA256
   ↓
signature
```

The receiver validates the signature before trusting the request.

This prevents attackers from simply forging webhook events.

The platform should also include a timestamp to help protect against replay attacks.

---

## 21. Webhook Retries

Suppose:

```
POST webhook
   ↓
HTTP 503
```

Retry:

```
30 seconds
   ↓
POST
   ↓
HTTP 503
   ↓
2 minutes
   ↓
POST
```

Eventually:

```
success → DELIVERED
```

or:

```
maximum attempts
   ↓
DLQ
```

Different status codes should be treated differently.

For example:

| Status | Handling |
|--------|----------|
| 500 | probably retry |
| 503 | probably retry |
| 429 | retry later |
| 400 | usually don't retry |
| 401 | configuration problem |
| 404 | endpoint probably invalid |

---

## 22. Rate Limiting

External providers impose limits.

For example:

```
Email Provider
10,000 messages/minute
```

The platform must prevent workers from exceeding that limit.

Likewise, a webhook destination might only tolerate:

```
100 requests/minute
```

Rate limiting should therefore exist per provider and potentially per destination.

---

## 23. Scheduling

Support:

```json
{
  "event_type": "reminder",
  "scheduled_for": "2026-08-30T10:00:00Z"
}
```

The notification remains scheduled until its delivery time.

Example:

```
Scheduled
   ↓
Wait
   ↓
Due
   ↓
Queue
   ↓
Worker
   ↓
Deliver
```

This can eventually support:

- delayed notifications
- reminders
- scheduled emails
- notification campaigns

---

## 24. Notification Templates

Templates should be stored independently of event processing.

Example:

**Template:** `order_confirmation`

**Subject:**

```
Order {{order_id}} confirmed
```

**Body:**

```
Your order {{order_id}} has been successfully received.
```

The rendering pipeline:

```
Template
   +
Event Data
   ↓
Renderer
   ↓
Message
```

Templates should support versioning.

For example:

```
order_confirmation:v1
order_confirmation:v2
```

This prevents changing a template from unexpectedly affecting historical/retry behavior.

---

## 25. Database Model

A reasonable schema could contain:

**events**

```
id
event_type
source
subject_id
payload
occurred_at
created_at
```

**notifications**

```
id
event_id
user_id
channel
template_id
recipient
status
scheduled_at
created_at
```

**delivery_attempts**

```
id
notification_id
provider
attempt_number
started_at
completed_at
status
response_code
error
```

**templates**

```
id
name
version
channel
content
created_at
```

**user_preferences**

```
user_id
channel
category
enabled
```

**webhook_endpoints**

```
id
user_id
url
secret
active
created_at
```

---

## 26. Event-to-Notification Relationship

One event can create multiple notifications.

```
          Event
            │
  ┌─────────┼─────────┐
  ▼         ▼         ▼
Email      SMS     Webhook
  │         │         │
  ▼         ▼         ▼
ntf_1     ntf_2     ntf_3
```

This relationship should be persisted.

That allows you to answer:

> What notifications were generated by this event?

and:

> Why did this user receive this notification?

---

## 27. API Surface

**Events**

```
POST /events
GET  /events/{id}
```

**Notifications**

```
GET  /notifications/{id}
POST /notifications/{id}/retry
POST /notifications/{id}/cancel
```

**Preferences**

```
GET /users/{id}/preferences
PUT /users/{id}/preferences
```

**Templates**

```
GET  /templates
POST /templates
PUT  /templates/{id}
```

**Webhooks**

```
GET    /webhooks
POST   /webhooks
DELETE /webhooks/{id}
```

**Administration**

```
GET /admin/queues
GET /admin/workers
GET /admin/failed-deliveries
GET /admin/providers
```

---

## 28. Observability

Track metrics such as:

```
events_received_total
notifications_created_total
notifications_delivered_total
notifications_failed_total
notifications_retried_total
delivery_latency_seconds
queue_latency_seconds
provider_requests_total
provider_errors_total
provider_rate_limits_total
webhook_success_total
webhook_failure_total
```

Useful dashboards:

```
┌────────────────────────────────────────────┐
│ Notifications/sec                          │
├────────────────────────────────────────────┤
│ Delivery Success Rate                      │
├────────────────────────────────────────────┤
│ p95 Delivery Latency                       │
├────────────────────────────────────────────┤
│ Queue Depth                                │
├────────────────────────────────────────────┤
│ Provider Error Rate                        │
└────────────────────────────────────────────┘
```

---

## 29. Structured Logging

Every notification should have a traceable ID.

Example:

```json
{
  "timestamp": "2026-08-25T18:00:21Z",
  "level": "INFO",
  "notification_id": "ntf_9281",
  "event_id": "evt_123",
  "channel": "webhook",
  "provider": "internal",
  "attempt": 2,
  "status": "delivered",
  "latency_ms": 183
}
```

This lets you follow:

```
Event
  ↓
Notification
  ↓
Attempt 1
  ↓
Failure
  ↓
Retry
  ↓
Attempt 2
  ↓
Success
```

---

## 30. Technology Stack

**Backend**

Python

- FastAPI
- asyncio
- Pydantic
- SQLAlchemy

**Messaging**

Start with:

```
Redis Streams
```

or:

```
RabbitMQ
```

Redis Streams is a reasonable starting point because it lets you explore consumer groups, pending messages, acknowledgements, and replay without introducing an enormous infrastructure stack.

**Database**

PostgreSQL

**Observability**

- Prometheus
- Grafana
- OpenTelemetry

**Infrastructure**

- Docker
- Docker Compose

---

## 31. Project Structure

A clean implementation could look like:

```
notification_platform/
│
├── api/
│   ├── events.py
│   ├── notifications.py
│   ├── preferences.py
│   ├── templates.py
│   └── webhooks.py
│
├── events/
│   ├── models.py
│   ├── schemas.py
│   └── processor.py
│
├── notifications/
│   ├── service.py
│   ├── rules.py
│   ├── scheduler.py
│   └── preferences.py
│
├── workers/
│   ├── email.py
│   ├── webhook.py
│   └── sms.py
│
├── providers/
│   ├── email.py
│   ├── sms.py
│   └── webhook.py
│
├── reliability/
│   ├── retry.py
│   ├── idempotency.py
│   └── rate_limit.py
│
├── templates/
│   └── renderer.py
│
├── observability/
│   ├── logging.py
│   ├── metrics.py
│   └── tracing.py
│
├── db/
│   ├── models.py
│   └── repositories.py
│
└── main.py
```

---

## 32. Testing Strategy

### Unit Tests

Test:

- event validation
- notification rules
- preference evaluation
- retry calculation
- rate limiting
- template rendering
- webhook signatures
- idempotency

### Integration Tests

Test:

```
POST Event
   ↓
Database
   ↓
Broker
   ↓
Worker
   ↓
Provider
   ↓
Delivery Record
```

### Failure Tests

Intentionally:

- make providers return 500
- return 429
- disconnect workers
- kill workers during delivery
- make webhook endpoints timeout
- submit duplicate events
- make the broker unavailable

---

## 33. Important Failure Scenario

This is the scenario I'd definitely demonstrate.

Suppose an event arrives:

```
PaymentCompleted
```

The platform generates:

```
Email
SMS
Webhook
```

Now intentionally make the webhook provider fail.

```
Webhook Attempt 1
   ↓
503
   ↓
Retry
   ↓
503
   ↓
Retry
   ↓
503
   ↓
Dead Letter Queue
```

Meanwhile:

```
Email   → Delivered ✓
SMS     → Delivered ✓
Webhook → Failed    ✗
```

The event itself is still considered processed.

This demonstrates that one notification channel failing doesn't cause the entire event-processing pipeline to fail.

---

## 34. Another Important Scenario — Duplicate Events

Submit:

```
evt_123
```

twice.

```
evt_123
   ↓
Event processor
   ↓
Idempotency check
   ↓
Already processed
   ↓
Do not generate duplicate notifications
```

Then demonstrate the opposite:

```
evt_123
evt_456
```

Even though their payloads are identical, they represent separate events and should be treated accordingly.

---

## 35. Load Testing

Eventually test:

```
10,000 events
100,000 events
1,000,000 events
```

Measure:

- events/sec
- notifications/sec
- queue depth
- processing latency
- delivery latency
- worker utilization
- database load
- broker throughput
- provider failures

A useful experiment:

| Workers | Throughput |
|---------|------------|
| 1 | X events/s |
| 2 | Y events/s |
| 4 | Z events/s |
| 8 | ... |
| 16 | ... |

Then determine where scaling stops being linear.

That gives you a concrete performance investigation rather than just claiming that the system is "scalable."

---

## 36. Security

The platform should implement:

- API authentication
- authorization
- webhook signing
- secret management
- request validation
- payload size limits
- rate limiting
- HTTPS
- encrypted credentials

Webhook secrets should never be exposed through normal API responses.

---

## 37. Definition of Done

A strong implementation should eventually satisfy:

- Events can be submitted through an API
- Events are persisted
- Events are delivered asynchronously
- Event IDs provide idempotency
- Events can generate multiple notifications
- Notification rules are configurable
- User notification preferences are supported
- Email delivery works
- Webhook delivery works
- SMS/push are represented through provider abstractions
- Delivery attempts are persisted
- Failed deliveries are retried
- Retries use exponential backoff
- Rate limits are respected
- Dead-letter queues are supported
- Webhooks are cryptographically signed
- Provider failover is supported
- Scheduled notifications work
- Templates are versioned
- Workers can scale independently
- Structured logs are available
- Metrics are available
- Distributed tracing is available
- Failure scenarios are tested
- Duplicate events are handled safely
- Load testing establishes throughput limits
- Docker Compose launches the complete platform
