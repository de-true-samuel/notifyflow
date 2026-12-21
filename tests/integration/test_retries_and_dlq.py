"""Integration tests for worker retry scheduling and DLQ emission (T-20, FR-14, FR-15)."""

from __future__ import annotations

from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Event, Notification, Template
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.providers.sms import MockSmsProvider
from notifyflow.reliability.dlq import DLQ_STREAM
from notifyflow.workers.delivery_worker import process_delivery


async def _read_stream(redis_client: Redis, stream_name: str) -> list[dict[str, str]]:
    raw: Any = await redis_client.xrange(stream_name)
    if not raw:
        return []
    return [{str(k): str(v) for k, v in fields.items()} for _, fields in raw if fields is not None]


async def _seed_sms_notification(
    *,
    status: str = "QUEUED",
    attempt_count: int = 0,
    max_attempts: int = 5,
    payload: dict[str, Any] | None = None,
    template_body: str = "Order {{ order_id }} update",
) -> tuple[str, str, str]:
    evt_id = generate_id("evt")
    tpl_id = generate_id("tpl")
    ntf_id = generate_id("ntf")
    now = utc_now()
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            session.add(
                Event(
                    id=evt_id,
                    event_type="payment.failed",
                    source="svc",
                    subject_id="usr_1",
                    payload=payload if payload is not None else {"order_id": "ord_1"},
                    payload_hash="a" * 64,
                    occurred_at=now,
                    scheduled_for=None,
                    status="PROCESSED",
                    created_at=now,
                    processed_at=now,
                )
            )
            session.add(
                Template(
                    id=tpl_id,
                    name=f"tpl_{tpl_id}",
                    version=1,
                    channel="sms",
                    subject=None,
                    body=template_body,
                    is_active=True,
                    created_at=now,
                )
            )
            await session.flush()
            session.add(
                Notification(
                    id=ntf_id,
                    event_id=evt_id,
                    user_id="usr_1",
                    channel="sms",
                    category="transactional",
                    template_id=tpl_id,
                    webhook_endpoint_id=None,
                    recipient="+2348000000000",
                    idempotency_key=f"{evt_id}:r1:sms:+2348000000000",
                    status=status,
                    status_reason=None,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    scheduled_at=None,
                    next_retry_at=None,
                    delivered_at=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
    finally:
        await engine.dispose()
    return evt_id, tpl_id, ntf_id


async def _cleanup(
    event_ids: list[str],
    tpl_ids: list[str],
    ntf_ids: list[str],
    dlq_stream: str,
    redis_client: Redis,
) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if ntf_ids:
                await session.execute(
                    delete(DeliveryAttempt).where(DeliveryAttempt.notification_id.in_(ntf_ids))
                )
                await session.execute(delete(Notification).where(Notification.id.in_(ntf_ids)))
            if event_ids:
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if tpl_ids:
                await session.execute(delete(Template).where(Template.id.in_(tpl_ids)))
    finally:
        await engine.dispose()
    await redis_client.delete(dlq_stream)


@pytest.mark.integration
async def test_retryable_error_schedules_retrying_and_honors_retry_after() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    dlq_stream = f"test:dlq:{generate_id('out')}"
    evt_id, tpl_id, ntf_id = await _seed_sms_notification(max_attempts=5)
    try:
        assert DLQ_STREAM == "notifications:dlq"
        before = utc_now()
        outcome = await process_delivery(
            factory,
            ntf_id,
            provider=MockSmsProvider(default_mode="429", retry_after_seconds=45.0),
            preference_policy="allow_transactional",
            redis_client=redis_client,
            dlq_stream=dlq_stream,
            retry_base_delay=2.0,
            retry_max_delay=300.0,
            retry_jitter_enabled=False,
        )
        assert outcome.outcome == "retrying"
        assert await _read_stream(redis_client, dlq_stream) == []

        async with factory() as session:
            row = await session.get(Notification, ntf_id)
            assert row is not None
            assert row.status == "RETRYING"
            assert row.attempt_count == 1
            assert row.next_retry_at is not None
            assert (row.next_retry_at - before).total_seconds() >= 44.0
    finally:
        await _cleanup([evt_id], [tpl_id], [ntf_id], dlq_stream, redis_client)
        await redis_client.aclose()
        await engine.dispose()


@pytest.mark.integration
async def test_exhausted_permanent_and_template_errors_enter_dead_letter_and_dlq() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    dlq_stream = f"test:dlq:{generate_id('out')}"

    e1, t1, n_exhaust = await _seed_sms_notification(attempt_count=4, max_attempts=5)
    e2, t2, n_perm = await _seed_sms_notification(attempt_count=0, max_attempts=5)
    e3, t3, n_tpl = await _seed_sms_notification(payload={}, template_body="Missing {{ order_id }}")
    try:
        o1 = await process_delivery(
            factory,
            n_exhaust,
            provider=MockSmsProvider(default_mode="500"),
            preference_policy="allow_transactional",
            redis_client=redis_client,
            dlq_stream=dlq_stream,
        )
        o2 = await process_delivery(
            factory,
            n_perm,
            provider=MockSmsProvider(default_mode="400"),
            preference_policy="allow_transactional",
            redis_client=redis_client,
            dlq_stream=dlq_stream,
        )
        o3 = await process_delivery(
            factory,
            n_tpl,
            provider=MockSmsProvider(default_mode="success"),
            preference_policy="allow_transactional",
            redis_client=redis_client,
            dlq_stream=dlq_stream,
        )
        assert o1.outcome == "dead_letter"
        assert o2.outcome == "dead_letter"
        assert o3.outcome == "dead_letter"

        dlq_entries = await _read_stream(redis_client, dlq_stream)
        by_ntf = {entry["notification_id"]: entry for entry in dlq_entries}
        assert set(by_ntf.keys()) == {n_exhaust, n_perm, n_tpl}
        assert by_ntf[n_exhaust]["reason"] == "max_attempts_exhausted"
        assert by_ntf[n_perm]["reason"] == "bad_request"
        assert by_ntf[n_tpl]["reason"] == "template_render_error"

        async with factory() as session:
            for nid in (n_exhaust, n_perm, n_tpl):
                row = await session.get(Notification, nid)
                assert row is not None
                assert row.status == "DEAD_LETTER"
                assert row.next_retry_at is None
    finally:
        await _cleanup(
            [e1, e2, e3],
            [t1, t2, t3],
            [n_exhaust, n_perm, n_tpl],
            dlq_stream,
            redis_client,
        )
        await redis_client.aclose()
        await engine.dispose()


@pytest.mark.integration
async def test_reclaimed_sending_notification_recovers_to_delivered() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    dlq_stream = f"test:dlq:{generate_id('out')}"
    evt_id, tpl_id, ntf_id = await _seed_sms_notification(status="SENDING", attempt_count=0)
    try:
        outcome = await process_delivery(
            factory,
            ntf_id,
            provider=MockSmsProvider(default_mode="success"),
            preference_policy="allow_transactional",
            redis_client=redis_client,
            dlq_stream=dlq_stream,
        )
        assert outcome.outcome == "delivered"
        async with factory() as session:
            row = await session.get(Notification, ntf_id)
            assert row is not None
            assert row.status == "DELIVERED"
            assert row.attempt_count == 1
    finally:
        await _cleanup([evt_id], [tpl_id], [ntf_id], dlq_stream, redis_client)
        await redis_client.aclose()
        await engine.dispose()
