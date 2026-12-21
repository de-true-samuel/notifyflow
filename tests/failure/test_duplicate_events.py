"""Failure Scenario B: Duplicate burst, conflict, and distinct identical events (T-32, FR-2)."""

from __future__ import annotations

import asyncio

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import ApiKey, Event, OutboxEvent
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


@pytest.mark.failure
async def test_scenario_b_duplicate_burst_conflict_and_distinct_identical() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    evt_dup = generate_id("evt")
    evt_a = generate_id("evt")
    evt_b = generate_id("evt")
    key_id = ""
    try:
        meta, raw_key = await create_api_key_record(factory, name="t32-b", scopes=["producer"])
        assert raw_key is not None
        key_id = meta.id

        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            payload = {
                "event_id": evt_dup,
                "event_type": "order.created",
                "source": "order-service",
                "subject_id": "usr_sc_b",
                "payload": {"order_id": "ord_burst", "amount": 50},
            }
            # 10x concurrent identical event_id -> exactly 1 event + 1 outbox row
            responses = await asyncio.gather(
                *[
                    client.post("/events", json=payload, headers={"X-API-Key": raw_key})
                    for _ in range(10)
                ]
            )
            statuses = [r.status_code for r in responses]
            assert statuses.count(202) == 1
            assert statuses.count(200) == 9

            # Same event_id, mutated payload -> 409 EVENT_ID_CONFLICT
            mutated = {**payload, "payload": {"order_id": "ord_burst", "amount": 999}}
            conflict = await client.post("/events", json=mutated, headers={"X-API-Key": raw_key})
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "EVENT_ID_CONFLICT"

            # Distinct event_ids with identical payload -> 2 independent events
            r_a = await client.post(
                "/events", json={**payload, "event_id": evt_a}, headers={"X-API-Key": raw_key}
            )
            r_b = await client.post(
                "/events", json={**payload, "event_id": evt_b}, headers={"X-API-Key": raw_key}
            )
            assert r_a.status_code == 202
            assert r_b.status_code == 202

        async with factory() as session:
            evt_count = int(
                (
                    await session.execute(
                        select(func.count(Event.id)).where(Event.id.in_([evt_dup, evt_a, evt_b]))
                    )
                ).scalar_one()
            )
            out_dup_count = int(
                (
                    await session.execute(
                        select(func.count(OutboxEvent.id)).where(OutboxEvent.entity_id == evt_dup)
                    )
                ).scalar_one()
            )
            assert evt_count == 3
            assert out_dup_count == 1
    finally:
        async with factory() as session, session.begin():
            await session.execute(
                delete(OutboxEvent).where(OutboxEvent.entity_id.in_([evt_dup, evt_a, evt_b]))
            )
            await session.execute(delete(Event).where(Event.id.in_([evt_dup, evt_a, evt_b])))
            if key_id:
                await session.execute(delete(ApiKey).where(ApiKey.id == key_id))
        await engine.dispose()
