"""Integration tests for Redis atomic Lua rate limiter (T-21, FR-17)."""

from __future__ import annotations

import asyncio
import logging

import pytest
from sqlalchemy import delete

from notifyflow.core.clock import utc_now
from notifyflow.core.config import Settings, get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import DeliveryAttempt, Event, Notification, Template
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.providers.sms import MockSmsProvider
from notifyflow.reliability.rate_limit import (
    RedisRateLimiter,
    provider_rate_limit_key,
    webhook_rate_limit_key,
)
from notifyflow.workers.delivery_worker import process_delivery


@pytest.mark.integration
async def test_rate_limiter_enforces_limit_window_and_key_helpers() -> None:
    assert provider_rate_limit_key("smtp") == "rl:provider:smtp"
    assert webhook_rate_limit_key("whk_1") == "rl:webhook:whk_1"

    redis_client = create_redis_client(get_settings())
    limiter = RedisRateLimiter(redis_client)
    key = f"rl:test:{generate_id('out')}"
    try:
        d1 = await limiter.check(key, limit=2, window_seconds=0.35)
        d2 = await limiter.check(key, limit=2, window_seconds=0.35)
        d3 = await limiter.check(key, limit=2, window_seconds=0.35)

        assert d1.allowed is True and d1.degraded is False
        assert d2.allowed is True and d2.degraded is False
        assert d3.allowed is False and d3.retry_after_seconds > 0.0

        await asyncio.sleep(0.4)
        d4 = await limiter.check(key, limit=2, window_seconds=0.35)
        assert d4.allowed is True
    finally:
        await redis_client.delete(key)
        await redis_client.aclose()


@pytest.mark.integration
async def test_rate_limiter_is_atomic_under_concurrent_burst() -> None:
    redis_client = create_redis_client(get_settings())
    limiter = RedisRateLimiter(redis_client)
    key = f"rl:test:burst:{generate_id('out')}"
    try:
        decisions = await asyncio.gather(
            *[limiter.check(key, limit=5, window_seconds=5.0) for _ in range(20)]
        )
        allowed_count = sum(1 for d in decisions if d.allowed)
        denied_count = sum(1 for d in decisions if not d.allowed)
        assert allowed_count == 5
        assert denied_count == 15
    finally:
        await redis_client.delete(key)
        await redis_client.aclose()


@pytest.mark.integration
async def test_rate_limiter_fails_closed_with_warning_when_redis_down(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bad_settings = Settings(
        redis_url="redis://127.0.0.1:59994/0",
        health_check_timeout_seconds=0.5,
    )
    bad_redis = create_redis_client(bad_settings)
    limiter = RedisRateLimiter(bad_redis, fallback_retry_after_seconds=5.0)
    caplog.set_level(logging.WARNING)
    try:
        decision = await limiter.check("rl:provider:smtp", limit=10, window_seconds=60.0)
        assert decision.allowed is False
        assert decision.degraded is True
        assert decision.retry_after_seconds == 5.0
        assert "rate limit" in caplog.text.lower()
    finally:
        await bad_redis.aclose()


@pytest.mark.integration
async def test_delivery_worker_defers_when_rate_limited_without_burning_attempt() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    limiter = RedisRateLimiter(redis_client)
    provider = MockSmsProvider(name=f"mock_sms_rl_{generate_id('out')}")
    rl_key = provider_rate_limit_key(provider.name)

    evt_id = generate_id("evt")
    tpl_id = generate_id("tpl")
    ntf_id = generate_id("ntf")
    now = utc_now()
    try:
        async with factory() as session, session.begin():
            session.add(
                Event(
                    id=evt_id,
                    event_type="payment.completed",
                    source="svc",
                    subject_id="usr_1",
                    payload={"order_id": "ord_rl"},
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
                    body="Order {{ order_id }}",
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
                    status="QUEUED",
                    status_reason=None,
                    attempt_count=0,
                    max_attempts=5,
                    scheduled_at=None,
                    next_retry_at=None,
                    delivered_at=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
            )

        # Pre-consume the single allowed slot
        first = await limiter.check(rl_key, limit=1, window_seconds=60.0)
        assert first.allowed is True

        outcome = await process_delivery(
            factory,
            ntf_id,
            provider=provider,
            preference_policy="allow_transactional",
            rate_limiter=limiter,
            provider_rate_limit_per_min=1,
        )
        assert outcome.outcome == "retrying"
        assert provider.calls == []

        async with factory() as session:
            row = await session.get(Notification, ntf_id)
            assert row is not None
            assert row.status == "RETRYING"
            assert row.status_reason == "rate_limited_internal"
            assert row.attempt_count == 0
            assert row.next_retry_at is not None
    finally:
        async with factory() as session, session.begin():
            await session.execute(
                delete(DeliveryAttempt).where(DeliveryAttempt.notification_id == ntf_id)
            )
            await session.execute(delete(Notification).where(Notification.id == ntf_id))
            await session.execute(delete(Event).where(Event.id == evt_id))
            await session.execute(delete(Template).where(Template.id == tpl_id))
        await redis_client.delete(rl_key)
        await redis_client.aclose()
        await engine.dispose()
