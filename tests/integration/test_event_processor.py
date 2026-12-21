"""Integration tests for the idempotent event processor & fan-out (T-13, FR-5, FR-6, FR-7, FR-9)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, func, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, Notification, OutboxEvent, UserPreference
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.processor import process_event
from notifyflow.notifications.rules import RuleEngine
from notifyflow.templates.seed import seed_default_templates

DEFAULT_RULES = Path("config/rules/default.yaml")


async def _seed_event(
    event_id: str,
    event_type: str,
    subject_id: str,
    payload: dict[str, Any],
    *,
    scheduled_for_offset: timedelta | None = None,
) -> None:
    now = utc_now()
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
            session.add(
                Event(
                    id=event_id,
                    event_type=event_type,
                    source="test-service",
                    subject_id=subject_id,
                    payload=payload,
                    payload_hash="a" * 64,
                    occurred_at=now,
                    scheduled_for=(now + scheduled_for_offset) if scheduled_for_offset else None,
                    status="RECEIVED",
                    created_at=now,
                    processed_at=None,
                )
            )
    finally:
        await engine.dispose()


async def _cleanup(event_ids: list[str], user_ids: list[str] | None = None) -> None:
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
                        delete(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids))
                    )
                await session.execute(
                    delete(Notification).where(Notification.event_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if user_ids:
                await session.execute(
                    delete(UserPreference).where(UserPreference.user_id.in_(user_ids))
                )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_order_created_fans_out_with_pinned_templates_and_is_idempotent() -> None:
    evt_id = generate_id("evt")
    user_id = f"usr_{generate_id('evt')}"
    rule_engine = RuleEngine.from_yaml(DEFAULT_RULES)
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        await _seed_event(
            evt_id,
            "order.created",
            user_id,
            {
                "order_id": "ord_100",
                "amount": 50,
                "currency": "NGN",
                "recipient": {
                    "email": "buyer@example.com",
                    "push_token": "tok_push_123",
                },
            },
        )

        res1 = await process_event(
            factory,
            evt_id,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )
        assert res1.notifications_created == 2
        assert res1.notifications_queued == 2
        assert res1.notifications_suppressed == 0
        assert res1.skipped_existing == 0

        # Reprocessing same event creates zero duplicates
        res2 = await process_event(
            factory,
            evt_id,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )
        assert res2.notifications_created == 0
        assert res2.skipped_existing == 2

        async with factory() as session:
            evt = await session.get(Event, evt_id)
            assert evt is not None
            assert evt.status == "PROCESSED"
            assert evt.processed_at is not None

            ntfs = list(
                (await session.execute(select(Notification).where(Notification.event_id == evt_id)))
                .scalars()
                .all()
            )
            assert len(ntfs) == 2
            assert {n.channel for n in ntfs} == {"email", "push"}
            assert all(n.status == "QUEUED" and n.template_id is not None for n in ntfs)

            ntf_ids = [n.id for n in ntfs]
            outbox_rows = list(
                (
                    await session.execute(
                        select(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids))
                    )
                )
                .scalars()
                .all()
            )
            assert len(outbox_rows) == 2
            assert {o.stream_name for o in outbox_rows} == {
                "notifications:email",
                "notifications:push",
            }
    finally:
        await _cleanup([evt_id], [user_id])
        await engine.dispose()


@pytest.mark.integration
async def test_unknown_event_type_marks_processed_with_zero_notifications() -> None:
    evt_id = generate_id("evt")
    user_id = f"usr_{generate_id('evt')}"
    rule_engine = RuleEngine.from_yaml(DEFAULT_RULES)
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        await _seed_event(evt_id, "unknown.event.happened", user_id, {})

        res = await process_event(
            factory,
            evt_id,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )
        assert res.notifications_created == 0

        async with factory() as session:
            evt = await session.get(Event, evt_id)
            assert evt is not None
            assert evt.status == "PROCESSED"
            count = await session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.event_id == evt_id)
            )
            assert count == 0
    finally:
        await _cleanup([evt_id])
        await engine.dispose()


@pytest.mark.integration
async def test_disabled_preference_and_missing_recipient_record_cancelled_notifications() -> None:
    evt_pay = generate_id("evt")
    evt_miss = generate_id("evt")
    user_id = f"usr_{generate_id('evt')}"
    rule_engine = RuleEngine.from_yaml(DEFAULT_RULES)
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            session.add(
                UserPreference(
                    user_id=user_id,
                    channel="sms",
                    category="transactional",
                    enabled=False,
                    updated_at=utc_now(),
                )
            )

        await _seed_event(
            evt_pay,
            "payment.failed",
            user_id,
            {
                "order_id": "ord_200",
                "reason": "card_declined",
                "recipient": {"email": "u@example.com", "phone": "+2348000000000"},
            },
        )
        await _seed_event(
            evt_miss,
            "order.created",
            user_id,
            {
                "order_id": "ord_201",
                "amount": 10,
                "currency": "NGN",
                "recipient": {"email": "u@example.com"},
            },
        )

        r_pay = await process_event(
            factory, evt_pay, rule_engine=rule_engine, preference_policy="allow_transactional"
        )
        assert r_pay.notifications_queued == 1
        assert r_pay.notifications_suppressed == 1

        r_miss = await process_event(
            factory, evt_miss, rule_engine=rule_engine, preference_policy="allow_transactional"
        )
        assert r_miss.notifications_queued == 1
        assert r_miss.notifications_suppressed == 1

        async with factory() as session:
            pay_ntfs = {
                n.channel: n
                for n in (
                    await session.execute(
                        select(Notification).where(Notification.event_id == evt_pay)
                    )
                )
                .scalars()
                .all()
            }
            assert pay_ntfs["email"].status == "QUEUED"
            assert pay_ntfs["sms"].status == "CANCELLED"
            assert pay_ntfs["sms"].status_reason == "suppressed_by_preference"

            miss_ntfs = {
                n.channel: n
                for n in (
                    await session.execute(
                        select(Notification).where(Notification.event_id == evt_miss)
                    )
                )
                .scalars()
                .all()
            }
            assert miss_ntfs["email"].status == "QUEUED"
            assert miss_ntfs["push"].status == "CANCELLED"
            assert miss_ntfs["push"].status_reason == "missing_recipient"

            # Neither cancelled notification emitted an outbox row
            cancelled_ids = [pay_ntfs["sms"].id, miss_ntfs["push"].id]
            outbox_count = await session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.entity_id.in_(cancelled_ids))
            )
            assert outbox_count == 0
    finally:
        await _cleanup([evt_pay, evt_miss], [user_id])
        await engine.dispose()


@pytest.mark.integration
async def test_future_scheduled_event_creates_pending_notification_without_outbox() -> None:
    evt_id = generate_id("evt")
    user_id = f"usr_{generate_id('evt')}"
    rule_engine = RuleEngine.from_yaml(DEFAULT_RULES)
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        await _seed_event(
            evt_id,
            "reminder.scheduled",
            user_id,
            {
                "title": "Invoice Due",
                "message": "Please pay tomorrow.",
                "recipient": {"email": "remind@example.com"},
            },
            scheduled_for_offset=timedelta(minutes=15),
        )

        res = await process_event(
            factory,
            evt_id,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )
        assert res.notifications_pending == 1
        assert res.notifications_queued == 0

        async with factory() as session:
            ntf = (
                await session.execute(select(Notification).where(Notification.event_id == evt_id))
            ).scalar_one()
            assert ntf.status == "PENDING"
            assert ntf.scheduled_at is not None
            outbox_count = await session.scalar(
                select(func.count()).select_from(OutboxEvent).where(OutboxEvent.entity_id == ntf.id)
            )
            assert outbox_count == 0
    finally:
        await _cleanup([evt_id])
        await engine.dispose()
