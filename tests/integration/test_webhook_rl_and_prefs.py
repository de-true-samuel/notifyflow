"""Integration tests for webhook rate limits & dual preference checks (T-26, FR-6, FR-17)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import (
    decrypt_secret as real_decrypt,
)
from notifyflow.core.security import (
    encrypt_secret,
    generate_webhook_secret,
)
from notifyflow.db.models import (
    DeliveryAttempt,
    Event,
    Notification,
    OutboxEvent,
    UserPreference,
    WebhookEndpoint,
)
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.notifications.preferences import upsert_user_preferences
from notifyflow.notifications.rules import RuleEngine
from notifyflow.providers.webhook import HttpWebhookProvider
from notifyflow.reliability.rate_limit import RedisRateLimiter, webhook_rate_limit_key
from notifyflow.schemas.preferences import PreferenceItem
from notifyflow.workers import delivery_worker
from notifyflow.workers.base import StreamMessage
from notifyflow.workers.delivery_worker import process_delivery
from notifyflow.workers.event_worker import handle_event_message


def _ok_transport(captured: list[httpx2.Request]) -> httpx2.MockTransport:
    def _handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, json={"ok": True})

    return httpx2.MockTransport(_handler)


async def _cleanup(
    *,
    event_ids: list[str],
    webhook_ids: list[str],
    user_ids: list[str],
) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    redis_client = create_redis_client(get_settings())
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
            if webhook_ids:
                await session.execute(
                    delete(WebhookEndpoint).where(WebhookEndpoint.id.in_(webhook_ids))
                )
                for wid in webhook_ids:
                    await redis_client.delete(webhook_rate_limit_key(wid))
            if user_ids:
                await session.execute(
                    delete(UserPreference).where(UserPreference.user_id.in_(user_ids))
                )
    finally:
        await redis_client.aclose()
        await engine.dispose()


async def _seed_webhook_endpoint(
    factory: Any,
    *,
    user_id: str | None,
    event_types: list[str],
    rate_limit_per_min: int,
) -> tuple[str, str]:
    settings = get_settings()
    wh_id = generate_id("whk")
    raw_secret = generate_webhook_secret()
    ciphertext = encrypt_secret(raw_secret, settings.webhook_secret_encryption_key)
    url = f"http://127.0.0.1:8090/hook/{wh_id}"
    async with factory() as session, session.begin():
        session.add(
            WebhookEndpoint(
                id=wh_id,
                user_id=user_id,
                url=url,
                secret_ciphertext=ciphertext,
                event_types=event_types,
                rate_limit_per_min=rate_limit_per_min,
                active=True,
                created_at=utc_now(),
            )
        )
    return wh_id, url


async def _seed_queued_webhook_notification(
    factory: Any,
    *,
    webhook_id: str,
    url: str,
    user_id: str,
    category: str = "transactional",
) -> tuple[str, str]:
    evt_id = generate_id("evt")
    ntf_id = generate_id("ntf")
    now = utc_now()
    async with factory() as session, session.begin():
        session.add(
            Event(
                id=evt_id,
                event_type="payment.completed",
                source="payment-service",
                subject_id=user_id,
                payload={"payment_id": f"pay_{evt_id[-6:]}", "amount": 25},
                payload_hash="0" * 64,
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
                user_id=user_id,
                channel="webhook",
                category=category,
                template_id=None,
                webhook_endpoint_id=webhook_id,
                recipient=url,
                idempotency_key=f"{evt_id}:webhook:{webhook_id}",
                status="QUEUED",
                attempt_count=0,
                max_attempts=5,
                created_at=now,
                updated_at=now,
            )
        )
    return evt_id, ntf_id


@pytest.mark.integration
async def test_webhook_preference_disabled_after_fanout_cancels_before_send() -> None:
    settings = get_settings()
    user_id = f"usr_t26_pref_{generate_id('evt')[-6:]}"
    evt_id = generate_id("evt")
    webhook_ids: list[str] = []
    captured: list[httpx2.Request] = []
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    try:
        wh_id, _ = await _seed_webhook_endpoint(
            factory,
            user_id=user_id,
            event_types=["payment.completed"],
            rate_limit_per_min=60,
        )
        webhook_ids.append(wh_id)

        now = utc_now()
        async with factory() as session, session.begin():
            session.add(
                Event(
                    id=evt_id,
                    event_type="payment.completed",
                    source="payment-service",
                    subject_id=user_id,
                    payload={"payment_id": "pay_1", "amount": 50},
                    payload_hash="a" * 64,
                    occurred_at=now,
                    status="RECEIVED",
                    created_at=now,
                )
            )

        await handle_event_message(
            StreamMessage(message_id="1-0", fields={"event_id": evt_id}),
            session_factory=factory,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )

        # User disables transactional webhooks AFTER fan-out queued the notification
        async with factory() as session:
            await upsert_user_preferences(
                session,
                user_id,
                [PreferenceItem(channel="webhook", category="transactional", enabled=False)],
                policy="allow_transactional",
            )

        async with factory() as session:
            ntf = (
                await session.execute(
                    select(Notification).where(
                        Notification.event_id == evt_id,
                        Notification.channel == "webhook",
                    )
                )
            ).scalar_one()
            assert ntf.status == "QUEUED"

        provider = HttpWebhookProvider(
            app_env="development",
            allowed_private_hosts=frozenset({"127.0.0.1"}),
            transport=_ok_transport(captured),
        )
        outcome = await process_delivery(
            factory,
            ntf.id,
            provider=provider,
            preference_policy="allow_transactional",
            webhook_encryption_key=settings.webhook_secret_encryption_key,
        )
        assert outcome.outcome == "cancelled"
        assert captured == []

        async with factory() as session:
            refreshed = await session.get(Notification, ntf.id)
            assert refreshed is not None
            assert refreshed.status == "CANCELLED"
            assert refreshed.status_reason == "suppressed_by_preference"
    finally:
        await engine.dispose()
        await _cleanup(event_ids=[evt_id], webhook_ids=webhook_ids, user_ids=[user_id])


@pytest.mark.integration
async def test_webhook_mandatory_security_delivers_despite_disabled_row() -> None:
    settings = get_settings()
    user_id = f"usr_t26_sec_{generate_id('evt')[-6:]}"
    event_ids: list[str] = []
    webhook_ids: list[str] = []
    captured: list[httpx2.Request] = []
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        wh_id, url = await _seed_webhook_endpoint(
            factory,
            user_id=user_id,
            event_types=["payment.completed"],
            rate_limit_per_min=60,
        )
        webhook_ids.append(wh_id)

        # Force an explicit disabled row in DB (bypassing API 422 guard)
        async with factory() as session, session.begin():
            session.add(
                UserPreference(
                    user_id=user_id,
                    channel="webhook",
                    category="security",
                    enabled=False,
                    updated_at=utc_now(),
                )
            )

        evt_id, ntf_id = await _seed_queued_webhook_notification(
            factory,
            webhook_id=wh_id,
            url=url,
            user_id=user_id,
            category="security",
        )
        event_ids.append(evt_id)

        provider = HttpWebhookProvider(
            app_env="development",
            allowed_private_hosts=frozenset({"127.0.0.1"}),
            transport=_ok_transport(captured),
        )
        outcome = await process_delivery(
            factory,
            ntf_id,
            provider=provider,
            preference_policy="deny_all",
            webhook_encryption_key=settings.webhook_secret_encryption_key,
        )
        assert outcome.outcome == "delivered"
        assert len(captured) == 1
    finally:
        await engine.dispose()
        await _cleanup(event_ids=event_ids, webhook_ids=webhook_ids, user_ids=[user_id])


@pytest.mark.integration
async def test_webhook_rate_limit_enforced_across_two_workers_and_skips_decrypt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    user_id = f"usr_t26_rl_{generate_id('evt')[-6:]}"
    event_ids: list[str] = []
    webhook_ids: list[str] = []
    captured_a: list[httpx2.Request] = []
    captured_b: list[httpx2.Request] = []
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_w1 = create_redis_client(settings)
    redis_w2 = create_redis_client(settings)
    decrypt_calls = 0

    def _counting_decrypt(ciphertext: str, key: str) -> str:
        nonlocal decrypt_calls
        decrypt_calls += 1
        return real_decrypt(ciphertext, key)

    monkeypatch.setattr(delivery_worker, "decrypt_secret", _counting_decrypt)

    try:
        wh_a, url_a = await _seed_webhook_endpoint(
            factory,
            user_id=user_id,
            event_types=["payment.completed"],
            rate_limit_per_min=2,
        )
        wh_b, url_b = await _seed_webhook_endpoint(
            factory,
            user_id=user_id,
            event_types=["payment.completed"],
            rate_limit_per_min=2,
        )
        webhook_ids.extend([wh_a, wh_b])

        ntf_ids_a: list[str] = []
        for _ in range(5):
            evt_id, ntf_id = await _seed_queued_webhook_notification(
                factory, webhook_id=wh_a, url=url_a, user_id=user_id
            )
            event_ids.append(evt_id)
            ntf_ids_a.append(ntf_id)

        evt_b, ntf_b = await _seed_queued_webhook_notification(
            factory, webhook_id=wh_b, url=url_b, user_id=user_id
        )
        event_ids.append(evt_b)

        provider_a = HttpWebhookProvider(
            app_env="development",
            allowed_private_hosts=frozenset({"127.0.0.1"}),
            transport=_ok_transport(captured_a),
        )
        provider_b = HttpWebhookProvider(
            app_env="development",
            allowed_private_hosts=frozenset({"127.0.0.1"}),
            transport=_ok_transport(captured_b),
        )
        limiter_w1 = RedisRateLimiter(redis_w1)
        limiter_w2 = RedisRateLimiter(redis_w2)

        # Dispatch 5 notifications across 2 independent worker limiter/redis connections
        outcomes_a = await asyncio.gather(
            *[
                process_delivery(
                    factory,
                    ntf_id,
                    provider=provider_a,
                    preference_policy="allow_transactional",
                    redis_client=redis_w1 if idx % 2 == 0 else redis_w2,
                    rate_limiter=limiter_w1 if idx % 2 == 0 else limiter_w2,
                    webhook_encryption_key=settings.webhook_secret_encryption_key,
                )
                for idx, ntf_id in enumerate(ntf_ids_a)
            ]
        )

        delivered = [o for o in outcomes_a if o.outcome == "delivered"]
        retrying = [o for o in outcomes_a if o.outcome == "retrying"]
        assert len(delivered) == 2
        assert len(retrying) == 3
        assert len(captured_a) == 2
        # Secret decryption happened ONLY for the 2 allowed deliveries
        assert decrypt_calls == 2

        async with factory() as session:
            for item in retrying:
                row = await session.get(Notification, item.notification_id)
                assert row is not None
                assert row.status == "RETRYING"
                assert row.status_reason == "rate_limited_internal"
                assert row.attempt_count == 0
                assert row.next_retry_at is not None

        # Distinct endpoint B is NOT affected by endpoint A's rate limit bucket
        outcome_b = await process_delivery(
            factory,
            ntf_b,
            provider=provider_b,
            preference_policy="allow_transactional",
            redis_client=redis_w1,
            rate_limiter=limiter_w1,
            webhook_encryption_key=settings.webhook_secret_encryption_key,
        )
        assert outcome_b.outcome == "delivered"
        assert len(captured_b) == 1
        assert decrypt_calls == 3
    finally:
        await redis_w1.aclose()
        await redis_w2.aclose()
        await engine.dispose()
        await _cleanup(event_ids=event_ids, webhook_ids=webhook_ids, user_ids=[user_id])
