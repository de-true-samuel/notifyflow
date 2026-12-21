"""Integration tests for provider failover inside delivery_worker (T-27, FR-13, ADR-007)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Event, Notification, Template
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.providers.base import MockChannelProvider
from notifyflow.providers.failover import FailoverProvider, ProviderHealthState
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.delivery_worker import process_delivery


class _FakeClock:
    def __init__(self, start: float = 50.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _primary_state(failover: FailoverProvider) -> ProviderHealthState:
    return failover.primary_state


async def _seed_email_notification(factory: Any, template_id: str) -> tuple[str, str]:
    evt_id = generate_id("evt")
    ntf_id = generate_id("ntf")
    now = utc_now()
    async with factory() as session, session.begin():
        session.add(
            Event(
                id=evt_id,
                event_type="order.created",
                source="order-service",
                subject_id="usr_t27",
                payload={"order_id": f"ord_{evt_id[-6:]}", "amount": 20, "currency": "USD"},
                payload_hash="f" * 64,
                occurred_at=now,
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
                user_id="usr_t27",
                channel="email",
                category="transactional",
                template_id=template_id,
                recipient="buyer@example.com",
                idempotency_key=f"{evt_id}:email:usr_t27",
                status="QUEUED",
                attempt_count=0,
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
                    delete(Notification).where(Notification.event_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_delivery_worker_records_fallback_provider_and_recovers_primary() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    event_ids: list[str] = []
    clock = _FakeClock()
    primary = MockChannelProvider(name="smtp_primary", channel="email", default_mode="500")
    fallback = MockChannelProvider(name="mock_email_fb", channel="email", default_mode="success")
    failover = FailoverProvider(
        primary=primary,
        fallback=fallback,
        failure_threshold=5,
        cooldown_seconds=30.0,
        clock=clock,
    )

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
            template_id = tpl.id

        # 5 notifications fail on primary (500) -> delivered via fallback, opens circuit
        ntf_ids: list[str] = []
        for _ in range(5):
            evt_id, ntf_id = await _seed_email_notification(factory, template_id)
            event_ids.append(evt_id)
            ntf_ids.append(ntf_id)
            out = await process_delivery(
                factory,
                ntf_id,
                provider=failover,
                preference_policy="allow_transactional",
            )
            assert out.outcome == "delivered"
            assert out.provider == "mock_email_fb"

        assert _primary_state(failover) is ProviderHealthState.UNHEALTHY
        assert len(primary.calls) == 5

        # 6th bypasses primary completely
        evt6, ntf6 = await _seed_email_notification(factory, template_id)
        event_ids.append(evt6)
        out6 = await process_delivery(
            factory,
            ntf6,
            provider=failover,
            preference_policy="allow_transactional",
        )
        assert out6.outcome == "delivered"
        assert out6.provider == "mock_email_fb"
        assert len(primary.calls) == 5

        async with factory() as session:
            att6 = (
                await session.execute(
                    select(DeliveryAttempt).where(DeliveryAttempt.notification_id == ntf6)
                )
            ).scalar_one()
            assert att6.provider == "mock_email_fb"
            assert att6.status == "SUCCESS"

        # Restore primary & expire cooldown -> 1 probe closes circuit
        primary.set_mode("success")
        clock.advance(31.0)
        evt7, ntf7 = await _seed_email_notification(factory, template_id)
        event_ids.append(evt7)
        out7 = await process_delivery(
            factory,
            ntf7,
            provider=failover,
            preference_policy="allow_transactional",
        )
        assert out7.outcome == "delivered"
        assert out7.provider == "smtp_primary"
        assert _primary_state(failover) is ProviderHealthState.HEALTHY
        assert len(primary.calls) == 6
    finally:
        await engine.dispose()
        await _cleanup(event_ids=event_ids)
