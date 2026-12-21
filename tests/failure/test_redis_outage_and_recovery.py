"""Failure test: Redis outage during ingestion & outbox recovery (T-32, FR-4, NFR-2)."""

from __future__ import annotations

import pytest
from httpx2 import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import delete, select

from notifyflow.core.config import Settings, get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import ApiKey, Event, OutboxEvent
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.outbox import relay_outbox_batch
from notifyflow.main import create_app


@pytest.mark.failure
async def test_post_events_survives_redis_outage_and_outbox_recovers() -> None:
    base_settings = get_settings()
    bad_redis_url = "redis://127.0.0.1:1/0"
    engine = create_engine(base_settings)
    factory = create_session_factory(engine)
    dead_redis = Redis.from_url(bad_redis_url, socket_connect_timeout=0.5, socket_timeout=0.5)
    live_redis = create_redis_client(base_settings)
    evt_id = generate_id("evt")
    key_id = ""
    try:
        meta, raw_key = await create_api_key_record(factory, name="t32-redis", scopes=["producer"])
        assert raw_key is not None
        key_id = meta.id

        outage_settings = Settings(
            database_url=base_settings.database_url,
            redis_url=bad_redis_url,
            app_env="test",
        )
        app = create_app(outage_settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            resp = await client.post(
                "/events",
                json={
                    "event_id": evt_id,
                    "event_type": "order.created",
                    "source": "order-service",
                    "subject_id": "usr_outage",
                    "payload": {"order_id": "ord_outage"},
                },
                headers={"X-API-Key": raw_key},
            )
            assert resp.status_code == 202

        # Relay during outage fails gracefully & records attempt/error
        failed_batch = await relay_outbox_batch(
            factory, dead_redis, batch_size=50, stream_maxlen=10_000
        )
        assert failed_batch.failed >= 1

        async with factory() as session:
            out_row = (
                await session.execute(select(OutboxEvent).where(OutboxEvent.entity_id == evt_id))
            ).scalar_one()
            assert out_row.published_at is None
            assert out_row.attempts >= 1
            assert out_row.last_error is not None

        # Relay after Redis recovers publishes cleanly
        recovered_batch = await relay_outbox_batch(
            factory, live_redis, batch_size=50, stream_maxlen=10_000
        )
        assert recovered_batch.published >= 1

        async with factory() as session:
            published_row = (
                await session.execute(select(OutboxEvent).where(OutboxEvent.entity_id == evt_id))
            ).scalar_one()
            assert published_row.published_at is not None
            assert published_row.last_error is None
    finally:
        async with factory() as session, session.begin():
            await session.execute(delete(OutboxEvent).where(OutboxEvent.entity_id == evt_id))
            await session.execute(delete(Event).where(Event.id == evt_id))
            if key_id:
                await session.execute(delete(ApiKey).where(ApiKey.id == key_id))
        await dead_redis.aclose()
        await live_redis.aclose()
        await engine.dispose()
