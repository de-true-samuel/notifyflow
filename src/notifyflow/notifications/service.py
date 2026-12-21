"""Notification inspection, admin DLQ retry, and cancel services (T-18, FR-10)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from notifyflow.core.clock import format_utc_iso, utc_now
from notifyflow.core.errors import NotFoundError
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Notification, OutboxEvent
from notifyflow.notifications.state_machine import (
    CANCELLABLE_STATES,
    InvalidStateTransitionError,
    NotificationStatus,
    transition_status,
)
from notifyflow.schemas.notifications import (
    DeliveryAttemptResponse,
    NotificationDetailResponse,
    NotificationRetryResponse,
)


def _to_detail(
    notification: Notification,
    attempts: list[DeliveryAttempt],
) -> NotificationDetailResponse:
    return NotificationDetailResponse(
        id=notification.id,
        event_id=notification.event_id,
        user_id=notification.user_id,
        channel=notification.channel,
        category=notification.category,
        template_id=notification.template_id,
        webhook_endpoint_id=notification.webhook_endpoint_id,
        recipient=notification.recipient,
        status=notification.status,
        status_reason=notification.status_reason,
        attempt_count=notification.attempt_count,
        max_attempts=notification.max_attempts,
        scheduled_at=notification.scheduled_at,
        next_retry_at=notification.next_retry_at,
        delivered_at=notification.delivered_at,
        last_error=notification.last_error,
        created_at=notification.created_at,
        updated_at=notification.updated_at,
        delivery_attempts=[
            DeliveryAttemptResponse(
                id=a.id,
                attempt_number=a.attempt_number,
                provider=a.provider,
                status=a.status,
                response_code=a.response_code,
                latency_ms=a.latency_ms,
                error=a.error,
                started_at=a.started_at,
                completed_at=a.completed_at,
            )
            for a in attempts
        ],
    )


async def _load_attempts(session: AsyncSession, notification_id: str) -> list[DeliveryAttempt]:
    stmt = (
        select(DeliveryAttempt)
        .where(DeliveryAttempt.notification_id == notification_id)
        .order_by(DeliveryAttempt.attempt_number.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_notification(
    session: AsyncSession,
    notification_id: str,
) -> NotificationDetailResponse:
    """Return full notification state plus ordered ``delivery_attempts``."""
    notification = await session.get(Notification, notification_id)
    if notification is None:
        raise NotFoundError(
            code="NOTIFICATION_NOT_FOUND",
            message=f"Notification {notification_id!r} was not found.",
            details={"notification_id": notification_id},
        )
    attempts = await _load_attempts(session, notification_id)
    return _to_detail(notification, attempts)


async def retry_notification(
    session: AsyncSession,
    notification_id: str,
    *,
    retry_budget: int = 5,
) -> NotificationRetryResponse:
    """Re-queue a ``DEAD_LETTER`` notification with a fresh retry budget.

    Preserves ``attempt_count`` monotonically by setting
    ``max_attempts = attempt_count + retry_budget``.
    """
    now = utc_now()
    async with session.begin():
        notification = await session.get(Notification, notification_id, with_for_update=True)
        if notification is None:
            raise NotFoundError(
                code="NOTIFICATION_NOT_FOUND",
                message=f"Notification {notification_id!r} was not found.",
                details={"notification_id": notification_id},
            )

        target = transition_status(
            notification.status,
            NotificationStatus.QUEUED,
            notification_id=notification_id,
        )
        notification.status = target.value
        notification.status_reason = None
        notification.next_retry_at = None
        notification.max_attempts = notification.attempt_count + retry_budget
        notification.updated_at = now

        session.add(
            OutboxEvent(
                id=generate_id("out"),
                stream_name=f"notifications:{notification.channel}",
                message_type="notification.queued",
                entity_id=notification.id,
                payload={
                    "notification_id": notification.id,
                    "enqueued_at": format_utc_iso(now),
                },
                created_at=now,
                published_at=None,
                attempts=0,
                last_error=None,
            )
        )

        attempt_count = notification.attempt_count
        max_attempts = notification.max_attempts

    return NotificationRetryResponse(
        id=notification_id,
        status=NotificationStatus.QUEUED.value,
        attempt_count=attempt_count,
        max_attempts=max_attempts,
        message="Re-queued for delivery (fresh retry budget granted)",
    )


async def cancel_notification(
    session: AsyncSession,
    notification_id: str,
) -> NotificationDetailResponse:
    """Cancel a ``PENDING``, ``QUEUED``, or ``RETRYING`` notification."""
    now = utc_now()
    async with session.begin():
        notification = await session.get(Notification, notification_id, with_for_update=True)
        if notification is None:
            raise NotFoundError(
                code="NOTIFICATION_NOT_FOUND",
                message=f"Notification {notification_id!r} was not found.",
                details={"notification_id": notification_id},
            )

        current = NotificationStatus(notification.status)
        if current not in CANCELLABLE_STATES:
            raise InvalidStateTransitionError(
                current=current,
                target=NotificationStatus.CANCELLED,
                notification_id=notification_id,
            )

        target = transition_status(
            current,
            NotificationStatus.CANCELLED,
            notification_id=notification_id,
        )
        notification.status = target.value
        notification.status_reason = "cancelled_by_api"
        notification.next_retry_at = None
        notification.updated_at = now

        attempts = await _load_attempts(session, notification_id)
        return _to_detail(notification, attempts)
