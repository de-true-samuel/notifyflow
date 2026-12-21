"""Integration tests for Redis Streams consumer base & event worker (T-14, FR-11, NFR-3)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, Notification, OutboxEvent
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.notifications.rules import RuleEngine
from notifyflow.observability.metrics import REGISTRY
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.base import (
    StreamConsumer,
    StreamMessage,
    ensure_consumer_group,
)
from notifyflow.workers.event_worker import handle_event_message


async def _pending_count(redis_client: Redis, stream: str, group: str) -> int:
    info: Any = await redis_client.xpending(stream, group)
    return int(info["pending"])


async def _read_stream(redis_client: Redis, stream: str) -> list[dict[str, str]]:
    raw: Any = await redis_client.xrange(stream)
    if not raw:
        return []
    return [{str(k): str(v) for k, v in fields.items()} for _, fields in raw if fields is not None]


@pytest.mark.integration
async def test_consumer_group_creation_is_idempotent_and_acks_after_success() -> None:
    redis_client = create_redis_client(get_settings())
    stream = f"test:stream:{generate_id('out')}"
    dlq = f"test:dlq:{generate_id('out')}"
    group = "test-group"
    received: list[StreamMessage] = []

    async def _handler(msg: StreamMessage) -> None:
        received.append(msg)

    try:
        await ensure_consumer_group(redis_client, stream, group)
        # Calling again must ignore BUSYGROUP cleanly
        await ensure_consumer_group(redis_client, stream, group)

        await redis_client.xadd(stream, {"event_id": "evt_123"})

        consumer = StreamConsumer(
            redis_client=redis_client,
            stream=stream,
            group=group,
            consumer_name="worker-1",
            handler=_handler,
            dlq_stream=dlq,
            claim_idle_ms=100,
            block_ms=100,
        )
        processed = await consumer.run_once()
        assert processed == 1
        assert len(received) == 1
        assert received[0].fields["event_id"] == "evt_123"
        assert await _pending_count(redis_client, stream, group) == 0
    finally:
        await redis_client.delete(stream, dlq)
        await redis_client.aclose()


@pytest.mark.integration
async def test_failing_handler_leaves_message_in_pel_and_xautoclaim_recovers_it() -> None:
    redis_client = create_redis_client(get_settings())
    stream = f"test:stream:{generate_id('out')}"
    dlq = f"test:dlq:{generate_id('out')}"
    group = "test-group"
    recovered: list[str] = []

    async def _failing_handler(msg: StreamMessage) -> None:
        raise RuntimeError(f"boom on {msg.message_id}")

    async def _ok_handler(msg: StreamMessage) -> None:
        recovered.append(msg.fields["event_id"])

    try:
        await ensure_consumer_group(redis_client, stream, group)
        await redis_client.xadd(stream, {"event_id": "evt_crash"})

        c1 = StreamConsumer(
            redis_client=redis_client,
            stream=stream,
            group=group,
            consumer_name="worker-crashed",
            handler=_failing_handler,
            dlq_stream=dlq,
            claim_idle_ms=50,
            block_ms=50,
            max_deliveries=5,
        )
        await c1.run_once()
        assert await _pending_count(redis_client, stream, group) == 1

        await asyncio.sleep(0.12)

        c2 = StreamConsumer(
            redis_client=redis_client,
            stream=stream,
            group=group,
            consumer_name="worker-healthy",
            handler=_ok_handler,
            dlq_stream=dlq,
            claim_idle_ms=50,
            block_ms=50,
            max_deliveries=5,
        )
        await c2.run_once()
        assert recovered == ["evt_crash"]
        assert await _pending_count(redis_client, stream, group) == 0
    finally:
        await redis_client.delete(stream, dlq)
        await redis_client.aclose()


@pytest.mark.integration
async def test_poison_pill_message_is_moved_to_dlq_and_acked() -> None:
    redis_client = create_redis_client(get_settings())
    stream = f"test:stream:{generate_id('out')}"
    dlq = f"test:dlq:{generate_id('out')}"
    group = "test-group"
    dlq_metric_before = float(
        REGISTRY.get_sample_value(
            "notifications_dlq_total",
            {"channel": "events", "reason": "poison_pill"},
        )
        or 0.0
    )

    async def _always_fail(msg: StreamMessage) -> None:
        raise ValueError(f"bad payload {msg.message_id}")

    try:
        await ensure_consumer_group(redis_client, stream, group)
        await redis_client.xadd(stream, {"event_id": "evt_poison"})

        consumer = StreamConsumer(
            redis_client=redis_client,
            stream=stream,
            group=group,
            consumer_name="worker-1",
            handler=_always_fail,
            dlq_stream=dlq,
            claim_idle_ms=20,
            block_ms=20,
            max_deliveries=2,
        )
        # Delivery 1 fails, stays in PEL
        await consumer.run_once()
        assert await _pending_count(redis_client, stream, group) == 1
        assert await _read_stream(redis_client, dlq) == []

        await asyncio.sleep(0.05)

        # Delivery 2 exceeds/hits max_deliveries -> DLQ + XACK
        await consumer.run_once()
        assert await _pending_count(redis_client, stream, group) == 0
        dlq_entries = await _read_stream(redis_client, dlq)
        assert len(dlq_entries) == 1
        assert dlq_entries[0]["stream"] == stream
        assert dlq_entries[0]["reason"] == "poison_pill"
        dlq_metric_after = float(
            REGISTRY.get_sample_value(
                "notifications_dlq_total",
                {"channel": "events", "reason": "poison_pill"},
            )
            or 0.0
        )
        assert dlq_metric_after == dlq_metric_before + 1.0
    finally:
        await redis_client.delete(stream, dlq)
        await redis_client.aclose()


@pytest.mark.integration
async def test_handle_event_message_processes_real_event() -> None:
    evt_id = generate_id("evt")
    user_id = f"usr_{generate_id('evt')}"
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    now = utc_now()
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
            session.add(
                Event(
                    id=evt_id,
                    event_type="order.created",
                    source="order-service",
                    subject_id=user_id,
                    payload={
                        "order_id": "ord_555",
                        "amount": 25,
                        "currency": "NGN",
                        "recipient": {"email": "a@example.com", "push_token": "tok_555"},
                    },
                    payload_hash="f" * 64,
                    occurred_at=now,
                    scheduled_for=None,
                    status="RECEIVED",
                    created_at=now,
                    processed_at=None,
                )
            )

        msg = StreamMessage(message_id="1-0", fields={"event_id": evt_id})
        await handle_event_message(
            msg,
            session_factory=factory,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )

        async with factory() as session:
            evt = await session.get(Event, evt_id)
            assert evt is not None
            assert evt.status == "PROCESSED"
            ntfs = list(
                (await session.execute(select(Notification).where(Notification.event_id == evt_id)))
                .scalars()
                .all()
            )
            assert len(ntfs) == 2
    finally:
        async with factory() as session, session.begin():
            ntf_ids = list(
                (
                    await session.execute(
                        select(Notification.id).where(Notification.event_id == evt_id)
                    )
                )
                .scalars()
                .all()
            )
            if ntf_ids:
                await session.execute(delete(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids)))
            await session.execute(delete(Notification).where(Notification.event_id == evt_id))
            await session.execute(delete(Event).where(Event.id == evt_id))
        await engine.dispose()
