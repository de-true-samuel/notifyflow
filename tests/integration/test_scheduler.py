"""Integration tests for durable PG scheduler worker (T-28, FR-14, FR-19, ADR-012)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Event, Notification, OutboxEvent, Template
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.outbox import relay_outbox_batch
from notifyflow.notifications.scheduler import promote_due_notifications
from notifyflow.providers.base import MockChannelProvider
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.delivery_worker import process_delivery


async def _seed_notification(
    factory: Any,
    *,
    status: str,
    channel: str = "email",
    template_id: str | None = None,
    scheduled_at: datetime | None = None,
    next_retry_at: datetime | None = None,
) -> tuple[str, str]:
    evt_id = generate_id("evt")
    ntf_id = generate_id("ntf")
    now = utc_now()
    async with factory() as session, session.begin():
        session.add(
            Event(
                id=evt_id,
                event_type="reminder.scheduled",
                source="reminder-service",
                subject_id="usr_t28",
                payload={"title": "Invoice due", "message": "Pay invoice"},
                payload_hash="c" * 64,
                occurred_at=now,
                scheduled_for=scheduled_at,
                status="PROCESSED",
                created_at=now,
                processed_at=now,
            )
        )
        await session.flush()
        session.add(
            Notification(
                id=ntf_id,
                event_id=evt_id,
                user_id="usr_t28",
                channel=channel,
                category="reminder",
                template_id=template_id,
                recipient="user@example.com",
                idempotency_key=f"{evt_id}:{channel}:usr_t28",
                status=status,
                scheduled_at=scheduled_at,
                next_retry_at=next_retry_at,
                attempt_count=1 if status == "RETRYING" else 0,
                max_attempts=5,
                created_at=now,
                updated_at=now,
            )
        )
    return evt_id, ntf_id


async def _cleanup(event_ids: list[str]) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if event_ids:
                ntf_ids = list(
                    (
                        await session.execute(
                            select(Notification.id).where(Notification.event_id.in_(event_ids))
                        )
                    )
                    .scalars()
                    .all()
                )
                if ntf_ids:
                    await session.execute(
                        delete(DeliveryAttempt).where(DeliveryAttempt.notification_id.in_(ntf_ids))
                    )
                    await session.execute(
                        delete(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids))
                    )
                await session.execute(
                    delete(Notification).where(Notification.event_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_scheduler_promotes_due_pending_and_skips_future_and_cancelled() -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    event_ids: list[str] = []
    now = utc_now()
    try:
        evt_due, ntf_due = await _seed_notification(
            factory, status="PENDING", scheduled_at=now - timedelta(seconds=5)
        )
        evt_future, ntf_future = await _seed_notification(
            factory, status="PENDING", scheduled_at=now + timedelta(minutes=10)
        )
        evt_cancelled, ntf_cancelled = await _seed_notification(
            factory, status="CANCELLED", scheduled_at=now - timedelta(seconds=5)
        )
        event_ids.extend([evt_due, evt_future, evt_cancelled])

        result = await promote_due_notifications(factory, batch_size=50, now=now)
        assert result.pending_promoted >= 1

        async with factory() as session:
            due_row = await session.get(Notification, ntf_due)
            future_row = await session.get(Notification, ntf_future)
            cancelled_row = await session.get(Notification, ntf_cancelled)
            assert due_row is not None and due_row.status == "QUEUED"
            # Preserve original scheduled_at for audit
            assert due_row.scheduled_at is not None
            assert future_row is not None and future_row.status == "PENDING"
            assert cancelled_row is not None and cancelled_row.status == "CANCELLED"

            due_outbox = list(
                (await session.execute(select(OutboxEvent).where(OutboxEvent.entity_id == ntf_due)))
                .scalars()
                .all()
            )
            assert len(due_outbox) == 1
            assert due_outbox[0].stream_name == "notifications:email"
            assert due_outbox[0].message_type == "notification.queued"
            assert due_outbox[0].payload["notification_id"] == ntf_due

            future_outbox = list(
                (
                    await session.execute(
                        select(OutboxEvent).where(OutboxEvent.entity_id == ntf_future)
                    )
                )
                .scalars()
                .all()
            )
            assert future_outbox == []
    finally:
        await engine.dispose()
        await _cleanup(event_ids=event_ids)


@pytest.mark.integration
async def test_scheduler_promotes_due_retrying_and_delivers_via_outbox() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    event_ids: list[str] = []
    now = utc_now()
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
            tpl = (
                await session.execute(
                    select(Template).where(
                        Template.name == "reminder",
                        Template.channel == "email",
                        Template.version == 1,
                    )
                )
            ).scalar_one()
            template_id = tpl.id

        evt_retry, ntf_retry = await _seed_notification(
            factory,
            status="RETRYING",
            template_id=template_id,
            next_retry_at=now - timedelta(seconds=2),
        )
        evt_future, ntf_future = await _seed_notification(
            factory,
            status="RETRYING",
            template_id=template_id,
            next_retry_at=now + timedelta(minutes=5),
        )
        event_ids.extend([evt_retry, evt_future])

        res = await promote_due_notifications(factory, batch_size=50, now=now)
        assert res.retrying_promoted >= 1

        async with factory() as session:
            retry_row = await session.get(Notification, ntf_retry)
            future_row = await session.get(Notification, ntf_future)
            assert retry_row is not None
            assert retry_row.status == "QUEUED"
            assert retry_row.next_retry_at is None
            assert future_row is not None and future_row.status == "RETRYING"

        # Relay outbox and deliver attempt 2 cleanly
        await relay_outbox_batch(factory, redis_client, batch_size=50, stream_maxlen=10000)
        provider = MockChannelProvider(name="mock_email", channel="email", default_mode="success")
        out = await process_delivery(
            factory,
            ntf_retry,
            provider=provider,
            preference_policy="allow_transactional",
        )
        assert out.outcome == "delivered"
        async with factory() as session:
            final = await session.get(Notification, ntf_retry)
            assert final is not None
            assert final.status == "DELIVERED"
            assert final.attempt_count == 2
    finally:
        await redis_client.aclose()
        await engine.dispose()
        await _cleanup(event_ids=event_ids)


@pytest.mark.integration
async def test_two_concurrent_schedulers_never_double_enqueue() -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    event_ids: list[str] = []
    ntf_ids: list[str] = []
    now = utc_now()
    try:
        for idx in range(20):
            if idx % 2 == 0:
                evt_id, ntf_id = await _seed_notification(
                    factory, status="PENDING", scheduled_at=now - timedelta(seconds=1)
                )
            else:
                evt_id, ntf_id = await _seed_notification(
                    factory, status="RETRYING", next_retry_at=now - timedelta(seconds=1)
                )
            event_ids.append(evt_id)
            ntf_ids.append(ntf_id)

        r1, r2 = await asyncio.gather(
            promote_due_notifications(factory, batch_size=20, now=now),
            promote_due_notifications(factory, batch_size=20, now=now),
        )
        assert r1.total >= 0 and r2.total >= 0

        async with factory() as session:
            for ntf_id in ntf_ids:
                row = await session.get(Notification, ntf_id)
                assert row is not None and row.status == "QUEUED"
                outbox_rows = list(
                    (
                        await session.execute(
                            select(OutboxEvent).where(OutboxEvent.entity_id == ntf_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(outbox_rows) == 1
    finally:
        await engine.dispose()
        await _cleanup(event_ids=event_ids)
