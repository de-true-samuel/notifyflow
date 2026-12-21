"""Integration tests for the transactional outbox relay (T-8, FR-4, NFR-2)."""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete

from notifyflow.core.clock import format_utc_iso, utc_now
from notifyflow.core.config import Settings, get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import OutboxEvent
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.outbox import relay_outbox_batch


async def _seed_outbox(rows: list[tuple[str, str, str]]) -> None:
    now = utc_now()
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            for out_id, stream_name, event_id in rows:
                session.add(
                    OutboxEvent(
                        id=out_id,
                        stream_name=stream_name,
                        message_type="event.ingested",
                        entity_id=event_id,
                        payload={
                            "event_id": event_id,
                            "enqueued_at": format_utc_iso(now),
                        },
                        created_at=now,
                        published_at=None,
                        attempts=0,
                        last_error=None,
                    )
                )
    finally:
        await engine.dispose()


async def _read_stream(redis_client: Redis, stream_name: str) -> list[dict[str, str]]:
    raw = await redis_client.xrange(stream_name)
    if not raw:
        return []
    return [{str(k): str(v) for k, v in fields.items()} for _, fields in raw if fields is not None]


async def _cleanup(outbox_ids: list[str], stream_name: str, redis_client: Redis) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if outbox_ids:
                await session.execute(delete(OutboxEvent).where(OutboxEvent.id.in_(outbox_ids)))
    finally:
        await engine.dispose()
    await redis_client.delete(stream_name)


@pytest.mark.integration
async def test_relay_publishes_unpublished_rows_and_marks_published() -> None:
    settings = get_settings()
    redis_client = create_redis_client(settings)
    engine = create_engine(settings)
    factory = create_session_factory(engine)

    stream = f"test:outbox:{generate_id('out')}"
    out_id = generate_id("out")
    evt_id = generate_id("evt")
    try:
        await _seed_outbox([(out_id, stream, evt_id)])

        result = await relay_outbox_batch(factory, redis_client, batch_size=10, stream_maxlen=1000)
        assert result.claimed >= 1
        assert result.published >= 1
        assert result.failed == 0

        entries = await _read_stream(redis_client, stream)
        matching = [fields for fields in entries if fields.get("outbox_id") == out_id]
        assert len(matching) == 1
        assert matching[0]["event_id"] == evt_id
        assert matching[0]["message_type"] == "event.ingested"

        async with factory() as session:
            row = await session.get(OutboxEvent, out_id)
            assert row is not None
            assert row.published_at is not None

        # Re-running does not republish already-published row
        await relay_outbox_batch(factory, redis_client, batch_size=10, stream_maxlen=1000)
        entries_after = await _read_stream(redis_client, stream)
        assert sum(1 for fields in entries_after if fields.get("outbox_id") == out_id) == 1
    finally:
        await _cleanup([out_id], stream, redis_client)
        await redis_client.aclose()
        await engine.dispose()


@pytest.mark.integration
async def test_concurrent_relays_never_publish_same_row_twice() -> None:
    settings = get_settings()
    redis_a = create_redis_client(settings)
    redis_b = create_redis_client(settings)
    engine_a = create_engine(settings)
    engine_b = create_engine(settings)
    factory_a = create_session_factory(engine_a)
    factory_b = create_session_factory(engine_b)

    stream = f"test:outbox:{generate_id('out')}"
    rows = [(generate_id("out"), stream, generate_id("evt")) for _ in range(20)]
    out_ids = [r[0] for r in rows]
    try:
        await _seed_outbox(rows)

        r_a, r_b = await asyncio.gather(
            relay_outbox_batch(factory_a, redis_a, batch_size=20, stream_maxlen=1000),
            relay_outbox_batch(factory_b, redis_b, batch_size=20, stream_maxlen=1000),
        )
        # Drain any remainder if one batch yielded early
        while True:
            extra = await relay_outbox_batch(factory_a, redis_a, batch_size=20, stream_maxlen=1000)
            if extra.claimed == 0:
                break

        assert r_a.failed == 0
        assert r_b.failed == 0

        entries = await _read_stream(redis_a, stream)
        published_ids = [fields["outbox_id"] for fields in entries if "outbox_id" in fields]
        counts = Counter(published_ids)
        for oid in out_ids:
            assert counts[oid] == 1, f"Row {oid} published {counts[oid]} times"
    finally:
        await _cleanup(out_ids, stream, redis_a)
        await redis_a.aclose()
        await redis_b.aclose()
        await engine_a.dispose()
        await engine_b.dispose()


@pytest.mark.integration
async def test_relay_records_failure_when_redis_down_then_recovers() -> None:
    base = get_settings()
    bad_settings = Settings(
        database_url=base.database_url,
        redis_url="redis://127.0.0.1:59996/0",
        health_check_timeout_seconds=0.5,
    )
    bad_redis = create_redis_client(bad_settings)
    good_redis = create_redis_client(base)
    engine = create_engine(base)
    factory = create_session_factory(engine)

    stream = f"test:outbox:{generate_id('out')}"
    out_id = generate_id("out")
    evt_id = generate_id("evt")
    try:
        await _seed_outbox([(out_id, stream, evt_id)])

        fail_res = await relay_outbox_batch(factory, bad_redis, batch_size=10, stream_maxlen=1000)
        assert fail_res.failed >= 1

        async with factory() as session:
            row = await session.get(OutboxEvent, out_id)
            assert row is not None
            assert row.published_at is None
            assert row.attempts == 1
            assert row.last_error is not None and len(row.last_error) > 0

        # Recover when Redis is reachable again
        ok_res = await relay_outbox_batch(factory, good_redis, batch_size=10, stream_maxlen=1000)
        assert ok_res.published >= 1

        async with factory() as session:
            recovered = await session.get(OutboxEvent, out_id)
            assert recovered is not None
            assert recovered.published_at is not None
            assert recovered.last_error is None

        entries = await _read_stream(good_redis, stream)
        assert sum(1 for fields in entries if fields.get("outbox_id") == out_id) == 1
    finally:
        await _cleanup([out_id], stream, good_redis)
        await bad_redis.aclose()
        await good_redis.aclose()
        await engine.dispose()
