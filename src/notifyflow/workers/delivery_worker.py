"""Generic per-channel delivery worker for email, sms, and push (T-17, FR-9, FR-11, FR-12).

Run with:
    python -m notifyflow.workers.delivery_worker --channel email
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import socket
import time
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.clock import utc_now
from notifyflow.core.config import Settings, get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Event, Notification, Template
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.notifications.preferences import should_deliver_notification
from notifyflow.notifications.state_machine import (
    TERMINAL_STATES,
    NotificationStatus,
    transition_status,
)
from notifyflow.providers.base import ChannelProvider, DeliveryRequest
from notifyflow.providers.email import MockEmailProvider, SmtpEmailProvider
from notifyflow.providers.push import MockPushProvider
from notifyflow.providers.sms import MockSmsProvider
from notifyflow.schemas.preferences import PreferencePolicy
from notifyflow.templates.renderer import TemplateRenderError, render_notification_template
from notifyflow.workers.base import (
    StreamConsumer,
    StreamMessage,
    install_signal_handlers,
)

logger = logging.getLogger(__name__)

OutcomeKind = Literal["delivered", "skipped", "cancelled", "failed", "dead_letter"]
SupportedWorkerChannel = Literal["email", "sms", "push"]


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
) -> DeliveryOutcome:
    """Execute delivery for a single notification with short non-blocking DB transactions.

    TX 1: Lock row, skip terminal states, re-check preferences (ADR-005), transition to SENDING.
    Outside TX: Render pinned template and call external provider.
    TX 2: Append ``delivery_attempts`` row and persist final status.
    """
    started_at = utc_now()

    # --- TX 1: Claim notification & snapshot render inputs ---
    async with session_factory() as session, session.begin():
        notification = await session.get(Notification, notification_id, with_for_update=True)
        if notification is None:
            logger.warning("Notification %s not found; skipping message", notification_id)
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        current_status = NotificationStatus(notification.status)
        if current_status in TERMINAL_STATES:
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        if current_status is NotificationStatus.DEAD_LETTER:
            return DeliveryOutcome(notification_id=notification_id, outcome="skipped")

        if notification.user_id is not None and not await should_deliver_notification(
            session,
            notification.user_id,
            notification.channel,
            notification.category,
            policy=preference_policy,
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

        sending_status = transition_status(
            current_status,
            NotificationStatus.SENDING,
            notification_id=notification_id,
        )
        notification.status = sending_status.value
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
        channel = notification.channel
        recipient = notification.recipient
        event_payload = dict(event.payload) if event is not None else {}
        template_subject = template.subject if template is not None else None
        template_body = template.body if template is not None else None

    # --- Render template outside DB lock ---
    if template_body is None:
        render_error = "Missing pinned template for notification."
        return await _record_template_failure(
            session_factory,
            notification_id=notification_id,
            attempt_number=attempt_number,
            provider_name=provider.name,
            started_at=started_at,
            error_message=render_error,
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
            attempt_number=attempt_number,
            provider_name=provider.name,
            started_at=started_at,
            error_message=f"{exc.code}: {exc.message}",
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
    )
    t0 = time.monotonic()
    result = await provider.send(request)
    latency_ms = int((time.monotonic() - t0) * 1000)
    completed_at = utc_now()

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
            row.status_reason = None
            row.last_error = None
            outcome: OutcomeKind = "delivered"
        elif not result.retryable or attempt_number >= max_attempts:
            target = transition_status(
                row.status,
                NotificationStatus.DEAD_LETTER,
                notification_id=notification_id,
            )
            row.status = target.value
            row.status_reason = (
                "non_retryable_error" if not result.retryable else "max_attempts_exhausted"
            )
            row.last_error = result.error_message
            outcome = "dead_letter"
        else:
            target = transition_status(
                row.status,
                NotificationStatus.FAILED,
                notification_id=notification_id,
            )
            row.status = target.value
            row.last_error = result.error_message
            outcome = "failed"

    return DeliveryOutcome(
        notification_id=notification_id,
        outcome=outcome,
        provider=result.provider,
        response_code=result.response_code,
        error=result.error_message,
    )


async def _record_template_failure(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    notification_id: str,
    attempt_number: int,
    provider_name: str,
    started_at: object,
    error_message: str,
) -> DeliveryOutcome:
    from datetime import datetime

    completed_at = utc_now()
    started_dt = started_at if isinstance(started_at, datetime) else completed_at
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
                started_at=started_dt,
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
        row.status_reason = "template_render_error"
        row.last_error = error_message
        row.updated_at = completed_at

    return DeliveryOutcome(
        notification_id=notification_id,
        outcome="dead_letter",
        provider=provider_name,
        error=error_message,
    )


def build_default_provider(channel: SupportedWorkerChannel, settings: Settings) -> ChannelProvider:
    """Instantiate the configured primary provider for ``channel``."""
    if channel == "email":
        if settings.email_provider_primary == "mock_email":
            return MockEmailProvider()
        return SmtpEmailProvider(
            host=settings.smtp_host,
            port=settings.smtp_port,
            from_address=settings.email_from_address,
            username=settings.smtp_username or None,
            password=settings.smtp_password or None,
            use_tls=settings.smtp_use_tls,
            timeout_seconds=settings.email_timeout_seconds,
        )
    if channel == "sms":
        return MockSmsProvider()
    return MockPushProvider()


async def run_delivery_worker(channel: SupportedWorkerChannel) -> None:
    """Consume ``notifications:{channel}`` stream until stopped."""
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    stop_event = asyncio.Event()
    install_signal_handlers(stop_event)

    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    provider = build_default_provider(channel, settings)

    stream = f"notifications:{channel}"
    group = f"{channel}-workers"
    consumer_name = f"{channel}-{socket.gethostname()}-{os.getpid()}"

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
        await redis_client.aclose()
        await engine.dispose()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a NotifyFlow channel delivery worker.")
    parser.add_argument(
        "--channel",
        required=True,
        choices=("email", "sms", "push"),
        help="Channel stream to consume.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_delivery_worker(args.channel))
