"""End-to-end integration tests for delivery_worker (email, sms, push) (T-17, FR-9/11/12)."""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import (
    ApiKey,
    DeliveryAttempt,
    Event,
    Notification,
    OutboxEvent,
)
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.outbox import relay_outbox_batch
from notifyflow.main import create_app
from notifyflow.notifications.rules import RuleEngine
from notifyflow.providers.email import MockEmailProvider, SmtpEmailProvider
from notifyflow.providers.push import MockPushProvider
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.base import StreamMessage
from notifyflow.workers.delivery_worker import process_delivery
from notifyflow.workers.event_worker import handle_event_message

MAILPIT_API = "http://localhost:8025/api/v1"


async def _create_producer_key() -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t17-test",
            scopes=["producer"],
        )
        assert raw_key is not None
        return key_meta.id, raw_key
    finally:
        await engine.dispose()


async def _cleanup(event_ids: list[str], key_ids: list[str]) -> None:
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
                    delete(OutboxEvent).where(OutboxEvent.entity_id.in_(event_ids))
                )
                await session.execute(
                    delete(Notification).where(Notification.event_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_e2e_order_created_delivers_real_email_to_mailpit_and_push_mock() -> None:
    settings = get_settings()
    key_id, prod_key = await _create_producer_key()
    evt_id = generate_id("evt")
    order_id = f"ord_{evt_id[-8:]}"
    recipient_email = f"buyer-{order_id}@example.com"
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    mailpit_msg_id: str | None = None
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)

        # 1. Producer posts order.created
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            post_resp = await client.post(
                "/events",
                json={
                    "event_id": evt_id,
                    "event_type": "order.created",
                    "source": "order-service",
                    "subject_id": "usr_e2e_1",
                    "payload": {
                        "order_id": order_id,
                        "amount": 150,
                        "currency": "NGN",
                        "recipient": {
                            "email": recipient_email,
                            "push_token": "tok_e2e_push",
                        },
                    },
                },
                headers={"X-API-Key": prod_key},
            )
            assert post_resp.status_code == 202

        # 2. Outbox relay publishes event.ingested
        await relay_outbox_batch(factory, redis_client, batch_size=50, stream_maxlen=10000)

        # 3. Event processor fans out email + push notifications + outbox entries
        await handle_event_message(
            StreamMessage(message_id="1-0", fields={"event_id": evt_id}),
            session_factory=factory,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )

        # 4. Deliver email via real Mailpit SMTP & push via MockPushProvider
        async with factory() as session:
            ntfs = {
                n.channel: n
                for n in (
                    await session.execute(
                        select(Notification).where(Notification.event_id == evt_id)
                    )
                )
                .scalars()
                .all()
            }
        assert set(ntfs.keys()) == {"email", "push"}

        smtp_provider = SmtpEmailProvider(
            host=settings.smtp_host,
            port=settings.smtp_port,
            from_address=settings.email_from_address,
            timeout_seconds=5.0,
        )
        push_provider = MockPushProvider()

        email_outcome = await process_delivery(
            factory,
            ntfs["email"].id,
            provider=smtp_provider,
            preference_policy="allow_transactional",
        )
        push_outcome = await process_delivery(
            factory,
            ntfs["push"].id,
            provider=push_provider,
            preference_policy="allow_transactional",
        )
        assert email_outcome.outcome == "delivered"
        assert push_outcome.outcome == "delivered"
        assert len(push_provider.calls) == 1

        # 5. Re-delivering already DELIVERED notification is a safe no-op
        replay_outcome = await process_delivery(
            factory,
            ntfs["push"].id,
            provider=push_provider,
            preference_policy="allow_transactional",
        )
        assert replay_outcome.outcome == "skipped"
        assert len(push_provider.calls) == 1

        # 6. Verify DB state & delivery_attempts
        async with factory() as session:
            for channel in ("email", "push"):
                row = await session.get(Notification, ntfs[channel].id)
                assert row is not None
                assert row.status == "DELIVERED"
                assert row.attempt_count == 1
                assert row.delivered_at is not None

                attempts = list(
                    (
                        await session.execute(
                            select(DeliveryAttempt).where(DeliveryAttempt.notification_id == row.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(attempts) == 1
                assert attempts[0].status == "SUCCESS"
                assert attempts[0].attempt_number == 1

        # 7. Verify real email arrived in Mailpit UI/API
        expected_subject = f"Order {order_id} confirmed"
        async with httpx2.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{MAILPIT_API}/messages", params={"query": expected_subject})
            assert resp.status_code == 200
            matched = next(m for m in resp.json()["messages"] if m["Subject"] == expected_subject)
            mailpit_msg_id = matched["ID"]
            detail = (await client.get(f"{MAILPIT_API}/message/{mailpit_msg_id}")).json()
            assert detail["To"][0]["Address"] == recipient_email
            assert order_id in detail["HTML"]
    finally:
        if mailpit_msg_id is not None:
            async with httpx2.AsyncClient(timeout=5.0) as client:
                await client.request(
                    "DELETE",
                    f"{MAILPIT_API}/messages",
                    json={"IDs": [mailpit_msg_id]},
                )
        await _cleanup([evt_id], [key_id])
        await redis_client.aclose()
        await engine.dispose()


@pytest.mark.integration
async def test_cancelled_and_missing_template_var_behavior() -> None:
    settings = get_settings()
    key_id, prod_key = await _create_producer_key()
    evt_bad = generate_id("evt")
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    mock_email = MockEmailProvider()
    mock_push = MockPushProvider()
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)

        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Missing amount & currency triggers StrictUndefined TEMPLATE_RENDER_ERROR
            await client.post(
                "/events",
                json={
                    "event_id": evt_bad,
                    "event_type": "order.created",
                    "source": "order-service",
                    "subject_id": "usr_bad_tpl",
                    "payload": {
                        "order_id": "ord_missing_vars",
                        "recipient": {"email": "u@example.com"},
                    },
                },
                headers={"X-API-Key": prod_key},
            )

        await handle_event_message(
            StreamMessage(message_id="2-0", fields={"event_id": evt_bad}),
            session_factory=factory,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )

        async with factory() as session:
            ntfs = {
                n.channel: n
                for n in (
                    await session.execute(
                        select(Notification).where(Notification.event_id == evt_bad)
                    )
                )
                .scalars()
                .all()
            }

        # Push was CANCELLED (missing_recipient) -> skipped without calling provider
        cancelled_out = await process_delivery(
            factory,
            ntfs["push"].id,
            provider=mock_push,
            preference_policy="allow_transactional",
        )
        assert cancelled_out.outcome == "skipped"
        assert mock_push.calls == []

        # Email fails template rendering -> immediate DEAD_LETTER without calling provider
        bad_tpl_out = await process_delivery(
            factory,
            ntfs["email"].id,
            provider=mock_email,
            preference_policy="allow_transactional",
        )
        assert bad_tpl_out.outcome == "dead_letter"
        assert mock_email.calls == []

        async with factory() as session:
            email_row = await session.get(Notification, ntfs["email"].id)
            assert email_row is not None
            assert email_row.status == "DEAD_LETTER"
            assert email_row.status_reason == "template_render_error"
            assert email_row.attempt_count == 1
            attempts_count = await session.scalar(
                select(func.count())
                .select_from(DeliveryAttempt)
                .where(DeliveryAttempt.notification_id == email_row.id)
            )
            assert attempts_count == 1
    finally:
        await _cleanup([evt_bad], [key_id])
        await engine.dispose()
