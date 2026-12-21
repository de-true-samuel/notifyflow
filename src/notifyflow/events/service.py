"""Event ingestion service with race-safe idempotency and atomic outbox write."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from notifyflow.core.clock import format_utc_iso, utc_now
from notifyflow.core.errors import ConflictError, NotFoundError
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, Notification, OutboxEvent, Template
from notifyflow.observability.metrics import EVENTS_RECEIVED_TOTAL
from notifyflow.observability.tracing import inject_traceparent
from notifyflow.reliability.idempotency import compute_event_payload_hash
from notifyflow.schemas.events import (
    EventCreate,
    EventDetailResponse,
    EventNotificationSummary,
)

EVENTS_INGEST_STREAM = "events:ingest"


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Outcome of ingesting an event."""

    event_id: str
    status: Literal["accepted", "duplicate"]
    received_at: datetime


async def ingest_event(session: AsyncSession, data: EventCreate) -> IngestResult:
    """Persist an event and its outbox row atomically in one PostgreSQL transaction.

    Uses ``INSERT ... ON CONFLICT DO NOTHING`` so concurrent submissions with the
    same ``event_id`` serialize safely at the PK index:
    - First writer inserts ``events`` + ``outbox_events`` and returns ``accepted``.
    - Duplicate with matching canonical hash returns ``duplicate`` (no extra rows).
    - Duplicate with differing canonical hash raises ``409 EVENT_ID_CONFLICT``.
    """
    payload_hash = compute_event_payload_hash(
        event_type=data.event_type,
        source=data.source,
        subject_id=data.subject_id,
        payload=data.payload,
    )
    now = utc_now()

    async with session.begin():
        insert_stmt = (
            pg_insert(Event)
            .values(
                id=data.event_id,
                event_type=data.event_type,
                source=data.source,
                subject_id=data.subject_id,
                payload=data.payload,
                payload_hash=payload_hash,
                occurred_at=data.occurred_at,
                scheduled_for=data.scheduled_for,
                status="RECEIVED",
                created_at=now,
                processed_at=None,
            )
            .on_conflict_do_nothing(index_elements=["id"])
            .returning(Event.id)
        )
        inserted_id = (await session.execute(insert_stmt)).scalar_one_or_none()

        if inserted_id is not None:
            outbox_payload: dict[str, str] = {
                "event_id": data.event_id,
                "enqueued_at": format_utc_iso(now),
            }
            inject_traceparent(outbox_payload)
            session.add(
                OutboxEvent(
                    id=generate_id("out"),
                    stream_name=EVENTS_INGEST_STREAM,
                    message_type="event.ingested",
                    entity_id=data.event_id,
                    payload=outbox_payload,
                    created_at=now,
                    published_at=None,
                    attempts=0,
                    last_error=None,
                )
            )
            EVENTS_RECEIVED_TOTAL.labels(event_type=data.event_type, status="accepted").inc()
            return IngestResult(
                event_id=data.event_id,
                status="accepted",
                received_at=now,
            )

        existing = (
            await session.execute(select(Event).where(Event.id == data.event_id))
        ).scalar_one()

    if not hmac.compare_digest(existing.payload_hash, payload_hash):
        raise ConflictError(
            code="EVENT_ID_CONFLICT",
            message=f"Event ID {data.event_id!r} already exists with a different payload.",
            details={"event_id": data.event_id},
        )

    EVENTS_RECEIVED_TOTAL.labels(event_type=existing.event_type, status="duplicate").inc()
    return IngestResult(
        event_id=existing.id,
        status="duplicate",
        received_at=existing.created_at,
    )


async def get_event(session: AsyncSession, event_id: str) -> EventDetailResponse:
    """Return event metadata and summaries of generated notifications (FR-3)."""
    event = await session.get(Event, event_id)
    if event is None:
        raise NotFoundError(
            code="EVENT_NOT_FOUND",
            message=f"Event {event_id!r} was not found.",
            details={"event_id": event_id},
        )

    stmt = (
        select(Notification, Template.name, Template.version)
        .outerjoin(Template, Notification.template_id == Template.id)
        .where(Notification.event_id == event_id)
        .order_by(Notification.created_at.asc(), Notification.id.asc())
    )
    rows = (await session.execute(stmt)).all()

    notifications = [
        EventNotificationSummary(
            id=notification.id,
            channel=notification.channel,
            category=notification.category,
            template_name=template_name,
            template_version=template_version,
            status=notification.status,
            attempt_count=notification.attempt_count,
            last_error=notification.last_error,
        )
        for notification, template_name, template_version in rows
    ]

    return EventDetailResponse(
        event_id=event.id,
        event_type=event.event_type,
        source=event.source,
        subject_id=event.subject_id,
        status=event.status,
        occurred_at=event.occurred_at,
        scheduled_for=event.scheduled_for,
        created_at=event.created_at,
        notifications=notifications,
    )
