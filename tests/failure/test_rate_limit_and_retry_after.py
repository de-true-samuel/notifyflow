"""Failure tests: 429 Retry-After, internal rate limit, and 302 SSRF block (T-32, FR-14/16/17)."""

from __future__ import annotations

import httpx2
import pytest
from sqlalchemy import delete

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import encrypt_secret, generate_webhook_secret
from notifyflow.db.models import Event, Notification, WebhookEndpoint
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.providers.webhook import HttpWebhookProvider
from notifyflow.reliability.rate_limit import RedisRateLimiter, webhook_rate_limit_key
from notifyflow.workers.delivery_worker import process_delivery


@pytest.mark.failure
async def test_429_retry_after_cap_rate_limit_defer_and_302_ssrf_block() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    wh_id = generate_id("whk")
    event_ids: list[str] = []
    now = utc_now()
    url = f"http://127.0.0.1:8090/f/{wh_id}"
    secret_ct = encrypt_secret(generate_webhook_secret(), settings.webhook_secret_encryption_key)
    try:
        async with factory() as session, session.begin():
            session.add(
                WebhookEndpoint(
                    id=wh_id,
                    user_id="usr_f_rl",
                    url=url,
                    secret_ciphertext=secret_ct,
                    event_types=["payment.completed"],
                    rate_limit_per_min=1,
                    active=True,
                    created_at=now,
                )
            )
            await session.flush()
            ntf_ids: list[str] = []
            for idx in range(3):
                evt_id = generate_id("evt")
                ntf_id = generate_id("ntf")
                event_ids.append(evt_id)
                ntf_ids.append(ntf_id)
                session.add(
                    Event(
                        id=evt_id,
                        event_type="payment.completed",
                        source="payment-service",
                        subject_id="usr_f_rl",
                        payload={"payment_id": f"p_{idx}"},
                        payload_hash="1" * 64,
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
                        user_id="usr_f_rl",
                        channel="webhook",
                        category="transactional",
                        webhook_endpoint_id=wh_id,
                        recipient=url,
                        idempotency_key=f"{evt_id}:webhook:{wh_id}",
                        status="QUEUED",
                        attempt_count=0,
                        max_attempts=5,
                        created_at=now,
                        updated_at=now,
                    )
                )

        # 1. 429 with huge Retry-After=9999 is capped at retry_max_delay=120s
        tp_429 = httpx2.MockTransport(
            lambda _r: httpx2.Response(429, headers={"Retry-After": "9999"})
        )
        p_429 = HttpWebhookProvider(
            app_env="development",
            allowed_private_hosts=frozenset({"127.0.0.1"}),
            max_retry_delay_seconds=120.0,
            transport=tp_429,
        )
        limiter = RedisRateLimiter(redis_client)
        out_429 = await process_delivery(
            factory,
            ntf_ids[0],
            provider=p_429,
            preference_policy="allow_transactional",
            rate_limiter=limiter,
            webhook_encryption_key=settings.webhook_secret_encryption_key,
            retry_max_delay=120.0,
            retry_jitter_enabled=False,
        )
        assert out_429.outcome == "retrying"
        assert out_429.response_code == 429

        async with factory() as session:
            r0 = await session.get(Notification, ntf_ids[0])
            assert r0 is not None and r0.next_retry_at is not None
            delta = (r0.next_retry_at - now).total_seconds()
            assert 115 <= delta <= 130

        # 2. Second notification hits internal rate limit (limit=1/min) -> attempt_count stays 0
        out_rl = await process_delivery(
            factory,
            ntf_ids[1],
            provider=p_429,
            preference_policy="allow_transactional",
            rate_limiter=limiter,
            webhook_encryption_key=settings.webhook_secret_encryption_key,
        )
        assert out_rl.outcome == "retrying"
        async with factory() as session:
            r1 = await session.get(Notification, ntf_ids[1])
            assert r1 is not None
            assert r1.status_reason == "rate_limited_internal"
            assert r1.attempt_count == 0

        # 3. 302 redirect to metadata IP is blocked (non-retryable -> DEAD_LETTER)
        tp_302 = httpx2.MockTransport(
            lambda _r: httpx2.Response(
                302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
            )
        )
        p_302 = HttpWebhookProvider(
            app_env="development",
            allowed_private_hosts=frozenset({"127.0.0.1"}),
            transport=tp_302,
        )
        out_302 = await process_delivery(
            factory,
            ntf_ids[2],
            provider=p_302,
            preference_policy="allow_transactional",
            webhook_encryption_key=settings.webhook_secret_encryption_key,
        )
        assert out_302.outcome == "dead_letter"
        assert out_302.response_code == 302
        async with factory() as session:
            r2 = await session.get(Notification, ntf_ids[2])
            assert r2 is not None and r2.status == "DEAD_LETTER"
    finally:
        await redis_client.delete(webhook_rate_limit_key(wh_id))
        async with factory() as session, session.begin():
            await session.execute(delete(Notification).where(Notification.event_id.in_(event_ids)))
            await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            await session.execute(delete(WebhookEndpoint).where(WebhookEndpoint.id == wh_id))
        await redis_client.aclose()
        await engine.dispose()
