"""Idempotent event processor fanning domain events into notifications + outbox rows.

Traceability: T-13, FR-5, FR-6, FR-7, FR-9, ADR-003, ADR-004, ADR-005, ADR-009.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.clock import format_utc_iso, utc_now
from notifyflow.core.errors import NotFoundError
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, Notification, OutboxEvent, WebhookEndpoint
from notifyflow.notifications.preferences import should_deliver_notification
from notifyflow.notifications.rules import RuleEngine
from notifyflow.notifications.state_machine import NotificationStatus
from notifyflow.observability.metrics import NOTIFICATIONS_CREATED_TOTAL
from notifyflow.observability.tracing import inject_traceparent
from notifyflow.reliability.idempotency import build_notification_idempotency_key
from notifyflow.schemas.preferences import PreferencePolicy
from notifyflow.templates.seed import resolve_template

logger = logging.getLogger(__name__)

_RECIPIENT_KEYS: dict[str, str] = {
    "email": "email",
    "sms": "phone",
    "push": "push_token",
}


@dataclass(frozen=True, slots=True)
class ProcessEventResult:
    """Summary counts from processing a single event."""

    event_id: str
    notifications_created: int
    notifications_queued: int
    notifications_pending: int
    notifications_suppressed: int
    skipped_existing: int


def _extract_recipient(payload: Mapping[str, Any], channel: str) -> str | None:
    recipient_obj = payload.get("recipient")
    if not isinstance(recipient_obj, Mapping):
        return None
    field = _RECIPIENT_KEYS.get(channel)
    if field is None:
        return None
    raw = recipient_obj.get(field)
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    return stripped if stripped else None


async def process_event(
    session_factory: async_sessionmaker[AsyncSession],
    event_id: str,
    *,
    rule_engine: RuleEngine,
    preference_policy: PreferencePolicy,
    max_attempts: int = 5,
) -> ProcessEventResult:
    """Evaluate rules, preferences, and templates for ``event_id`` atomically.

    Idempotent on replay: ``ON CONFLICT (idempotency_key) DO NOTHING`` ensures
    reprocessing never creates duplicate ``notifications`` or ``outbox_events``.
    """
    now = utc_now()
    created = 0
    queued = 0
    pending = 0
    suppressed = 0
    skipped = 0

    async with session_factory() as session, session.begin():
        event = await session.get(Event, event_id)
        if event is None:
            raise NotFoundError(
                code="EVENT_NOT_FOUND",
                message=f"Event {event_id!r} was not found for processing.",
                details={"event_id": event_id},
            )

        rules = rule_engine.match(event.event_type, event.payload)
        if not rules:
            logger.info(
                "No notification rules matched event_id=%s event_type=%s",
                event.id,
                event.event_type,
            )

        for rule in rules:
            if rule.channel == "webhook":
                whk_stmt = select(WebhookEndpoint).where(
                    WebhookEndpoint.active.is_(True),
                    or_(
                        WebhookEndpoint.user_id.is_(None),
                        WebhookEndpoint.user_id == event.subject_id,
                    ),
                )
                endpoints = list((await session.execute(whk_stmt)).scalars().all())
                matching = [ep for ep in endpoints if event.event_type in ep.event_types]
                for ep in matching:
                    idem_key = build_notification_idempotency_key(
                        event.id,
                        rule.id,
                        "webhook",
                        ep.id,
                    )
                    if not await should_deliver_notification(
                        session,
                        event.subject_id,
                        "webhook",
                        rule.category,
                        policy=preference_policy,
                    ):
                        whk_status = NotificationStatus.CANCELLED
                        whk_reason: str | None = "suppressed_by_preference"
                        whk_sched = None
                    elif event.scheduled_for is not None and event.scheduled_for > now:
                        whk_status = NotificationStatus.PENDING
                        whk_reason = None
                        whk_sched = event.scheduled_for
                    else:
                        whk_status = NotificationStatus.QUEUED
                        whk_reason = None
                        whk_sched = None

                    whk_ntf_id = generate_id("ntf")
                    whk_insert = (
                        pg_insert(Notification)
                        .values(
                            id=whk_ntf_id,
                            event_id=event.id,
                            user_id=event.subject_id,
                            channel="webhook",
                            category=rule.category,
                            template_id=None,
                            webhook_endpoint_id=ep.id,
                            recipient=ep.url,
                            idempotency_key=idem_key,
                            status=whk_status.value,
                            status_reason=whk_reason,
                            attempt_count=0,
                            max_attempts=max_attempts,
                            scheduled_at=whk_sched,
                            next_retry_at=None,
                            delivered_at=None,
                            last_error=None,
                            created_at=now,
                            updated_at=now,
                        )
                        .on_conflict_do_nothing(constraint="uq_notifications_idempotency_key")
                        .returning(Notification.id)
                    )
                    whk_inserted_id = (await session.execute(whk_insert)).scalar_one_or_none()
                    if whk_inserted_id is None:
                        skipped += 1
                        continue
                    created += 1
                    NOTIFICATIONS_CREATED_TOTAL.labels(channel="webhook").inc()
                    if whk_status is NotificationStatus.QUEUED:
                        queued += 1
                        whk_outbox_payload: dict[str, Any] = {
                            "notification_id": whk_inserted_id,
                            "enqueued_at": format_utc_iso(now),
                        }
                        inject_traceparent(whk_outbox_payload)
                        session.add(
                            OutboxEvent(
                                id=generate_id("out"),
                                stream_name="notifications:webhook",
                                message_type="notification.queued",
                                entity_id=whk_inserted_id,
                                payload=whk_outbox_payload,
                                created_at=now,
                                published_at=None,
                                attempts=0,
                                last_error=None,
                            )
                        )
                    elif whk_status is NotificationStatus.PENDING:
                        pending += 1
                    else:
                        suppressed += 1
                continue

            if rule.template_name is None:
                continue

            recipient = _extract_recipient(event.payload, rule.channel)
            destination_key = recipient if recipient is not None else "missing"
            idempotency_key = build_notification_idempotency_key(
                event.id,
                rule.id,
                rule.channel,
                destination_key,
            )

            template = await resolve_template(
                session,
                name=rule.template_name,
                channel=rule.channel,
                version=rule.template_version,
            )

            status: NotificationStatus
            status_reason: str | None = None
            scheduled_at = None

            if recipient is None:
                status = NotificationStatus.CANCELLED
                status_reason = "missing_recipient"
                logger.warning(
                    "Missing recipient for event_id=%s rule=%s channel=%s",
                    event.id,
                    rule.id,
                    rule.channel,
                )
            elif not await should_deliver_notification(
                session,
                event.subject_id,
                rule.channel,
                rule.category,
                policy=preference_policy,
            ):
                status = NotificationStatus.CANCELLED
                status_reason = "suppressed_by_preference"
            elif event.scheduled_for is not None and event.scheduled_for > now:
                status = NotificationStatus.PENDING
                scheduled_at = event.scheduled_for
            else:
                status = NotificationStatus.QUEUED

            notification_id = generate_id("ntf")
            insert_stmt = (
                pg_insert(Notification)
                .values(
                    id=notification_id,
                    event_id=event.id,
                    user_id=event.subject_id,
                    channel=rule.channel,
                    category=rule.category,
                    template_id=template.id,
                    webhook_endpoint_id=None,
                    recipient=recipient if recipient is not None else "",
                    idempotency_key=idempotency_key,
                    status=status.value,
                    status_reason=status_reason,
                    attempt_count=0,
                    max_attempts=max_attempts,
                    scheduled_at=scheduled_at,
                    next_retry_at=None,
                    delivered_at=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(constraint="uq_notifications_idempotency_key")
                .returning(Notification.id)
            )
            inserted_id = (await session.execute(insert_stmt)).scalar_one_or_none()
            if inserted_id is None:
                skipped += 1
                continue

            created += 1
            NOTIFICATIONS_CREATED_TOTAL.labels(channel=rule.channel).inc()
            if status is NotificationStatus.QUEUED:
                queued += 1
                outbox_payload: dict[str, Any] = {
                    "notification_id": inserted_id,
                    "enqueued_at": format_utc_iso(now),
                }
                inject_traceparent(outbox_payload)
                session.add(
                    OutboxEvent(
                        id=generate_id("out"),
                        stream_name=f"notifications:{rule.channel}",
                        message_type="notification.queued",
                        entity_id=inserted_id,
                        payload=outbox_payload,
                        created_at=now,
                        published_at=None,
                        attempts=0,
                        last_error=None,
                    )
                )
            elif status is NotificationStatus.PENDING:
                pending += 1
            else:
                suppressed += 1

        event.status = "PROCESSED"
        event.processed_at = now

    return ProcessEventResult(
        event_id=event_id,
        notifications_created=created,
        notifications_queued=queued,
        notifications_pending=pending,
        notifications_suppressed=suppressed,
        skipped_existing=skipped,
    )
