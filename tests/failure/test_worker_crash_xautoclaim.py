"""Failure test: Worker crash mid-delivery & XAUTOCLAIM recovery (T-32, FR-11, NFR-3)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Event, Notification, Template
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.providers.base import MockChannelProvider
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.base import StreamConsumer, StreamMessage
from notifyflow.workers.delivery_worker import process_delivery


@pytest.mark.failure
async def test_crashed_worker_sending_message_reclaimed_and_delivered() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    evt_id = generate_id("evt")
    ntf_id = generate_id("ntf")
    stream = f"test:crash:{evt_id}"
    group = "crash-workers"
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
            tpl = (
                await session.execute(
                    select(Template).where(
                        Template.name == "order_confirmation",
                        Template.channel == "email",
                        Template.version == 1,
                    )
                )
            ).scalar_one()
            now = utc_now()
            session.add(
                Event(
                    id=evt_id,
                    event_type="order.created",
                    source="order-service",
                    subject_id="usr_crash",
                    payload={"order_id": "ord_crash", "amount": 10, "currency": "USD"},
                    payload_hash="e" * 64,
                    occurred_at=now,
                    status="PROCESSED",
                    created_at=now,
                    processed_at=now,
                )
            )
            await session.flush()
            # Row stuck in SENDING when crashed worker died before TX 2 / XACK
            session.add(
                Notification(
                    id=ntf_id,
                    event_id=evt_id,
                    user_id="usr_crash",
                    channel="email",
                    category="transactional",
                    template_id=tpl.id,
                    recipient="crash@example.com",
                    idempotency_key=f"{evt_id}:email:usr_crash",
                    status="SENDING",
                    attempt_count=0,
                    max_attempts=5,
                    created_at=now,
                    updated_at=now,
                )
            )

        await redis_client.xgroup_create(stream, group, id="0", mkstream=True)
        await redis_client.xadd(stream, {"notification_id": ntf_id})
        # Worker 1 reads message into PEL and crashes without XACK
        await redis_client.xreadgroup(
            groupname=group,
            consumername="dead-w1",
            streams={stream: ">"},
        )
        await asyncio.sleep(0.15)

        provider = MockChannelProvider(name="mock_email", channel="email", default_mode="success")

        async def _handle(msg: StreamMessage) -> None:
            await process_delivery(
                factory,
                msg.fields["notification_id"],
                provider=provider,
                preference_policy="allow_transactional",
            )

        consumer = StreamConsumer(
            redis_client=redis_client,
            stream=stream,
            group=group,
            consumer_name="live-w2",
            handler=_handle,
            claim_idle_ms=50,
            block_ms=100,
        )
        claimed = await consumer._claim_idle_messages()
        assert len(claimed) == 1
        await consumer._process_message(claimed[0])

        pending = await redis_client.xpending(stream, group)
        assert int(pending["pending"]) == 0

        async with factory() as session:
            final = await session.get(Notification, ntf_id)
            assert final is not None
            assert final.status == "DELIVERED"
            assert final.attempt_count == 1
            attempts = list(
                (
                    await session.execute(
                        select(DeliveryAttempt).where(DeliveryAttempt.notification_id == ntf_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(attempts) == 1
            assert attempts[0].status == "SUCCESS"
    finally:
        await redis_client.delete(stream)
        async with factory() as session, session.begin():
            await session.execute(delete(Notification).where(Notification.id == ntf_id))
            await session.execute(delete(Event).where(Event.id == evt_id))
        await redis_client.aclose()
        await engine.dispose()
