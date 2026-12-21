"""Integration tests for GET /notifications/{id}, POST /retry, POST /cancel (T-18, FR-10)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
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
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


async def _create_scoped_key(*scopes: str) -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t18-test",
            scopes=list(scopes),
        )
        assert raw_key is not None
        return key_meta.id, raw_key
    finally:
        await engine.dispose()


async def _seed_notification(
    status: str,
    *,
    attempt_count: int = 0,
    max_attempts: int = 5,
    with_attempts: bool = False,
) -> tuple[str, str]:
    evt_id = generate_id("evt")
    ntf_id = generate_id("ntf")
    now = utc_now()
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            session.add(
                Event(
                    id=evt_id,
                    event_type="order.created",
                    source="svc",
                    subject_id="usr_1",
                    payload={},
                    payload_hash="a" * 64,
                    occurred_at=now,
                    scheduled_for=None,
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
                    user_id="usr_1",
                    channel="email",
                    category="transactional",
                    template_id=None,
                    webhook_endpoint_id=None,
                    recipient="u@example.com",
                    idempotency_key=f"{evt_id}:r1:email:u@example.com",
                    status=status,
                    status_reason=None,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                    scheduled_at=None,
                    next_retry_at=now + timedelta(seconds=30) if status == "RETRYING" else None,
                    delivered_at=now if status == "DELIVERED" else None,
                    last_error="HTTP 503" if status == "DEAD_LETTER" else None,
                    created_at=now,
                    updated_at=now,
                )
            )
            if with_attempts:
                await session.flush()
                # Insert out of order to verify ORDER BY attempt_number ASC
                for num in (2, 1):
                    session.add(
                        DeliveryAttempt(
                            id=generate_id("att"),
                            notification_id=ntf_id,
                            attempt_number=num,
                            provider="smtp",
                            idempotency_key=ntf_id,
                            status="FAILED",
                            response_code=503,
                            latency_ms=120 + num,
                            error=f"err {num}",
                            started_at=now,
                            completed_at=now + timedelta(milliseconds=120 + num),
                        )
                    )
    finally:
        await engine.dispose()
    return evt_id, ntf_id


async def _cleanup(event_ids: list[str], ntf_ids: list[str], key_ids: list[str]) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if ntf_ids:
                await session.execute(
                    delete(DeliveryAttempt).where(DeliveryAttempt.notification_id.in_(ntf_ids))
                )
                await session.execute(delete(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids)))
                await session.execute(delete(Notification).where(Notification.id.in_(ntf_ids)))
            if event_ids:
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_get_notification_returns_ordered_attempts_and_404_when_missing() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    evt_id, ntf_id = await _seed_notification(
        "DEAD_LETTER", attempt_count=2, max_attempts=2, with_attempts=True
    )
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_404 = await client.get("/notifications/ntf_missing", headers={"X-API-Key": prod_key})
            assert r_404.status_code == 404
            assert r_404.json()["error"]["code"] == "NOTIFICATION_NOT_FOUND"

            resp = await client.get(f"/notifications/{ntf_id}", headers={"X-API-Key": prod_key})
            assert resp.status_code == 200
            body = resp.json()
            assert body["id"] == ntf_id
            assert body["event_id"] == evt_id
            assert body["status"] == "DEAD_LETTER"
            assert [a["attempt_number"] for a in body["delivery_attempts"]] == [1, 2]
    finally:
        await _cleanup([evt_id], [ntf_id], [prod_id])


@pytest.mark.integration
async def test_retry_requires_admin_only_allows_dead_letter_and_extends_budget() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    admin_id, admin_key = await _create_scoped_key("admin")
    e_dlq, n_dlq = await _seed_notification("DEAD_LETTER", attempt_count=5, max_attempts=5)
    e_del, n_del = await _seed_notification("DELIVERED", attempt_count=1, max_attempts=5)
    e_q, n_q = await _seed_notification("QUEUED")
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_forb = await client.post(
                f"/notifications/{n_dlq}/retry",
                headers={"X-API-Key": prod_key},
            )
            assert r_forb.status_code == 403
            assert r_forb.json()["error"]["code"] == "FORBIDDEN"

            for bad_id in (n_del, n_q):
                r_conflict = await client.post(
                    f"/notifications/{bad_id}/retry",
                    headers={"X-API-Key": admin_key},
                )
                assert r_conflict.status_code == 409
                assert r_conflict.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            r_ok = await client.post(
                f"/notifications/{n_dlq}/retry",
                headers={"X-API-Key": admin_key},
            )
            assert r_ok.status_code == 202
            body = r_ok.json()
            assert body["id"] == n_dlq
            assert body["status"] == "QUEUED"
            assert body["attempt_count"] == 5
            assert body["max_attempts"] == 10

        engine = create_engine(get_settings())
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                outbox = (
                    await session.execute(select(OutboxEvent).where(OutboxEvent.entity_id == n_dlq))
                ).scalar_one_or_none()
                assert outbox is not None
                assert outbox.stream_name == "notifications:email"
                assert outbox.payload["notification_id"] == n_dlq
        finally:
            await engine.dispose()
    finally:
        await _cleanup([e_dlq, e_del, e_q], [n_dlq, n_del, n_q], [prod_id, admin_id])


@pytest.mark.integration
async def test_cancel_allows_pending_queued_retrying_and_rejects_terminal() -> None:
    prod_id, prod_key = await _create_scoped_key("producer")
    e_p, n_p = await _seed_notification("PENDING")
    e_q, n_q = await _seed_notification("QUEUED")
    e_r, n_r = await _seed_notification("RETRYING")
    e_d, n_d = await _seed_notification("DELIVERED")
    e_dlq, n_dlq = await _seed_notification("DEAD_LETTER")
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            for ok_id in (n_p, n_q, n_r):
                resp = await client.post(
                    f"/notifications/{ok_id}/cancel",
                    headers={"X-API-Key": prod_key},
                )
                assert resp.status_code == 200
                body = resp.json()
                assert body["status"] == "CANCELLED"
                assert body["status_reason"] == "cancelled_by_api"
                assert body["next_retry_at"] is None

            for bad_id in (n_d, n_dlq, n_p):
                resp = await client.post(
                    f"/notifications/{bad_id}/cancel",
                    headers={"X-API-Key": prod_key},
                )
                assert resp.status_code == 409
                assert resp.json()["error"]["code"] == "INVALID_STATE_TRANSITION"
    finally:
        await _cleanup(
            [e_p, e_q, e_r, e_d, e_dlq],
            [n_p, n_q, n_r, n_d, n_dlq],
            [prod_id],
        )
