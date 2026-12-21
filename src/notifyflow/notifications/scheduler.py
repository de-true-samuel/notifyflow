"""Durable PostgreSQL-backed scheduler for PENDING & RETRYING notifications.

Uses partial indexes + ``SELECT ... FOR UPDATE SKIP LOCKED`` so multiple scheduler
replicas never double-enqueue, and writes ``outbox_events`` rows atomically in the
same transaction (T-28, FR-14, FR-19, ADR-012).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.clock import format_utc_iso, utc_now
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Notification, OutboxEvent
from notifyflow.notifications.state_machine import NotificationStatus, transition_status


@dataclass(frozen=True, slots=True)
class SchedulerBatchResult:
    """Summary of one scheduler polling pass."""

    pending_promoted: int
    retrying_promoted: int

    @property
    def total(self) -> int:
        return self.pending_promoted + self.retrying_promoted


async def _promote_slice(
    session: AsyncSession,
    *,
    source_status: NotificationStatus,
    now: datetime,
    batch_size: int,
) -> int:
    due_col = (
        Notification.scheduled_at
        if source_status is NotificationStatus.PENDING
        else Notification.next_retry_at
    )
    stmt = (
        select(Notification)
        .where(
            Notification.status == source_status.value,
            due_col.is_not(None),
            due_col <= now,
        )
        .order_by(due_col.asc(), Notification.id.asc())
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    for row in rows:
        target = transition_status(
            row.status,
            NotificationStatus.QUEUED,
            notification_id=row.id,
        )
        row.status = target.value
        if source_status is NotificationStatus.RETRYING:
            row.next_retry_at = None
        row.updated_at = now
        session.add(
            OutboxEvent(
                id=generate_id("out"),
                stream_name=f"notifications:{row.channel}",
                message_type="notification.queued",
                entity_id=row.id,
                payload={
                    "notification_id": row.id,
                    "enqueued_at": format_utc_iso(now),
                },
                created_at=now,
                published_at=None,
            )
        )
    return len(rows)


async def promote_due_notifications(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    batch_size: int = 100,
    now: datetime | None = None,
) -> SchedulerBatchResult:
    """Atomically promote due ``PENDING`` and ``RETRYING`` rows to ``QUEUED`` + outbox."""
    effective_now = utc_now() if now is None else now
    async with session_factory() as session, session.begin():
        pending_promoted = await _promote_slice(
            session,
            source_status=NotificationStatus.PENDING,
            now=effective_now,
            batch_size=batch_size,
        )
        retrying_promoted = await _promote_slice(
            session,
            source_status=NotificationStatus.RETRYING,
            now=effective_now,
            batch_size=batch_size,
        )
    return SchedulerBatchResult(
        pending_promoted=pending_promoted,
        retrying_promoted=retrying_promoted,
    )
