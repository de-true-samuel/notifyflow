"""Generic per-channel delivery worker for email, sms, push, and webhook.

Integrates non-blocking retry scheduling (next_retry_at), HTTP/error classification,
DLQ emission, and SENDING crash-recovery reclaim (T-17, T-20, T-25, FR-9/11/12/14/15/16).

Run with:
    python -m notifyflow.workers.delivery_worker --channel email
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import random
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.clock import utc_now
from notifyflow.core.config import Settings, get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import decrypt_secret
from notifyflow.db.models import DeliveryAttempt, Event, Notification, Template, WebhookEndpoint
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.notifications.preferences import should_deliver_notification
from notifyflow.notifications.state_machine import (
    TERMINAL_STATES,
    NotificationStatus,
    transition_status,
)
from notifyflow.observability.logging import configure_logging
from notifyflow.observability.metrics import (
    DELIVERY_LATENCY_SECONDS,
    NOTIFICATIONS_DELIVERED_TOTAL,
    NOTIFICATIONS_DLQ_TOTAL,
    NOTIFICATIONS_FAILED_TOTAL,
    NOTIFICATIONS_RETRIED_TOTAL,
    PROVIDER_REQUESTS_TOTAL,
    QUEUE_LATENCY_SECONDS,
    start_worker_metrics_server,
)
from notifyflow.providers.base import ChannelProvider, DeliveryRequest
from notifyflow.providers.email import MockEmailProvider, SmtpEmailProvider
from notifyflow.providers.failover import FailoverProvider
from notifyflow.providers.push import MockPushProvider
from notifyflow.providers.sms import MockSmsProvider
from notifyflow.providers.webhook import HttpWebhookProvider
from notifyflow.reliability.dlq import DLQ_STREAM, push_to_dlq
from notifyflow.reliability.rate_limit import (
    RedisRateLimiter,
    provider_rate_limit_key,
    webhook_rate_limit_key,
)
from notifyflow.reliability.retry import classify_delivery_outcome, compute_retry_delay
from notifyflow.schemas.preferences import PreferencePolicy
from notifyflow.templates.renderer import TemplateRenderError, render_notification_template
from notifyflow.workers.base import (
    StreamConsumer,
    StreamMessage,
    install_signal_handlers,
)

logger = logging.getLogger(__name__)

OutcomeKind = Literal["delivered", "skipped", "cancelled", "retrying", "dead_letter"]
SupportedWorkerChannel = Literal["email", "sms", "push", "webhook"]


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    """Result of executing one notification delivery cycle."""

    notification_id: str
    outcome: OutcomeKind
    provider: str | None = None
    response_code: int | None = None
    error: str | None = None


async def process_delivery(
    session_factory: async_sessionmaker[AsyncSession],
    notification_id: str,
    *,
    provider: ChannelProvider,
    preference_policy: PreferencePolicy,
    redis_client: Redis | None = None,
    rate_limiter: RedisRateLimiter | None = None,
    provider_rate_limit_per_min: int | None = None,
    webhook_rate_limit_per_min: int | None = None,
    webhook_encryption_key: str = "",
    dlq_stream: str = DLQ_STREAM,
    stream_maxlen: int = 100_000,
    retry_base_delay: float = 2.0,
    retry_max_delay: float = 300.0,
    retry_jitter_enabled: bool = True,
) -> DeliveryOutcome:
    """Execute delivery for a single notification with short non-blocking DB transactions.

    TX 1: Lock row, skip terminal/DLQ states, re-check preferences (ADR-005), mark SENDING
          (also resumes cleanly if reclaimed while already SENDING after a worker crash).
    Outside TX: Render pinned template and call external provider.
    TX 2: Append ``delivery_attempts`` row and transition to DELIVERED, RETRYING, or DEAD_LETTER.
    Post-TX: On DEAD_LETTER, push reference to ``notifications:dlq`` (best effort).
    """
    started_at = utc_now()

    # --- TX 1: Claim notification & snapshot render inputs ---
    async with session_factory() as session, session.begin():
        notification = await session.get(Notification, notification_id, with_for_update=True)
        if notification is None:
            logger.warning("Notification %s not found; skipping message", notification_id)
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        current_status = NotificationStatus(notification.status)
        if current_status in TERMINAL_STATES or current_status is NotificationStatus.DEAD_LETTER:
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        if (
            current_status is not NotificationStatus.SENDING
            and notification.user_id is not None
            and not await should_deliver_notification(
                session,
                notification.user_id,
                notification.channel,
                notification.category,
                policy=preference_policy,
            )
        ):
            new_status = transition_status(
                current_status,
                NotificationStatus.CANCELLED,
                notification_id=notification_id,
            )
            notification.status = new_status.value
            notification.status_reason = "suppressed_by_preference"
            notification.updated_at = utc_now()
            return DeliveryOutcome(notification_id=notification_id, outcome="cancelled")

        endpoint: WebhookEndpoint | None = None
        if notification.channel == "webhook":
            if notification.webhook_endpoint_id is not None:
                endpoint = await session.get(WebhookEndpoint, notification.webhook_endpoint_id)
            if endpoint is None or not endpoint.active:
                cancelled_status = transition_status(
                    current_status,
                    NotificationStatus.CANCELLED,
                    notification_id=notification_id,
                )
                notification.status = cancelled_status.value
                notification.status_reason = "webhook_endpoint_inactive"
                notification.updated_at = utc_now()
                return DeliveryOutcome(notification_id=notification_id, outcome="cancelled")

        if current_status is not NotificationStatus.SENDING:
            sending_status = transition_status(
                current_status,
                NotificationStatus.SENDING,
                notification_id=notification_id,
            )
            notification.status = sending_status.value
            wait_seconds = max(0.0, (started_at - notification.updated_at).total_seconds())
            QUEUE_LATENCY_SECONDS.labels(channel=notification.channel).observe(wait_seconds)

        notification.updated_at = started_at

        event = await session.get(Event, notification.event_id)
        template = (
            await session.get(Template, notification.template_id)
            if notification.template_id is not None
            else None
        )

        attempt_number = notification.attempt_count + 1
        max_attempts = notification.max_attempts
        event_id = notification.event_id
        event_type = event.event_type if event is not None else ""
        event_occurred_at = event.occurred_at.isoformat() if event is not None else ""
        channel = notification.channel
        recipient = notification.recipient
        webhook_endpoint_id = notification.webhook_endpoint_id
        webhook_secret_ciphertext = endpoint.secret_ciphertext if endpoint is not None else None
        effective_webhook_rl = (
            webhook_rate_limit_per_min
            if webhook_rate_limit_per_min is not None
            else (endpoint.rate_limit_per_min if endpoint is not None else None)
        )
        event_payload = dict(event.payload) if event is not None else {}
        template_subject = template.subject if template is not None else None
        template_body = template.body if template is not None else None

    # --- Atomic rate limit check BEFORE secret decryption / rendering ---
    if rate_limiter is not None:
        checks: list[tuple[str, int]] = []
        if provider_rate_limit_per_min is not None:
            checks.append((provider_rate_limit_key(provider.name), provider_rate_limit_per_min))
        if webhook_endpoint_id is not None and effective_webhook_rl is not None:
            checks.append((webhook_rate_limit_key(webhook_endpoint_id), effective_webhook_rl))
        for rl_key, limit in checks:
            decision = await rate_limiter.check(rl_key, limit=limit, window_seconds=60.0)
            if not decision.allowed:
                jitter = random.uniform(0.0, 1.0)
                return await _defer_for_rate_limit(
                    session_factory,
                    notification_id=notification_id,
                    delay_seconds=decision.retry_after_seconds + jitter,
                )

    # --- Build payload / render template outside DB lock ---
    request_metadata: dict[str, Any] = {}
    if channel == "webhook":
        if webhook_secret_ciphertext is None or not webhook_encryption_key:
            return await _record_template_failure(
                session_factory,
                notification_id=notification_id,
                event_id=event_id,
                channel=channel,
                recipient=recipient,
                attempt_number=attempt_number,
                provider_name=provider.name,
                started_at=started_at,
                error_message="Missing webhook signing secret or encryption key.",
                redis_client=redis_client,
                dlq_stream=dlq_stream,
                stream_maxlen=stream_maxlen,
            )
        signing_secret = decrypt_secret(webhook_secret_ciphertext, webhook_encryption_key)
        rendered_subject: str | None = None
        rendered_body = json.dumps(
            {
                "event_id": event_id,
                "event_type": event_type,
                "occurred_at": event_occurred_at,
                "payload": event_payload,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        request_metadata = {
            "signing_secret": signing_secret,
            "webhook_endpoint_id": webhook_endpoint_id or "",
        }
    else:
        if template_body is None:
            return await _record_template_failure(
                session_factory,
                notification_id=notification_id,
                event_id=event_id,
                channel=channel,
                recipient=recipient,
                attempt_number=attempt_number,
                provider_name=provider.name,
                started_at=started_at,
                error_message="Missing pinned template for notification.",
                redis_client=redis_client,
                dlq_stream=dlq_stream,
                stream_maxlen=stream_maxlen,
            )

        try:
            rendered_subject, rendered_body = render_notification_template(
                subject=template_subject,
                body=template_body,
                context=event_payload,
                channel=channel,
            )
        except TemplateRenderError as exc:
            return await _record_template_failure(
                session_factory,
                notification_id=notification_id,
                event_id=event_id,
                channel=channel,
                recipient=recipient,
                attempt_number=attempt_number,
                provider_name=provider.name,
                started_at=started_at,
                error_message=f"{exc.code}: {exc.message}",
                redis_client=redis_client,
                dlq_stream=dlq_stream,
                stream_maxlen=stream_maxlen,
            )

    # --- Call external provider outside DB lock ---
    request = DeliveryRequest(
        notification_id=notification_id,
        event_id=event_id,
        channel=channel,
        recipient=recipient,
        subject=rendered_subject,
        body=rendered_body,
        idempotency_key=notification_id,
        metadata=request_metadata,
    )
    t0 = time.monotonic()
    result = await provider.send(request)
    latency_ms = int((time.monotonic() - t0) * 1000)
    completed_at = utc_now()

    DELIVERY_LATENCY_SECONDS.labels(channel=channel, provider=result.provider).observe(
        max(0.0, latency_ms / 1000.0)
    )
    status_label = str(result.response_code) if result.response_code is not None else "error"
    PROVIDER_REQUESTS_TOTAL.labels(
        channel=channel,
        provider=result.provider,
        status_code=status_label,
    ).inc()

    classification = classify_delivery_outcome(
        response_code=result.response_code,
        error_code=result.error_code,
    )
    # Honor explicit non-retryable signal from provider (e.g., SMTP 5xx)
    is_permanent = classification.kind == "permanent" or (not result.ok and not result.retryable)

    dlq_reason: str | None = None

    # --- TX 2: Persist delivery attempt & transition lifecycle state ---
    async with session_factory() as session, session.begin():
        row = await session.get(Notification, notification_id, with_for_update=True)
        if row is None:
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        session.add(
            DeliveryAttempt(
                id=generate_id("att"),
                notification_id=notification_id,
                attempt_number=attempt_number,
                provider=result.provider,
                idempotency_key=notification_id,
                status="SUCCESS" if result.ok else "FAILED",
                response_code=result.response_code,
                latency_ms=latency_ms,
                error=result.error_message,
                started_at=started_at,
                completed_at=completed_at,
            )
        )
        row.attempt_count = attempt_number
        row.updated_at = completed_at

        if result.ok:
            target = transition_status(
                row.status,
                NotificationStatus.DELIVERED,
                notification_id=notification_id,
            )
            row.status = target.value
            row.delivered_at = completed_at
            row.next_retry_at = None
            row.status_reason = None
            row.last_error = None
            outcome: OutcomeKind = "delivered"
        elif is_permanent or attempt_number >= max_attempts:
            target = transition_status(
                row.status,
                NotificationStatus.DEAD_LETTER,
                notification_id=notification_id,
            )
            row.status = target.value
            row.next_retry_at = None
            dlq_reason = classification.reason if is_permanent else "max_attempts_exhausted"
            row.status_reason = dlq_reason
            row.last_error = result.error_message
            outcome = "dead_letter"
        else:
            delay_seconds = compute_retry_delay(
                attempt_number,
                base_delay=retry_base_delay,
                max_delay=retry_max_delay,
                jitter_enabled=retry_jitter_enabled,
                retry_after_seconds=result.retry_after_seconds,
            )
            target = transition_status(
                row.status,
                NotificationStatus.RETRYING,
                notification_id=notification_id,
            )
            row.status = target.value
            row.next_retry_at = completed_at + timedelta(seconds=delay_seconds)
            row.status_reason = classification.reason
            row.last_error = result.error_message
            outcome = "retrying"

    if result.ok:
        NOTIFICATIONS_DELIVERED_TOTAL.labels(channel=channel, provider=result.provider).inc()
    elif dlq_reason is not None:
        NOTIFICATIONS_FAILED_TOTAL.labels(
            channel=channel,
            provider=result.provider,
            reason=dlq_reason,
        ).inc()
        NOTIFICATIONS_DLQ_TOTAL.labels(channel=channel, reason=dlq_reason).inc()
    else:
        NOTIFICATIONS_FAILED_TOTAL.labels(
            channel=channel,
            provider=result.provider,
            reason=classification.reason,
        ).inc()
        NOTIFICATIONS_RETRIED_TOTAL.labels(channel=channel, provider=result.provider).inc()

    # --- Post-TX: Publish DLQ reference (DB truth already committed) ---
    if dlq_reason is not None and redis_client is not None:
        await push_to_dlq(
            redis_client,
            notification_id=notification_id,
            event_id=event_id,
            channel=channel,
            recipient=recipient,
            provider=result.provider,
            reason=dlq_reason,
            last_error=result.error_message,
            response_code=result.response_code,
            attempt_count=attempt_number,
            stream_name=dlq_stream,
            maxlen=stream_maxlen,
        )

    return DeliveryOutcome(
        notification_id=notification_id,
        outcome=outcome,
        provider=result.provider,
        response_code=result.response_code,
        error=result.error_message,
    )


async def _defer_for_rate_limit(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    notification_id: str,
    delay_seconds: float,
) -> DeliveryOutcome:
    """Reschedule a rate-limited notification without incrementing ``attempt_count``."""
    now = utc_now()
    async with session_factory() as session, session.begin():
        row = await session.get(Notification, notification_id, with_for_update=True)
        if row is None:
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        target = transition_status(
            row.status,
            NotificationStatus.RETRYING,
            notification_id=notification_id,
        )
        row.status = target.value
        row.status_reason = "rate_limited_internal"
        row.next_retry_at = now + timedelta(seconds=delay_seconds)
        row.updated_at = now

    return DeliveryOutcome(notification_id=notification_id, outcome="retrying")


async def _record_template_failure(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    notification_id: str,
    event_id: str,
    channel: str,
    recipient: str,
    attempt_number: int,
    provider_name: str,
    started_at: datetime,
    error_message: str,
    redis_client: Redis | None,
    dlq_stream: str,
    stream_maxlen: int,
) -> DeliveryOutcome:
    completed_at = utc_now()
    async with session_factory() as session, session.begin():
        row = await session.get(Notification, notification_id, with_for_update=True)
        if row is None:
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        session.add(
            DeliveryAttempt(
                id=generate_id("att"),
                notification_id=notification_id,
                attempt_number=attempt_number,
                provider=provider_name,
                idempotency_key=notification_id,
                status="FAILED",
                response_code=None,
                latency_ms=0,
                error=error_message,
                started_at=started_at,
                completed_at=completed_at,
            )
        )
        row.attempt_count = attempt_number
        target = transition_status(
            row.status,
            NotificationStatus.DEAD_LETTER,
            notification_id=notification_id,
        )
        row.status = target.value
        row.next_retry_at = None
        row.status_reason = "template_render_error"
        row.last_error = error_message
        row.updated_at = completed_at

    NOTIFICATIONS_FAILED_TOTAL.labels(
        channel=channel,
        provider=provider_name,
        reason="template_render_error",
    ).inc()
    NOTIFICATIONS_DLQ_TOTAL.labels(channel=channel, reason="template_render_error").inc()

    if redis_client is not None:
        await push_to_dlq(
            redis_client,
            notification_id=notification_id,
            event_id=event_id,
            channel=channel,
            recipient=recipient,
            provider=provider_name,
            reason="template_render_error",
            last_error=error_message,
            response_code=None,
            attempt_count=attempt_number,
            stream_name=dlq_stream,
            maxlen=stream_maxlen,
        )

    return DeliveryOutcome(
        notification_id=notification_id,
        outcome="dead_letter",
        provider=provider_name,
        error=error_message,
    )


def build_default_provider(channel: SupportedWorkerChannel, settings: Settings) -> ChannelProvider:
    """Instantiate the configured primary (and optional fallback) provider for ``channel``."""
    if channel == "email":
        primary: ChannelProvider = (
            MockEmailProvider()
            if settings.email_provider_primary == "mock_email"
            else SmtpEmailProvider(
                host=settings.smtp_host,
                port=settings.smtp_port,
                from_address=settings.email_from_address,
                username=settings.smtp_username or None,
                password=settings.smtp_password or None,
                use_tls=settings.smtp_use_tls,
                timeout_seconds=settings.email_timeout_seconds,
            )
        )
        if settings.email_provider_fallback == "mock_email":
            fallback: ChannelProvider = MockEmailProvider(name="mock_email_fallback")
            return FailoverProvider(
                primary=primary,
                fallback=fallback,
                failure_threshold=settings.circuit_breaker_failure_threshold,
                cooldown_seconds=settings.circuit_breaker_cooldown_seconds,
            )
        return primary
    if channel == "sms":
        return MockSmsProvider()
    if channel == "webhook":
        return HttpWebhookProvider(
            app_env=settings.app_env,
            allowed_private_hosts=settings.allowed_private_hosts_set,
            timeout_seconds=settings.webhook_timeout_seconds,
            max_retry_delay_seconds=settings.retry_max_delay_seconds,
        )
    return MockPushProvider()


async def run_delivery_worker(channel: SupportedWorkerChannel) -> None:
    """Consume ``notifications:{channel}`` stream until stopped."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    stop_event = asyncio.Event()
    install_signal_handlers(stop_event)

    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    provider = build_default_provider(channel, settings)
    rate_limiter = RedisRateLimiter(redis_client)
    provider_rl = settings.email_rate_limit_per_min if channel == "email" else None

    stream = f"notifications:{channel}"
    group = f"{channel}-workers"
    consumer_name = f"{channel}-{socket.gethostname()}-{os.getpid()}"
    metrics_server = None
    if settings.prometheus_enabled and settings.worker_metrics_port > 0:
        metrics_server, _ = start_worker_metrics_server(settings.worker_metrics_port)
        logger.info(
            "Delivery worker (%s) metrics server listening on :%d",
            channel,
            settings.worker_metrics_port,
        )

    logger.info(
        "Delivery worker started (channel=%s provider=%s consumer=%s)",
        channel,
        provider.name,
        consumer_name,
    )
    try:

        async def _handle(msg: StreamMessage) -> None:
            notification_id = msg.fields.get("notification_id", "").strip()
            if not notification_id:
                raise ValueError(
                    f"Stream message {msg.message_id} missing required 'notification_id' field."
                )
            await process_delivery(
                session_factory,
                notification_id,
                provider=provider,
                preference_policy=settings.default_preference_missing_policy,
                redis_client=redis_client,
                rate_limiter=rate_limiter,
                provider_rate_limit_per_min=provider_rl,
                webhook_encryption_key=settings.webhook_secret_encryption_key,
                stream_maxlen=settings.redis_stream_maxlen,
                retry_base_delay=settings.retry_base_delay_seconds,
                retry_max_delay=settings.retry_max_delay_seconds,
                retry_jitter_enabled=settings.retry_jitter_enabled,
            )

        consumer = StreamConsumer(
            redis_client=redis_client,
            stream=stream,
            group=group,
            consumer_name=consumer_name,
            handler=_handle,
            claim_idle_ms=settings.redis_consumer_claim_idle_ms,
            block_ms=settings.redis_block_ms,
            stream_maxlen=settings.redis_stream_maxlen,
        )
        await consumer.run_forever(stop_event)
    finally:
        logger.info("Delivery worker (%s) shutting down cleanly.", channel)
        if metrics_server is not None:
            metrics_server.shutdown()
            metrics_server.server_close()
        await redis_client.aclose()
        await engine.dispose()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a NotifyFlow channel delivery worker.")
    parser.add_argument(
        "--channel",
        required=True,
        choices=("email", "sms", "push", "webhook"),
        help="Channel stream to consume.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_delivery_worker(args.channel))
