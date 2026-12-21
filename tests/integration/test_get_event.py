"""Integration tests for GET /events/{event_id} inspection endpoint (T-7, FR-3)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import (
    ApiKey,
    Event,
    Notification,
    OutboxEvent,
    Template,
    WebhookEndpoint,
)
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


async def _create_scoped_key(*scopes: str) -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t7-test",
            scopes=list(scopes),
        )
        assert raw_key is not None
        return key_meta.id, raw_key
    finally:
        await engine.dispose()


async def _cleanup(
    *,
    event_ids: list[str],
    notification_ids: list[str],
    template_ids: list[str],
    webhook_ids: list[str],
    key_ids: list[str],
) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if notification_ids:
                await session.execute(
                    delete(Notification).where(Notification.id.in_(notification_ids))
                )
            if event_ids:
                await session.execute(
                    delete(OutboxEvent).where(OutboxEvent.entity_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if template_ids:
                await session.execute(delete(Template).where(Template.id.in_(template_ids)))
            if webhook_ids:
                await session.execute(
                    delete(WebhookEndpoint).where(WebhookEndpoint.id.in_(webhook_ids))
                )
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_get_event_returns_metadata_and_empty_notifications_before_fanout() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    admin_id, admin_key = await _create_scoped_key("admin")
    evt_id = generate_id("evt")
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            created = await client.post(
                "/events",
                json={
                    "event_id": evt_id,
                    "event_type": "order.created",
                    "source": "order-service",
                    "subject_id": "usr_456",
                    "occurred_at": "2026-08-25T17:00:00Z",
                    "payload": {"order_id": "ord_1"},
                },
                headers={"X-API-Key": prod_key},
            )
            assert created.status_code == 202

            resp = await client.get(f"/events/{evt_id}", headers={"X-API-Key": prod_key})
            assert resp.status_code == 200
            body = resp.json()
            assert body["event_id"] == evt_id
            assert body["event_type"] == "order.created"
            assert body["source"] == "order-service"
            assert body["subject_id"] == "usr_456"
            assert body["status"] == "RECEIVED"
            assert body["scheduled_for"] is None
            assert body["notifications"] == []

            # admin also allowed
            admin_resp = await client.get(f"/events/{evt_id}", headers={"X-API-Key": admin_key})
            assert admin_resp.status_code == 200
    finally:
        await _cleanup(
            event_ids=[evt_id],
            notification_ids=[],
            template_ids=[],
            webhook_ids=[],
            key_ids=[prod_id, admin_id],
        )


@pytest.mark.integration
async def test_get_event_includes_template_and_webhook_notifications_ordered() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    evt_id = generate_id("evt")
    tpl_id = generate_id("tpl")
    whk_id = generate_id("whk")
    ntf_email_id = generate_id("ntf")
    ntf_whk_id = generate_id("ntf")
    now = utc_now()
    try:
        engine = create_engine(get_settings())
        factory = create_session_factory(engine)
        try:
            async with factory() as session, session.begin():
                session.add(
                    Event(
                        id=evt_id,
                        event_type="payment.completed",
                        source="billing",
                        subject_id="usr_99",
                        payload={"amount": 100},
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
                        version=2,
                        channel="email",
                        subject="Paid",
                        body="Thanks",
                        is_active=True,
                        created_at=now,
                    )
                )
                session.add(
                    WebhookEndpoint(
                        id=whk_id,
                        user_id="usr_99",
                        url="https://merchant.example/hook",
                        secret_ciphertext="encrypted-placeholder",
                        event_types=["payment.completed"],
                        rate_limit_per_min=60,
                        active=True,
                        created_at=now,
                    )
                )
                await session.flush()
                session.add(
                    Notification(
                        id=ntf_email_id,
                        event_id=evt_id,
                        user_id="usr_99",
                        channel="email",
                        category="transactional",
                        template_id=tpl_id,
                        webhook_endpoint_id=None,
                        recipient="u@example.com",
                        idempotency_key=f"{evt_id}:r1:email:u@example.com",
                        status="DELIVERED",
                        attempt_count=1,
                        max_attempts=5,
                        last_error=None,
                        created_at=now,
                        updated_at=now,
                    )
                )
                session.add(
                    Notification(
                        id=ntf_whk_id,
                        event_id=evt_id,
                        user_id="usr_99",
                        channel="webhook",
                        category="transactional",
                        template_id=None,
                        webhook_endpoint_id=whk_id,
                        recipient="https://merchant.example/hook",
                        idempotency_key=f"{evt_id}:r2:webhook:{whk_id}",
                        status="RETRYING",
                        attempt_count=2,
                        max_attempts=5,
                        last_error="HTTP 503 Service Unavailable",
                        created_at=now + timedelta(milliseconds=10),
                        updated_at=now + timedelta(milliseconds=10),
                    )
                )
        finally:
            await engine.dispose()

        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            resp = await client.get(f"/events/{evt_id}", headers={"X-API-Key": prod_key})
            assert resp.status_code == 200
            notifications = resp.json()["notifications"]
            assert len(notifications) == 2

            assert notifications[0] == {
                "id": ntf_email_id,
                "channel": "email",
                "category": "transactional",
                "template_name": f"tpl_{tpl_id}",
                "template_version": 2,
                "status": "DELIVERED",
                "attempt_count": 1,
                "last_error": None,
            }
            assert notifications[1] == {
                "id": ntf_whk_id,
                "channel": "webhook",
                "category": "transactional",
                "template_name": None,
                "template_version": None,
                "status": "RETRYING",
                "attempt_count": 2,
                "last_error": "HTTP 503 Service Unavailable",
            }
    finally:
        await _cleanup(
            event_ids=[evt_id],
            notification_ids=[ntf_email_id, ntf_whk_id],
            template_ids=[tpl_id],
            webhook_ids=[whk_id],
            key_ids=[prod_id],
        )


@pytest.mark.integration
async def test_get_event_missing_and_auth_errors() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    pref_id, pref_key = await _create_scoped_key("preferences")
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_unauth = await client.get("/events/evt_missing")
            assert r_unauth.status_code == 401
            assert r_unauth.json()["error"]["code"] == "UNAUTHORIZED"

            r_forb = await client.get("/events/evt_missing", headers={"X-API-Key": pref_key})
            assert r_forb.status_code == 403
            assert r_forb.json()["error"]["code"] == "FORBIDDEN"

            r_404 = await client.get("/events/evt_missing", headers={"X-API-Key": prod_key})
            assert r_404.status_code == 404
            assert r_404.json()["error"]["code"] == "EVENT_NOT_FOUND"
    finally:
        await _cleanup(
            event_ids=[],
            notification_ids=[],
            template_ids=[],
            webhook_ids=[],
            key_ids=[prod_id, pref_id],
        )
