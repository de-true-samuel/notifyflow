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
from notifyflow.core.errors import ConflictError
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, OutboxEvent
from notifyflow.reliability.idempotency import compute_event_payload_hash
from notifyflow.schemas.events import EventCreate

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
            session.add(
                OutboxEvent(
                    id=generate_id("out"),
                    stream_name=EVENTS_INGEST_STREAM,
                    message_type="event.ingested",
                    entity_id=data.event_id,
                    payload={
                        "event_id": data.event_id,
                        "enqueued_at": format_utc_iso(now),
                    },
                    created_at=now,
                    published_at=None,
                    attempts=0,
                    last_error=None,
                )
            )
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

    return IngestResult(
        event_id=existing.id,
        status="duplicate",
        received_at=existing.created_at,
    )
