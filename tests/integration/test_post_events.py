"""Integration tests for POST /events with idempotency and atomic outbox write.

Traceability: T-6, FR-1, FR-2, FR-4, NFR-1, NFR-2.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from notifyflow.core.config import Settings, get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import ApiKey, Event, OutboxEvent
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


async def _create_scoped_key(*scopes: str) -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t6-test",
            scopes=list(scopes),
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
                await session.execute(
                    delete(OutboxEvent).where(OutboxEvent.entity_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


def _sample_event(
    event_id: str | None = None,
    *,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "event_type": "order.created",
        "source": "order-service",
        "subject_id": "usr_456",
        "occurred_at": "2026-08-25T17:00:00Z",
        "payload": payload if payload is not None else {"order_id": "ord_1", "amount": 50.0},
    }
    if event_id is not None:
        body["event_id"] = event_id
    return body


@pytest.mark.integration
async def test_post_events_persists_event_and_outbox_atomically() -> None:
    key_id, raw_key = await _create_scoped_key("producer")
    evt_id = generate_id("evt")
    created_ids = [evt_id]
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            resp = await client.post(
                "/events",
                json=_sample_event(evt_id),
                headers={"X-API-Key": raw_key},
            )
            assert resp.status_code == 202
            body = resp.json()
            assert body["event_id"] == evt_id
            assert body["status"] == "accepted"
            assert body["received_at"].endswith("Z") or "+00:00" in body["received_at"]

            # Omitted event_id auto-generates evt_*
            resp_auto = await client.post(
                "/events",
                json=_sample_event(),
                headers={"X-API-Key": raw_key},
            )
            assert resp_auto.status_code == 202
            auto_id = resp_auto.json()["event_id"]
            assert auto_id.startswith("evt_")
            created_ids.append(auto_id)

        engine = create_engine(get_settings())
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                evt = await session.get(Event, evt_id)
                assert evt is not None
                assert evt.status == "RECEIVED"
                assert evt.event_type == "order.created"

                outbox = (
                    await session.execute(
                        select(OutboxEvent).where(OutboxEvent.entity_id == evt_id)
                    )
                ).scalar_one_or_none()
                assert outbox is not None
                assert outbox.stream_name == "events:ingest"
                assert outbox.published_at is None
                assert outbox.payload["event_id"] == evt_id
        finally:
            await engine.dispose()
    finally:
        await _cleanup(created_ids, [key_id])


@pytest.mark.integration
async def test_post_events_auth_size_and_validation_errors() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    pref_id, pref_key = await _create_scoped_key("preferences")
    base = get_settings()
    small_settings = Settings(
        database_url=base.database_url,
        redis_url=base.redis_url,
        max_event_payload_bytes=200,
    )
    try:
        app = create_app(small_settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_unauth = await client.post("/events", json=_sample_event(generate_id("evt")))
            assert r_unauth.status_code == 401
            assert r_unauth.json()["error"]["code"] == "UNAUTHORIZED"

            r_forb = await client.post(
                "/events",
                json=_sample_event(generate_id("evt")),
                headers={"X-API-Key": pref_key},
            )
            assert r_forb.status_code == 403
            assert r_forb.json()["error"]["code"] == "FORBIDDEN"

            oversized = json.dumps(_sample_event(generate_id("evt"), payload={"big": "x" * 500}))
            r_413 = await client.post(
                "/events",
                content=oversized,
                headers={"X-API-Key": prod_key, "Content-Type": "application/json"},
            )
            assert r_413.status_code == 413
            assert r_413.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

            r_bad_json = await client.post(
                "/events",
                content="{not-json",
                headers={"X-API-Key": prod_key, "Content-Type": "application/json"},
            )
            assert r_bad_json.status_code == 422
            assert r_bad_json.json()["error"]["code"] == "VALIDATION_ERROR"

            r_bad_ts = await client.post(
                "/events",
                json={
                    "event_type": "order.created",
                    "source": "svc",
                    "subject_id": "u1",
                    "occurred_at": "2026-08-25T17:00:00",
                    "payload": {},
                },
                headers={"X-API-Key": prod_key},
            )
            assert r_bad_ts.status_code == 422
            assert r_bad_ts.json()["error"]["code"] == "INVALID_TIMESTAMP"
    finally:
        await _cleanup([], [prod_id, pref_id])


@pytest.mark.integration
async def test_post_events_duplicate_conflict_and_distinct_identical_payload() -> None:
    key_id, raw_key = await _create_scoped_key("producer")
    evt_a = generate_id("evt")
    evt_b = generate_id("evt")
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            payload = {"order_id": "ord_same", "amount": 99}
            r1 = await client.post(
                "/events",
                json=_sample_event(evt_a, payload=payload),
                headers={"X-API-Key": raw_key},
            )
            assert r1.status_code == 202

            # Same event_id, same semantic payload (reordered keys) -> 200 duplicate
            r_dup = await client.post(
                "/events",
                json=_sample_event(evt_a, payload={"amount": 99, "order_id": "ord_same"}),
                headers={"X-API-Key": raw_key},
            )
            assert r_dup.status_code == 200
            assert r_dup.json()["event_id"] == evt_a
            assert r_dup.json()["status"] == "duplicate"

            # Same event_id, different payload -> 409 EVENT_ID_CONFLICT
            r_conflict = await client.post(
                "/events",
                json=_sample_event(evt_a, payload={"order_id": "ord_same", "amount": 999}),
                headers={"X-API-Key": raw_key},
            )
            assert r_conflict.status_code == 409
            assert r_conflict.json()["error"]["code"] == "EVENT_ID_CONFLICT"

            # Distinct event_id, identical payload -> 202 separate row
            r_distinct = await client.post(
                "/events",
                json=_sample_event(evt_b, payload=payload),
                headers={"X-API-Key": raw_key},
            )
            assert r_distinct.status_code == 202

        engine = create_engine(get_settings())
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                evt_count = await session.scalar(
                    select(func.count()).select_from(Event).where(Event.id.in_([evt_a, evt_b]))
                )
                outbox_count = await session.scalar(
                    select(func.count())
                    .select_from(OutboxEvent)
                    .where(OutboxEvent.entity_id.in_([evt_a, evt_b]))
                )
                assert evt_count == 2
                assert outbox_count == 2

                original = await session.get(Event, evt_a)
                assert original is not None
                assert original.payload["amount"] == 99
        finally:
            await engine.dispose()
    finally:
        await _cleanup([evt_a, evt_b], [key_id])


@pytest.mark.integration
async def test_post_events_concurrent_same_id_creates_single_row() -> None:
    key_id, raw_key = await _create_scoped_key("producer")
    evt_id = generate_id("evt")
    body = _sample_event(evt_id)
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            responses = await asyncio.gather(
                *[
                    client.post("/events", json=body, headers={"X-API-Key": raw_key})
                    for _ in range(10)
                ]
            )

        statuses = [r.status_code for r in responses]
        assert statuses.count(202) == 1
        assert statuses.count(200) == 9

        engine = create_engine(get_settings())
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                evt_count = await session.scalar(
                    select(func.count()).select_from(Event).where(Event.id == evt_id)
                )
                outbox_count = await session.scalar(
                    select(func.count())
                    .select_from(OutboxEvent)
                    .where(OutboxEvent.entity_id == evt_id)
                )
                assert evt_count == 1
                assert outbox_count == 1
        finally:
            await engine.dispose()
    finally:
        await _cleanup([evt_id], [key_id])


@pytest.mark.integration
async def test_post_events_succeeds_even_when_redis_is_unreachable() -> None:
    key_id, raw_key = await _create_scoped_key("producer")
    evt_id = generate_id("evt")
    base = get_settings()
    settings = Settings(
        database_url=base.database_url,
        redis_url="redis://127.0.0.1:59997/0",
    )
    try:
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            resp = await client.post(
                "/events",
                json=_sample_event(evt_id),
                headers={"X-API-Key": raw_key},
            )
            assert resp.status_code == 202
            assert resp.json()["event_id"] == evt_id
    finally:
        await _cleanup([evt_id], [key_id])
